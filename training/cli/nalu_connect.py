#!/usr/bin/env python3
"""Nalu Universal Connections Hub — CLI Providers & Claude/Codex MCP Connectors.

Manages local CLI integrations (GitHub, Vercel, Cloudflare, Supabase, Neon, Docker, Fly,
Railway, AWS, Stripe, Google Cloud, Hugging Face, Nalu Backend) and MCP server connectors
(Linear, Sentry, Slack, Notion, Figma, Postgres, Filesystem, Playwright, Context7, Fetch, etc.),
including one-command import from Claude Code, Codex CLI, and Cursor configs.

Stdlib-only, Python 3.10+, zero shell=True, strict URL/slug validation, zero token storage.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
from typing import Any, Callable
from urllib.parse import urlsplit

import nalu_logo as ui

try:
    import tomllib  # Python 3.11+ stdlib
except Exception:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

CLI_PROVIDERS: dict[str, dict[str, Any]] = {
    "github": {
        "name": "GitHub",
        "bins": ("gh",),
        "auth_cmd": ("auth", "status"),
        "login_cmd": ("auth", "login"),
        "install": "brew install gh  (Windows: winget install GitHub.cli)",
        "about": "Repos, branches, pull requests, and push.",
    },
    "vercel": {
        "name": "Vercel",
        "bins": ("vercel",),
        "auth_cmd": ("whoami",),
        "login_cmd": ("login",),
        "install": "npm i -g vercel",
        "about": "Deployments, linked projects, and env vars (respects deploy.sh guards).",
    },
    "cloudflare": {
        "name": "Cloudflare",
        "bins": ("wrangler",),
        "auth_cmd": ("whoami",),
        "login_cmd": ("login",),
        "install": "npm i -g wrangler",
        "about": "Workers, Pages, KV, and D1 databases.",
    },
    "supabase": {
        "name": "Supabase",
        "bins": ("supabase",),
        "auth_cmd": ("projects", "list"),
        "login_cmd": ("login",),
        "install": "brew install supabase/tap/supabase  (npm i -g supabase)",
        "about": "Postgres projects, auth, and edge functions.",
    },
    "neon": {
        "name": "Neon",
        "bins": ("neonctl", "neon"),
        "auth_cmd": ("me",),
        "login_cmd": ("auth",),
        "install": "npm i -g neonctl",
        "about": "Serverless Postgres branches and databases.",
    },
    "docker": {
        "name": "Docker",
        "bins": ("docker",),
        "auth_cmd": ("info", "--format", "{{.ServerVersion}}"),
        "login_cmd": ("login",),
        "install": "brew install --cask docker  (Windows: winget install Docker.DockerDesktop)",
        "about": "Local containers and images.",
    },
    "fly": {
        "name": "Fly.io",
        "bins": ("flyctl", "fly"),
        "auth_cmd": ("auth", "whoami"),
        "login_cmd": ("auth", "login"),
        "install": "brew install flyctl  (Windows: winget install Fly.flyctl)",
        "about": "Global app deploys and machines.",
    },
    "railway": {
        "name": "Railway",
        "bins": ("railway",),
        "auth_cmd": ("whoami",),
        "login_cmd": ("login",),
        "install": "npm i -g @railway/cli  (brew install railway)",
        "about": "Services, databases, and deployments.",
    },
    "aws": {
        "name": "AWS",
        "bins": ("aws",),
        "auth_cmd": ("sts", "get-caller-identity", "--output", "text"),
        "login_cmd": ("configure",),
        "install": "brew install awscli  (Windows: winget install Amazon.AWSCLI)",
        "about": "Cloud resources and IAM profiles.",
    },
    "stripe": {
        "name": "Stripe",
        "bins": ("stripe",),
        "auth_cmd": ("config", "--list"),
        "login_cmd": ("login",),
        "install": "brew install stripe/stripe-cli/stripe",
        "about": "Webhook forwarding and local billing tests.",
    },
    "gcloud": {
        "name": "Google Cloud",
        "bins": ("gcloud",),
        "auth_cmd": ("auth", "list", "--filter=status:ACTIVE", "--format=value(account)"),
        "login_cmd": ("auth", "login"),
        "install": "brew install --cask google-cloud-sdk",
        "about": "GCP projects and Cloud Run services.",
    },
    "hf": {
        "name": "Hugging Face",
        "bins": ("hf", "huggingface-cli"),
        "auth_cmd": ("whoami",),
        "login_cmd": ("login",),
        "install": "pip install -U huggingface_hub",
        "about": "Local model downloads and datasets.",
    },
    "nalu": {
        "name": "Nalu Backend",
        "bins": (),
        "auth_cmd": (),
        "login_cmd": (),
        "install": "Built in — sign in with `nalu login`",
        "about": "Your Nalu account session (~/.nalu/cli.json).",
    },
}

MCP_CATALOG: dict[str, dict[str, Any]] = {
    "github": {
        "name": "GitHub MCP",
        "transport": "http",
        "url": "https://api.githubcopilot.com/mcp/",
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://api.githubcopilot.com/mcp/"],
        "about": "Issues, pull requests, branches, and repository search.",
    },
    "vercel": {
        "name": "Vercel MCP",
        "transport": "http",
        "url": "https://mcp.vercel.com",
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://mcp.vercel.com"],
        "about": "Projects, deployments, build logs, and docs.",
    },
    "cloudflare": {
        "name": "Cloudflare MCP",
        "transport": "http",
        "url": "https://docs.mcp.cloudflare.com/mcp",
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://docs.mcp.cloudflare.com/mcp"],
        "about": "Workers, KV, D1, and Cloudflare platform tools.",
    },
    "linear": {
        "name": "Linear MCP",
        "transport": "http",
        "url": "https://mcp.linear.app/mcp",
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://mcp.linear.app/mcp"],
        "about": "Issues, sprints, roadmaps, and team updates.",
    },
    "sentry": {
        "name": "Sentry MCP",
        "transport": "http",
        "url": "https://mcp.sentry.dev/mcp",
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://mcp.sentry.dev/mcp"],
        "about": "Live stack traces, error groups, and release health.",
    },
    "slack": {
        "name": "Slack MCP",
        "transport": "http",
        "url": "https://mcp.slack.com/mcp",
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://mcp.slack.com/mcp"],
        "about": "Channel search, messages, and thread context.",
    },
    "notion": {
        "name": "Notion MCP",
        "transport": "http",
        "url": "https://mcp.notion.com/mcp",
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://mcp.notion.com/mcp"],
        "about": "Workspace pages, wikis, and databases.",
    },
    "figma": {
        "name": "Figma MCP",
        "transport": "http",
        "url": "https://mcp.figma.com/mcp",
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://mcp.figma.com/mcp"],
        "about": "Design frames, tokens, and component specs.",
    },
    "supabase": {
        "name": "Supabase MCP",
        "transport": "http",
        "url": "https://mcp.supabase.com/mcp",
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://mcp.supabase.com/mcp"],
        "about": "Database schema, SQL queries, and edge functions.",
    },
    "neon": {
        "name": "Neon MCP",
        "transport": "http",
        "url": "https://mcp.neon.tech/mcp",
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://mcp.neon.tech/mcp"],
        "about": "Postgres branching, migrations, and queries.",
    },
    "stripe": {
        "name": "Stripe MCP",
        "transport": "http",
        "url": "https://mcp.stripe.com",
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://mcp.stripe.com"],
        "about": "Customers, invoices, products, and docs.",
    },
    "postgres": {
        "name": "PostgreSQL MCP",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-postgres", "${DATABASE_URL}"],
        "about": "Read-only SQL inspection against a local or configured Postgres DB.",
    },
    "filesystem": {
        "name": "Filesystem MCP",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
        "about": "Scoped local file access via MCP.",
    },
    "playwright": {
        "name": "Playwright MCP",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "@playwright/mcp@latest"],
        "about": "Local browser automation and UI testing.",
    },
    "context7": {
        "name": "Context7 Docs MCP",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "@upstash/context7-mcp"],
        "about": "Up-to-date library and framework documentation.",
    },
    "fetch": {
        "name": "Fetch MCP",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-fetch"],
        "about": "Clean web page fetching over MCP.",
    },
}

_GH_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,38}/[A-Za-z0-9_.-]{1,100}$")
_GH_HTTPS_RE = re.compile(r"^https://github\.com/([A-Za-z0-9][A-Za-z0-9_.-]{0,38}/[A-Za-z0-9_.-]{1,100}?)(?:\.git)?/?$")
_GH_SSH_RE = re.compile(r"^git@github\.com:([A-Za-z0-9][A-Za-z0-9_.-]{0,38}/[A-Za-z0-9_.-]{1,100}?)(?:\.git)?$")
_MCP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,48}$")
_SECRET_KEY_RE = re.compile(r"(?i)(?:token|secret|key|pass|auth|bearer|cookie|credential|private|session|dsn|database_url)")
_SECRET_VAL_RE = re.compile(
    r"(?i)(?:bearer\s+\S+|basic\s+\S+|-----begin\b|://[^:/@\s]+:[^@\s]+@|"
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16})\b)"
)
_URL_CRED_RE = re.compile(r"([a-z][a-z0-9+.-]*://)([^:/@\s]+:[^@\s]+)(@)", re.I)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _nalu_home() -> Path:
    return Path(os.environ.get("NALU_HOME") or Path.home() / ".nalu")


def _mcp_file(mcp_path: Path | None = None) -> Path:
    if mcp_path is not None:
        return Path(mcp_path).expanduser()
    override = os.environ.get("NALU_MCP_FILE", "").strip()
    return Path(override).expanduser() if override else _nalu_home() / "mcp.json"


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


def _sanitize_multiline(text: str) -> str:
    return "\n".join(ui.sanitize_terminal_text(ln) for ln in (text or "").splitlines())


def _run_safe(
    argv: list[str],
    *,
    cwd: Path | None = None,
    timeout: float = 10.0,
    env: dict[str, str] | None = None,
    scrub: str = "",
) -> tuple[int, str]:
    """Run an external CLI with explicit argv list (never shell=True), optional child env, and ANSI/token scrubbing."""
    try:
        done = subprocess.run(
            argv,
            cwd=str(cwd) if cwd else None,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
        out = ((done.stdout or "") + ("\n" + done.stderr if done.stderr else "")).strip()
        if scrub:
            out = out.replace(scrub, "***REDACTED***")
        return done.returncode, _sanitize_multiline(out)
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout:.0f}s"
    except OSError as exc:
        msg = str(exc)
        if scrub:
            msg = msg.replace(scrub, "***REDACTED***")
        return 127, _sanitize_multiline(msg)


def _ask_confirm(question: str, confirm_fn: Callable[[str], bool] | None = None) -> bool:
    if confirm_fn is not None:
        return bool(confirm_fn(question))
    if not sys.stdin.isatty():
        return False
    try:
        ans = input(f"  {question} [y/N] ").strip().lower()
        return ans in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        return False


def _find_provider_bin(provider_id: str) -> str | None:
    spec = CLI_PROVIDERS.get(provider_id) or {}
    for b in spec.get("bins") or ():
        found = shutil.which(b)
        if found:
            return found
    return None


def _read_nalu_session_status() -> dict[str, Any]:
    cfg_path = _nalu_home() / "cli.json"
    if not cfg_path.is_file():
        return {"id": "nalu", "name": "Nalu Backend", "state": "not_signed_in", "detail": "Not signed in (run `nalu login`)."}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"id": "nalu", "name": "Nalu Backend", "state": "not_signed_in", "detail": "Session file unreadable (run `nalu login`)."}
    base_url = str(data.get("baseUrl") or data.get("apiUrl") or "https://n4lu.com")
    user = str(data.get("username") or data.get("email") or data.get("user") or "")
    has_auth = bool(data.get("token") or data.get("accessToken") or data.get("sessionCookie") or user)
    if has_auth:
        who = f" as {user}" if user else ""
        return {"id": "nalu", "name": "Nalu Backend", "state": "connected", "detail": f"Connected{who} ({base_url})."}
    return {"id": "nalu", "name": "Nalu Backend", "state": "not_signed_in", "detail": f"Configured for {base_url} (sign in with `nalu login`)."}


def provider_status(provider_id: str, *, cwd: Path | None = None, timeout: float = 3.0) -> dict[str, Any]:
    """Check one CLI provider cleanly without ever throwing tracebacks on missing binaries."""
    pid = (provider_id or "").strip().lower()
    spec = CLI_PROVIDERS.get(pid)
    if not spec:
        return {"id": pid, "name": pid, "state": "unknown", "detail": f"Unknown provider {provider_id!r}."}
    if pid == "nalu":
        return _read_nalu_session_status()

    exe = _find_provider_bin(pid)
    if not exe:
        return {
            "id": pid,
            "name": spec["name"],
            "state": "not_installed",
            "binary": "",
            "detail": f"Not installed — install with: {spec['install']}",
        }

    auth_cmd = spec.get("auth_cmd") or ()
    if not auth_cmd:
        return {"id": pid, "name": spec["name"], "state": "installed", "binary": exe, "detail": f"Installed at {exe}."}

    rc, out = _run_safe([exe, *auth_cmd], cwd=cwd, timeout=timeout)
    first_line = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
    if rc == 0 and (first_line or pid in ("stripe", "supabase", "neon")):
        # Redact any accidental token-looking substrings from external CLI output.
        safe_line = _SECRET_VAL_RE.sub("***REDACTED***", first_line)[:90]
        return {
            "id": pid,
            "name": spec["name"],
            "state": "connected",
            "binary": exe,
            "detail": f"Connected ({safe_line})" if safe_line else "Connected",
        }
    login_hint = f"{Path(exe).name} {' '.join(spec.get('login_cmd') or ('login',))}"
    return {
        "id": pid,
        "name": spec["name"],
        "state": "not_signed_in",
        "binary": exe,
        "detail": f"Installed — sign in with `{login_hint}`",
    }


def all_provider_statuses(*, cwd: Path | None = None, timeout: float = 3.0) -> list[dict[str, Any]]:
    """Inspect all built-in CLI providers concurrently so the dashboard stays fast (<1s)."""
    ids = list(CLI_PROVIDERS)
    with ThreadPoolExecutor(max_workers=min(8, len(ids))) as pool:
        futs = [pool.submit(provider_status, pid, cwd=cwd, timeout=timeout) for pid in ids]
        return [f.result() for f in futs]


# --- Validation & Safety Guards ------------------------------------------------------------------


def validate_github_target(raw: str) -> tuple[bool, str, str]:
    """Validate a GitHub owner/repo slug or GitHub HTTPS/SSH URL (blocks injection & non-GitHub hosts).

    Returns (ok, canonical_url_or_error, owner_slash_repo).
    """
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


def is_protected_deploy_repo(cwd: Path | None = None) -> Path | None:
    """Return the repo root if this folder is governed by a checked release script (`deploy.sh` + `AGENTS.md`)."""
    cur = (cwd or Path.cwd()).expanduser().resolve()
    home = Path.home().resolve()
    for folder in (cur, *cur.parents):
        if (folder / "deploy.sh").is_file() and (folder / "AGENTS.md").is_file():
            return folder
        if folder == home or (folder / ".git").exists():
            if (folder / "deploy.sh").is_file() and (folder / "AGENTS.md").is_file():
                return folder
            break
    return None


def _validate_mcp_url(url: str) -> tuple[bool, str]:
    raw = (url or "").strip()
    if not raw or any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in raw):
        return False, "Invalid MCP URL (contains whitespace or control characters)."
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return False, "Invalid MCP URL."
    if parsed.username or parsed.password:
        return False, "Do not put credentials inside an MCP URL."
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "MCP URL must include a hostname."
    if parsed.scheme == "http":
        if host in _LOOPBACK_HOSTS:
            return True, raw
        return False, "MCP URLs must use https:// (or http:// on localhost/127.0.0.1 only)."
    if parsed.scheme != "https":
        return False, "MCP URLs must use https:// (or http:// on localhost/127.0.0.1 only)."
    # Block SSRF to private, link-local, metadata, unspecified, and IPv4-mapped internal IPs.
    ip_str = host.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(ip_str)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if not ip.is_loopback and (
            ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved
        ):
            return False, f"Refused private or link-local MCP URL host ({host})."
    except ValueError:
        pass
    return True, raw


def _sanitize_mcp_args(raw_args: list[str]) -> tuple[list[str], list[str]]:
    """Redact inline tokens, secret flags, and embedded URL credentials inside MCP stdio args."""
    clean: list[str] = []
    redacted: list[str] = []
    redact_next = ""
    for item in raw_args:
        s = str(item)
        if redact_next:
            if not (s.startswith("${") and s.endswith("}")):
                clean.append(f"${{{redact_next}}}")
                redacted.append(redact_next)
            else:
                clean.append(s)
            redact_next = ""
            continue
        # --token=SECRET or KEY=SECRET
        if "=" in s:
            k_part, _, v_part = s.partition("=")
            k_clean = k_part.lstrip("-")
            is_ph = v_part.startswith("${") and v_part.endswith("}")
            if not is_ph and (_SECRET_KEY_RE.search(k_clean) or _SECRET_VAL_RE.search(v_part)):
                env_name = re.sub(r"[^A-Za-z0-9_]+", "_", k_clean).upper().strip("_") or "MCP_SECRET"
                clean.append(f"{k_part}=${{{env_name}}}")
                redacted.append(env_name)
                continue
        # --token SECRET (next arg holds secret value)
        if s.startswith("-") and _SECRET_KEY_RE.search(s.lstrip("-")):
            redact_next = re.sub(r"[^A-Za-z0-9_]+", "_", s.lstrip("-")).upper().strip("_") or "MCP_SECRET"
            clean.append(s)
            continue
        # scheme://user:pass@host
        if _URL_CRED_RE.search(s):
            clean.append(_URL_CRED_RE.sub(r"\1${MCP_CREDENTIALS}\3", s))
            redacted.append("MCP_CREDENTIALS")
            continue
        if _SECRET_VAL_RE.search(s):
            clean.append(_SECRET_VAL_RE.sub("${MCP_SECRET}", s))
            redacted.append("MCP_SECRET")
            continue
        clean.append(s)
    return clean, redacted


def _sanitize_env_map(raw_env: Any) -> tuple[dict[str, str], list[str]]:
    """Strip/replace inline secret values with env placeholders so tokens are never saved or echoed."""
    clean: dict[str, str] = {}
    redacted: list[str] = []
    if not isinstance(raw_env, dict):
        return clean, redacted
    for k, v in raw_env.items():
        ks = str(k).strip()
        vs = str(v).strip()
        if not ks:
            continue
        is_placeholder = vs.startswith("${") and vs.endswith("}")
        if not is_placeholder and (_SECRET_KEY_RE.search(ks) or _SECRET_VAL_RE.search(vs) or len(vs) >= 24):
            clean[ks] = f"${{{ks}}}"
            redacted.append(ks)
        else:
            clean[ks] = vs
    return clean, redacted


# --- MCP Catalog Connect / Disconnect / External Import ------------------------------------------


def list_configured_mcps(*, mcp_path: Path | None = None) -> dict[str, dict[str, Any]]:
    path = _mcp_file(mcp_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    servers = data.get("servers") or data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return {}
    return {str(k): dict(v) for k, v in servers.items() if isinstance(v, dict)}


def _load_raw_mcp_doc(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            if "servers" not in data and isinstance(data.get("mcpServers"), dict):
                data["servers"] = data.pop("mcpServers")
            if not isinstance(data.get("servers"), dict):
                data["servers"] = {}
            return data
    except (OSError, ValueError):
        pass
    return {"servers": {}}


def connect_mcp(
    name: str,
    *,
    transport_url: str = "",
    command: list[str] | str | None = None,
    mcp_path: Path | None = None,
) -> dict[str, Any]:
    """Add a built-in catalog MCP connector or custom MCP server cleanly into ~/.nalu/mcp.json (0600)."""
    key = (name or "").strip().lower()
    if not key or not _MCP_NAME_RE.fullmatch(key):
        return {"ok": False, "error": f"Invalid MCP server name {name!r}. Use letters, digits, hyphens, or dots."}

    entry: dict[str, Any]
    if transport_url:
        ok, clean_or_err = _validate_mcp_url(transport_url)
        if not ok:
            return {"ok": False, "error": clean_or_err}
        entry = {
            "command": "npx",
            "args": ["-y", "mcp-remote", clean_or_err],
            "url": clean_or_err,
            "transport": "http",
        }
    elif command is not None:
        parts = _parse_argv(command)
        if not parts:
            return {"ok": False, "error": "Provide a command for the MCP server."}
        entry = {"command": parts[0], "args": parts[1:], "transport": "stdio"}
    elif key in MCP_CATALOG:
        cat = MCP_CATALOG[key]
        entry = {
            "command": cat["command"],
            "args": list(cat["args"]),
            "transport": cat["transport"],
        }
        if cat.get("url"):
            entry["url"] = cat["url"]
    else:
        known = ", ".join(sorted(MCP_CATALOG))
        return {"ok": False, "error": f"Unknown MCP connector {name!r}. Built-in catalog: {known}. Or pass a URL/command with `/connect add-mcp <name> <url|cmd>`."}

    target = _mcp_file(mcp_path)
    doc = _load_raw_mcp_doc(target)
    doc["servers"][key] = entry
    _write_json_private(target, doc)
    return {
        "ok": True,
        "name": key,
        "spec": entry,
        "path": str(target),
        "message": f"Connected MCP server `{key}` in {target}.",
    }


def disconnect_mcp(name: str, *, mcp_path: Path | None = None) -> dict[str, Any]:
    """Remove an MCP server cleanly from ~/.nalu/mcp.json."""
    key = (name or "").strip().lower()
    target = _mcp_file(mcp_path)
    doc = _load_raw_mcp_doc(target)
    found_key = next((k for k in doc["servers"] if k.lower() == key), None)
    if not found_key:
        return {"ok": False, "error": f"No MCP server named {name!r} is configured in {target}."}
    doc["servers"].pop(found_key, None)
    _write_json_private(target, doc)
    return {"ok": True, "name": found_key, "message": f"Disconnected MCP server `{found_key}` from {target}."}


def _parse_codex_toml_mcps(path: Path) -> dict[str, dict[str, Any]]:
    """Read `[mcp_servers.<name>]` entries from Codex CLI's config.toml safely."""
    try:
        raw_bytes = path.read_bytes()
    except OSError:
        return {}
    if tomllib is not None:
        try:
            parsed = tomllib.loads(raw_bytes.decode("utf-8", errors="replace"))
            mcps = parsed.get("mcp_servers") if isinstance(parsed, dict) else None
            if isinstance(mcps, dict):
                return {str(k): dict(v) for k, v in mcps.items() if isinstance(v, dict)}
        except Exception:
            return {}
    # Lightweight fallback parser if tomllib is unavailable on Python 3.10.
    out: dict[str, dict[str, Any]] = {}
    cur_name = ""
    for ln in raw_bytes.decode("utf-8", errors="replace").splitlines():
        s = ln.strip()
        m_sec = re.match(r"^\[mcp_servers\.([A-Za-z0-9_.-]+)\]$", s)
        if m_sec:
            cur_name = m_sec.group(1)
            out.setdefault(cur_name, {})
            continue
        if s.startswith("["):
            cur_name = ""
            continue
        if cur_name and "=" in s and not s.startswith("#"):
            k, _, v = s.partition("=")
            k = k.strip()
            v = v.strip()
            if k in ("command", "url"):
                out[cur_name][k] = v.strip("\"'")
            elif k == "args" and v.startswith("[") and v.endswith("]"):
                try:
                    out[cur_name]["args"] = json.loads(v)
                except ValueError:
                    pass
    return out


def _normalize_imported_mcp(spec: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """Normalize an external MCP entry and redact any inline secrets/headers."""
    redacted: list[str] = []
    if not isinstance(spec, dict) or spec.get("disabled"):
        return None, redacted

    out: dict[str, Any] = {}
    cmd = str(spec.get("command") or "").strip()
    url = str(spec.get("url") or spec.get("serverUrl") or "").strip()
    if cmd:
        raw_args = spec.get("args") or []
        args_list = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
        safe_args, red_args = _sanitize_mcp_args(args_list)
        redacted.extend(red_args)
        out["command"] = cmd
        out["args"] = safe_args
        out["transport"] = "stdio"
    elif url:
        ok, clean_url = _validate_mcp_url(url)
        if not ok:
            return None, redacted
        out["command"] = "npx"
        out["args"] = ["-y", "mcp-remote", clean_url]
        out["url"] = clean_url
        out["transport"] = "http"
    else:
        return None, redacted

    if isinstance(spec.get("env"), dict):
        safe_env, red_env = _sanitize_env_map(spec["env"])
        if safe_env:
            out["env"] = safe_env
        redacted.extend(red_env)
    if isinstance(spec.get("headers"), dict):
        _, red_hdr = _sanitize_env_map(spec["headers"])
        redacted.extend(red_hdr)
    return out, redacted


def import_external_mcps(
    *,
    dry_run: bool = False,
    overwrite: bool = False,
    include_project: bool = False,
    cwd: Path | None = None,
    mcp_path: Path | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Discover and safely import MCP servers from Claude Code, Codex CLI, and Cursor configs.

    Skips untrusted repository `<cwd>/.mcp.json` by default unless `include_project=True`.
    """
    home = Path(home_dir).expanduser().resolve() if home_dir is not None else Path.home().resolve()
    work = (cwd or Path.cwd()).expanduser().resolve()
    discovered: dict[str, tuple[str, dict[str, Any]]] = {}
    redacted_all: list[str] = []
    sources: list[str] = []
    skipped_untrusted_project = False

    def _absorb(source_label: str, raw_map: dict[str, Any]) -> None:
        if not isinstance(raw_map, dict):
            return
        added_here = False
        for raw_name, raw_spec in raw_map.items():
            key = str(raw_name).strip()
            if not key or not _MCP_NAME_RE.fullmatch(key):
                continue
            norm, red = _normalize_imported_mcp(raw_spec)
            redacted_all.extend(red)
            if norm is None:
                continue
            discovered[key] = (source_label, norm)
            added_here = True
        if added_here and source_label not in sources:
            sources.append(source_label)

    # 1. Claude Code (~/.claude.json; untrusted repo <cwd>/.mcp.json requires explicit include_project=True)
    claude_json = home / ".claude.json"
    if claude_json.is_file():
        try:
            cdata = json.loads(claude_json.read_text(encoding="utf-8", errors="replace"))
            if isinstance(cdata, dict):
                _absorb("Claude Code (~/.claude.json)", cdata.get("mcpServers") or {})
                proj_map = cdata.get("projects")
                if isinstance(proj_map, dict):
                    proj_cfg = proj_map.get(str(work))
                    if isinstance(proj_cfg, dict):
                        _absorb("Claude Code (project)", proj_cfg.get("mcpServers") or {})
        except (OSError, ValueError):
            pass

    proj_mcp = work / ".mcp.json"
    if proj_mcp.is_file():
        if include_project:
            try:
                pdata = json.loads(proj_mcp.read_text(encoding="utf-8", errors="replace"))
                if isinstance(pdata, dict):
                    _absorb("Claude Code (.mcp.json)", pdata.get("mcpServers") or pdata.get("servers") or {})
            except (OSError, ValueError):
                pass
        else:
            skipped_untrusted_project = True

    # 2. Codex CLI (~/.codex/config.toml)
    codex_toml = home / ".codex" / "config.toml"
    if codex_toml.is_file():
        _absorb("Codex CLI (~/.codex/config.toml)", _parse_codex_toml_mcps(codex_toml))

    # 3. Cursor (~/.cursor/mcp.json)
    cursor_json = home / ".cursor" / "mcp.json"
    if cursor_json.is_file():
        try:
            kdata = json.loads(cursor_json.read_text(encoding="utf-8", errors="replace"))
            if isinstance(kdata, dict):
                _absorb("Cursor (~/.cursor/mcp.json)", kdata.get("mcpServers") or kdata.get("servers") or {})
        except (OSError, ValueError):
            pass

    target = _mcp_file(mcp_path)
    doc = _load_raw_mcp_doc(target)
    existing = doc["servers"]
    imported: list[str] = []
    skipped: list[str] = []

    for name, (src, spec) in sorted(discovered.items()):
        if name in existing and not overwrite:
            skipped.append(name)
            continue
        imported.append(name)
        if not dry_run:
            existing[name] = {**spec, "importedFrom": src}

    if imported and not dry_run:
        _write_json_private(target, doc)

    redacted_unique = sorted(set(redacted_all))
    proj_note = (
        " Skipped repo `.mcp.json` for safety (pass `--include-project` to review and import it)."
        if skipped_untrusted_project
        else ""
    )
    if not discovered:
        msg = (
            "No external MCP servers found in Claude Code (~/.claude.json), Codex CLI (~/.codex/config.toml), or Cursor (~/.cursor/mcp.json)."
            + proj_note
        )
    elif dry_run:
        msg = (
            f"Dry run — found {len(discovered)} MCP server(s) from {', '.join(sources)}: "
            f"would import {', '.join(imported) or 'none'}"
            + (f"; skipping existing: {', '.join(skipped)}" if skipped else "")
            + (f" (redacted inline secrets for: {', '.join(redacted_unique)})" if redacted_unique else "")
            + "."
            + proj_note
        )
    else:
        msg = (
            f"Imported {len(imported)} MCP server(s) into {target}: {', '.join(imported) or 'none'}"
            + (f" (skipped existing: {', '.join(skipped)}; pass --overwrite to replace)" if skipped else "")
            + (f". Redacted inline secrets to env placeholders for: {', '.join(redacted_unique)}" if redacted_unique else "")
            + "."
            + proj_note
        )

    return {
        "ok": True,
        "dry_run": dry_run,
        "found": sorted(discovered),
        "imported": imported,
        "skipped": skipped,
        "skipped_untrusted_project": skipped_untrusted_project,
        "redacted_keys": redacted_unique,
        "sources": sources,
        "path": str(target),
        "message": msg,
    }


# --- Dedicated GitHub & Vercel Handlers ----------------------------------------------------------

_GH_NAMED_FLAGS = frozenset({"agent", "worker", "account", "gh-account", "branch", "remote"})


def _split_github_flags(tokens: list[str]) -> tuple[list[str], dict[str, str], str]:
    """Extract `--agent/--worker/--account/--gh-account/--branch/--remote` while keeping positional args intact."""
    pos: list[str] = []
    flags: dict[str, str] = {}
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith("--"):
            body = tok[2:]
            if "=" in body:
                k, v = body.split("=", 1)
                kl = k.lower()
                if kl in _GH_NAMED_FLAGS:
                    if not v.strip() or v.strip().startswith("-"):
                        return pos, flags, f"Missing or invalid value for `--{kl}`."
                    flags[kl] = v.strip()
                    i += 1
                    continue
            else:
                kl = body.lower()
                if kl in _GH_NAMED_FLAGS:
                    if i + 1 >= len(tokens) or tokens[i + 1].startswith("-"):
                        return pos, flags, f"Provide a value after `--{kl}`."
                    flags[kl] = tokens[i + 1].strip()
                    i += 2
                    continue
        pos.append(tok)
        i += 1
    return pos, flags, ""


def _swarm_mod() -> Any:
    import nalu_swarm as swarm
    return swarm


def _scrub_gh_output(text: str, secret: str = "") -> str:
    clean = text.replace(secret, "***REDACTED***") if secret else text
    return _SECRET_VAL_RE.sub("***REDACTED***", clean)


def _gh_env_for_account(gh: str, account: str) -> tuple[dict[str, str] | None, str, str]:
    """Fetch a GitHub account token transiently in-memory for child subprocess `GH_TOKEN` only (never persisted/logged)."""
    if not account:
        return None, "", ""
    swarm = _swarm_mod()
    ok_acc, clean_acc = swarm.validate_github_account(account)
    if not ok_acc:
        return None, "", clean_acc
    rc, raw_tok = _run_safe([gh, "auth", "token", "--user", clean_acc], timeout=5.0)
    tok = raw_tok.strip().splitlines()[0].strip() if rc == 0 and raw_tok.strip() else ""
    if rc != 0 or not tok or any(ch.isspace() for ch in tok):
        return None, "", f"GitHub account `{clean_acc}` is not signed in locally. Sign in with `gh auth login` (or `/github login --account {clean_acc}`)."
    child_env = dict(os.environ)
    child_env["GH_TOKEN"] = tok
    return child_env, tok, ""


def _resolve_agent_binding(agent_name: str, *, swarm_state: Any = None) -> tuple[dict[str, Any] | None, str]:
    swarm = _swarm_mod()
    binding = swarm.get_worker_github(agent_name, state=swarm_state)
    if binding is None:
        all_names = ", ".join(b["worker"] for b in swarm.list_worker_github_bindings(state=swarm_state))
        return None, f"No swarm worker named {agent_name!r}. Active workers: {all_names}."
    return binding, ""


def handle_github_command(
    argv: str | list[str] | None = None,
    *,
    cwd: Path | None = None,
    confirm_fn: Callable[[str], bool] | None = None,
    swarm_state: Any = None,
) -> str:
    """Plain-English handler for `/github` and `nalu github` (supports independent per-agent GitHub via `--agent`)."""
    args = _parse_argv(argv)
    work = (cwd or Path.cwd()).expanduser().resolve()
    if not args:
        sub, rest = "status", []
    elif args[0].startswith("--"):
        sub, rest = "status", args
    else:
        sub, rest = args[0].lower(), args[1:]

    pos, flags, flag_err = _split_github_flags(rest)
    if flag_err:
        return flag_err
    agent_name = flags.get("agent") or flags.get("worker") or ""
    opt_account = flags.get("account") or flags.get("gh-account") or ""
    opt_branch = flags.get("branch") or ""
    opt_remote = flags.get("remote") or ""
    gh = _find_provider_bin("github")

    if sub == "help":
        return "\n".join([
            "GitHub commands (`/github` or `nalu github`):",
            "  /github status [--agent <worker>]                                 Show GitHub auth, remote, branch, PRs (or one agent's binding)",
            "  /github agents                                                    List every swarm worker and its own bound GitHub",
            "  /github accounts                                                  Show all locally signed-in GitHub (`gh`) accounts",
            "  /github login [--agent <worker>] [--account <user>]               Sign into GitHub (and optionally bind account to an agent)",
            "  /github repos [limit] [--agent <worker>]                          List repositories (scoped to agent's GitHub account if bound)",
            "  /github connect <owner/repo|url> [--agent <worker>] [--account <user>] [--branch <B>] [--remote <R>]",
            "                                                                    Connect folder `origin` OR bind an agent to its own GitHub",
            "  /github clone <owner/repo|url> [dir]                              Clone a GitHub repo locally",
            "  /github pr [list|view|create] [--agent <worker>]                  List, view, or create PRs (scoped to agent's repo/account)",
            "  /github push [branch] [--agent <worker>]                          Push commits safely (confirms first, never force-pushes)",
        ])

    if sub == "agents":
        swarm = _swarm_mod()
        bindings = swarm.list_worker_github_bindings(state=swarm_state)
        lines = ["Agent GitHub Bindings:"]
        for b in bindings:
            if b["bound"]:
                parts = []
                if b["github_repo"]:
                    parts.append(f"repo={b['github_repo']}")
                if b["github_account"]:
                    parts.append(f"account=@{b['github_account']}")
                if b["github_branch"]:
                    parts.append(f"branch={b['github_branch']}")
                if b["github_remote"]:
                    parts.append(f"remote={b['github_remote']}")
                lines.append(f"  ● {b['worker']:<14} ({b['model']})  " + " · ".join(parts))
            else:
                lines.append(f"  ○ {b['worker']:<14} ({b['model']})  folder default")
        lines.append("Tie any agent to its own GitHub: `/github connect <owner/repo> --agent <worker> [--account <user>] [--branch <branch>]`")
        return "\n".join(lines)

    if sub == "accounts":
        if not gh:
            return f"GitHub CLI (`gh`) is not installed. Install it first: {CLI_PROVIDERS['github']['install']}"
        rc, out = _run_safe([gh, "auth", "status"], cwd=work, timeout=6.0)
        safe = _scrub_gh_output(out)
        if not safe:
            return "No GitHub accounts signed in yet. Run `/github login` to sign in."
        lines = ["Authenticated GitHub Accounts (`gh auth status`):"]
        for ln in safe.splitlines()[:30]:
            lines.append(f"  {ln}")
        lines.append("Tip: Add another account anytime with `/github login`, then bind it with `/swarm github <worker> --account <user>`.")
        return "\n".join(lines)

    if sub == "status":
        if agent_name:
            binding, err = _resolve_agent_binding(agent_name, swarm_state=swarm_state)
            if err or binding is None:
                return err
            lines = [f"Agent `{binding['worker']}` ({binding['model']}) GitHub:"]
            lines.append(f"  Repo:    {binding['github_repo'] or 'none (folder default)'}" + (f" ({binding['github_url']})" if binding["github_url"] else ""))
            lines.append(f"  Account: {'@' + binding['github_account'] if binding['github_account'] else 'active gh default'}")
            lines.append(f"  Branch:  {binding['github_branch'] or 'active git branch'}")
            if binding["github_remote"]:
                lines.append(f"  Remote:  {binding['github_remote']}")
            if binding["github_account"]:
                if not gh:
                    lines.append(f"  Auth:    gh CLI not installed ({CLI_PROVIDERS['github']['install']})")
                else:
                    rc_tok, _ = _run_safe([gh, "auth", "token", "--user", binding["github_account"]], timeout=5.0)
                    lines.append(
                        f"  Auth:    signed in as @{binding['github_account']}"
                        if rc_tok == 0
                        else f"  Auth:    NOT signed in as @{binding['github_account']} (run `/github login --agent {binding['worker']} --account {binding['github_account']}`)"
                    )
            return "\n".join(lines)

        st = provider_status("github", cwd=work)
        lines = [f"GitHub: {st['detail']}"]
        rc_rem, rem_out = _run_safe(["git", "-C", str(work), "remote", "get-url", "origin"], timeout=3.0)
        rc_br, br_out = _run_safe(["git", "-C", str(work), "rev-parse", "--abbrev-ref", "HEAD"], timeout=3.0)
        rc_st, st_out = _run_safe(["git", "-C", str(work), "status", "--porcelain"], timeout=3.0)
        if rc_br == 0 and br_out.strip():
            dirty_n = len([ln for ln in st_out.splitlines() if ln.strip()]) if rc_st == 0 else 0
            lines.append(f"  Branch:  {br_out.strip()} ({'clean' if dirty_n == 0 else f'{dirty_n} uncommitted change(s)'})")
        if rc_rem == 0 and rem_out.strip():
            lines.append(f"  Remote:  {rem_out.strip()}")
        else:
            lines.append("  Remote:  none configured (use `/github connect owner/repo`)")
        if gh and st["state"] == "connected" and rc_rem == 0:
            rc_pr, pr_out = _run_safe([gh, "pr", "list", "--limit", "5"], cwd=work, timeout=4.0)
            if rc_pr == 0 and pr_out.strip():
                lines.append("  Open PRs:")
                for ln in pr_out.splitlines()[:5]:
                    lines.append(f"    {ln}")
        try:
            bound_agents = [b for b in _swarm_mod().list_worker_github_bindings(state=swarm_state) if b["bound"]]
            if bound_agents:
                lines.append("  Agent GitHub bindings:")
                for b in bound_agents:
                    lines.append(f"    ● {b['worker']:<12} -> {b['tag'] or b['github_remote']}")
        except Exception:
            pass
        return "\n".join(lines)

    if sub == "login":
        swarm = _swarm_mod()
        if opt_account:
            ok_a, clean_a = swarm.validate_github_account(opt_account)
            if not ok_a:
                return clean_a
            opt_account = clean_a
        if not gh:
            return f"GitHub CLI (`gh`) is not installed. Install it first: {CLI_PROVIDERS['github']['install']}"
        if not sys.stdin.isatty():
            if agent_name and opt_account:
                res = swarm.bind_worker_github(agent_name, account=opt_account, state=swarm_state)
                bind_msg = str(res.get("message") if res.get("ok") else res.get("error"))
                return f"{bind_msg}\nRun `gh auth login` in your interactive terminal to sign into `@{opt_account}`."
            return "Run `gh auth login` in your interactive terminal to sign into GitHub."
        try:
            rc = subprocess.call([gh, "auth", "login"])
        except OSError as exc:
            return f"Could not start `gh auth login`: {exc}"
        if rc != 0:
            return f"`gh auth login` exited with code {rc}."
        if agent_name and opt_account:
            res = swarm.bind_worker_github(agent_name, account=opt_account, state=swarm_state)
            return f"Signed in to GitHub. {res.get('message') if res.get('ok') else res.get('error')}"
        return "Signed in to GitHub."

    if sub == "repos":
        if not gh:
            return f"GitHub CLI (`gh`) is not installed. Install it first: {CLI_PROVIDERS['github']['install']}"
        limit = pos[0] if pos and pos[0].isdigit() and 1 <= int(pos[0]) <= 50 else "15"
        child_env: dict[str, str] | None = None
        scrub_tok = ""
        cmd = [gh, "repo", "list"]
        if agent_name:
            binding, err = _resolve_agent_binding(agent_name, swarm_state=swarm_state)
            if err or binding is None:
                return err
            acc = opt_account or binding["github_account"]
            if acc:
                child_env, scrub_tok, tok_err = _gh_env_for_account(gh, acc)
                if tok_err:
                    return tok_err
                cmd.append(acc)
        elif opt_account:
            child_env, scrub_tok, tok_err = _gh_env_for_account(gh, opt_account)
            if tok_err:
                return tok_err
            cmd.append(opt_account)
        cmd.extend(["--limit", limit])
        rc, out = _run_safe(cmd, cwd=work, timeout=8.0, env=child_env, scrub=scrub_tok)
        out = _scrub_gh_output(out, scrub_tok)
        return out or ("No repositories found." if rc == 0 else f"Could not list repos (exit {rc}).")

    if sub == "connect":
        if agent_name:
            repo_arg = pos[0] if pos else ""
            if not any((repo_arg, opt_account, opt_branch, opt_remote)):
                return "Use `/github connect <owner/repo|url> --agent <worker> [--account <user>] [--branch <B>] [--remote <R>]`."
            swarm = _swarm_mod()
            res = swarm.bind_worker_github(
                agent_name,
                repo=repo_arg,
                account=opt_account,
                branch=opt_branch,
                remote=opt_remote,
                state=swarm_state,
            )
            if not res.get("ok"):
                return str(res.get("error"))
            msg = str(res["message"])
            binding = res["binding"]
            # Never clobber `origin` on per-agent bind; only configure a dedicated remote when explicitly requested.
            if opt_remote and binding.get("github_url"):
                if opt_remote == "origin":
                    return f"{msg} Skipped modifying `origin` (choose a dedicated `--remote` name like `{binding['worker']}` so `origin` stays untouched)."
                if (work / ".git").exists():
                    rc_cur, cur_url = _run_safe(["git", "-C", str(work), "remote", "get-url", opt_remote], timeout=3.0)
                    if rc_cur == 0 and cur_url.strip():
                        if cur_url.strip() != binding["github_url"]:
                            if _ask_confirm(f"Replace existing remote `{opt_remote}` ({cur_url.strip()}) with `{binding['github_url']}`?", confirm_fn):
                                rc_set, set_out = _run_safe(["git", "-C", str(work), "remote", "set-url", opt_remote, binding["github_url"]], timeout=5.0)
                                msg += f" Updated git remote `{opt_remote}`." if rc_set == 0 else f" (remote update failed: {set_out})"
                            else:
                                msg += f" Left existing git remote `{opt_remote}` unchanged."
                    else:
                        if _ask_confirm(f"Add dedicated git remote `{opt_remote}` -> `{binding['github_url']}` in `{work.name}`?", confirm_fn):
                            rc_add, add_out = _run_safe(["git", "-C", str(work), "remote", "add", opt_remote, binding["github_url"]], timeout=5.0)
                            msg += f" Added git remote `{opt_remote}`." if rc_add == 0 else f" (could not add remote: {add_out})"
            return msg

        if not pos:
            return "Use `/github connect <owner/repo>` or `/github connect https://github.com/owner/repo`."
        ok, url_or_err, slug = validate_github_target(pos[0])
        if not ok:
            return url_or_err
        if not (work / ".git").exists():
            rc_init, init_out = _run_safe(["git", "-C", str(work), "init"], timeout=5.0)
            if rc_init != 0:
                return f"Could not initialize git repository: {init_out}"
        rc_cur, cur_url = _run_safe(["git", "-C", str(work), "remote", "get-url", "origin"], timeout=3.0)
        if rc_cur == 0 and cur_url.strip():
            if cur_url.strip() == url_or_err:
                return f"Already connected: `origin` points to {url_or_err}."
            if not _ask_confirm(f"Replace existing origin `{cur_url.strip()}` with `{url_or_err}`?", confirm_fn):
                return "Cancelled. Existing `origin` remote was left unchanged."
            rc_set, set_out = _run_safe(["git", "-C", str(work), "remote", "set-url", "origin", url_or_err], timeout=5.0)
        else:
            rc_set, set_out = _run_safe(["git", "-C", str(work), "remote", "add", "origin", url_or_err], timeout=5.0)
        if rc_set != 0:
            return f"Could not set GitHub remote: {set_out}"
        return f"Connected `{work.name}` to GitHub `{slug}` (`origin` -> {url_or_err})."

    if sub == "clone":
        if not pos:
            return "Use `/github clone <owner/repo> [folder]`."
        ok, url_or_err, slug = validate_github_target(pos[0])
        if not ok:
            return url_or_err
        dest_arg = pos[1] if len(pos) >= 2 else slug.split("/", 1)[1]
        raw_dest = Path(dest_arg)
        if (
            not dest_arg
            or dest_arg.startswith(("-", "/", "\\", "~"))
            or raw_dest.is_absolute()
            or ":" in dest_arg
            or ".." in raw_dest.parts
        ):
            return f"Invalid destination folder {dest_arg!r}. Use a relative subfolder inside {work.name}."
        raw_target = work / raw_dest
        if raw_target.is_symlink() or any(par.is_symlink() for par in raw_target.parents if par != work and work in par.parents):
            return f"Refused symlink destination folder {dest_arg!r}."
        dest = raw_target.resolve()
        if not dest.is_relative_to(work):
            return f"Refused destination outside {work.name}: {dest_arg!r}."
        if dest.exists():
            return f"Destination already exists: {dest}"
        rc, out = _run_safe(["git", "clone", "--", url_or_err, str(dest)], cwd=work, timeout=60.0)
        if rc != 0:
            return f"Clone failed (exit {rc}): {out}"
        return f"Cloned `{slug}` into {dest}."

    if sub == "pr":
        if not gh:
            return f"GitHub CLI (`gh`) is not installed. Install it first: {CLI_PROVIDERS['github']['install']}"
        action = pos[0].lower() if pos else "list"
        child_env = None
        scrub_tok = ""
        repo_flag: list[str] = []
        bound_branch = opt_branch
        target_label = "this repository"
        if agent_name:
            binding, err = _resolve_agent_binding(agent_name, swarm_state=swarm_state)
            if err or binding is None:
                return err
            acc = opt_account or binding["github_account"]
            if acc:
                child_env, scrub_tok, tok_err = _gh_env_for_account(gh, acc)
                if tok_err:
                    return tok_err
            if binding["github_repo"]:
                repo_flag = ["-R", binding["github_repo"]]
                target_label = f"`{binding['github_repo']}`" + (f" as @{acc}" if acc else "")
            elif acc:
                target_label = f"agent `{binding['worker']}` (@{acc})"
            bound_branch = bound_branch or binding["github_branch"]

        if action == "list":
            rc, out = _run_safe([gh, "pr", "list", *repo_flag, "--limit", "10"], cwd=work, timeout=8.0, env=child_env, scrub=scrub_tok)
            out = _scrub_gh_output(out, scrub_tok)
            return out or ("No open pull requests." if rc == 0 else f"Could not list PRs (exit {rc}).")
        if action == "view":
            pr_num = [pos[1]] if len(pos) >= 2 and pos[1].isdigit() else []
            rc, out = _run_safe([gh, "pr", "view", *pr_num, *repo_flag], cwd=work, timeout=8.0, env=child_env, scrub=scrub_tok)
            out = _scrub_gh_output(out, scrub_tok)
            return out or f"Could not view PR (exit {rc})."
        if action == "create":
            if not _ask_confirm(f"Create a GitHub pull request on {target_label} from the current branch?", confirm_fn):
                return "Cancelled. No pull request was created."
            create_cmd = [gh, "pr", "create", *repo_flag, "--fill"]
            if bound_branch:
                ok_b, clean_b = _swarm_mod().validate_git_branch(bound_branch)
                if not ok_b:
                    return clean_b
                create_cmd.extend(["--head", clean_b])
            rc, out = _run_safe(create_cmd, cwd=work, timeout=15.0, env=child_env, scrub=scrub_tok)
            out = _scrub_gh_output(out, scrub_tok)
            return out or ("Pull request created." if rc == 0 else f"Could not create PR (exit {rc}).")
        return "Use `/github pr list`, `/github pr view [number]`, or `/github pr create`."

    if sub == "push":
        if any(a in ("-f", "--force", "--force-with-lease") or a.startswith("+") for a in pos):
            return "Force-push is blocked for safety. Use a normal `/github push [branch]`."
        swarm = _swarm_mod()
        rc_br, br_out = _run_safe(["git", "-C", str(work), "rev-parse", "--abbrev-ref", "HEAD"], timeout=3.0)
        head_branch = br_out.strip() if rc_br == 0 else ""

        if agent_name:
            binding, err = _resolve_agent_binding(agent_name, swarm_state=swarm_state)
            if err or binding is None:
                return err
            target_url = binding["github_url"]
            target_rem = binding["github_remote"]
            if not target_url and not target_rem:
                return f"Agent `{binding['worker']}` has no bound GitHub repo yet. Bind one first with `/github connect <owner/repo> --agent {binding['worker']}`."
            raw_br = (pos[0] if pos and not pos[0].startswith("-") else "") or opt_branch or binding["github_branch"] or head_branch
            if not raw_br or raw_br == "HEAD":
                return "Could not determine a valid git branch to push."
            ok_b, branch = swarm.validate_git_branch(raw_br)
            if not ok_b:
                return branch
            acc = opt_account or binding["github_account"]
            push_dest = target_url or target_rem
            dest_label = binding["github_repo"] or push_dest
            acc_label = f" as @{acc}" if acc else ""
            if not _ask_confirm(f"Push branch `{branch}` for agent `{binding['worker']}`{acc_label} to `{dest_label}` (non-force)?", confirm_fn):
                return "Cancelled. Nothing was pushed."
            child_env = None
            scrub_tok = ""
            if acc:
                if not gh:
                    return f"GitHub CLI (`gh`) is not installed. Install it first: {CLI_PROVIDERS['github']['install']}"
                child_env, scrub_tok, tok_err = _gh_env_for_account(gh, acc)
                if tok_err:
                    return tok_err
                push_cmd = [
                    "git", "-C", str(work),
                    "-c", "credential.helper=",
                    "-c", "credential.helper=!gh auth git-credential",
                    "push", "--", push_dest, f"HEAD:refs/heads/{branch}",
                ]
            else:
                push_cmd = ["git", "-C", str(work), "push", "--", push_dest, f"HEAD:refs/heads/{branch}"]
            rc, out = _run_safe(push_cmd, timeout=30.0, env=child_env, scrub=scrub_tok)
            out = _scrub_gh_output(out, scrub_tok)
            return out or (f"Pushed `{branch}` to `{dest_label}`." if rc == 0 else f"Push failed (exit {rc}).")

        raw_br = (pos[0] if pos and not pos[0].startswith("-") else "") or opt_branch or head_branch
        if not raw_br or raw_br == "HEAD":
            return "Could not determine a valid git branch to push."
        ok_b, branch = swarm.validate_git_branch(raw_br)
        if not ok_b:
            return branch
        if not _ask_confirm(f"Push branch `{branch}` to `origin` (normal non-force push)?", confirm_fn):
            return "Cancelled. Nothing was pushed."
        rc, out = _run_safe(["git", "-C", str(work), "push", "origin", branch], timeout=30.0)
        return out or (f"Pushed `{branch}` to `origin`." if rc == 0 else f"Push failed (exit {rc}).")

    return f"Unknown `/github` action {sub!r}. Try `/github status`, `agents`, `accounts`, `login`, `repos`, `connect`, `clone`, `pr`, `push`, or `help`."


def handle_vercel_command(
    argv: str | list[str] | None = None,
    *,
    cwd: Path | None = None,
    confirm_fn: Callable[[str], bool] | None = None,
) -> str:
    """Plain-English handler for `/vercel` and `nalu vercel` (strictly enforces deploy.sh safety guard)."""
    args = _parse_argv(argv)
    work = (cwd or Path.cwd()).expanduser().resolve()
    sub = args[0].lower() if args else "status"
    vc = _find_provider_bin("vercel")

    if sub == "help":
        return "\n".join([
            "Vercel commands (`/vercel` or `nalu vercel`):",
            "  /vercel status          Show Vercel account and linked project in this folder",
            "  /vercel login           Sign in interactively via `vercel login`",
            "  /vercel link            Link this folder to a Vercel project",
            "  /vercel ls              List recent Vercel deployments",
            "  /vercel env             List Vercel environment variable names (values stay hidden)",
            "  /vercel deploy [--prod] Deploy (confirms first; refuses direct prod bypass on deploy.sh repos)",
        ])

    if sub == "status":
        st = provider_status("vercel", cwd=work)
        lines = [f"Vercel: {st['detail']}"]
        proj_json = work / ".vercel" / "project.json"
        if proj_json.is_file():
            try:
                pdata = json.loads(proj_json.read_text(encoding="utf-8"))
                pname = pdata.get("projectName") or pdata.get("projectId") or "linked"
                lines.append(f"  Linked project: {pname} ({proj_json})")
            except (OSError, ValueError):
                lines.append(f"  Linked project: {proj_json}")
        else:
            lines.append("  Linked project: none in this folder (run `/vercel link` when ready)")
        protected = is_protected_deploy_repo(work)
        if protected is not None:
            lines.append(f"  Release guard: ON ({protected.name}/deploy.sh) — direct `vercel --prod` / `vercel alias` is blocked; publish via `npm run check:release` + `./deploy.sh`.")
        return "\n".join(lines)

    if sub == "login":
        if not vc:
            return f"Vercel CLI is not installed. Install it first: {CLI_PROVIDERS['vercel']['install']}"
        if not sys.stdin.isatty():
            return "Run `vercel login` in your interactive terminal to sign into Vercel."
        try:
            rc = subprocess.call([vc, "login"])
            return "Signed in to Vercel." if rc == 0 else f"`vercel login` exited with code {rc}."
        except OSError as exc:
            return f"Could not start `vercel login`: {exc}"

    if sub == "link":
        if not vc:
            return f"Vercel CLI is not installed. Install it first: {CLI_PROVIDERS['vercel']['install']}"
        if not _ask_confirm(f"Run `vercel link` in {work}?", confirm_fn):
            return "Cancelled."
        rc, out = _run_safe([vc, "link", "--yes"], cwd=work, timeout=20.0)
        return out or ("Linked folder to Vercel." if rc == 0 else f"`vercel link` failed (exit {rc}).")

    if sub in ("ls", "deployments", "list"):
        if not vc:
            return f"Vercel CLI is not installed. Install it first: {CLI_PROVIDERS['vercel']['install']}"
        rc, out = _run_safe([vc, "ls"], cwd=work, timeout=12.0)
        return out or ("No deployments found." if rc == 0 else f"`vercel ls` failed (exit {rc}).")

    if sub == "env":
        if not vc:
            return f"Vercel CLI is not installed. Install it first: {CLI_PROVIDERS['vercel']['install']}"
        rc, out = _run_safe([vc, "env", "ls"], cwd=work, timeout=12.0)
        return out or ("No environment variables listed." if rc == 0 else f"`vercel env ls` failed (exit {rc}).")

    if sub in ("deploy", "alias", "prod", "--prod"):
        protected = is_protected_deploy_repo(work)
        is_prod = sub in ("alias", "prod", "--prod") or any(flag in ("--prod", "--yes-prod", "prod") for flag in args[1:])
        if protected is not None:
            return (
                f"Blocked by release guard ({protected}/deploy.sh): direct `vercel{' --prod' if is_prod else ''}` / `vercel alias` "
                "is not allowed in this repository. Run `npm run check:release` and publish strictly through `./deploy.sh`."
            )
        if sub == "alias":
            return "Run `vercel alias` directly with your verified deployment URL after reviewing the preview build."
        if not vc:
            return f"Vercel CLI is not installed. Install it first: {CLI_PROVIDERS['vercel']['install']}"
        mode_lbl = "PRODUCTION" if is_prod else "preview"
        if not _ask_confirm(f"Deploy {work.name} to Vercel ({mode_lbl})?", confirm_fn):
            return "Cancelled. Nothing was deployed."
        cmd = [vc, "--prod"] if is_prod else [vc]
        rc, out = _run_safe(cmd, cwd=work, timeout=120.0)
        return out or ("Deployment finished." if rc == 0 else f"Vercel deploy failed (exit {rc}).")

    return f"Unknown `/vercel` action {sub!r}. Try `/vercel status`, `login`, `link`, `ls`, `env`, `deploy`, or `help`."


def _handle_cloudflare(args: list[str], work: Path) -> str:
    sub = args[0].lower() if args else "status"
    wr = _find_provider_bin("cloudflare")
    if sub == "status":
        st = provider_status("cloudflare", cwd=work)
        lines = [f"Cloudflare: {st['detail']}"]
        cfg = next((work / n for n in ("wrangler.toml", "wrangler.jsonc", "wrangler.json") if (work / n).is_file()), None)
        lines.append(f"  Config: {cfg}" if cfg else "  Config: no wrangler.toml in this folder")
        return "\n".join(lines)
    if not wr:
        return f"Wrangler CLI is not installed. Install it first: {CLI_PROVIDERS['cloudflare']['install']}"
    if sub == "login":
        if not sys.stdin.isatty():
            return "Run `wrangler login` in your interactive terminal."
        try:
            rc = subprocess.call([wr, "login"])
            return "Signed in to Cloudflare." if rc == 0 else f"`wrangler login` exited with code {rc}."
        except OSError as exc:
            return f"Could not start `wrangler login`: {exc}"
    if sub == "deployments":
        rc, out = _run_safe([wr, "deployments", "list"], cwd=work, timeout=10.0)
        return out or (f"Done (exit {rc}).")
    if sub == "kv":
        rc, out = _run_safe([wr, "kv", "namespace", "list"], cwd=work, timeout=10.0)
        return out or (f"Done (exit {rc}).")
    if sub == "d1":
        rc, out = _run_safe([wr, "d1", "list"], cwd=work, timeout=10.0)
        return out or (f"Done (exit {rc}).")
    return "Use `/connect cloudflare status|login|deployments|kv|d1`."


# --- Master `/connect` Command Handler -----------------------------------------------------------


def handle_connect_command(
    argv: str | list[str] | None = None,
    *,
    cwd: Path | None = None,
    confirm_fn: Callable[[str], bool] | None = None,
) -> str:
    """Plain-English handler for `/connect` and `nalu connect` (CLIs + MCP connectors + import)."""
    args = _parse_argv(argv)
    work = (cwd or Path.cwd()).expanduser().resolve()
    sub = args[0].lower() if args else "status"

    if sub == "help":
        return "\n".join([
            "Nalu Connections Hub (`/connect` or `nalu connect`):",
            "  /connect status                                Show all CLI & MCP connections",
            "  /connect list                                  List all supported CLIs and MCP connectors",
            "  /connect import [--dry-run] [--overwrite]      Import MCPs from Claude Code, Codex CLI & Cursor",
            "  /connect add-mcp <name> [url|command...]       Connect a catalog or custom MCP server",
            "  /connect remove-mcp <name>                     Disconnect an MCP server",
            "  /connect github [status|login|repos|connect|clone|pr|push]",
            "  /connect vercel [status|login|link|ls|env|deploy]",
            "  /connect cloudflare [status|login|deployments|kv|d1]",
            "  /connect <provider> [status|login|disconnect]  Check or sign in to any provider",
        ])

    if sub == "status":
        statuses = all_provider_statuses(cwd=work)
        mcps = list_configured_mcps()
        lines = ["CLI Connections:"]
        for item in statuses:
            mark = "●" if item["state"] == "connected" else ("◐" if item["state"] == "not_signed_in" else "○")
            lines.append(f"  {mark} {item['id']:<11} {item['detail']}")
        lines.append("")
        if mcps:
            lines.append(f"Connected MCP Servers ({len(mcps)} in {_mcp_file()}):")
            for mname, mspec in sorted(mcps.items()):
                where = mspec.get("url") or mspec.get("command") or "configured"
                lines.append(f"  ● {mname:<14} {where}")
        else:
            lines.append("Connected MCP Servers: none yet (run `/connect import` or `/connect add-mcp linear`).")
        lines.append("")
        lines.append("Tip: Run `/connect list` for all 16 built-in MCP connectors, or `/connect import --dry-run` to inspect Claude/Codex/Cursor MCPs.")
        return "\n".join(lines)

    if sub == "list":
        lines = ["Built-in CLI Providers:"]
        for pid, spec in CLI_PROVIDERS.items():
            lines.append(f"  - {pid:<11} {spec['name']} — {spec['about']}")
        lines.append("")
        lines.append(f"Built-in Claude/Codex MCP Connectors ({len(MCP_CATALOG)}):")
        for mid, spec in MCP_CATALOG.items():
            lines.append(f"  - {mid:<12} {spec['name']} ({spec['transport']}) — {spec['about']}")
        lines.append("")
        lines.append("Connect any MCP with `/connect add-mcp <name>`, or import existing ones with `/connect import`.")
        return "\n".join(lines)

    if sub == "import":
        flags = {a.lower() for a in args[1:]}
        dry_run = "--dry-run" in flags
        inc_proj = "--include-project" in flags
        if inc_proj and not dry_run and (work / ".mcp.json").is_file():
            if not _ask_confirm(f"Import MCP servers from repository file `{work / '.mcp.json'}`?", confirm_fn):
                inc_proj = False
        rep = import_external_mcps(
            dry_run=dry_run,
            overwrite="--overwrite" in flags,
            include_project=inc_proj,
            cwd=work,
        )
        return str(rep["message"])

    if sub in ("add-mcp", "mcp-add"):
        if len(args) < 2:
            return "Use `/connect add-mcp <catalog-name>` or `/connect add-mcp <name> <https-url | command...>`."
        mname = args[1]
        rest = args[2:]
        if not rest:
            res = connect_mcp(mname)
        elif len(rest) == 1 and "://" in rest[0]:
            res = connect_mcp(mname, transport_url=rest[0])
        else:
            res = connect_mcp(mname, command=rest)
        return str(res.get("message") if res.get("ok") else res.get("error"))

    if sub in ("remove-mcp", "mcp-remove", "rm-mcp"):
        if len(args) < 2:
            return "Use `/connect remove-mcp <name>`."
        res = disconnect_mcp(args[1])
        return str(res.get("message") if res.get("ok") else res.get("error"))

    if sub == "github":
        return handle_github_command(args[1:], cwd=work, confirm_fn=confirm_fn)

    if sub == "vercel":
        return handle_vercel_command(args[1:], cwd=work, confirm_fn=confirm_fn)

    if sub == "cloudflare":
        return _handle_cloudflare(args[1:], work)

    if sub in CLI_PROVIDERS:
        action = args[1].lower() if len(args) >= 2 else "status"
        if action == "status":
            st = provider_status(sub, cwd=work)
            return f"{st['name']}: {st['detail']}"
        if action == "login":
            spec = CLI_PROVIDERS[sub]
            if sub == "nalu":
                return "Sign in to Nalu Backend with `nalu login`."
            exe = _find_provider_bin(sub)
            if not exe:
                return f"{spec['name']} CLI is not installed. Install it first: {spec['install']}"
            login_cmd = spec.get("login_cmd") or ("login",)
            if not sys.stdin.isatty():
                return f"Run `{Path(exe).name} {' '.join(login_cmd)}` in your interactive terminal."
            try:
                rc = subprocess.call([exe, *login_cmd])
                return f"Finished `{Path(exe).name} {' '.join(login_cmd)}`." if rc == 0 else f"Login exited with code {rc}."
            except OSError as exc:
                return f"Could not run {exe}: {exc}"
        if action == "disconnect":
            if sub in list_configured_mcps():
                return str(disconnect_mcp(sub).get("message"))
            return f"To sign out of {CLI_PROVIDERS[sub]['name']}, run its local logout command."
        return f"Use `/connect {sub} status` or `/connect {sub} login`."

    if sub in MCP_CATALOG:
        action = args[1].lower() if len(args) >= 2 else "connect"
        if action in ("disconnect", "remove", "rm"):
            res = disconnect_mcp(sub)
        else:
            res = connect_mcp(sub)
        return str(res.get("message") if res.get("ok") else res.get("error"))

    return f"Unknown connection {sub!r}. Run `/connect list` to see all supported CLIs and MCP connectors."
