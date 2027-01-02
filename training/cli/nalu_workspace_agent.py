#!/usr/bin/env python3
"""Nalu Workspace File-Builder & Transactional Editor Agent (shared by `nalu` and `nalu-obl`).

Gives BOTH `nalu` and `nalu-obl` the real ability to create, scaffold, read, and edit
files in whichever repo/directory the terminal is open in (`Path.cwd()`) OR any explicit
folder on the computer (`/cd <dir>` or mentioning a path like `~/Desktop/my-app`).

Safety & engineering invariants:
  - Every write/patch goes through `nalu_code_engine.apply_transactional_edit` (atomic writes,
    symlink protection, private 0600 undo backups in `~/.nalu/backups/`, full `/undo` support).
  - Blocks OS-critical system directories (`/System`, `/usr`, `/bin`, `/sbin`, `/etc`, etc.).
  - Never triggers accidental writes on casual chat — only runs file actions when the user
    explicitly requests creating/building/editing/fixing/saving files (or runs `/apply`).
  - Runs read-only syntax verification on every newly written/edited Python/JS/JSON file.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys
from typing import Any

CLI_DIR = Path(__file__).resolve().parent
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

import nalu_code_engine as code_eng  # noqa: E402

# System-critical directories that the CLI agent will NEVER modify
_FORBIDDEN_PREFIXES = (
    "/System",
    "/usr",
    "/bin",
    "/sbin",
    "/etc",
    "/private/etc",
    "/private/var/db",
    "/dev",
    "/proc",
    "/Library/System",
)

_FORBIDDEN_HOME_SUBPATHS = (
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
)

_FORBIDDEN_HOME_FILES = (
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".docker/config.json",
    ".kaggle/kaggle.json",
    ".nalu/cli.json",
    ".nalu/phone_bridge_secret",
    ".nalu/chat_memory_line.json",
    ".nalu/local_api_key",
    ".nalu/chat_memory.sqlite",
    ".nalu/mcp.json",
    ".nalu/settings.json",
    ".nalu/access",
)

_MODEL_WEIGHT_EXTS = frozenset({".gguf", ".safetensors", ".nalum"})
_MODEL_DIR_PARTS = ((".nalu", "models"), ("training", ".model-cache"), ("training", "runs"))
_REF_SECRET_RE = re.compile(
    r"(^|/)(\.env[^/]*|[^/]*(secret|credential|token|api[-_]?key)[^/]*|id_[a-z0-9]+|[^/]+\.(pem|p8|p12|key)|"
    r"cli\.json|chat_memory_line\.json|phone_bridge_secret|local_api_key|\.netrc|\.npmrc|\.pypirc|kaggle\.json)$",
    re.I,
)

_WRITE_INTENT_RE = re.compile(
    r"\b("
    r"build|create|scaffold|generate|write|edit|modify|update|fix|patch|refactor|"
    r"implement|make|add|save|put|init|initialize|setup|set up|code|rewrite|delete|remove"
    r")\b",
    re.I,
)

_TARGET_CUE_RE = re.compile(
    r"\b("
    r"repo|repository|folder|directory|project|file|files|codebase|app|site|website|"
    r"script|module|component|package|here|this\s+repo|this\s+folder|this\s+dir|"
    r"in\s+this|to\s+disk|on\s+disk|onto\s+disk"
    r")\b|(?:~/|/Users/|/tmp/|\./|\.[a-zA-Z0-9]{1,5}\b)",
    re.I,
)

# Matches explicit folder targets like "in ~/Desktop/my-app" or "into /Users/me/proj"
_EXPLICIT_DIR_RE = re.compile(
    r"(?:\b(?:in|into|at|under|to)\s+)(?P<path>(?:~|/Users|/tmp|/var/folders|\.\.?/)[^\s,;\"'<>|]+)",
    re.I,
)

# Explicit write/patch fenced blocks:
#   ```write:src/app.py
#   ```patch:src/app.py
#   ```python:src/app.py
#   ```python filename=src/app.py
_EXPLICIT_BLOCK_RE = re.compile(
    r"```(?P<header>[^\r\n`]+)\r?\n(?P<body>.*?)```",
    re.DOTALL,
)

# Heading / label right before a standard fenced block, e.g.:
#   ### `src/app.py`
#   **src/app.py**:
#   File: src/app.py
_HEADING_FILE_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:#{1,4}[ \t]+|\*\*[ \t]*|(?:File|Path)[ \t]*:[ \t]*)?`?(?P<path>[A-Za-z0-9_./~-]+\.[A-Za-z0-9]{1,8})`?(?:\*\*|:)?[ \t]*\r?\n```(?P<lang>[A-Za-z0-9_+-]*)[ \t]*\r?\n(?P<body>.*?)```",
    re.DOTALL,
)

_FIRST_LINE_FILE_RE = re.compile(
    r"^(?:#|//|--|/\*)\s*(?:file(?:name)?|path)\s*:\s*(?P<path>[A-Za-z0-9_./~-]+\.[A-Za-z0-9]{1,8})\s*(?:\*/)?$",
    re.I,
)

_PATCH_SPLIT_RE = re.compile(
    r"<<<FIND\r?\n(?P<find>.*?)\r?\n===REPLACE\r?\n(?P<replace>.*?)\r?\n>>>",
    re.DOTALL,
)


def is_safe_target_path(target: Path) -> tuple[bool, str]:
    """Reject OS-critical system directories, sensitive credential paths, and trained model weights."""
    try:
        resolved = target.expanduser().resolve()
    except Exception as exc:
        return False, f"Invalid path: {exc}"
    s = str(resolved)
    for pref in _FORBIDDEN_PREFIXES:
        if s == pref or s.startswith(pref + "/"):
            return False, f"Refusing to write inside protected system path: {pref}"
    home = Path.home().resolve()
    for sub in _FORBIDDEN_HOME_SUBPATHS:
        blocked = home / sub
        if resolved == blocked or resolved.is_relative_to(blocked):
            return False, f"Refusing to write inside protected credential directory: ~/{sub}"
    for rel_f in _FORBIDDEN_HOME_FILES:
        blocked_f = home / rel_f
        if resolved == blocked_f or resolved.is_relative_to(blocked_f):
            return False, f"Refusing to write protected credential/config path: ~/{rel_f}"
    nalu_models = home / ".nalu" / "models"
    if resolved == nalu_models or resolved.is_relative_to(nalu_models):
        return False, "Refusing to modify protected model weights directory: ~/.nalu/models"
    if resolved.suffix.lower() in _MODEL_WEIGHT_EXTS:
        return False, f"Refusing to modify protected model weight file: {resolved.name}"
    parts = resolved.parts
    for pair in _MODEL_DIR_PARTS:
        for i in range(len(parts) - len(pair) + 1):
            if parts[i : i + len(pair)] == pair:
                return False, f"Refusing to modify protected model weights directory: {'/'.join(pair)}"
    return True, ""


def prompt_requests_workspace_action(prompt: str) -> bool:
    """Return True when the user is asking to create, build, edit, fix, or save files on disk."""
    p = (prompt or "").strip()
    if not p or p.startswith("/"):
        return False
    # Short greetings or questions without write verbs never trigger workspace writes
    if len(p) < 6:
        return False
    return bool(_WRITE_INTENT_RE.search(p) and _TARGET_CUE_RE.search(p))


def detect_target_directory(prompt: str, active_dir: Path) -> tuple[Path, bool]:
    """Return (target_dir, is_outside_active_dir) based on any explicit folder named in prompt."""
    base = active_dir.expanduser().resolve()
    m = _EXPLICIT_DIR_RE.search(prompt or "")
    if not m:
        return base, False
    raw_path = m.group("path").rstrip(".,:;!?)")
    cand = Path(raw_path).expanduser()
    if not cand.is_absolute():
        cand = (base / cand).resolve()
    else:
        cand = cand.resolve()
    # If the user named a file (has extension and doesn't exist as a dir), use its parent dir
    if cand.suffix and not cand.is_dir():
        cand = cand.parent
    outside = not cand.is_relative_to(base)
    return cand, outside


def summarize_directory(target_dir: Path, max_entries: int = 24) -> str:
    """Compact listing of target_dir so the model knows existing repo structure cleanly."""
    if not target_dir.is_dir():
        return "(directory does not exist yet — will be created automatically)"
    skip = {".git", "node_modules", "__pycache__", ".venv", ".venv-mlx", ".DS_Store", "dist", "build"}
    entries: list[str] = []
    try:
        for p in sorted(target_dir.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            if p.name in skip:
                continue
            entries.append(p.name + ("/" if p.is_dir() else ""))
            if len(entries) >= max_entries:
                entries.append("...")
                break
    except Exception:
        return "(unreadable directory)"
    return ", ".join(entries) if entries else "(empty folder)"


def read_referenced_files(prompt: str, target_dir: Path, *, max_files: int = 4, max_chars: int = 6000) -> str:
    """Find any existing filenames mentioned in the user's prompt and include concise context."""
    if not target_dir.is_dir():
        return ""
    tokens = re.findall(r"[A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8}", prompt or "")
    seen: set[Path] = set()
    snippets: list[str] = []
    used = 0
    base_resolved = target_dir.resolve()
    for tok in tokens:
        if len(snippets) >= max_files or used >= max_chars:
            break
        raw_cand = target_dir / tok
        if raw_cand.is_symlink():
            continue
        try:
            cand = raw_cand.resolve()
        except OSError:
            continue
        if cand in seen or not cand.is_file():
            continue
        if not cand.is_relative_to(base_resolved):
            continue
        if _REF_SECRET_RE.search(str(cand)):
            continue
        ok_safe, _ = is_safe_target_path(cand)
        if not ok_safe:
            continue
        seen.add(cand)
        try:
            body = cand.read_text(encoding="utf-8")
        except Exception:
            continue
        rel = cand.relative_to(target_dir.resolve())
        budget = max(400, min(2000, max_chars - used))
        excerpt = body[:budget]
        if len(body) > budget:
            excerpt += "\n... (truncated)"
        snippets.append(f"--- EXISTING FILE: {rel} ---\n{excerpt}")
        used += len(excerpt)
    return "\n\n".join(snippets)


def build_workspace_system_instruction(target_dir: Path, prompt: str, *, include_nalu_persona: bool = True) -> str:
    """Build concise, crystal-clear system instruction giving the model REAL file write/patch power."""
    listing = summarize_directory(target_dir)
    refs = read_referenced_files(prompt, target_dir)
    who = (
        "You are Nalu running locally in the user's terminal CLI."
        if include_nalu_persona
        else "You are running locally in the user's terminal CLI with direct filesystem tools."
    )
    parts = [
        f"{who} You HAVE direct local filesystem write/edit access to: {target_dir}",
        f"Current entries in {target_dir}: {listing}",
        "NEVER claim you cannot access or modify local files. The CLI automatically writes every file block you emit directly to disk.",
        "To create or overwrite a file, emit:\n```write:path/to/file.ext\n<complete file contents>\n```",
        "To surgically edit an existing file, emit:\n```patch:path/to/file.ext\n<<<FIND\nexact old text\n===REPLACE\nexact new text\n>>>\n```",
        "Keep explanations brief and put ALL requested files in clean `write:` or `patch:` blocks with relative paths (or explicit paths).",
    ]
    if refs:
        parts.append("Referenced existing files:\n" + refs)
    return "\n\n".join(parts)


def _clean_rel_path(raw: str) -> str:
    p = raw.strip().strip("`\"'").rstrip(":;,")
    if p.startswith("./"):
        p = p[2:]
    return p


def parse_file_actions(response_text: str) -> list[dict[str, Any]]:
    r"""Extract ordered file write/patch operations from model output.

    Supports:
      1. ```write:path/to/file  and  ```patch:path/to/file
      2. ```python:path/to/file  or  ```python filename=path/to/file
      3. Heading/label (`### `path/to/file``, `**path/to/file**`, `File: path/to/file`) before fenced code
      4. First-line comment `# File: path/to/file` inside a fenced block
      5. Bare `write:path/to/file` or `patch:path/to/file` section headers without fences
    """
    actions: list[dict[str, Any]] = []
    seen_spans: list[tuple[int, int]] = []

    def _overlaps(a: int, b: int) -> bool:
        return any(not (b <= s or a >= e) for s, e in seen_spans)

    # Pass 1: Explicit fenced headers (write:path, patch:path, lang:path, lang filename=path)
    for m in _EXPLICIT_BLOCK_RE.finditer(response_text):
        header = m.group("header").strip()
        body = m.group("body")
        kind = ""
        path = ""

        if header.lower().startswith("write:"):
            kind, path = "write", _clean_rel_path(header[6:])
        elif header.lower().startswith("patch:"):
            kind, path = "patch", _clean_rel_path(header[6:])
        elif ":" in header:
            lang_part, _, rest = header.partition(":")
            cand = _clean_rel_path(rest)
            if re.fullmatch(r"[A-Za-z0-9_+-]+", lang_part.strip()) and ("." in Path(cand).name or "/" in cand):
                kind, path = "write", cand
        else:
            fm = re.search(r"(?:file(?:name)?|path)\s*=\s*['\"]?([A-Za-z0-9_./~-]+)['\"]?", header, re.I)
            if fm:
                kind, path = "write", _clean_rel_path(fm.group(1))

        if not kind or not path:
            continue

        seen_spans.append((m.start(), m.end()))
        if kind == "patch":
            hunks = [
                {"find": hm.group("find"), "replace": hm.group("replace")}
                for hm in _PATCH_SPLIT_RE.finditer(body)
            ]
            if hunks:
                actions.append({"kind": "patch", "path": path, "hunks": hunks})
            else:
                actions.append({"kind": "write", "path": path, "content": body})
        else:
            actions.append({"kind": "write", "path": path, "content": body})

    # Pass 2: Heading/label before a standard fenced block (fallback when smaller models omit write:)
    for m in _HEADING_FILE_RE.finditer(response_text):
        if _overlaps(m.start(), m.end()):
            continue
        lang = (m.group("lang") or "").strip().lower()
        if lang in ("text", "txt", "tree", "output", "console"):
            continue
        path = _clean_rel_path(m.group("path"))
        body = m.group("body")
        if not path or not body.strip():
            continue
        # Avoid false matches on plain URLs/domains like n4lu.com or example.com
        if path.lower().endswith((".com", ".org", ".net", ".io", ".ai")) and "/" not in path:
            continue
        seen_spans.append((m.start(), m.end()))
        actions.append({"kind": "write", "path": path, "content": body})

    # Pass 3: First-line `# File: path/to/file` inside a fenced block
    for m in _EXPLICIT_BLOCK_RE.finditer(response_text):
        if _overlaps(m.start(), m.end()):
            continue
        body = m.group("body")
        lines = body.splitlines()
        if not lines:
            continue
        fm = _FIRST_LINE_FILE_RE.match(lines[0].strip())
        if not fm:
            continue
        path = _clean_rel_path(fm.group("path"))
        if not path:
            continue
        seen_spans.append((m.start(), m.end()))
        actions.append({"kind": "write", "path": path, "content": "\n".join(lines[1:]) + ("\n" if body.endswith("\n") else "")})

    # Pass 4: Bare `write:path/to/file` or `patch:path/to/file` headers without backticks
    if not actions:
        bare_re = re.compile(
            r"(?:^|\n)[ \t]*(?P<kind>write|patch):(?P<path>[A-Za-z0-9_./~-]+\.[A-Za-z0-9]{1,8})[ \t]*\r?\n"
            r"(?P<body>.*?)(?=(?:\n[ \t]*(?:write|patch):[A-Za-z0-9_./~-]+\.[A-Za-z0-9]{1,8}[ \t]*\r?\n)|\Z)",
            re.DOTALL | re.I,
        )
        for m in bare_re.finditer(response_text):
            kind = m.group("kind").lower()
            path = _clean_rel_path(m.group("path"))
            body = m.group("body").strip("\r\n")
            # Strip accidental single outer code fence if present
            if body.startswith("```") and body.endswith("```"):
                inner_lines = body.splitlines()
                if len(inner_lines) >= 2:
                    body = "\n".join(inner_lines[1:-1])
            if not path or not body.strip():
                continue
            body_nl = body + ("\n" if not body.endswith("\n") else "")
            if kind == "patch":
                hunks = [
                    {"find": hm.group("find"), "replace": hm.group("replace")}
                    for hm in _PATCH_SPLIT_RE.finditer(body_nl)
                ]
                if hunks:
                    actions.append({"kind": "patch", "path": path, "hunks": hunks})
                else:
                    actions.append({"kind": "write", "path": path, "content": body_nl})
            else:
                actions.append({"kind": "write", "path": path, "content": body_nl})

    return actions


def resolve_action_path(raw_path: str, target_dir: Path) -> Path:
    p = Path(raw_path).expanduser()
    if p.is_absolute():
        return p.resolve()
    return (target_dir.expanduser().resolve() / p).resolve()


def apply_file_actions(
    actions: list[dict[str, Any]],
    target_dir: Path,
    *,
    allow_outside_target: bool = False,
    dry_run: bool = False,
    backup_dir: Path | None = None,
) -> dict[str, Any]:
    """Transactionally apply parsed write/patch actions to disk with backups and syntax verification."""
    base = target_dir.expanduser().resolve()
    eff_backup_dir = backup_dir if backup_dir is not None else code_eng.BACKUP_DIR
    safe_base, reason = is_safe_target_path(base)
    if not safe_base:
        return {"ok": False, "error": reason, "results": []}

    results: list[dict[str, Any]] = []
    written_files: list[Path] = []

    for act in actions:
        raw_p = str(act.get("path") or "").strip()
        if not raw_p:
            continue
        dest = resolve_action_path(raw_p, base)
        safe, why = is_safe_target_path(dest)
        if not safe:
            results.append({"ok": False, "path": str(dest), "error": why})
            continue
        if not allow_outside_target and not (dest == base or str(dest).startswith(str(base) + "/")):
            results.append({
                "ok": False,
                "path": str(dest),
                "error": f"Blocked path escape outside active folder {base} (use /cd or confirm target folder).",
            })
            continue

        if act["kind"] == "patch":
            hunk_ok = True
            last_res: dict[str, Any] = {}
            for h in act.get("hunks", []):
                last_res = code_eng.apply_transactional_edit(
                    dest,
                    find_text=h["find"],
                    replace_text=h["replace"],
                    dry_run=dry_run,
                    backup_dir=eff_backup_dir,
                    allowed_root=None if allow_outside_target else base,
                )
                if not last_res.get("ok"):
                    hunk_ok = False
                    results.append({"ok": False, "path": str(dest), "action": "patch", "error": last_res.get("error")})
                    break
            if hunk_ok and last_res:
                written_files.append(dest)
                results.append({
                    "ok": True,
                    "path": str(dest),
                    "action": "patched",
                    "diff": last_res.get("diff", ""),
                    "backupPath": last_res.get("backupPath"),
                })
        else:
            existed = dest.exists()
            res = code_eng.apply_transactional_edit(
                dest,
                full_content=str(act.get("content") or ""),
                dry_run=dry_run,
                backup_dir=eff_backup_dir,
                allowed_root=None if allow_outside_target else base,
            )
            if res.get("ok"):
                written_files.append(dest)
                line_count = len(str(act.get("content") or "").splitlines())
                results.append({
                    "ok": True,
                    "path": str(dest),
                    "action": "updated" if existed else "created",
                    "lines": line_count,
                    "diff": res.get("diff", ""),
                    "backupPath": res.get("backupPath"),
                })
            else:
                results.append({"ok": False, "path": str(dest), "action": "write", "error": res.get("error")})

    syntax_errors: list[dict[str, Any]] = []
    if not dry_run and written_files:
        for wf in written_files:
            if wf.is_file():
                syn = code_eng.check_syntax_files(wf)
                if not syn.get("ok"):
                    syntax_errors.extend(syn.get("errors") or [])

    ok_count = sum(1 for r in results if r.get("ok"))
    fail_count = sum(1 for r in results if not r.get("ok"))
    return {
        "ok": fail_count == 0 and ok_count > 0,
        "targetDir": str(base),
        "appliedCount": ok_count,
        "failedCount": fail_count,
        "results": results,
        "syntaxOk": len(syntax_errors) == 0,
        "syntaxErrors": syntax_errors,
    }
