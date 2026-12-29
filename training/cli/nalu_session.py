#!/usr/bin/env python3
"""What a session of `nalu` knows and keeps, beyond the single request.

  - project notes: NALU.md, AGENTS.md or CLAUDE.md of the folder and its parents, given to the model with every request;
  - `/init`: a first NALU.md, worked out from the files (no model needed, so it is never made up);
  - `@file` in a request: the file itself goes along, so the model need not go looking;
  - sessions: every talk is kept in ~/.nalu/cli_sessions and can be continued (`nalu -c`, `/resume`);
  - `/compact`: an old talk becomes a short summary, so a long session never forgets its beginning all at once;
  - your own commands: .nalu/commands/<name>.md in a project, or ~/.nalu/commands/<name>.md, run as /<name>;
  - `/diff` and `/rewind`: everything the agent changed since a point, shown or taken back as one.

Nothing here talks to a model by itself. Where a model is needed the caller passes a function that asks it.
"""
from __future__ import annotations

from datetime import datetime
import difflib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import time
from typing import Any, Callable, Iterable

HOME_DIR = Path(os.environ.get("NALU_HOME") or Path.home() / ".nalu")
NOTE_NAMES = ("NALU.md", "AGENTS.md", "CLAUDE.md")
NOTES_LIMIT = 3600  # characters of project notes the model gets, of a 16k token window
MENTION_LIMIT = 6000  # characters of one @file
MENTIONS_LIMIT = 14000  # of all of them together
KEPT_SESSIONS = 60

_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", "target", ".cache", ".idea", ".mypy_cache", ".pytest_cache", "DerivedData", "Pods"}
_MENTION_RE = re.compile(r"""(?<![\w@])@(?:"([^"\n]+)"|((?:~|\.{1,2})?/?[\w.+-][\w.+/-]*))""")
_SECRET_RE = re.compile(r"(^|/)(\.env[^/]*|[^/]*(secret|credential|token|api[-_]?key)[^/]*|id_[a-z0-9]+|[^/]+\.(pem|p8|p12|key))$", re.I)


def _private_dir(p: Path) -> Path:
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    return p


def _write_private(p: Path, text: str) -> None:
    _private_dir(p.parent)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{secrets.token_hex(3)}")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, p)


def git_root(folder: Path) -> Path | None:
    folder = folder.resolve()
    for p in (folder, *folder.parents):
        if (p / ".git").exists():
            return p
        if p == Path.home():
            break
    return None


# --- project notes --------------------------------------------------------------------------------


def note_files(root: Path) -> list[Path]:
    """The notes that apply in this folder, the most general first: yours, the repo's, then the folder's own."""
    root = root.resolve()
    top = git_root(root) or root
    chain = [p for p in (root, *root.parents) if p == top or top in p.parents]
    found: list[Path] = []
    mine = HOME_DIR / "NALU.md"
    if mine.is_file():
        found.append(mine)
    for folder in reversed(chain):
        for name in NOTE_NAMES:  # one per folder: NALU.md wins, the others are read when it is absent
            p = folder / name
            if p.is_file() and not p.is_symlink():
                found.append(p)
                break
    return found


def project_notes(root: Path, limit: int = NOTES_LIMIT) -> str:
    """The text of those notes for the model, the nearest file kept whole first when room is short."""
    files = note_files(root)
    if not files:
        return ""
    parts: list[str] = []
    left = limit
    for p in reversed(files):
        try:
            text = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text or left < 200:
            continue
        if len(text) > left:
            text = text[: left - 40].rsplit("\n", 1)[0] + "\n(the rest is in the file)"
        left -= len(text)
        parts.append(f"From {p}:\n{text}")
    if not parts:
        return ""
    return "The user's standing notes for this project. Follow them:\n" + "\n\n".join(reversed(parts))


def _first_lines(p: Path, n: int = 40) -> str:
    try:
        with p.open(encoding="utf-8", errors="replace") as f:
            return "".join(line for _, line in zip(range(n), f))
    except OSError:
        return ""


def _commands_of(root: Path) -> list[tuple[str, str]]:
    """How this project is installed, run and tested, read from its own files."""
    found: list[tuple[str, str]] = []
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}
        except (OSError, ValueError):
            scripts = {}
        runner = "pnpm" if (root / "pnpm-lock.yaml").exists() else "yarn" if (root / "yarn.lock").exists() else "bun" if (root / "bun.lockb").exists() else "npm"
        found.append(("Install", f"{runner} install"))
        for name in ("dev", "start", "build", "test", "lint", "typecheck", "check"):
            if name in scripts:
                found.append((name.capitalize(), f"{runner} run {name}" if runner == "npm" and name not in ("test", "start") else f"{runner} {name}"))
    if (root / "pyproject.toml").is_file() or (root / "setup.py").is_file() or (root / "requirements.txt").is_file():
        if (root / "requirements.txt").is_file():
            found.append(("Install", "pip install -r requirements.txt"))
        elif (root / "pyproject.toml").is_file():
            found.append(("Install", "pip install -e ."))
        tests = next((d for d in ("tests", "test") if (root / d).is_dir()), "")
        if tests:
            uses_pytest = "pytest" in _first_lines(root / "pyproject.toml", 200) or (root / "pytest.ini").exists() or (root / "conftest.py").exists()
            found.append(("Test", "pytest" if uses_pytest else f"python3 -m unittest discover -s {tests}"))
    if (root / "Cargo.toml").is_file():
        found += [("Build", "cargo build"), ("Test", "cargo test")]
    if (root / "go.mod").is_file():
        found += [("Build", "go build ./..."), ("Test", "go test ./...")]
    if (root / "Package.swift").is_file():
        found += [("Build", "swift build"), ("Test", "swift test")]
    if (root / "Makefile").is_file():
        targets = re.findall(r"^([a-zA-Z][\w-]*):", _first_lines(root / "Makefile", 300), re.M)
        for t in targets[:6]:
            found.append((t.capitalize(), f"make {t}"))
    seen: set[str] = set()
    return [(k, v) for k, v in found if not (v in seen or seen.add(v))]


def _languages(root: Path, cap: int = 4000) -> list[tuple[str, int]]:
    names = {".py": "Python", ".ts": "TypeScript", ".tsx": "TypeScript", ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".swift": "Swift", ".rs": "Rust", ".go": "Go", ".rb": "Ruby", ".java": "Java", ".kt": "Kotlin", ".c": "C", ".cpp": "C++", ".cs": "C#", ".sh": "Shell", ".css": "CSS", ".html": "HTML", ".sql": "SQL"}
    count: dict[str, int] = {}
    seen = 0
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP and not d.startswith(".")]
        for f in files:
            lang = names.get(Path(f).suffix.lower())
            if lang:
                count[lang] = count.get(lang, 0) + 1
            seen += 1
        if seen > cap:
            break
    return sorted(count.items(), key=lambda kv: -kv[1])


def init_notes(root: Path) -> str:
    """A first NALU.md: only what the files themselves say, so there is nothing in it to distrust."""
    root = root.resolve()
    langs = _languages(root)
    cmds = _commands_of(root)
    tops = sorted(p for p in root.iterdir() if not p.name.startswith(".") and p.name not in _SKIP)
    folders = [p for p in tops if p.is_dir()][:14]
    lines = [f"# {root.name}", ""]
    readme = next((p for p in (root / "README.md", root / "readme.md", root / "README") if p.is_file()), None)
    if readme:
        about = next((ln.strip() for ln in _first_lines(readme, 60).splitlines() if ln.strip() and not ln.lstrip().startswith(("#", "!", "<", "[", "|", "="))), "")
        if about:
            lines += [about[:300], ""]
    if langs:
        lines += ["## Written in", "", ", ".join(f"{name} ({n} files)" for name, n in langs[:5]), ""]
    if cmds:
        lines += ["## Commands", ""] + [f"- {what}: `{cmd}`" for what, cmd in cmds] + [""]
    if folders:
        lines += ["## Folders", ""]
        for d in folders:
            try:
                inside = sum(1 for _ in d.iterdir())
            except OSError:
                inside = 0
            lines.append(f"- `{d.name}/` ({inside} entries)")
        lines.append("")
    lines += [
        "## How to work here",
        "",
        "- Run the tests after every change, and say plainly when they fail.",
        "- Keep changes small and in the style of the file around them.",
        "",
        "Add your own rules below. Nalu reads this file at the start of every request in this folder.",
        "",
    ]
    return "\n".join(lines)


# --- @file ----------------------------------------------------------------------------------------


def _mention_path(raw: str, root: Path) -> Path:
    p = Path(raw).expanduser()
    return (p if p.is_absolute() else root / p).resolve()


def expand_mentions(prompt: str, root: Path, *, allow: Callable[[Path], bool] | None = None) -> tuple[str, list[str]]:
    """Adds the files named with @ to the request. Returns the request for the model and what was attached.

    An email address or a word after @ that is no file here is left alone. A file that looks like it holds secrets
    is only named, never attached.
    """
    root = root.resolve()
    attached: list[str] = []
    blocks: list[str] = []
    room = MENTIONS_LIMIT
    for m in _MENTION_RE.finditer(prompt or ""):
        raw = (m.group(1) or m.group(2)).rstrip(".,:;!?)")
        try:
            p = _mention_path(raw, root)
            exists = p.exists()
        except OSError:
            continue
        if not exists or str(p) in attached:
            continue
        if allow is not None and not allow(p):
            continue
        short = str(p.relative_to(root)) if p.is_relative_to(root) else str(p)
        if p.is_dir():
            try:
                names = sorted(c.name + ("/" if c.is_dir() else "") for c in p.iterdir() if c.name not in _SKIP)
            except OSError:
                continue
            body = "  ".join(names[:120]) + (f"  (and {len(names) - 120} more)" if len(names) > 120 else "")
            blocks.append(f"Folder {short} holds:\n{body}")
        elif _SECRET_RE.search(str(p)):
            blocks.append(f"File {short} may hold secrets, so it is not attached. Ask before opening it.")
        else:
            try:
                data = p.read_bytes()[: MENTION_LIMIT * 4]
            except OSError:
                continue
            if b"\x00" in data[:4000]:
                blocks.append(f"File {short} is not text ({p.stat().st_size} bytes), so it is not attached.")
            else:
                text = data.decode("utf-8", errors="replace")
                total = text.count("\n") + 1
                cut = min(MENTION_LIMIT, max(400, room))
                if len(text) > cut:
                    text = text[:cut].rsplit("\n", 1)[0]
                    shown = text.count("\n") + 1
                    text += f"\n(lines {shown + 1} to {total} not shown; read from {shown + 1})"
                room -= len(text)
                blocks.append(f"File {short} ({total} lines):\n{text}")
        attached.append(str(p))
        if room <= 0:
            break
    if not blocks:
        return prompt, []
    return prompt + "\n\nThe user attached these with @. They are already read; do not read them again unless you need more of them:\n\n" + "\n\n".join(blocks), attached


def mention_hits(prefix: str, root: Path, limit: int = 40) -> list[str]:
    """What an unfinished @path can become. Folders end with a slash, so Tab can go on into them."""
    raw = prefix[1:] if prefix.startswith("@") else prefix
    folder_part, _, stem = raw.rpartition("/")
    base = _mention_path(folder_part or ".", root) if folder_part or not raw.startswith(("~", "/")) else _mention_path(raw, root)
    if raw in ("~", "/"):
        folder_part, stem, base = raw, "", _mention_path(raw, root)
    try:
        names = sorted(base.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError:
        return []
    hits = []
    for p in names:
        if p.name in _SKIP or (p.name.startswith(".") and not stem.startswith(".")):
            continue
        if p.name.lower().startswith(stem.lower()):
            lead = f"{folder_part}/" if folder_part and not folder_part.endswith("/") else folder_part
            hits.append("@" + lead + p.name + ("/" if p.is_dir() else ""))
            if len(hits) >= limit:
                break
    return hits


def find_files(pattern: str, root: Path, limit: int = 60) -> list[str]:
    """Files whose name or path fits, for the agent's `find`: a glob (`*.py`, `src/**/*.ts`) or a part of the name."""
    root = root.resolve()
    pat = (pattern or "").strip()
    if not pat:
        return []
    is_glob = any(ch in pat for ch in "*?[")
    low = pat.lower()
    hits: list[tuple[float, str]] = []
    seen = 0
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP)
        rel_folder = os.path.relpath(folder, root)
        for name in files:
            seen += 1
            rel = name if rel_folder == "." else f"{rel_folder}/{name}"
            if is_glob:
                ok = _glob_fits(pat, rel, name)
            else:
                ok = low in rel.lower()
            if ok:
                try:
                    hits.append((os.path.getmtime(os.path.join(folder, name)), rel))
                except OSError:
                    hits.append((0.0, rel))
        if seen > 60000 or len(hits) > 4000:
            break
    hits.sort(reverse=True)  # the files touched last are the ones a task is most often about
    return [rel for _, rel in hits[:limit]]


def _glob_fits(pat: str, rel: str, name: str) -> bool:
    rx = _glob_regex(pat)
    return bool(rx.fullmatch(rel) or ("/" not in pat and rx.fullmatch(name)))


_GLOB_CACHE: dict[str, re.Pattern[str]] = {}


def _glob_regex(pat: str) -> re.Pattern[str]:
    if pat not in _GLOB_CACHE:
        out, i = "", 0
        while i < len(pat):
            ch = pat[i]
            if pat.startswith("**/", i):
                out += "(?:.*/)?"
                i += 3
                continue
            if pat.startswith("**", i):
                out += ".*"
                i += 2
                continue
            if ch == "*":
                out += "[^/]*"
            elif ch == "?":
                out += "[^/]"
            elif ch == "[":
                j = pat.find("]", i + 1)
                if j == -1:
                    out += re.escape(ch)
                else:
                    out += "[" + pat[i + 1 : j].replace("\\", "\\\\") + "]"
                    i = j
            else:
                out += re.escape(ch)
            i += 1
        _GLOB_CACHE[pat] = re.compile(out, re.I)
    return _GLOB_CACHE[pat]


# --- sessions -------------------------------------------------------------------------------------


def sessions_dir() -> Path:
    return Path(os.environ.get("NALU_SESSIONS_DIR") or HOME_DIR / "cli_sessions")


class Session:
    """One talk, kept line by line as it happens, so a crash or a closed window loses nothing."""

    def __init__(self, folder: Path | None = None, sid: str | None = None) -> None:
        self.folder = str((folder or Path.cwd()).resolve())
        self.id = sid or f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        self.path = sessions_dir() / f"{self.id}.jsonl"
        self.turns = 0
        self.title = ""
        self.on = os.environ.get("NALU_NO_SESSIONS") != "1"

    def _append(self, rec: dict[str, Any]) -> None:
        if not self.on:
            return
        try:
            _private_dir(self.path.parent)
            new = not self.path.exists()
            fd = os.open(str(self.path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                if new:
                    os.write(fd, (json.dumps({"kind": "start", "id": self.id, "folder": self.folder, "at": time.time()}) + "\n").encode())
                os.write(fd, (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))
            finally:
                os.close(fd)
        except OSError:
            self.on = False  # a full disk must never stop the talk itself

    def add(self, asked: str, answered: str, *, kind: str = "chat", changed: Iterable[str] = ()) -> None:
        if not asked.strip() and not answered.strip():
            return
        self.turns += 1
        self.title = self.title or asked.strip().splitlines()[0][:80]
        self._append({"kind": kind, "at": time.time(), "asked": asked, "answered": answered, "changed": list(changed)})

    def note_summary(self, summary: str) -> None:
        self._append({"kind": "summary", "at": time.time(), "summary": summary})

    def note_folder(self, folder: Path) -> None:
        self.folder = str(folder.resolve())
        self._append({"kind": "folder", "at": time.time(), "folder": self.folder})


def _read_session(path: Path) -> dict[str, Any] | None:
    try:
        rows = [json.loads(ln) for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except (OSError, ValueError):
        return None
    if not rows:
        return None
    info: dict[str, Any] = {"id": path.stem, "path": path, "folder": "", "at": path.stat().st_mtime, "title": "", "turns": 0, "history": [], "changed": []}
    for r in rows:
        kind = r.get("kind")
        if kind in ("start", "folder"):
            info["folder"] = r.get("folder") or info["folder"]
        elif kind == "summary":
            info["history"] = [{"role": "user", "content": "Summary of our talk so far, for you to go on from."}, {"role": "assistant", "content": str(r.get("summary") or "")}]
        elif kind in ("chat", "job"):
            asked, answered = str(r.get("asked") or ""), str(r.get("answered") or "")
            info["title"] = info["title"] or asked.strip().splitlines()[0][:80] if asked.strip() else info["title"]
            info["turns"] += 1
            info["history"] += [{"role": "user", "content": asked}, {"role": "assistant", "content": answered}]
            for c in r.get("changed") or []:
                if c not in info["changed"]:
                    info["changed"].append(c)
    return info if info["turns"] else None


def list_sessions(folder: Path | None = None, limit: int = 12) -> list[dict[str, Any]]:
    """The newest talks first. With a folder, those held in it come before the others."""
    try:
        paths = sorted(sessions_dir().glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return []
    for old in paths[KEPT_SESSIONS:]:
        try:
            old.unlink()
        except OSError:
            pass
    found = [s for s in (_read_session(p) for p in paths[:KEPT_SESSIONS]) if s]
    if folder is not None:
        here = str(folder.resolve())
        found.sort(key=lambda s: s["folder"] != here)  # stable: the order by time is kept inside each group
    return found[:limit]


def load_session(which: str = "", folder: Path | None = None) -> dict[str, Any] | None:
    """A talk by its id, by its number in the list (1 is the newest), or the newest one in this folder."""
    found = list_sessions(folder, limit=KEPT_SESSIONS)
    which = which.strip()
    if not which:
        here = str((folder or Path.cwd()).resolve())
        return next((s for s in found if s["folder"] == here), None)
    if which.isdigit() and 1 <= int(which) <= len(found):
        return found[int(which) - 1]
    return next((s for s in found if s["id"] == which or s["id"].startswith(which)), None)


def ago(at: float) -> str:
    sec = max(0, time.time() - at)
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if sec >= size:
            n = int(sec // size)
            return f"{n} {word}{'' if n == 1 else 's'} ago"
    return "just now"


# --- /compact -------------------------------------------------------------------------------------

COMPACT_ASK = (
    "Summarise this talk so that you can carry on from the summary alone. Keep: what the user wants, what was decided, "
    "which files were read or changed and how, commands that were run and what they showed, and what is still to do. "
    "Use short plain lines. Leave out greetings and anything already finished and not needed again."
)


def hooks() -> dict[str, str]:
    """Your own commands that Nalu runs by itself, from ~/.nalu/hooks.json. Only that file counts: a project folder
    cannot add one, so opening someone else's project never runs their commands. Known: after_edit."""
    try:
        data = json.loads((HOME_DIR / "hooks.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v.strip() for k, v in data.items() if isinstance(k, str) and isinstance(v, str) and v.strip()} if isinstance(data, dict) else {}


def run_hook(name: str, root: Path, *, file: Path | None = None, timeout: float = 30.0) -> tuple[int, str] | None:
    """Runs the hook if there is one. Returns its exit code and what it printed, or None when there is none."""
    command = hooks().get(name)
    if not command:
        return None
    env = {**os.environ, "NALU_FOLDER": str(root), "FILE": str(file or "")}
    try:
        done = subprocess.run(["/bin/sh", "-c", command], cwd=str(root), env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"took longer than {timeout:.0f} seconds"
    except OSError as exc:
        return 127, str(exc)
    return done.returncode, ((done.stdout or "") + (done.stderr or "")).strip()


def needs_compact(history: list[dict[str, Any]], room: int) -> bool:
    return len(history) > 6 and history_size(history) > room * 0.8


def history_size(history: list[dict[str, Any]]) -> int:
    return sum(len(str(m.get("content") or "")) for m in history)


def compact(history: list[dict[str, Any]], ask: Callable[[str], str], *, keep_last: int = 2) -> str:
    """Replaces all but the last turns of `history` with a summary, in place. Returns the summary, or nothing when
    there was too little to shorten or the model gave none (then the history is left as it was)."""
    cut = len(history) - keep_last * 2
    while 0 < cut < len(history) and history[cut].get("role") != "user":
        cut -= 1
    if cut < 2:
        return ""
    old = history[:cut]
    talk = "\n".join(f"{m.get('role')}: {str(m.get('content') or '')[:1500]}" for m in old)
    summary = (ask(f"{COMPACT_ASK}\n\n{talk[-24000:]}") or "").strip()
    if len(summary) < 20:
        return ""
    history[:cut] = [{"role": "user", "content": "Summary of our talk so far, for you to go on from."}, {"role": "assistant", "content": summary}]
    return summary


# --- your own commands ----------------------------------------------------------------------------


def custom_commands(root: Path) -> dict[str, dict[str, str]]:
    """/<name> for every <name>.md in ~/.nalu/commands and in the project's .nalu/commands (the project's wins)."""
    found: dict[str, dict[str, str]] = {}
    top = git_root(root) or root
    for folder in (HOME_DIR / "commands", top / ".nalu" / "commands", root / ".nalu" / "commands"):
        try:
            files = sorted(folder.glob("*.md"))
        except OSError:
            continue
        for p in files:
            name = p.stem.lower()
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", name) or p.is_symlink():
                continue
            try:
                body = p.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            about = ""
            m = re.match(r"---\n(.*?)\n---\n?", body, re.S)
            if m:
                d = re.search(r"^description:\s*(.+)$", m.group(1), re.M)
                about = d.group(1).strip().strip("\"'") if d else ""
                body = body[m.end():].strip()
            if body:
                found[name] = {"body": body, "about": about or body.splitlines()[0][:70], "path": str(p)}
    return found


def render_command(body: str, arg_str: str) -> str:
    """$ARGUMENTS is everything typed after the name, $1 $2 ... its words. Without either, the words are added at the end."""
    try:
        words = shlex.split(arg_str)
    except ValueError:
        words = arg_str.split()
    used = "$ARGUMENTS" in body or re.search(r"\$[1-9]", body) is not None
    out = body.replace("$ARGUMENTS", arg_str)
    out = re.sub(r"\$([1-9])", lambda m: words[int(m.group(1)) - 1] if int(m.group(1)) <= len(words) else "", out)
    return out if used or not arg_str else f"{out}\n\n{arg_str}"


# --- /diff and /rewind ----------------------------------------------------------------------------


def edit_mark(backup_dir: Path) -> int:
    """How many edits are on record now. Kept at the start of a job, to know later what the job changed."""
    try:
        return sum(1 for ln in (backup_dir / "history.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip())
    except OSError:
        return 0


def edits_since(mark: int, backup_dir: Path) -> list[dict[str, Any]]:
    try:
        rows = [json.loads(ln) for ln in (backup_dir / "history.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    except (OSError, ValueError):
        return []
    return rows[mark:]


def diff_since(mark: int, backup_dir: Path) -> list[tuple[str, str]]:
    """For each file changed since the mark: its path and one diff from how it was then to how it is now."""
    first: dict[str, dict[str, Any]] = {}
    for rec in edits_since(mark, backup_dir):
        first.setdefault(str(rec.get("path")), rec)
    out: list[tuple[str, str]] = []
    for path, rec in first.items():
        old = ""
        if rec.get("existed") and rec.get("backupPath"):
            try:
                old = Path(rec["backupPath"]).read_text(encoding="utf-8", errors="replace")
            except OSError:
                old = ""
        try:
            new = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            new = ""
        if old == new:
            continue
        diff = "".join(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True), "before", "now", n=2))
        out.append((path, diff))
    return out


def rewind(mark: int, backup_dir: Path, undo: Callable[..., dict[str, Any]]) -> dict[str, Any]:
    """Takes back every edit made since the mark, the newest first. Stops at the first one that cannot be undone."""
    restored: list[str] = []
    while edit_mark(backup_dir) > mark:
        res = undo(backup_dir=backup_dir)
        if not res.get("ok"):
            return {"ok": False, "restored": restored, "error": str(res.get("error") or "an edit could not be taken back")}
        if res["path"] not in restored:
            restored.append(res["path"])
    return {"ok": True, "restored": restored}


# --- one look at the folder, for the status line and /context -------------------------------------


def branch(folder: Path) -> str:
    top = git_root(folder)
    if top is None:
        return ""
    try:
        head = (top / ".git" / "HEAD").read_text(encoding="utf-8").strip() if (top / ".git").is_dir() else ""
    except OSError:
        head = ""
    if head.startswith("ref: refs/heads/"):
        return head[len("ref: refs/heads/"):]
    if head:
        return head[:7]
    try:
        return subprocess.run(["git", "-C", str(top), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=2).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


_CODE_ENDS = {".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".go", ".rs", ".rb", ".java", ".c", ".h", ".cpp", ".swift", ".sh", ".json", ".toml", ".yaml", ".yml", ".md", ".html", ".css", ".sql", ".csv", ".txt"}
_DOTTED = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\.([A-Za-z_]\w*)")


def names_code(line: str, root: Path, limit: int = 400) -> bool:
    """True when the line names something that lives in this folder: a file by its full name (cart.py), or a part of
    one by its module (b.shout, cart.total). Such a question is about the files here, so it needs them read, not a
    guess. Looks two levels deep and at a bounded number of files, so it costs nothing on a huge folder."""
    words = {(a.lower(), b.lower()) for a, b in _DOTTED.findall(line or "")}
    if not words:
        return False
    stems: set[str] = set()
    names: set[str] = set()
    seen = 0
    try:
        for folder in [root, *[d for d in sorted(root.iterdir()) if d.is_dir() and not d.name.startswith(".") and d.name not in {"node_modules", "__pycache__", "venv", "dist", "build"}][:40]]:
            for f in sorted(folder.iterdir()):
                if seen >= limit:
                    break
                if f.is_file() and f.suffix.lower() in _CODE_ENDS:
                    seen += 1
                    stems.add(f.stem.lower())
                    names.add(f.name.lower())
    except OSError:
        return False
    return any(f"{a}.{b}" in names or (a in stems and f".{b}" not in _CODE_ENDS and b not in {"com", "org", "net", "io", "ai"}) for a, b in words)

