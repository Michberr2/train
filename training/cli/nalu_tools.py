"""The coding tools already on this computer, and which of them are signed in.

Nalu needs no account of its own to reach GitHub and the like: the person's own tools (gh, git, npm, docker, ...) are
already installed and signed in, and Nalu's run tool can use them. This finds them once, remembers what it found in
~/.nalu/tools.json so that every later chat starts knowing it, and gives the agent one short note when a task is about
one of them. Nothing here reads a token or a password: only whether a tool answers and whether it says it is signed in.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

HOME_DIR = Path(os.environ.get("NALU_HOME") or Path.home() / ".nalu")
FILE = Path(os.environ.get("NALU_TOOLS_FILE") or HOME_DIR / "tools.json")
FRESH_SECONDS = 6 * 3600

# name, the program, how to ask its version, how to ask whether it is signed in (or None), words in a task that mean
# it, a hint for the agent on how to use it, and how the person signs in.
_KNOWN: list[dict[str, Any]] = [
    {"name": "GitHub", "bin": "gh", "version": ["gh", "--version"], "signed": ["gh", "auth", "status"], "ok": r"Logged in to (\S+) (?:account|as) (\S+)",
     "words": r"\b(github|gh|pull request|prs?|repos?|repository|issues?|gist|release|workflow|actions)\b",
     "hint": "use the gh command (gh repo list, gh repo clone, gh issue list, gh pr create, gh pr view, gh run list)", "login": "gh auth login --web --hostname github.com --git-protocol https"},
    {"name": "Git", "bin": "git", "version": ["git", "--version"], "signed": None, "words": r"\b(git|commit|branch|merge|rebase|push|pull|clone|diff|stash)\b",
     "hint": "use the git command", "login": ""},
    {"name": "npm", "bin": "npm", "version": ["npm", "--version"], "signed": ["npm", "whoami"], "ok": r"^(\S+)$", "words": r"\b(npm|node|package\.json|publish)\b",
     "hint": "use npm (npm install, npm test, npm run <script>)", "login": "npm login"},
    {"name": "Node", "bin": "node", "version": ["node", "--version"], "signed": None, "words": r"\b(node|javascript|typescript)\b", "hint": "run scripts with node", "login": ""},
    {"name": "Python", "bin": "python3", "version": ["python3", "--version"], "signed": None, "words": r"\b(python|pip|pytest|venv)\b", "hint": "run scripts with python3", "login": ""},
    {"name": "Docker", "bin": "docker", "version": ["docker", "--version"], "signed": None, "words": r"\b(docker|container|image|compose)\b", "hint": "use the docker command", "login": "docker login"},
    {"name": "Vercel", "bin": "vercel", "version": ["vercel", "--version"], "signed": ["vercel", "whoami"], "ok": r"^(\S+)$", "words": r"\b(vercel)\b",
     "hint": "use the vercel command to look (vercel ls, vercel inspect); ask before any deploy", "login": "vercel login"},
    {"name": "Cloudflare", "bin": "wrangler", "version": ["wrangler", "--version"], "signed": None, "words": r"\b(cloudflare|wrangler|workers?)\b", "hint": "use the wrangler command", "login": "wrangler login"},
    {"name": "Homebrew", "bin": "brew", "version": ["brew", "--version"], "signed": None, "words": r"\b(brew|homebrew)\b", "hint": "use the brew command", "login": ""},
    {"name": "Rust", "bin": "cargo", "version": ["cargo", "--version"], "signed": None, "words": r"\b(rust|cargo|crate)\b", "hint": "use cargo (cargo build, cargo test)", "login": ""},
    {"name": "Go", "bin": "go", "version": ["go", "version"], "signed": None, "words": r"\b(golang|go build|go test|go mod)\b", "hint": "use the go command", "login": ""},
]


def _say(cmd: list[str], seconds: float = 6.0) -> tuple[int, str]:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=seconds, stdin=subprocess.DEVNULL, env={**os.environ, "NO_COLOR": "1", "GH_NO_UPDATE_NOTIFIER": "1"})
        return done.returncode, (done.stdout + "\n" + done.stderr).strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def look() -> dict[str, Any]:
    """Ask each known tool whether it is here and signed in. Takes a second or two; the answer is saved."""
    found: list[dict[str, Any]] = []
    for tool in _KNOWN:
        if not shutil.which(tool["bin"]):
            continue
        _, said = _say(tool["version"])
        version = (re.search(r"\d+(?:\.\d+)+", said) or [""])[0] if said else ""
        one: dict[str, Any] = {"name": tool["name"], "bin": tool["bin"], "version": version}
        if tool["signed"]:
            code, said = _say(tool["signed"])
            who = re.findall(tool["ok"], said, re.M) if code == 0 or tool["bin"] == "gh" else []
            if who and tool["bin"] == "gh":
                active = re.search(r"Logged in to \S+ (?:account|as) (\S+)[^\n]*\n(?:[^\n]*\n)*?\s*- Active account: true", said)
                one["signed_in"] = True
                one["as"] = (active.group(1) if active else who[0][1])[:60]
            elif who:
                one["signed_in"], one["as"] = True, str(who[0])[:60]
            else:
                one["signed_in"] = False
        found.append(one)
    state = {"at": time.time(), "tools": found}
    try:
        FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(FILE.parent, 0o700)
        except OSError:
            pass
        tmp = FILE.with_name(f".{FILE.name}.{os.getpid()}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps(state, indent=1).encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, FILE)
    except OSError:
        pass
    return state


def known(fresh: bool = False) -> dict[str, Any]:
    """What was found, from memory when that is recent enough."""
    if not fresh:
        try:
            state = json.loads(FILE.read_text(encoding="utf-8"))
            if isinstance(state, dict) and time.time() - float(state.get("at") or 0) < FRESH_SECONDS and isinstance(state.get("tools"), list):
                return state
        except (OSError, ValueError):
            pass
    return look()


def note_for(task: str) -> str:
    """One short note for the agent when the task is about a tool that is on this computer. Empty for any other task."""
    low = task.lower()
    wanted = [t for t in _KNOWN if re.search(t["words"], low)]
    if not wanted:
        return ""
    have = {t["name"]: t for t in known().get("tools", [])}
    parts: list[str] = []
    for tool in wanted[:4]:
        mine = have.get(tool["name"])
        if not mine:
            parts.append(f"{tool['name']} is not installed here ({tool['bin']} is missing): say so if the task needs it")
        elif mine.get("signed_in") is False:
            parts.append(f"{tool['name']} is installed but not signed in: tell the user to run `{tool['login']}` once")
        else:
            parts.append(f"{tool['name']} is ready" + (f" (signed in as {mine['as']})" if mine.get("as") else "") + f": {tool['hint']}")
    return "Tools on this computer, usable through the run tool: " + "; ".join(parts) + "."


def lines(fresh: bool = False) -> list[tuple[str, str, str]]:
    """For showing to the person: (name, state, detail) for every known tool."""
    have = {t["name"]: t for t in known(fresh).get("tools", [])}
    out: list[tuple[str, str, str]] = []
    for tool in _KNOWN:
        mine = have.get(tool["name"])
        if not mine:
            out.append((tool["name"], "missing", f"{tool['bin']} is not installed"))
        elif mine.get("signed_in") is False:
            out.append((tool["name"], "sign in", f"run: {tool['login']}"))
        else:
            out.append((tool["name"], "ready", (f"signed in as {mine['as']}, " if mine.get("as") else "") + f"version {mine.get('version') or '?'}"))
    return out


def login_command(name: str) -> str:
    """The command with which the person signs in to a tool, by its name or its program's name."""
    low = name.strip().lower()
    for tool in _KNOWN:
        if low in (tool["name"].lower(), tool["bin"]):
            return tool["login"]
    return ""
