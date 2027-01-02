#!/usr/bin/env python3
"""Nalu CLI v3.0 — Transactional Patch Engine, Multi-Pass Verifier & Code Review Helpers.

Provides:
  - Safe transactional file edits with unified diffs, private (0600/0700) backups, SHA-256 TOCTOU
    & rollback verification, atomic writes, and 1-command rollback (`undo`).
  - Deterministic read-only local project verification (in-memory Python/Node syntax checks,
    defensive security audit, git diff hygiene, optional safe test command).
  - Execution-verified self-repair loop against the local Nalu daemon (:8787).
  - 4-lens quality review (Correctness, Defensive Security, Architecture, Design/UX).
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import tempfile
from typing import Any, Callable

import nalu_agent_tools as tools
import nalu_design_marketing as dm
import nalu_security_audit as sec

BACKUP_DIR = Path.home() / ".nalu" / "edit_backups"


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    if path.parent.name == ".nalu":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass


def _write_private_exclusive(path: Path, text: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(str(path), flags, 0o600)
    try:
        fh = os.fdopen(fd, "w", encoding="utf-8", newline="")
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    with fh:
        fh.write(text)


def _append_private(path: Path, line: str) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    if hasattr(os, "fchmod"):
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
    try:
        fh = os.fdopen(fd, "a", encoding="utf-8", newline="")
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    with fh:
        fh.write(line)


def _atomic_write_text(target: Path, text: str, mode: int | None = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".nalu_tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        try:
            fh = os.fdopen(fd, "w", encoding="utf-8", newline="")
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        with fh:
            fh.write(text)
        if mode is not None and os.name != "nt":
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def make_unified_diff(old_text: str, new_text: str, label: str) -> str:
    old_norm = old_text.replace("\r\n", "\n")
    new_norm = new_text.replace("\r\n", "\n")
    a_text, b_text = (old_norm, new_norm) if old_norm != new_norm else (old_text, new_text)
    return "".join(
        difflib.unified_diff(
            a_text.splitlines(keepends=True),
            b_text.splitlines(keepends=True),
            fromfile=f"a/{label}",
            tofile=f"b/{label}",
            n=3,
        )
    )


def apply_transactional_edit(
    path_str: str | Path,
    *,
    find_text: str | None = None,
    replace_text: str | None = None,
    full_content: str | None = None,
    replace_all: bool = False,
    dry_run: bool = False,
    expected_sha256: str | None = None,
    allowed_root: Path | None = None,
    backup_dir: Path = BACKUP_DIR,
) -> dict[str, Any]:
    """Apply a safe atomic edit with unified diff preview and private 0600 rollback backup."""
    raw_target = Path(path_str).expanduser()
    if raw_target.is_symlink():
        return {"ok": False, "error": f"Refusing to edit symlink directly: {raw_target}"}
    try:
        target = raw_target.resolve()
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "error": f"Could not resolve target path: {exc}"}

    if allowed_root is not None:
        root_res = Path(allowed_root).expanduser().resolve()
        if not target.is_relative_to(root_res):
            return {"ok": False, "error": f"Path {target} is outside allowed workspace root {root_res}"}

    if target.exists() and not target.is_file():
        return {"ok": False, "error": f"Target exists and is not a regular file: {target}"}

    existed = target.is_file()
    orig_mode: int | None = None
    if existed:
        try:
            orig_mode = stat.S_IMODE(target.stat().st_mode)
            with target.open("r", encoding="utf-8", newline="") as fh:
                old_text = fh.read()
        except (OSError, UnicodeDecodeError) as exc:
            return {"ok": False, "error": f"Cannot read target as UTF-8 text: {exc}"}
    else:
        old_text = ""

    old_sha = _sha256_text(old_text)
    if expected_sha256 is not None and old_sha != expected_sha256:
        return {"ok": False, "error": f"File changed on disk since preview (TOCTOU guard triggered): {target.name}"}

    crlf_count = old_text.count("\r\n")
    lf_count = old_text.count("\n")
    orig_crlf = existed and crlf_count > 0 and crlf_count >= (lf_count / 2)

    if full_content is not None:
        if orig_crlf and "\r\n" not in full_content and "\n" in full_content:
            new_text = full_content.replace("\n", "\r\n")
        else:
            new_text = full_content
    else:
        if not existed:
            return {"ok": False, "error": f"File not found for find/replace: {target}"}
        if not find_text or replace_text is None:
            return {"ok": False, "error": "Provide both find_text and replace_text, or full_content."}
        eff_find = find_text
        eff_replace = replace_text
        occurrences = old_text.count(eff_find)
        if occurrences == 0 and orig_crlf and "\r\n" not in eff_find and "\n" in eff_find:
            cand_find = eff_find.replace("\n", "\r\n")
            occurrences = old_text.count(cand_find)
            if occurrences > 0:
                eff_find = cand_find
        if occurrences == 0:
            return {"ok": False, "error": f"Target snippet not found in {target.name}"}
        if occurrences > 1 and not replace_all:
            return {
                "ok": False,
                "error": f"Target snippet matched {occurrences} times in {target.name}; pass --all or include more surrounding context.",
            }
        if orig_crlf and "\r\n" not in eff_replace and "\n" in eff_replace:
            eff_replace = eff_replace.replace("\n", "\r\n")
        new_text = old_text.replace(eff_find, eff_replace) if replace_all else old_text.replace(eff_find, eff_replace, 1)

    diff = make_unified_diff(old_text, new_text, target.name)
    if dry_run or old_text == new_text:
        return {
            "ok": True,
            "dryRun": dry_run,
            "path": str(target),
            "changed": old_text != new_text,
            "oldSha256": old_sha,
            "diff": diff,
        }

    _ensure_private_dir(backup_dir)
    stamp = _utc_stamp()
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", target.name)
    backup_path = backup_dir / f"{stamp}_{secrets.token_hex(6)}_{safe_name}.bak"
    if existed:
        _write_private_exclusive(backup_path, old_text)

    _atomic_write_text(target, new_text, mode=orig_mode)
    after_sha = _sha256_text(new_text)

    rec = {
        "utc": stamp,
        "path": str(target),
        "existed": existed,
        "backupPath": str(backup_path) if existed else None,
        "afterSha256": after_sha,
        "origMode": orig_mode,
    }
    _append_private(backup_dir / "history.jsonl", json.dumps(rec) + "\n")

    return {
        "ok": True,
        "dryRun": False,
        "path": str(target),
        "changed": old_text != new_text,
        "backupPath": rec["backupPath"],
        "afterSha256": after_sha,
        "diff": diff,
    }


def record_trash_delete(
    target_path: str | Path,
    trash_path: str | Path,
    *,
    backup_dir: Path = BACKUP_DIR,
) -> dict[str, Any]:
    """Record a file/folder moved to Trash in edit history so undo/rewind can restore it."""
    target = Path(target_path).expanduser().resolve()
    trashed = Path(trash_path).expanduser().resolve()
    _ensure_private_dir(backup_dir)
    rec = {
        "utc": _utc_stamp(),
        "action": "trash",
        "path": str(target),
        "trashPath": str(trashed),
        "existed": True,
        "backupPath": None,
    }
    _append_private(backup_dir / "history.jsonl", json.dumps(rec) + "\n")
    return {"ok": True, "path": str(target), "trashPath": str(trashed)}


def undo_last_edit(*, backup_dir: Path = BACKUP_DIR, force: bool = False) -> dict[str, Any]:
    """Safely restore the most recent edit or Trash delete (verifies containment & post-edit SHA-256)."""
    index_path = backup_dir / "history.jsonl"
    if not index_path.is_file():
        return {"ok": False, "error": "No edit history found to undo."}
    try:
        lines = [ln for ln in index_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except (OSError, UnicodeDecodeError) as exc:
        return {"ok": False, "error": f"Could not read edit history: {exc}"}
    if not lines:
        return {"ok": False, "error": "Edit history is empty."}

    try:
        last = json.loads(lines[-1])
        target = Path(last["path"])
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        return {"ok": False, "error": f"Corrupted edit history entry: {exc}"}

    if target.is_symlink():
        return {"ok": False, "error": f"Refusing to undo onto symlink: {target}"}

    if last.get("action") == "trash":
        raw_trash = last.get("trashPath")
        if not raw_trash:
            return {"ok": False, "error": "Missing trashPath in history entry."}
        trash_p = Path(raw_trash)
        if trash_p.is_symlink():
            return {"ok": False, "error": f"Refusing symlink trash path: {trash_p}"}
        if not trash_p.exists():
            return {"ok": False, "error": f"Deleted item is no longer in Trash: {trash_p}"}
        if target.exists():
            if not force:
                return {"ok": False, "error": f"{target.name} already exists; pass --force to replace it with the deleted copy."}
            if target.is_dir():
                return {"ok": False, "error": f"Refusing to overwrite existing folder: {target}"}
            target.unlink()
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(trash_p), str(target))
        _atomic_write_text(index_path, "\n".join(lines[:-1]) + ("\n" if len(lines) > 1 else ""), mode=0o600)
        return {"ok": True, "action": "restored_from_trash", "path": str(target)}

    expected_after = last.get("afterSha256")
    if expected_after and target.is_file() and not force:
        try:
            with target.open("r", encoding="utf-8", newline="") as fh:
                cur_sha = _sha256_text(fh.read())
        except (OSError, UnicodeDecodeError) as exc:
            return {"ok": False, "error": f"Cannot verify target before undo: {exc}"}
        if cur_sha != expected_after:
            return {
                "ok": False,
                "error": f"{target.name} was modified after the last Nalu edit; pass --force to overwrite anyway.",
            }

    existed = bool(last.get("existed"))
    orig_mode = last.get("origMode")
    if existed:
        raw_bk = last.get("backupPath")
        if not raw_bk:
            return {"ok": False, "error": "Missing backupPath in history entry."}
        bk_path = Path(raw_bk)
        if bk_path.is_symlink():
            return {"ok": False, "error": f"Refusing symlink backup path: {bk_path}"}
        bk_res = bk_path.resolve()
        if not bk_res.is_relative_to(backup_dir.resolve()):
            return {"ok": False, "error": f"Backup path escapes backup directory: {bk_res}"}
        if not bk_res.is_file():
            return {"ok": False, "error": f"Backup file missing: {bk_res}"}
        with bk_res.open("r", encoding="utf-8", newline="") as fh:
            bk_text = fh.read()
        _atomic_write_text(target, bk_text, mode=orig_mode if isinstance(orig_mode, int) else None)
        action = "restored"
    else:
        if target.is_file():
            target.unlink()
        action = "removed_new_file"

    _atomic_write_text(index_path, "\n".join(lines[:-1]) + ("\n" if len(lines) > 1 else ""), mode=0o600)
    return {"ok": True, "action": action, "path": str(target)}


def _strip_jsonc(text: str) -> str:
    """Strip // and /* */ comments (outside strings) and trailing commas for tsconfig/jsconfig/VSCode JSONC."""
    out: list[str] = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                if text[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _find_js_tool(name: str, root: Path) -> str | None:
    """Locate esbuild/tsc on PATH or inside the nearest ancestor node_modules/.bin."""
    found = shutil.which(name)
    if found:
        return found
    start = root if root.is_dir() else root.parent
    home = Path.home().resolve()
    candidates = [name + ".cmd", name] if os.name == "nt" else [name]
    cur = start
    for _ in range(5):
        bin_dir = cur / "node_modules" / ".bin"
        if bin_dir.is_dir():
            for cand in candidates:
                exe = bin_dir / cand
                if exe.is_file() and os.access(exe, os.X_OK):
                    return str(exe)
        if cur == home or cur.parent == cur:
            break
        cur = cur.parent
    return None


def _clean_esbuild_error(raw: str) -> str:
    """Keep concise esbuild syntax diagnostics without npm wrapper stack noise."""
    text = raw.strip()
    cut = text.find("\nnode:child_process:")
    if cut != -1:
        text = text[:cut].strip()
    return text[:400]


def check_syntax_files(root_path: str | Path, *, max_files: int = 200) -> dict[str, Any]:
    """Read-only deterministic syntax check for Python, JS/MJS/CJS, TS/TSX, JSON, TOML, and Shell files."""
    try:
        root = Path(root_path).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "error": f"Could not resolve path: {exc}", "checked": 0, "errors": []}
    if not root.exists():
        return {"ok": False, "error": f"Path not found: {root}", "checked": 0, "errors": []}

    py_files: list[Path] = []
    js_files: list[Path] = []
    ts_files: list[Path] = []
    json_files: list[Path] = []
    toml_files: list[Path] = []
    sh_files: list[Path] = []

    def _classify(p: Path) -> bool:
        suf = p.suffix.lower()
        if suf == ".py":
            py_files.append(p)
        elif suf in (".js", ".mjs", ".cjs"):
            js_files.append(p)
        elif suf in (".ts", ".tsx", ".mts", ".cts", ".jsx"):
            ts_files.append(p)
        elif suf == ".json":
            json_files.append(p)
        elif suf == ".toml":
            toml_files.append(p)
        elif suf in (".sh", ".bash", ".zsh"):
            sh_files.append(p)
        else:
            return False
        return True

    if root.is_file():
        _classify(root)
    else:
        total_found = 0
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in sec.SKIP_DIRS)
            for fname in sorted(filenames):
                if total_found >= max_files:
                    break
                p = Path(dirpath) / fname
                if p.is_symlink():
                    continue
                if _classify(p):
                    total_found += 1
            if total_found >= max_files:
                break

    errors: list[dict[str, str]] = []
    py_checked = 0
    for pf in py_files:
        try:
            if pf.stat().st_size > sec.MAX_FILE_BYTES:
                continue
            py_checked += 1
            compile(pf.read_bytes(), str(pf), "exec")
        except (SyntaxError, ValueError, OSError) as exc:
            errors.append({"file": str(pf), "kind": "python-syntax", "error": str(exc)})

    json_checked = 0
    for jf_json in json_files:
        try:
            if jf_json.stat().st_size > sec.MAX_FILE_BYTES:
                continue
            json_checked += 1
            raw_json = jf_json.read_text(encoding="utf-8")
            name_low = jf_json.name.lower()
            is_jsonc = (
                name_low in ("tsconfig.json", "jsconfig.json")
                or name_low.startswith("tsconfig.")
                or jf_json.parent.name == ".vscode"
            )
            json.loads(_strip_jsonc(raw_json) if is_jsonc else raw_json)
        except (ValueError, OSError) as exc:
            errors.append({"file": str(jf_json), "kind": "json-syntax", "error": str(exc)})

    toml_checked = 0
    if toml_files:
        try:
            import tomllib  # Python 3.11+
            for tf in toml_files:
                try:
                    if tf.stat().st_size > sec.MAX_FILE_BYTES:
                        continue
                    toml_checked += 1
                    tomllib.loads(tf.read_text(encoding="utf-8"))
                except (ValueError, OSError) as exc:
                    errors.append({"file": str(tf), "kind": "toml-syntax", "error": str(exc)})
        except ImportError:
            pass

    sh_checked = 0
    bash_bin = shutil.which("bash") or shutil.which("sh")
    if bash_bin and os.name != "nt":
        zsh_bin = shutil.which("zsh")
        sh_bin = shutil.which("sh") or bash_bin
        for sf in sh_files:
            try:
                if sf.stat().st_size > sec.MAX_FILE_BYTES:
                    continue
                first_line = sf.read_text(encoding="utf-8", errors="replace").splitlines()[:1]
                shebang = first_line[0].lower() if first_line and first_line[0].startswith("#!") else ""
                if (sf.suffix.lower() == ".zsh" or "zsh" in shebang) and zsh_bin:
                    checker = zsh_bin
                elif shebang.endswith("/sh") or " sh" in shebang:
                    checker = sh_bin
                else:
                    checker = bash_bin
                proc = subprocess.run([checker, "-n", str(sf)], capture_output=True, text=True, timeout=10)
                sh_checked += 1
                if proc.returncode != 0:
                    errors.append({"file": str(sf), "kind": "shell-syntax", "error": (proc.stderr or proc.stdout).strip()[:400]})
            except (subprocess.TimeoutExpired, OSError) as exc:
                errors.append({"file": str(sf), "kind": "shell-syntax", "error": str(exc)})

    js_checked = 0
    node_bin = shutil.which("node")
    if node_bin:
        for jf in js_files:
            try:
                if jf.stat().st_size > sec.MAX_FILE_BYTES:
                    continue
                js_checked += 1
                proc = subprocess.run([node_bin, "--check", str(jf)], capture_output=True, text=True, timeout=15)
                if proc.returncode != 0:
                    err_txt = (proc.stderr or proc.stdout).strip()
                    if jf.suffix.lower() == ".js" and (
                        "To load an ES module" in err_txt
                        or "Cannot use import statement outside a module" in err_txt
                        or "Unexpected token 'export'" in err_txt
                    ):
                        esm_proc = subprocess.run(
                            [node_bin, "--input-type=module", "--check"],
                            input=jf.read_text(encoding="utf-8", errors="replace"),
                            capture_output=True,
                            text=True,
                            timeout=15,
                        )
                        if esm_proc.returncode == 0:
                            continue
                        err_txt = (esm_proc.stderr or esm_proc.stdout).strip() or err_txt
                    errors.append({"file": str(jf), "kind": "js-syntax", "error": err_txt[:400]})
            except (subprocess.TimeoutExpired, OSError) as exc:
                errors.append({"file": str(jf), "kind": "js-syntax", "error": str(exc)})

    ts_checked = 0
    if ts_files:
        esbuild_bin = _find_js_tool("esbuild", root)
        tsc_bin = None if esbuild_bin else _find_js_tool("tsc", root)
        if esbuild_bin:
            for tsf in ts_files:
                try:
                    if tsf.stat().st_size > sec.MAX_FILE_BYTES:
                        continue
                    suf = tsf.suffix.lower()
                    loader = "tsx" if suf == ".tsx" else ("jsx" if suf == ".jsx" else "ts")
                    proc = subprocess.run(
                        [esbuild_bin, f"--loader={loader}", f"--sourcefile={tsf.name}"],
                        input=tsf.read_bytes(),
                        capture_output=True,
                        timeout=15,
                    )
                    ts_checked += 1
                    if proc.returncode != 0:
                        raw_err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace")
                        errors.append({"file": str(tsf), "kind": "ts-syntax", "error": _clean_esbuild_error(raw_err)})
                except (subprocess.TimeoutExpired, OSError) as exc:
                    errors.append({"file": str(tsf), "kind": "ts-syntax", "error": str(exc)})
        elif tsc_bin:
            only_ts = [p for p in ts_files if p.suffix.lower() in (".ts", ".tsx", ".mts", ".cts")]
            for tsf in only_ts:
                try:
                    if tsf.stat().st_size > sec.MAX_FILE_BYTES:
                        continue
                    proc = subprocess.run(
                        [tsc_bin, "--noEmit", "--pretty", "false", "--skipLibCheck", "--jsx", "preserve", str(tsf)],
                        capture_output=True,
                        text=True,
                        timeout=20,
                    )
                    ts_checked += 1
                    if proc.returncode != 0:
                        out_txt = (proc.stdout or "") + "\n" + (proc.stderr or "")
                        syn_lines = [ln.strip() for ln in out_txt.splitlines() if re.search(r"error TS1\d{3}:", ln)]
                        if syn_lines:
                            errors.append({"file": str(tsf), "kind": "ts-syntax", "error": "\n".join(syn_lines[:3])[:400]})
                except (subprocess.TimeoutExpired, OSError) as exc:
                    errors.append({"file": str(tsf), "kind": "ts-syntax", "error": str(exc)})

    return {
        "ok": len(errors) == 0,
        "checked": py_checked + js_checked + ts_checked + json_checked + toml_checked + sh_checked,
        "pythonChecked": py_checked,
        "jsChecked": js_checked,
        "tsChecked": ts_checked,
        "jsonChecked": json_checked,
        "tomlChecked": toml_checked,
        "shellChecked": sh_checked,
        "errors": errors,
    }


def _run_test_argv(test_cmd: str, cwd: Path, timeout: int = 120) -> dict[str, Any]:
    """Run an explicitly confirmed test command without invoking a login shell."""
    try:
        argv = shlex.split(test_cmd)
    except ValueError as exc:
        return {"ok": False, "returncode": 2, "stdout": "", "stderr": f"Invalid test command quoting: {exc}"}
    if not argv:
        return {"ok": False, "returncode": 2, "stdout": "", "stderr": "Empty test command."}
    try:
        proc = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, timeout=timeout, shell=False)
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": proc.stdout[-12000:],
            "stderr": proc.stderr[-4000:],
        }
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {"ok": False, "returncode": 1, "stdout": "", "stderr": str(exc)}


def verify_workspace(
    target: str | Path = ".",
    *,
    test_cmd: str | None = None,
    fail_on_sec: str = "HIGH",
) -> dict[str, Any]:
    """Run deterministic local verification: syntax + defensive security + git diff check + optional tests."""
    try:
        root = Path(target).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        return {
            "ok": False,
            "target": str(target),
            "syntax": {"ok": False, "checked": 0, "pythonChecked": 0, "jsChecked": 0, "errors": [], "error": str(exc)},
            "security": {"ok": False, "filesScanned": 0, "counts": {}, "failThreshold": fail_on_sec, "topFindings": []},
            "gitDiffCheck": {"ok": True, "skipped": True},
            "tests": None,
        }
    if not root.exists():
        err = f"Path not found: {root}"
        return {
            "ok": False,
            "target": str(root),
            "syntax": {"ok": False, "checked": 0, "pythonChecked": 0, "jsChecked": 0, "errors": [], "error": err},
            "security": {"ok": False, "filesScanned": 0, "counts": {}, "failThreshold": fail_on_sec, "topFindings": []},
            "gitDiffCheck": {"ok": True, "skipped": True},
            "tests": None,
        }
    syn = check_syntax_files(root)
    sec_rep = sec.scan_path(root)
    sec_fail = sec.exceeds_threshold(sec_rep, fail_on_sec)

    git_check: dict[str, Any] = {"ok": True, "skipped": True}
    cwd = root if root.is_dir() else root.parent
    try:
        g_proc = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=str(cwd), capture_output=True, text=True, timeout=15)
        if g_proc.returncode == 0:
            dc = subprocess.run(["git", "diff", "--check"], cwd=str(cwd), capture_output=True, text=True, timeout=15)
            git_check = {"ok": dc.returncode == 0, "skipped": False, "output": (dc.stdout or dc.stderr).strip()[:1000]}
    except (subprocess.TimeoutExpired, OSError):
        git_check = {"ok": True, "skipped": True}

    test_res: dict[str, Any] | None = None
    if test_cmd:
        test_res = _run_test_argv(test_cmd, cwd=cwd, timeout=120)

    overall_ok = (
        bool(syn["ok"])
        and bool(sec_rep["ok"])
        and not sec_fail
        and bool(git_check["ok"])
        and (True if test_res is None else bool(test_res["ok"]))
    )
    return {
        "ok": overall_ok,
        "target": str(root),
        "syntax": syn,
        "security": {
            "ok": sec_rep["ok"] and not sec_fail,
            "filesScanned": sec_rep.get("filesScanned", 0),
            "counts": sec_rep.get("counts", {}),
            "failThreshold": fail_on_sec,
            "topFindings": sec_rep.get("findings", [])[:10],
        },
        "gitDiffCheck": git_check,
        "tests": test_res,
    }


def extract_fenced_blocks(text: str, lang_hint: str | None = None) -> list[tuple[str, str]]:
    """Extract (language, code) pairs from markdown fenced blocks (handles CRLF and trailing spaces)."""
    blocks = re.findall(r"```([A-Za-z0-9_+-]*)[ \t]*\r?\n(.*?)```", text, flags=re.DOTALL)
    out = [(lang.lower().strip(), code) for lang, code in blocks]
    if lang_hint:
        lh = lang_hint.lower()
        return [(l, c) for l, c in out if l == lh or (lh == "python" and l in ("py", "python3", ""))]
    return out


def multi_angle_static_review(target: str | Path) -> dict[str, Any]:
    """Run 4 deterministic local review lenses on a file or directory (zero cloud calls)."""
    try:
        p = Path(target).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "error": f"Could not resolve path: {exc}"}
    if not p.exists():
        return {"ok": False, "error": f"Path not found: {p}"}

    syn = check_syntax_files(p)
    sec_rep = sec.scan_path(p)

    arch_notes: list[str] = []
    files_list: list[Path] = []
    if p.is_file():
        files_list = [p]
    else:
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = sorted(d for d in dirnames if d not in sec.SKIP_DIRS)
            for fname in sorted(filenames):
                if len(files_list) >= 100:
                    break
                f = Path(dirpath) / fname
                if not f.is_symlink() and f.suffix in (".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".html", ".css"):
                    files_list.append(f)
            if len(files_list) >= 100:
                break

    for f in files_list:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = text.splitlines()
        if len(lines) > 800:
            arch_notes.append(f"{f.name}: {len(lines)} lines — consider splitting into focused modules.")
        if f.suffix == ".py":
            try:
                tree = ast.parse(text, filename=str(f))
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and getattr(node, "end_lineno", None):
                        span = int(node.end_lineno) - int(node.lineno) + 1
                        if span > 120:
                            arch_notes.append(f"{f.name}:{node.lineno} `def {node.name}` spans {span} lines.")
            except SyntaxError:
                pass

    site_audits: list[dict[str, Any]] = []
    html_files = [f for f in files_list if f.suffix.lower() in (".html", ".htm")][:5]
    for hf in html_files:
        site_audits.append(dm.audit_site(hf))

    return {
        "ok": syn["ok"] and not sec.exceeds_threshold(sec_rep, "HIGH"),
        "target": str(p),
        "lenses": {
            "1_correctness_syntax": syn,
            "2_defensive_security": {
                "counts": sec_rep.get("counts", {}),
                "findings": sec_rep.get("findings", [])[:15],
            },
            "3_architecture_maintainability": {
                "filesInspected": len(files_list),
                "notes": arch_notes[:15],
            },
            "4_design_ux_marketing": {
                "htmlFilesAudited": len(site_audits),
                "audits": site_audits,
            },
        },
    }


def run_verified_code_loop(
    task: str,
    ask_fn: Callable[[str], dict[str, Any]],
    *,
    file_paths: list[str] | None = None,
    exec_py: bool = False,
    require_os_sandbox: bool = False,
    max_repairs: int = 2,
) -> dict[str, Any]:
    """Query local Nalu daemon with repo context and iteratively self-repair Python failures."""
    ctx_parts: list[str] = []
    for fp in (file_paths or []):
        rf = tools.read_workspace_file(fp, 1, 260)
        if not rf.get("ok"):
            return {"ok": False, "error": rf.get("error", f"Could not read {fp}")}
        ctx_parts.append(f"[File: {rf['path']}]\n{rf['content']}")

    g = tools.git_status_summary(".")
    if g.get("ok") and g.get("status"):
        ctx_parts.append(f"[Git Status]\n{g['status'][:600]}")

    prompt = (
        ("\n\n".join(ctx_parts) + "\n\n") if ctx_parts else ""
    ) + (
        f"Coding Task:\n{task}\n\n"
        "Requirements: Write clean, defensive, bug-free code inside fenced code blocks (e.g. ```python ... ```). "
        "Include edge-case handling and zero hardcoded secrets."
    )

    attempts: list[dict[str, Any]] = []
    cur_prompt = prompt
    last_reply = ""
    passed = not exec_py

    for attempt in range(1, max(1, max_repairs + 1) + 1):
        res = ask_fn(cur_prompt)
        if res.get("offline") or not res.get("ok", True):
            return {"ok": False, "offline": bool(res.get("offline")), "error": res.get("error", "Local Nalu daemon error"), "attempts": attempts}
        reply = (res.get("reply") or res.get("response") or res.get("text") or "").strip()
        last_reply = reply
        rec: dict[str, Any] = {"attempt": attempt, "replyLen": len(reply)}

        if not exec_py:
            attempts.append(rec)
            passed = True
            break

        blocks = extract_fenced_blocks(reply, "python")
        if not blocks:
            rec["execOk"] = False
            rec["error"] = "No fenced Python code block found in reply."
            attempts.append(rec)
            cur_prompt = (
                f"{prompt}\n\nYour previous reply had no fenced ```python``` block. "
                "Respond with a complete, self-contained runnable ```python ... ``` block."
            )
            continue

        run = tools.run_python_code(blocks[0][1], require_os_sandbox=require_os_sandbox)
        rec["execOk"] = bool(run["ok"])
        rec["stdout"] = (run.get("stdout") or "")[:1000]
        rec["stderr"] = (run.get("stderr") or run.get("error") or "")[:1000]
        attempts.append(rec)
        if run["ok"]:
            passed = True
            break

        cur_prompt = (
            f"{prompt}\n\nPrevious Python attempt failed with:\n{rec['stderr']}\n\n"
            "Fix the exact root cause and return the complete corrected ```python ... ``` block."
        )

    return {
        "ok": passed,
        "reply": last_reply,
        "attempts": attempts,
    }
