#!/usr/bin/env python3
"""Nalu Always-On Parallel Multi-Agent Swarm Engine.

Keeps Nalu running as a coordinated multi-agent swarm (never just a single lone agent)
and lets users tie any local model (with its own agent or N-worker sub-swarm) or local
CLI / loopback server directly into the swarm for lightning-fast parallel or raced execution.

Stdlib-only, Python 3.10+, strict loopback-only SSRF guard, zero shell=True, 0600/0700 state.
"""
from __future__ import annotations

import ast
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait as wait_futures
from dataclasses import dataclass, field
import inspect
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import threading
import time
from typing import Any, Callable, TypeVar
from urllib.parse import urlsplit

import nalu_logo as ui
import nalu_session as session

T = TypeVar("T")

SWARM_MODES: tuple[str, ...] = ("parallel", "race", "pipeline")

SWARM_PRESETS: dict[str, dict[str, Any]] = {
    "fast": {
        "mode": "race",
        "about": "Lowest-latency race mode: runs scout + fast coder in parallel and takes the first clean winner.",
        "workers": [
            {"name": "scout", "role": "scout", "model": "nalu", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "coder", "role": "coder", "model": "compact", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "critic", "role": "critic", "model": "gemma_cpu", "kind": "local", "core": True, "origin": "builtin"},
        ],
    },
    "coding": {
        "mode": "parallel",
        "about": "Default always-on 4-worker coding swarm (scout, architect, coder, critic) running in parallel.",
        "workers": [
            {"name": "scout", "role": "scout", "model": "nalu", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "architect", "role": "architect", "model": "nalu", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "coder", "role": "coder", "model": "compact", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "critic", "role": "critic", "model": "gemma_cpu", "kind": "local", "core": True, "origin": "builtin"},
        ],
    },
    "council": {
        "mode": "parallel",
        "about": "Cross-family adversarial council: parallel architect + coder + dual critics on every edit.",
        "workers": [
            {"name": "scout", "role": "scout", "model": "nalu", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "architect", "role": "architect", "model": "compact", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "coder", "role": "coder", "model": "compact", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "critic", "role": "critic", "model": "gemma_cpu", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "reviewer", "role": "reviewer", "model": "llama_cpu", "kind": "local", "core": False, "origin": "preset"},
        ],
    },
    "race": {
        "mode": "race",
        "about": "Millisecond speed race: fans prompt across parallel models and returns the first clean answer.",
        "workers": [
            {"name": "scout", "role": "scout", "model": "nalu", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "architect", "role": "architect", "model": "nalu", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "coder", "role": "coder", "model": "compact", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "critic", "role": "critic", "model": "gemma_cpu", "kind": "local", "core": True, "origin": "builtin"},
        ],
    },
    "max": {
        "mode": "parallel",
        "about": "Maximum parallel firepower: scout + architect + 2-worker coder sub-swarm + dual critics.",
        "workers": [
            {"name": "scout", "role": "scout", "model": "nalu", "kind": "local", "core": True, "origin": "builtin"},
            {"name": "architect", "role": "architect", "model": "compact", "kind": "local", "core": True, "origin": "builtin"},
            {
                "name": "coder",
                "role": "coder",
                "model": "compact",
                "kind": "local",
                "count": 2,
                "sub_swarm": [
                    {"name": "coder-1", "role": "coder", "model": "compact"},
                    {"name": "coder-2", "role": "tester", "model": "compact"},
                ],
                "core": True,
                "origin": "builtin",
            },
            {"name": "critic", "role": "critic", "model": "gemma_cpu", "kind": "local", "core": True, "origin": "builtin"},
        ],
    },
}

_EXTERNAL_CLIS = frozenset({"codex", "claude", "grok"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_GH_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_GH_REMOTE_RE = re.compile(r"^[A-Za-z0-9._-]{1,48}$")
_GH_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,38}/[A-Za-z0-9_.-]{1,100}$")
_GH_HTTPS_RE = re.compile(r"^https://github\.com/([A-Za-z0-9][A-Za-z0-9_.-]{0,38}/[A-Za-z0-9_.-]{1,100}?)(?:\.git)?/?$")
_GH_SSH_RE = re.compile(r"^git@github\.com:([A-Za-z0-9][A-Za-z0-9_.-]{0,38}/[A-Za-z0-9_.-]{1,100}?)(?:\.git)?$")
_BRANCH_BAD_RE = re.compile(r"[\x00-\x20\x7f~^:?*\[\\;|&`$()'\"]")

_SCOUT_SKIP_DIRS = frozenset({
    ".git", "node_modules", ".venv", ".venv-mlx", "venv", "__pycache__",
    ".model-cache", "source-data", "local-data", "dist", "build", "target",
    ".next", ".pytest_cache", ".ruff_cache", "site-packages", "runs",
    ".mypy_cache", ".cache", "DerivedData", "Pods",
})
_SCOUT_PRIORITY_DIRS = frozenset({"src", "client", "api", "lib", "app", "scripts", "training", "pkg", "cmd", "internal", "core"})
_SCOUT_CODE_EXTS = frozenset({".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".swift", ".c", ".cpp", ".sh"})
_DEAD_CODE_CUE_RE = re.compile(
    r"\b(dead\s+code|unused|unreachable|orphan(?:ed)?|clean\s*up|cleanup|lint|audit|bugs?|refactor|smells?|redundant)\b",
    re.I,
)
_ENTRY_NAME_RE = re.compile(r"^(?:main|run|cli|setup|teardown|cmd_|handle_|do_|on_|test_|_test)")
_IDENT_SCAN_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")


def _home_dir() -> Path:
    return Path(os.environ.get("NALU_HOME") or Path.home() / ".nalu")


def swarm_file() -> Path:
    override = os.environ.get("NALU_SWARM_FILE", "").strip()
    return Path(override).expanduser() if override else _home_dir() / "swarm.json"


def _write_json_private(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return path


def _parse_argv(argv: str | list[str] | tuple[str, ...] | None) -> list[str]:
    if argv is None:
        return []
    if isinstance(argv, str):
        text = argv.strip()
        if not text:
            return []
        try:
            return shlex.split(text)
        except ValueError:
            return text.split()
    return [str(x) for x in argv if str(x).strip()]


def _safe_slug(raw: str, fallback: str = "worker") -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", (raw or "").strip().lower()).strip("-")
    return slug[:28] or fallback


def validate_loopback_url(raw_url: str) -> tuple[bool, str]:
    """Allow strictly local loopback HTTP(S) URLs only (blocks SSRF to LAN/public/metadata hosts)."""
    url = (raw_url or "").strip()
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False, "Invalid URL syntax."
    if parsed.scheme not in ("http", "https"):
        return False, "Only http:// or https:// loopback URLs are allowed."
    if parsed.username or parsed.password:
        return False, "Credentials in URL are not allowed."
    host = (parsed.hostname or "").strip().lower()
    if host not in _LOOPBACK_HOSTS:
        return False, "Refused: only local loopback URLs (127.0.0.1, localhost, ::1) may be attached to Nalu's swarm."
    try:
        port = parsed.port
    except ValueError:
        return False, "Invalid port number."
    if port is not None and not (1 <= port <= 65535):
        return False, "Port must be between 1 and 65535."
    clean = f"{parsed.scheme}://{f'[{host}]' if ':' in host else host}{f':{port}' if port else ''}{parsed.path.rstrip('/')}"
    return True, clean


def validate_github_account(raw: str) -> tuple[bool, str]:
    """Validate a GitHub username (`^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$`, no leading/trailing dash)."""
    val = (raw or "").strip()
    if val.startswith("@"):
        val = val[1:]
    if not val or not _GH_ACCOUNT_RE.fullmatch(val) or val.endswith("-"):
        return False, f"Invalid GitHub account {raw!r}. Use a plain GitHub username (letters, digits, hyphens)."
    return True, val


def validate_git_branch(raw: str) -> tuple[bool, str]:
    """Validate a git branch name (blocks flag injection, `..`, `@{`, `.lock`, and control/shell chars)."""
    val = (raw or "").strip()
    if not val or len(val) > 120 or val == "@":
        return False, f"Invalid git branch {raw!r}."
    if val.startswith(("-", ".", "/")) or val.endswith((".", "/")):
        return False, f"Invalid git branch {raw!r}."
    if ".." in val or "//" in val or "@{" in val or _BRANCH_BAD_RE.search(val):
        return False, f"Invalid git branch {raw!r}."
    parts = val.split("/")
    if any(not p or p in (".", "..") or p.startswith(".") or p.endswith(".lock") for p in parts):
        return False, f"Invalid git branch {raw!r}."
    return True, val


def validate_git_remote(raw: str) -> tuple[bool, str]:
    """Validate a git remote name (`^[A-Za-z0-9._-]{1,48}$`, no leading `-` or `..`)."""
    val = (raw or "").strip()
    if not val or val.startswith("-") or val in (".", "..") or ".." in val or not _GH_REMOTE_RE.fullmatch(val):
        return False, f"Invalid git remote name {raw!r}. Use letters, digits, dots, hyphens, or underscores."
    return True, val


def _validate_github_repo(raw: str) -> tuple[bool, str, str]:
    """Validate a GitHub `owner/repo`, HTTPS URL, or SSH URL. Returns (ok, canonical_url_or_err, owner/repo)."""
    val = (raw or "").strip()
    if not val or val.startswith("-") or any(ch in val for ch in (" ", "\t", "\n", "\r", ";", "|", "&", "`", "$", "(", ")")):
        return False, "Give a clean GitHub repo like `owner/repo` or `https://github.com/owner/repo`.", ""
    if _GH_SLUG_RE.fullmatch(val):
        slug = val[:-4] if val.endswith(".git") else val
        owner, repo = slug.split("/", 1)
        if ".." in slug or owner in (".", "..") or repo in (".", ".."):
            return False, "Invalid repository path.", ""
        return True, f"https://github.com/{slug}.git", slug
    m_https = _GH_HTTPS_RE.fullmatch(val)
    if m_https:
        slug = m_https.group(1)
        owner, repo = slug.split("/", 1)
        if ".." in slug or owner in (".", "..") or repo in (".", ".."):
            return False, "Invalid repository path.", ""
        return True, f"https://github.com/{slug}.git", slug
    m_ssh = _GH_SSH_RE.fullmatch(val)
    if m_ssh:
        slug = m_ssh.group(1)
        owner, repo = slug.split("/", 1)
        if ".." in slug or owner in (".", "..") or repo in (".", ".."):
            return False, "Invalid repository path.", ""
        return True, f"git@github.com:{slug}.git", slug
    return False, f"Invalid GitHub repository {raw!r}. Use `owner/repo`, `https://github.com/owner/repo`, or `git@github.com:owner/repo.git`.", ""


def _format_github_tag(repo: str = "", account: str = "", branch: str = "") -> str:
    if repo and account:
        base = f"gh:{account}@{repo}"
    elif repo:
        base = f"gh:{repo}"
    elif account:
        base = f"gh:@{account}"
    else:
        base = ""
    if branch and base:
        return f"{base}#{branch}"
    if branch:
        return f"gh:#{branch}"
    return base


def _build_sub_swarm(base_name: str, model: str, role: str, workers: int, sub_roles: tuple[str, ...] | list[str] = ()) -> list[dict[str, Any]]:
    roles = [r.strip().lower() for r in sub_roles if str(r).strip()]
    if roles:
        return [{"name": f"{base_name}-{r}", "role": r, "model": model} for r in roles[:8]]
    if workers > 1:
        return [{"name": f"{base_name}-{i}", "role": role, "model": model} for i in range(1, workers + 1)]
    return []


@dataclass
class SwarmWorker:
    """One worker agent or multi-worker sub-swarm attached to Nalu's active swarm."""

    name: str
    role: str
    model: str
    kind: str = "local"  # "local" | "external_cli" | "http_loopback"
    count: int = 1
    sub_swarm: list[dict[str, Any]] = field(default_factory=list)
    enabled: bool = True
    endpoint: str = ""
    core: bool = False
    origin: str = "builtin"
    github_repo: str = ""
    github_url: str = ""
    github_account: str = ""
    github_branch: str = ""
    github_remote: str = ""

    def github_tag(self) -> str:
        return _format_github_tag(self.github_repo, self.github_account, self.github_branch)

    def _github_fields(self) -> dict[str, str]:
        return {
            "github_repo": self.github_repo,
            "github_url": self.github_url,
            "github_account": self.github_account,
            "github_branch": self.github_branch,
            "github_remote": self.github_remote,
        }

    def expanded_slots(self) -> list[dict[str, str]]:
        """Return concrete runnable worker slots (expanding sub_swarm or count > 1)."""
        if not self.enabled:
            return []
        gh = self._github_fields()
        if self.sub_swarm:
            return [
                {
                    "name": str(s.get("name") or f"{self.name}-{idx}"),
                    "role": str(s.get("role") or self.role),
                    "model": str(s.get("model") or self.model),
                    "kind": self.kind,
                    "endpoint": self.endpoint,
                    **gh,
                }
                for idx, s in enumerate(self.sub_swarm, 1)
            ]
        if self.count > 1:
            return [
                {"name": f"{self.name}-{i}", "role": self.role, "model": self.model, "kind": self.kind, "endpoint": self.endpoint, **gh}
                for i in range(1, self.count + 1)
            ]
        return [{"name": self.name, "role": self.role, "model": self.model, "kind": self.kind, "endpoint": self.endpoint, **gh}]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "role": self.role,
            "model": self.model,
            "kind": self.kind,
            "count": int(self.count),
            "sub_swarm": list(self.sub_swarm),
            "enabled": bool(self.enabled),
            "endpoint": self.endpoint,
            "core": bool(self.core),
            "origin": self.origin,
            "github_repo": self.github_repo,
            "github_url": self.github_url,
            "github_account": self.github_account,
            "github_branch": self.github_branch,
            "github_remote": self.github_remote,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SwarmWorker | None":
        if not isinstance(data, dict):
            return None
        name = str(data.get("name") or "").strip()
        model = str(data.get("model") or "").strip()
        if not name or not model:
            return None
        kind = str(data.get("kind") or "local").strip()
        if kind not in ("local", "external_cli", "http_loopback"):
            kind = "local"
        endpoint = str(data.get("endpoint") or "").strip()
        if kind == "http_loopback":
            ok, clean = validate_loopback_url(endpoint or model)
            if not ok:
                return None
            endpoint = clean
        count = max(1, min(8, int(data.get("count") or 1)))
        raw_sub = data.get("sub_swarm")
        sub_swarm = [dict(s) for s in raw_sub if isinstance(s, dict)] if isinstance(raw_sub, list) else []

        # Re-validate persisted GitHub fields on load so hand-edited JSON cannot inject git/gh flags.
        gh_repo = ""
        gh_url = ""
        raw_gh = str(data.get("github_url") or data.get("github_repo") or "").strip()
        if raw_gh:
            ok_r, canon_url, slug = _validate_github_repo(raw_gh)
            if ok_r:
                gh_repo, gh_url = slug, canon_url
        gh_account = ""
        raw_acc = str(data.get("github_account") or "").strip()
        if raw_acc:
            ok_a, clean_a = validate_github_account(raw_acc)
            if ok_a:
                gh_account = clean_a
        gh_branch = ""
        raw_br = str(data.get("github_branch") or "").strip()
        if raw_br:
            ok_b, clean_b = validate_git_branch(raw_br)
            if ok_b:
                gh_branch = clean_b
        gh_remote = ""
        raw_rem = str(data.get("github_remote") or "").strip()
        if raw_rem:
            ok_rm, clean_rm = validate_git_remote(raw_rem)
            if ok_rm:
                gh_remote = clean_rm

        return cls(
            name=name,
            role=str(data.get("role") or "specialist").strip() or "specialist",
            model=model,
            kind=kind,
            count=max(count, len(sub_swarm)) if sub_swarm else count,
            sub_swarm=sub_swarm,
            enabled=bool(data.get("enabled", True)),
            endpoint=endpoint,
            core=bool(data.get("core", False)),
            origin=str(data.get("origin") or ("builtin" if data.get("core") else "tied")),
            github_repo=gh_repo,
            github_url=gh_url,
            github_account=gh_account,
            github_branch=gh_branch,
            github_remote=gh_remote,
        )


def _default_workers(preset: str = "coding") -> list[SwarmWorker]:
    spec = SWARM_PRESETS.get(preset, SWARM_PRESETS["coding"])
    out: list[SwarmWorker] = []
    for raw in spec["workers"]:
        w = SwarmWorker.from_dict(raw)
        if w is not None:
            out.append(w)
    return out


@dataclass
class SwarmState:
    """Persistent always-on multi-agent swarm configuration."""

    mode: str = "parallel"
    preset: str = "coding"
    always_on: bool = True
    workers: list[SwarmWorker] = field(default_factory=_default_workers)

    def active_workers(self) -> list[SwarmWorker]:
        active = [w for w in self.workers if w.enabled]
        return active if active else _default_workers()

    def expanded_workers(self) -> list[dict[str, str]]:
        slots: list[dict[str, str]] = []
        for w in self.active_workers():
            slots.extend(w.expanded_slots())
        return slots

    def total_slots(self) -> int:
        return len(self.expanded_workers())

    def sync_tied_models(self, tied_roles: list[str], *, primary: str = "nalu", persist: bool = True) -> list[str]:
        """Mirror models tied via `/model tie` into the active swarm without duplicating explicit workers."""
        return sync_tied_models(tied_roles, primary=primary, state=self, persist=persist)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "preset": self.preset,
            "always_on": True,
            "workers": [w.to_dict() for w in self.workers],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SwarmState":
        if not isinstance(data, dict):
            return cls()
        mode = str(data.get("mode") or "parallel").strip().lower()
        if mode not in SWARM_MODES:
            mode = "parallel"
        preset = str(data.get("preset") or "coding").strip().lower()
        if preset not in SWARM_PRESETS:
            preset = "coding"
        loaded: list[SwarmWorker] = []
        for item in data.get("workers") or []:
            w = SwarmWorker.from_dict(item)
            if w is not None:
                loaded.append(w)
        if not loaded:
            loaded = _default_workers(preset)
        return cls(mode=mode, preset=preset, always_on=True, workers=loaded)

    @classmethod
    def load(cls, path: Path | None = None) -> "SwarmState":
        target = path or swarm_file()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            return cls.from_dict(raw)
        except (OSError, ValueError):
            return cls()

    def save(self, path: Path | None = None) -> Path:
        target = path or swarm_file()
        try:
            return _write_json_private(target, self.to_dict())
        except OSError:
            return target

    def reload(self, path: Path | None = None) -> "SwarmState":
        fresh = self.load(path)
        self.mode = fresh.mode
        self.preset = fresh.preset
        self.always_on = True
        self.workers = fresh.workers
        return self

    def reset(self, *, persist: bool = True, path: Path | None = None) -> "SwarmState":
        self.mode = "parallel"
        self.preset = "coding"
        self.always_on = True
        self.workers = _default_workers("coding")
        if persist:
            self.save(path)
        return self

    def status_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "preset": self.preset,
            "always_on": True,
            "worker_count": len(self.active_workers()),
            "total_slots": self.total_slots(),
            "workers": [w.to_dict() for w in self.workers],
            "path": str(swarm_file()),
        }

    def summary_line(self) -> str:
        n = self.total_slots()
        return f"{n} worker{'s' if n != 1 else ''} · {self.mode} (always-on)"


ACTIVE_SWARM = SwarmState.load()


def _state(state: SwarmState | None) -> SwarmState:
    return ACTIVE_SWARM if state is None else state


def _resolve_model_token(token: str) -> str:
    tok = (token or "").strip()
    if not tok:
        return ""
    try:
        import nalu_ensemble as ens
        reg = ens.load_registry()
        roles = reg.get("roles") or {}
        if tok in roles:
            return tok
        low = tok.lower()
        for rname, info in roles.items():
            if rname.lower() == low or str(info.get("name") or "").lower() == low:
                return rname
            aliases = [str(a).lower() for a in (info.get("aliases") or [])]
            if low in aliases:
                return rname
    except Exception:
        pass
    return tok


def _infer_role_for_model(model: str) -> str:
    low = model.lower()
    if any(k in low for k in ("critic", "gemma", "review", "audit")):
        return "critic"
    if any(k in low for k in ("coder", "compact", "devstral", "qwen")):
        return "coder"
    if any(k in low for k in ("frontier", "nemotron", "r1", "reason")):
        return "architect"
    return "specialist"


# --- Swarm management API ------------------------------------------------------------------------


def set_swarm_mode(mode: str, *, state: SwarmState | None = None, persist: bool = True) -> dict[str, Any]:
    st = _state(state)
    clean = (mode or "").strip().lower()
    if clean not in SWARM_MODES:
        return {"ok": False, "error": f"Unknown swarm mode {mode!r}. Choose: {', '.join(SWARM_MODES)}."}
    st.mode = clean
    if persist:
        st.save()
    notes = {
        "parallel": "Workers run concurrently and combine their best insights.",
        "race": "Workers race in parallel and return the first clean verified answer in milliseconds.",
        "pipeline": "Staged handoff: scout -> architect -> coder -> critic.",
    }
    return {"ok": True, "mode": clean, "message": f"Swarm mode set to {clean}. {notes[clean]}"}


def _validate_github_opts(
    github: str = "",
    gh_account: str = "",
    branch: str = "",
    remote: str = "",
) -> tuple[bool, dict[str, str], str]:
    out = {"github_repo": "", "github_url": "", "github_account": "", "github_branch": "", "github_remote": ""}
    if (github or "").strip():
        ok, url_or_err, slug = _validate_github_repo(github)
        if not ok:
            return False, out, url_or_err
        out["github_repo"] = slug
        out["github_url"] = url_or_err
    if (gh_account or "").strip():
        ok, acc_or_err = validate_github_account(gh_account)
        if not ok:
            return False, out, acc_or_err
        out["github_account"] = acc_or_err
    if (branch or "").strip():
        ok, br_or_err = validate_git_branch(branch)
        if not ok:
            return False, out, br_or_err
        out["github_branch"] = br_or_err
    if (remote or "").strip():
        ok, rem_or_err = validate_git_remote(remote)
        if not ok:
            return False, out, rem_or_err
        out["github_remote"] = rem_or_err
    return True, out, ""


def _find_worker(st: SwarmState, worker_name: str) -> SwarmWorker | None:
    want = (worker_name or "").strip().lower()
    if not want:
        return None
    for w in st.workers:
        if w.name.lower() == want:
            return w
    for w in st.workers:
        if any(str(s.get("name") or "").lower() == want for s in w.sub_swarm):
            return w
    model_hits = [w for w in st.workers if w.model.lower() == want]
    if len(model_hits) == 1:
        return model_hits[0]
    return None


def _binding_record(w: SwarmWorker) -> dict[str, Any]:
    return {
        "worker": w.name,
        "role": w.role,
        "model": w.model,
        "kind": w.kind,
        "github_repo": w.github_repo,
        "github_url": w.github_url,
        "github_account": w.github_account,
        "github_branch": w.github_branch,
        "github_remote": w.github_remote,
        "bound": bool(w.github_repo or w.github_account or w.github_branch or w.github_remote),
        "tag": w.github_tag(),
    }


def bind_worker_github(
    worker_name: str,
    repo: str = "",
    *,
    account: str = "",
    branch: str = "",
    remote: str = "",
    clear: bool = False,
    state: SwarmState | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Tie any individual swarm worker to its own GitHub repo, account, branch, and remote."""
    st = _state(state)
    w = _find_worker(st, worker_name)
    if w is None:
        names = ", ".join(x.name for x in st.workers)
        return {"ok": False, "error": f"No swarm worker named {worker_name!r}. Active workers: {names}."}
    if clear:
        w.github_repo = ""
        w.github_url = ""
        w.github_account = ""
        w.github_branch = ""
        w.github_remote = ""
        if persist:
            st.save()
        return {
            "ok": True,
            "worker": w.name,
            "binding": _binding_record(w),
            "message": f"Cleared GitHub binding for worker `{w.name}` (now uses folder default).",
        }

    if not any((repo.strip(), account.strip(), branch.strip(), remote.strip())):
        return {"ok": False, "error": "Provide a GitHub repo (`owner/repo`), `--account <user>`, `--branch <branch>`, or `clear`."}
    ok, vals, err = _validate_github_opts(repo, account, branch, remote)
    if not ok:
        return {"ok": False, "error": err}

    if vals["github_repo"]:
        w.github_repo = vals["github_repo"]
        w.github_url = vals["github_url"]
    if vals["github_account"]:
        w.github_account = vals["github_account"]
    if vals["github_branch"]:
        w.github_branch = vals["github_branch"]
    if vals["github_remote"]:
        w.github_remote = vals["github_remote"]
    if persist:
        st.save()
    tag = w.github_tag() or "configured"
    rem_note = f" (remote: {w.github_remote})" if w.github_remote else ""
    return {
        "ok": True,
        "worker": w.name,
        "binding": _binding_record(w),
        "message": f"Bound worker `{w.name}` to {tag}{rem_note}.",
    }


def get_worker_github(worker_name: str, *, state: SwarmState | None = None) -> dict[str, Any] | None:
    st = _state(state)
    w = _find_worker(st, worker_name)
    return _binding_record(w) if w is not None else None


def list_worker_github_bindings(*, state: SwarmState | None = None) -> list[dict[str, Any]]:
    st = _state(state)
    return [_binding_record(w) for w in st.workers]


def tie_model_swarm(
    model_token: str,
    *,
    role: str = "specialist",
    workers: int = 1,
    name: str = "",
    sub_roles: tuple[str, ...] | list[str] = (),
    github: str = "",
    gh_account: str = "",
    branch: str = "",
    remote: str = "",
    state: SwarmState | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Tie any model (with its own agent or N-worker sub-swarm) into Nalu's always-on swarm."""
    st = _state(state)
    raw_model = (model_token or "").strip()
    if not raw_model or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,80}", raw_model):
        return {"ok": False, "error": f"Give a valid model name or role id (got {model_token!r})."}
    try:
        count = int(workers)
    except (TypeError, ValueError):
        return {"ok": False, "error": "Worker count must be a whole number from 1 to 8."}
    if not (1 <= count <= 8):
        return {"ok": False, "error": "Worker count must be between 1 and 8."}
    ok_gh, gh_vals, gh_err = _validate_github_opts(github, gh_account, branch, remote)
    if not ok_gh:
        return {"ok": False, "error": gh_err}

    resolved = _resolve_model_token(raw_model)
    clean_role = _safe_slug(role or "specialist", "specialist")
    base_name = _safe_slug(name or resolved, "worker")
    sub_list = _build_sub_swarm(base_name, resolved, clean_role, count, sub_roles)
    eff_count = len(sub_list) if sub_list else count

    worker = SwarmWorker(
        name=base_name,
        role=clean_role,
        model=resolved,
        kind="local",
        count=eff_count,
        sub_swarm=sub_list,
        enabled=True,
        core=False,
        origin="tied",
        **gh_vals,
    )
    st.workers = [w for w in st.workers if not (w.name.lower() == base_name.lower() and not w.core)]
    st.workers.append(worker)
    if persist:
        st.save()
    sub_note = f" ({eff_count}-worker sub-swarm: {', '.join(s['name'] for s in sub_list)})" if sub_list else ""
    gh_note = f" · {worker.github_tag()}" if worker.github_tag() else ""
    return {
        "ok": True,
        "worker": worker.to_dict(),
        "total_slots": st.total_slots(),
        "message": f"Tied {resolved} into the swarm as `{base_name}` ({clean_role}){sub_note}{gh_note}. Active: {st.summary_line()}.",
    }


def untie_worker(target: str, *, state: SwarmState | None = None, persist: bool = True) -> dict[str, Any]:
    """Remove a tied worker, model, or sub-swarm without breaking core built-in swarm roles."""
    st = _state(state)
    want = (target or "").strip().lower()
    if not want:
        return {"ok": False, "error": "Specify which worker or model to untie: `/swarm untie <name>`."}
    removed: list[str] = []
    kept: list[SwarmWorker] = []
    matched_core = False
    for w in st.workers:
        sub_names = {str(s.get("name") or "").lower() for s in w.sub_swarm}
        matches = want in (w.name.lower(), w.model.lower()) or want in sub_names
        if matches:
            if w.core:
                matched_core = True
                kept.append(w)
            else:
                removed.append(w.name)
        else:
            kept.append(w)
    if not removed:
        if matched_core:
            return {"ok": False, "error": f"`{target}` is a core built-in swarm worker. Core workers stay always-on; use `/swarm reset` to restore defaults."}
        return {"ok": False, "error": f"No tied worker or model named {target!r} in the swarm."}
    st.workers = kept
    if persist:
        st.save()
    return {
        "ok": True,
        "removed": removed,
        "total_slots": st.total_slots(),
        "message": f"Untied {', '.join(removed)} from the swarm. Active: {st.summary_line()}.",
    }


def attach_external_swarm(
    target: str,
    *,
    name: str = "",
    role: str = "specialist",
    workers: int = 1,
    github: str = "",
    gh_account: str = "",
    branch: str = "",
    remote: str = "",
    state: SwarmState | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Attach an external local CLI agent (`codex`/`claude`/`grok`) or local loopback OpenAI server."""
    st = _state(state)
    raw = (target or "").strip()
    if not raw:
        return {"ok": False, "error": "Give a local CLI (`codex`, `claude`, `grok`) or loopback URL (`http://127.0.0.1:PORT`)."}
    try:
        count = int(workers)
    except (TypeError, ValueError):
        return {"ok": False, "error": "Worker count must be between 1 and 8."}
    if not (1 <= count <= 8):
        return {"ok": False, "error": "Worker count must be between 1 and 8."}
    ok_gh, gh_vals, gh_err = _validate_github_opts(github, gh_account, branch, remote)
    if not ok_gh:
        return {"ok": False, "error": gh_err}

    clean_role = _safe_slug(role or "specialist", "specialist")
    low = raw.lower()
    if low in _EXTERNAL_CLIS:
        where = shutil.which(low) or ""
        base_name = _safe_slug(name or f"{low}-agent", "ext-agent")
        sub_list = _build_sub_swarm(base_name, low, clean_role, count)
        worker = SwarmWorker(
            name=base_name,
            role=clean_role,
            model=low,
            kind="external_cli",
            count=len(sub_list) if sub_list else count,
            sub_swarm=sub_list,
            enabled=True,
            endpoint=where,
            core=False,
            origin="external",
            **gh_vals,
        )
        st.workers = [w for w in st.workers if not (w.name.lower() == base_name.lower() and not w.core)]
        st.workers.append(worker)
        if persist:
            st.save()
        avail = f"found at {where}" if where else "not yet on PATH (will activate once installed)"
        gh_note = f" · {worker.github_tag()}" if worker.github_tag() else ""
        return {
            "ok": True,
            "worker": worker.to_dict(),
            "installed": bool(where),
            "total_slots": st.total_slots(),
            "message": f"Attached local CLI agent `{base_name}` ({low}, {clean_role} · {avail}){gh_note}. Active: {st.summary_line()}.",
        }

    if "://" in raw:
        ok, clean_or_err = validate_loopback_url(raw)
        if not ok:
            return {"ok": False, "error": clean_or_err}
        parsed = urlsplit(clean_or_err)
        port_tag = parsed.port or (443 if parsed.scheme == "https" else 80)
        base_name = _safe_slug(name or f"local-{port_tag}", "local-endpoint")
        sub_list = _build_sub_swarm(base_name, clean_or_err, clean_role, count)
        worker = SwarmWorker(
            name=base_name,
            role=clean_role,
            model=clean_or_err,
            kind="http_loopback",
            count=len(sub_list) if sub_list else count,
            sub_swarm=sub_list,
            enabled=True,
            endpoint=clean_or_err,
            core=False,
            origin="external",
            **gh_vals,
        )
        st.workers = [w for w in st.workers if not (w.name.lower() == base_name.lower() and not w.core)]
        st.workers.append(worker)
        if persist:
            st.save()
        gh_note = f" · {worker.github_tag()}" if worker.github_tag() else ""
        return {
            "ok": True,
            "worker": worker.to_dict(),
            "total_slots": st.total_slots(),
            "message": f"Attached local loopback worker `{base_name}` -> {clean_or_err} ({clean_role}){gh_note}. Active: {st.summary_line()}.",
        }

    return {"ok": False, "error": f"Cannot attach {raw!r}. Use `codex`, `claude`, `grok`, or a loopback URL like `http://127.0.0.1:8080`."}


def sync_tied_models(
    tied_roles: list[str],
    *,
    primary: str = "nalu",
    state: SwarmState | None = None,
    persist: bool = True,
) -> list[str]:
    """Mirror models tied via `/model tie` into the active swarm roster without duplicates."""
    st = _state(state)
    clean_tied = list(dict.fromkeys(str(r).strip() for r in (tied_roles or []) if str(r).strip()))
    want_set = {r.lower() for r in clean_tied}

    # Drop previously auto-synced workers that are no longer tied.
    st.workers = [w for w in st.workers if not (w.origin == "synced" and w.model.lower() not in want_set)]

    # Keep primary reflected on core scout/architect if customized.
    if primary and primary.strip():
        for w in st.workers:
            if w.core and w.name == "scout":
                w.model = primary.strip()

    existing_models = {w.model.lower() for w in st.workers if w.enabled}
    added: list[str] = []
    for role_id in clean_tied:
        if role_id.lower() in existing_models:
            continue
        wname = _safe_slug(role_id, "tied")
        if any(w.name.lower() == wname for w in st.workers):
            wname = f"{wname}-agent"
        st.workers.append(
            SwarmWorker(
                name=wname,
                role=_infer_role_for_model(role_id),
                model=role_id,
                kind="local",
                count=1,
                enabled=True,
                core=False,
                origin="synced",
            )
        )
        existing_models.add(role_id.lower())
        added.append(role_id)

    if persist:
        st.save()
    return added


def apply_preset(name: str, *, state: SwarmState | None = None, persist: bool = True) -> dict[str, Any]:
    st = _state(state)
    key = (name or "").strip().lower()
    if key == "reset":
        st.reset(persist=persist)
        return {"ok": True, "preset": "coding", "message": f"Swarm reset to default always-on coding preset ({st.summary_line()})."}
    spec = SWARM_PRESETS.get(key)
    if not spec:
        return {"ok": False, "error": f"Unknown swarm preset {name!r}. Choose: {', '.join(SWARM_PRESETS)}, reset."}
    # Keep user-attached external & explicitly tied workers while switching built-in preset topology.
    custom = [w for w in st.workers if w.origin in ("tied", "external")]
    st.mode = spec["mode"]
    st.preset = key
    st.workers = _default_workers(key) + custom
    if persist:
        st.save()
    return {"ok": True, "preset": key, "mode": st.mode, "message": f"Swarm preset `{key}` applied: {spec['about']} ({st.summary_line()})."}


# --- Fast deterministic repo & AST dead-code scout (<250ms) --------------------------------------


def _scan_py_ast(path: Path, rel: str) -> tuple[list[dict[str, Any]], set[str], list[tuple[str, int]]]:
    """Parse one Python file to find unused imports, unreachable lines, and candidate top-level defs."""
    findings: list[dict[str, Any]] = []
    used_names: set[str] = set()
    defined_funcs: list[tuple[str, int]] = []
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=rel)
    except (OSError, SyntaxError, ValueError):
        return findings, used_names, defined_funcs

    # Collect referenced identifiers across all AST Name/Attribute nodes.
    imports: list[tuple[str, int]] = []
    in_type_checking = False
    is_init = path.name == "__init__.py"
    is_test = path.name.startswith("test_") or "/tests/" in f"/{rel}"

    for node in tree.body:
        if isinstance(node, ast.If):
            test_txt = ast.unparse(node.test) if hasattr(ast, "unparse") else ""
            if "TYPE_CHECKING" in test_txt:
                in_type_checking = True
                continue
        if isinstance(node, ast.Import) and not is_init and not in_type_checking:
            for alias in node.names:
                bound = alias.asname or alias.name.split(".", 1)[0]
                if bound and not bound.startswith("_"):
                    imports.append((bound, node.lineno))
        elif isinstance(node, ast.ImportFrom) and not is_init and not in_type_checking:
            if node.module != "__future__":
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    bound = alias.asname or alias.name
                    if bound and not bound.startswith("_"):
                        imports.append((bound, node.lineno))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not is_test:
            if not node.decorator_list and not _ENTRY_NAME_RE.match(node.name) and not (node.name.startswith("__") and node.name.endswith("__")):
                defined_funcs.append((node.name, node.lineno))

    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used_names.add(node.id)
        elif isinstance(node, ast.Attribute):
            used_names.add(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            for idx, stmt in enumerate(body[:-1]):
                if isinstance(stmt, (ast.Return, ast.Raise)):
                    nxt = body[idx + 1]
                    findings.append({
                        "file": rel,
                        "line": int(getattr(nxt, "lineno", stmt.lineno + 1)),
                        "kind": "unreachable",
                        "symbol": node.name,
                        "detail": f"Unreachable code after {type(stmt).__name__.lower()} inside `{node.name}`",
                    })
                    break

    # Check if `__all__` exports any imported symbol.
    all_names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "__all__" and isinstance(node.value, (ast.List, ast.Tuple)):
                    for elt in node.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            all_names.add(elt.value)

    for bound, lineno in imports:
        if bound not in used_names and bound not in all_names:
            findings.append({
                "file": rel,
                "line": lineno,
                "kind": "unused_import",
                "symbol": bound,
                "detail": f"Unused import `{bound}`",
            })

    return findings, used_names, defined_funcs


def run_repo_scout(
    root: Path,
    task: str = "",
    *,
    max_ms: int = 250,
    force_ast: bool = False,
) -> dict[str, Any]:
    """Deterministic <250ms scout: maps git/layout + AST unused imports/defs/unreachable code."""
    t0 = time.monotonic()
    deadline = t0 + max(0.05, float(max_ms) / 1000.0)
    try:
        base = Path(root).expanduser().resolve()
    except (OSError, RuntimeError):
        return {"ok": False, "worker": "scout", "elapsed_ms": 0.0, "findings": [], "summary": "Invalid folder.", "prompt_block": ""}
    if not base.is_dir():
        return {"ok": False, "worker": "scout", "elapsed_ms": 0.0, "findings": [], "summary": "Folder not found.", "prompt_block": ""}

    branch_name = session.branch(base)
    top_dirs: list[str] = []
    skipped_dirs: list[str] = []
    source_files: list[Path] = []
    queue: deque[tuple[Path, int]] = deque([(base, 0)])

    try:
        for entry in sorted(base.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name in _SCOUT_SKIP_DIRS:
                    skipped_dirs.append(entry.name)
                elif not entry.name.startswith("."):
                    top_dirs.append(entry.name)
    except OSError:
        pass

    dirs_visited = 0
    while queue and dirs_visited < 60 and len(source_files) < 220 and time.monotonic() < deadline:
        cur, depth = queue.popleft()
        dirs_visited += 1
        try:
            entries = sorted(cur.iterdir(), key=lambda e: e.name)
        except OSError:
            continue
        subs: list[Path] = []
        for entry in entries:
            if time.monotonic() >= deadline or len(source_files) >= 220:
                break
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    if depth < 3 and entry.name not in _SCOUT_SKIP_DIRS and not entry.name.startswith("."):
                        subs.append(entry)
                elif entry.is_file() and entry.suffix.lower() in _SCOUT_CODE_EXTS:
                    source_files.append(entry)
            except OSError:
                continue
        subs.sort(key=lambda d: (0 if d.name.lower() in _SCOUT_PRIORITY_DIRS else 1, d.name.lower()))
        for sd in subs[:16]:
            queue.append((sd, depth + 1))

    want_ast = force_ast or bool(_DEAD_CODE_CUE_RE.search(task or ""))
    findings: list[dict[str, Any]] = []
    ast_files = 0
    if want_ast and source_files:
        py_files = [f for f in source_files if f.suffix.lower() == ".py"]
        cross_file_refs: dict[str, set[str]] = {}
        candidates: list[tuple[str, str, int]] = []  # (rel, fn_name, lineno)
        for pf in py_files:
            if time.monotonic() >= deadline or ast_files >= 60:
                break
            try:
                if pf.stat().st_size > 160_000:
                    continue
            except OSError:
                continue
            rel = pf.relative_to(base).as_posix()
            f_list, used, defs = _scan_py_ast(pf, rel)
            ast_files += 1
            findings.extend(f_list)
            for sym in used:
                cross_file_refs.setdefault(sym, set()).add(rel)
            for fn_name, lineno in defs:
                candidates.append((rel, fn_name, lineno))

        # Check remaining non-test text for references before flagging an unused top-level def.
        for rel, fn_name, lineno in candidates:
            ref_files = cross_file_refs.get(fn_name, set())
            if not ref_files:
                findings.append({
                    "file": rel,
                    "line": lineno,
                    "kind": "unused_def",
                    "symbol": fn_name,
                    "detail": f"Function `{fn_name}` is never referenced in scanned source files",
                })

    elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
    bits = []
    if branch_name:
        bits.append(f"branch={branch_name}")
    bits.append(f"{len(source_files)} source files")
    if top_dirs:
        bits.append("dirs: " + ", ".join(top_dirs[:8]))
    if findings:
        bits.append(f"{len(findings)} AST findings")
    summary = " · ".join(bits)

    block_lines: list[str] = []
    if top_dirs:
        block_lines.append(f"Source folders: {', '.join(top_dirs[:10])}" + (f" (skipped caches: {', '.join(skipped_dirs[:5])})" if skipped_dirs else ""))
    if findings:
        block_lines.append("Fast AST dead-code/hygiene leads (verify before editing):")
        for item in findings[:12]:
            block_lines.append(f"- {item['file']}:{item['line']} [{item['kind']}] {item['detail']}")

    return {
        "ok": True,
        "worker": "scout",
        "elapsed_ms": elapsed_ms,
        "branch": branch_name,
        "top_dirs": top_dirs,
        "skipped_dirs": skipped_dirs,
        "files_scanned": len(source_files),
        "ast_files": ast_files,
        "findings": findings[:30],
        "summary": summary,
        "prompt_block": "\n".join(block_lines),
    }


# --- True parallel fan-out and millisecond race executors ----------------------------------------


def _call_with_optional_cancel(fn: Callable[..., T], cancel_event: threading.Event | None) -> T:
    if cancel_event is not None:
        try:
            params = inspect.signature(fn).parameters
            if "cancel_event" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                return fn(cancel_event=cancel_event)
        except (TypeError, ValueError):
            pass
    return fn()


def _is_clean_winner(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        if value.get("ok") is False:
            return False
        if "reply" in value:
            return bool(str(value.get("reply") or "").strip())
        return bool(value)
    return True


def run_parallel_workers(
    jobs: list[tuple[str, str, Callable[[], T]]],
    *,
    max_workers: int = 6,
    timeout_sec: float = 90.0,
    cancel_event: threading.Event | None = None,
    on_worker_done: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    """Run all worker jobs concurrently via ThreadPoolExecutor and return per-worker results + ms timings."""
    if not jobs:
        return []
    workers_n = max(1, min(int(max_workers), len(jobs)))
    results: list[dict[str, Any] | None] = [None] * len(jobs)
    deadline = time.monotonic() + max(0.1, float(timeout_sec))

    def _run_one(idx: int, name: str, task_desc: str, fn: Callable[[], T]) -> dict[str, Any]:
        t0 = time.monotonic()
        if cancel_event is not None and cancel_event.is_set():
            return {"worker": name, "task": task_desc, "ok": False, "cancelled": True, "elapsed_ms": 0.0, "result": None, "error": "cancelled"}
        try:
            val = _call_with_optional_cancel(fn, cancel_event)
            ok = not (isinstance(val, dict) and val.get("ok") is False)
            rec = {
                "worker": name,
                "task": task_desc,
                "ok": ok,
                "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
                "result": val,
                "error": "" if ok else str(val.get("error") or "worker returned error"),
            }
        except Exception as exc:
            rec = {
                "worker": name,
                "task": task_desc,
                "ok": False,
                "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
                "result": None,
                "error": str(exc),
            }
        results[idx] = rec
        if on_worker_done is not None:
            try:
                on_worker_done(rec)
            except Exception:
                pass
        return rec

    pool = ThreadPoolExecutor(max_workers=workers_n, thread_name_prefix="nalu-swarm")
    try:
        fut_to_idx: dict[Future[dict[str, Any]], int] = {
            pool.submit(_run_one, idx, name, desc, fn): idx
            for idx, (name, desc, fn) in enumerate(jobs)
        }
        pending = set(fut_to_idx)
        while pending:
            if cancel_event is not None and cancel_event.is_set():
                for f in pending:
                    f.cancel()
                break
            rem = deadline - time.monotonic()
            if rem <= 0:
                for f in pending:
                    f.cancel()
                break
            done, pending = wait_futures(pending, timeout=min(0.05, rem), return_when=FIRST_COMPLETED)
            for f in done:
                idx = fut_to_idx[f]
                if results[idx] is None:
                    try:
                        results[idx] = f.result()
                    except Exception as exc:
                        name, desc, _ = jobs[idx]
                        results[idx] = {"worker": name, "task": desc, "ok": False, "elapsed_ms": 0.0, "result": None, "error": str(exc)}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    final: list[dict[str, Any]] = []
    for idx, (name, desc, _) in enumerate(jobs):
        rec = results[idx]
        if rec is None:
            is_cancel = bool(cancel_event is not None and cancel_event.is_set())
            rec = {
                "worker": name,
                "task": desc,
                "ok": False,
                "cancelled": is_cancel,
                "elapsed_ms": round(float(timeout_sec) * 1000, 1) if not is_cancel else 0.0,
                "result": None,
                "error": "cancelled" if is_cancel else "timed out",
            }
        final.append(rec)
    return final


def run_race_workers(
    jobs: list[tuple[str, str, Callable[[], T]]],
    *,
    cancel_event: threading.Event | None = None,
    timeout_sec: float = 60.0,
) -> dict[str, Any]:
    """Race all workers concurrently and return the FIRST clean non-empty winner immediately."""
    t_all = time.monotonic()
    if not jobs:
        return {"ok": False, "winner": "", "task": "", "elapsed_ms": 0.0, "result": None, "errors": ["no workers"]}

    race_cancel = threading.Event()
    deadline = t_all + max(0.1, float(timeout_sec))

    def _run_racer(name: str, task_desc: str, fn: Callable[[], T]) -> dict[str, Any]:
        t0 = time.monotonic()
        if race_cancel.is_set() or (cancel_event is not None and cancel_event.is_set()):
            return {"worker": name, "task": task_desc, "ok": False, "elapsed_ms": 0.0, "result": None, "error": "cancelled"}
        try:
            val = _call_with_optional_cancel(fn, race_cancel)
            good = _is_clean_winner(val)
            return {
                "worker": name,
                "task": task_desc,
                "ok": good,
                "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
                "result": val,
                "error": "" if good else "empty or failed result",
            }
        except Exception as exc:
            return {
                "worker": name,
                "task": task_desc,
                "ok": False,
                "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
                "result": None,
                "error": str(exc),
            }

    pool = ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="nalu-race")
    errors: list[str] = []
    try:
        pending = {pool.submit(_run_racer, name, desc, fn) for name, desc, fn in jobs}
        while pending:
            if cancel_event is not None and cancel_event.is_set():
                race_cancel.set()
                for f in pending:
                    f.cancel()
                return {
                    "ok": False,
                    "winner": "",
                    "task": "",
                    "cancelled": True,
                    "elapsed_ms": round((time.monotonic() - t_all) * 1000, 1),
                    "result": None,
                    "errors": ["cancelled"],
                }
            rem = deadline - time.monotonic()
            if rem <= 0:
                race_cancel.set()
                for f in pending:
                    f.cancel()
                errors.append("timed out")
                break
            done, pending = wait_futures(pending, timeout=min(0.03, rem), return_when=FIRST_COMPLETED)
            for fut in done:
                try:
                    rec = fut.result()
                except Exception as exc:
                    errors.append(str(exc))
                    continue
                if rec.get("ok"):
                    race_cancel.set()
                    for other in pending:
                        other.cancel()
                    return {
                        "ok": True,
                        "winner": rec["worker"],
                        "task": rec["task"],
                        "elapsed_ms": rec["elapsed_ms"],
                        "result": rec["result"],
                        "errors": errors,
                    }
                errors.append(f"{rec['worker']}: {rec.get('error') or 'failed'}")
    finally:
        race_cancel.set()
        pool.shutdown(wait=False, cancel_futures=True)

    return {
        "ok": False,
        "winner": "",
        "task": "",
        "elapsed_ms": round((time.monotonic() - t_all) * 1000, 1),
        "result": None,
        "errors": errors or ["all workers failed"],
    }


# --- Live Swarm Tree UI & Plain-English `/swarm` Command Handler ---------------------------------


def render_swarm_banner(
    workers: list[Any],
    *,
    mode: str = "parallel",
    force_color: bool | None = None,
) -> str:
    """Render a crisp Claude/Codex-style live Swarm worker tree with model, role, and ms timing."""
    rows: list[dict[str, Any]] = []
    for item in workers:
        if isinstance(item, SwarmWorker):
            if not item.enabled:
                continue
            rows.append({
                "name": item.name,
                "role": item.role,
                "model": item.model,
                "count": item.count,
                "kind": item.kind,
                "status": "ready",
                "github_tag": item.github_tag(),
            })
        elif isinstance(item, dict):
            rows.append(item)

    total = sum(max(1, int(r.get("count") or 1)) for r in rows) if rows else 0
    head = (
        f"  {ui.tone('ice', '●', force_color=force_color)} "
        f"{ui.tone('ink', 'Swarm', bold_on=True, force_color=force_color)} "
        f"{ui.tone('muted', f'[{total} worker' + ('' if total == 1 else 's') + f' · {mode}]', force_color=force_color)}"
    )
    lines = [head]
    for idx, r in enumerate(rows):
        branch = "└─" if idx == len(rows) - 1 else "├─"
        wname = ui.sanitize_terminal_text(str(r.get("name") or "worker"))
        model = ui.sanitize_terminal_text(str(r.get("model") or "nalu"))
        role = ui.sanitize_terminal_text(str(r.get("role") or ""))
        detail = ui.sanitize_terminal_text(str(r.get("detail") or r.get("task") or ""))
        gh_tag = ui.sanitize_terminal_text(
            str(r.get("github_tag") or _format_github_tag(str(r.get("github_repo") or ""), str(r.get("github_account") or ""), str(r.get("github_branch") or "")))
        )
        status = str(r.get("status") or "").strip()
        cnt = int(r.get("count") or 1)
        ms = r.get("elapsed_ms")

        meta_parts: list[str] = []
        if role and role != wname:
            meta_parts.append(role)
        if cnt > 1:
            meta_parts.append(f"x{cnt}")
        if gh_tag:
            meta_parts.append(gh_tag)
        if detail:
            meta_parts.append(detail)
        if ms is not None:
            meta_parts.append(f"{float(ms):.0f}ms")
        mark = ""
        if status == "done":
            mark = " " + ui.tone("good", "✓", force_color=force_color)
        elif status == "failed":
            mark = " " + ui.tone("bad", "✗", force_color=force_color)
        elif status and status not in ("ready", "idle"):
            meta_parts.append(status)

        meta = f" · {' · '.join(meta_parts)}" if meta_parts else ""
        lines.append(
            f"    {ui.tone('line', branch, force_color=force_color)} "
            f"{ui.tone('text', wname, force_color=force_color)} "
            f"{ui.tone('muted', f'({model}){meta}', force_color=force_color)}{mark}"
        )
    return "\n".join(lines)


def _extract_flags(tokens: list[str]) -> tuple[list[str], dict[str, str]]:
    pos: list[str] = []
    flags: dict[str, str] = {}
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith("--") and len(tok) > 2:
            if "=" in tok:
                k, v = tok[2:].split("=", 1)
                flags[k.lower()] = v
            elif i + 1 < len(tokens) and not tokens[i + 1].startswith("--"):
                flags[tok[2:].lower()] = tokens[i + 1]
                i += 1
            else:
                flags[tok[2:].lower()] = "1"
        else:
            pos.append(tok)
        i += 1
    return pos, flags


def handle_swarm_command(
    argv: str | list[str] | None = None,
    *,
    state: SwarmState | None = None,
    cwd: Path | None = None,
) -> str:
    """Plain-English handler for `/swarm` and `nalu swarm`."""
    st = _state(state)
    args = _parse_argv(argv)
    sub = args[0].lower() if args else "status"

    if sub in ("status", "list", "show"):
        tree = render_swarm_banner(st.active_workers(), mode=st.mode, force_color=False)
        lines = [
            tree,
            f"  Preset: {st.preset} · Always-on: yes · Saved: {swarm_file()}",
            "  Commands: `/swarm tie <model> [--role R] [--workers N]`, `/swarm attach <codex|claude|grok|http://127.0.0.1:PORT>`, `/swarm mode parallel|race|pipeline`, `/swarm preset fast|coding|council|race|max`.",
        ]
        return "\n".join(lines)

    if sub == "help":
        return "\n".join([
            "Nalu Always-On Swarm commands:",
            "  /swarm status                                      Show active workers and mode",
            "  /swarm tie <model> [--role R] [--workers N] [--github owner/repo] [--gh-account user] [--branch B] [--remote R]",
            "                                                     Tie a model + agent or N-worker sub-swarm",
            "  /swarm untie <name>                                Remove a tied worker or sub-swarm",
            "  /swarm attach <codex|claude|grok|http://127.0.0.1:PORT> [--role R] [--workers N] [--github owner/repo] [--gh-account user]",
            "                                                     Attach a local CLI agent or loopback server",
            "  /swarm github [list]                               Show each worker's bound GitHub",
            "  /swarm github <worker> <owner/repo|url> [--account user] [--branch B] [--remote R]",
            "                                                     Tie a worker to its own GitHub repo/account",
            "  /swarm github <worker> --account <user> [--branch B]",
            "                                                     Bind a GitHub account to a worker",
            "  /swarm github <worker> clear                       Clear that worker's GitHub binding",
            "  /swarm mode <parallel|race|pipeline>               Switch how workers run",
            "  /swarm preset <fast|coding|council|race|max|reset> Apply a swarm preset",
            "  /swarm scout [task]                                Run the <250ms AST & repo scout right now",
            "  /swarm reset                                       Restore default 4-worker coding swarm",
        ])

    if sub == "github":
        pos, flags = _extract_flags(args[1:])
        if not pos or (len(pos) == 1 and pos[0].lower() in ("list", "status", "show")):
            bindings = list_worker_github_bindings(state=st)
            lines = ["Swarm Worker GitHub Bindings:"]
            for b in bindings:
                if b["bound"]:
                    bits = []
                    if b["tag"]:
                        bits.append(b["tag"])
                    if b["github_remote"]:
                        bits.append(f"remote={b['github_remote']}")
                    detail = " · ".join(bits)
                else:
                    detail = "folder default"
                lines.append(f"  - {b['worker']:<14} ({b['model']}) -> {detail}")
            lines.append("Bind any agent: `/swarm github <worker> <owner/repo> [--account <user>] [--branch <branch>]`")
            return "\n".join(lines)
        worker_name = pos[0]
        second = pos[1] if len(pos) >= 2 else ""
        if second.lower() in ("clear", "untie", "none", "reset", "off"):
            res = bind_worker_github(worker_name, clear=True, state=st)
            return str(res.get("message") if res.get("ok") else res.get("error"))
        res = bind_worker_github(
            worker_name,
            repo=second or flags.get("github", ""),
            account=flags.get("account") or flags.get("gh-account", ""),
            branch=flags.get("branch", ""),
            remote=flags.get("remote", ""),
            state=st,
        )
        return str(res.get("message") if res.get("ok") else res.get("error"))

    if sub == "mode":
        if len(args) < 2:
            return f"Current swarm mode: {st.mode}. Switch with `/swarm mode parallel|race|pipeline`."
        res = set_swarm_mode(args[1], state=st)
        return str(res.get("message") if res.get("ok") else res.get("error"))

    if sub == "preset":
        if len(args) < 2:
            lines = [f"Active preset: {st.preset} ({st.summary_line()})", "Available presets:"]
            for k, v in SWARM_PRESETS.items():
                mark = "●" if k == st.preset else "○"
                lines.append(f"  {mark} {k:<8} ({v['mode']}) — {v['about']}")
            return "\n".join(lines)
        res = apply_preset(args[1], state=st)
        return str(res.get("message") if res.get("ok") else res.get("error"))

    if sub == "reset":
        res = apply_preset("reset", state=st)
        return str(res.get("message") or "Swarm reset.")

    if sub == "tie":
        pos, flags = _extract_flags(args[1:])
        if not pos:
            return "Use `/swarm tie <model> [--role specialist] [--workers 1] [--name X] [--github owner/repo] [--gh-account user]`."
        sub_roles = tuple(r.strip() for r in flags.get("sub-roles", "").split(",") if r.strip())
        res = tie_model_swarm(
            pos[0],
            role=flags.get("role", "specialist"),
            workers=int(flags["workers"]) if flags.get("workers", "").isdigit() else (0 if flags.get("workers") else 1),
            name=flags.get("name", ""),
            sub_roles=sub_roles,
            github=flags.get("github", ""),
            gh_account=flags.get("gh-account") or flags.get("account", ""),
            branch=flags.get("branch", ""),
            remote=flags.get("remote", ""),
            state=st,
        )
        return str(res.get("message") if res.get("ok") else res.get("error"))

    if sub in ("untie", "remove", "rm"):
        if len(args) < 2:
            return "Use `/swarm untie <worker-or-model>`."
        res = untie_worker(args[1], state=st)
        return str(res.get("message") if res.get("ok") else res.get("error"))

    if sub == "attach":
        pos, flags = _extract_flags(args[1:])
        if not pos:
            return "Use `/swarm attach <codex|claude|grok|http://127.0.0.1:PORT> [--role specialist] [--workers 1] [--github owner/repo] [--gh-account user]`."
        res = attach_external_swarm(
            pos[0],
            name=flags.get("name", ""),
            role=flags.get("role", "specialist"),
            workers=int(flags["workers"]) if flags.get("workers", "").isdigit() else (0 if flags.get("workers") else 1),
            github=flags.get("github", ""),
            gh_account=flags.get("gh-account") or flags.get("account", ""),
            branch=flags.get("branch", ""),
            remote=flags.get("remote", ""),
            state=st,
        )
        return str(res.get("message") if res.get("ok") else res.get("error"))

    if sub == "scout":
        target_dir = (cwd or Path.cwd()).expanduser().resolve()
        query = " ".join(args[1:]) or "dead code unused"
        rep = run_repo_scout(target_dir, query, force_ast=True)
        lines = [f"Swarm scout ({rep['elapsed_ms']:.0f}ms): {rep['summary']}"]
        if rep.get("prompt_block"):
            lines.append(rep["prompt_block"])
        return "\n".join(lines)

    return f"Unknown swarm action {sub!r}. Try `/swarm status`, `/swarm tie`, `/swarm attach`, `/swarm mode`, `/swarm preset`, or `/swarm help`."
