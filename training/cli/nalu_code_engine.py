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
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _append_private(path: Path, line: str) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        pass
    try:
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _atomic_write_text(target: Path, text: str, mode: int | None = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".nalu_tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def make_unified_diff(old_text: str, new_text: str, label: str) -> str:
    return "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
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
            old_text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return {"ok": False, "error": f"Cannot read target as UTF-8 text: {exc}"}
    else:
        old_text = ""

    old_sha = _sha256_text(old_text)
    if expected_sha256 is not None and old_sha != expected_sha256:
        return {"ok": False, "error": f"File changed on disk since preview (TOCTOU guard triggered): {target.name}"}

    if full_content is not None:
        new_text = full_content
    else:
        if not existed:
            return {"ok": False, "error": f"File not found for find/replace: {target}"}
        if not find_text or replace_text is None:
            return {"ok": False, "error": "Provide both find_text and replace_text, or full_content."}
        occurrences = old_text.count(find_text)
        if occurrences == 0:
            return {"ok": False, "error": f"Target snippet not found in {target.name}"}
        if occurrences > 1 and not replace_all:
            return {
                "ok": False,
                "error": f"Target snippet matched {occurrences} times in {target.name}; pass --all or include more surrounding context.",
            }
        new_text = old_text.replace(find_text, replace_text) if replace_all else old_text.replace(find_text, replace_text, 1)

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


def undo_last_edit(*, backup_dir: Path = BACKUP_DIR, force: bool = False) -> dict[str, Any]:
    """Safely restore the most recent transactional edit (verifies containment & post-edit SHA-256)."""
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

    expected_after = last.get("afterSha256")
    if expected_after and target.is_file() and not force:
        try:
            cur_sha = _sha256_text(target.read_text(encoding="utf-8"))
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
        _atomic_write_text(target, bk_res.read_text(encoding="utf-8"), mode=orig_mode if isinstance(orig_mode, int) else None)
        action = "restored"
    else:
        if target.is_file():
            target.unlink()
        action = "removed_new_file"

    _atomic_write_text(index_path, "\n".join(lines[:-1]) + ("\n" if len(lines) > 1 else ""), mode=0o600)
    return {"ok": True, "action": action, "path": str(target)}


def check_syntax_files(root_path: str | Path, *, max_files: int = 200) -> dict[str, Any]:
    """Read-only deterministic syntax check for Python (.py) and Node (.js/.mjs/.cjs) files."""
    try:
        root = Path(root_path).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "error": f"Could not resolve path: {exc}", "checked": 0, "errors": []}
    if not root.exists():
        return {"ok": False, "error": f"Path not found: {root}", "checked": 0, "errors": []}

    py_files: list[Path] = []
    js_files: list[Path] = []
    if root.is_file():
        if root.suffix == ".py":
            py_files.append(root)
        elif root.suffix in (".js", ".mjs", ".cjs"):
            js_files.append(root)
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in sec.SKIP_DIRS)
            for fname in sorted(filenames):
                if len(py_files) + len(js_files) >= max_files:
                    break
                p = Path(dirpath) / fname
                if p.is_symlink():
                    continue
                if p.suffix == ".py":
                    py_files.append(p)
                elif p.suffix in (".js", ".mjs", ".cjs"):
                    js_files.append(p)
            if len(py_files) + len(js_files) >= max_files:
                break

    errors: list[dict[str, str]] = []
    for pf in py_files:
        try:
            if pf.stat().st_size > sec.MAX_FILE_BYTES:
                continue
            compile(pf.read_bytes(), str(pf), "exec")
        except (SyntaxError, ValueError, OSError) as exc:
            errors.append({"file": str(pf), "kind": "python-syntax", "error": str(exc)})

    node_bin = shutil.which("node")
    if node_bin:
        for jf in js_files:
            try:
                proc = subprocess.run([node_bin, "--check", str(jf)], capture_output=True, text=True, timeout=15)
                if proc.returncode != 0:
                    errors.append({"file": str(jf), "kind": "js-syntax", "error": (proc.stderr or proc.stdout).strip()[:400]})
            except (subprocess.TimeoutExpired, OSError) as exc:
                errors.append({"file": str(jf), "kind": "js-syntax", "error": str(exc)})

    return {
        "ok": len(errors) == 0,
        "checked": len(py_files) + (len(js_files) if node_bin else 0),
        "pythonChecked": len(py_files),
        "jsChecked": len(js_files) if node_bin else 0,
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
