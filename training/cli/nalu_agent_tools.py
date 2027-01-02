"""Local workspace, verification, Office, Agent-Web, Screen, Vault, and Style tools for the Nalu CLI.

100% local execution with zero cloud AI calls. Mutating actions show unified diffs and
require explicit confirmation unless --yes is passed.
"""
from __future__ import annotations

import difflib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

TRAINING = Path(__file__).resolve().parent.parent
REPO = TRAINING.parent
TOOLS_DIR = TRAINING / "assist" / "tools"
EVAL_DIR = TRAINING / "assist" / "eval"
DRIVER_V2 = TRAINING / "assist" / "driver_v2"
for _p in (str(TOOLS_DIR), str(EVAL_DIR), str(DRIVER_V2)):
    if Path(_p).is_dir() and _p not in sys.path:
        sys.path.insert(0, _p)


def read_workspace_file(path_str: str, start_line: int = 1, end_line: int = 200) -> dict[str, Any]:
    p = Path(path_str).expanduser().resolve()
    if not p.is_file():
        return {"ok": False, "error": f"File not found: {p}"}
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    lo = max(1, int(start_line))
    hi = min(len(lines), max(lo, int(end_line)))
    numbered = [f"{i:>4} | {lines[i - 1]}" for i in range(lo, hi + 1)]
    return {"ok": True, "path": str(p), "totalLines": len(lines), "range": [lo, hi], "content": "\n".join(numbered)}


def preview_edit_diff(path_str: str, target: str, replacement: str) -> dict[str, Any]:
    p = Path(path_str).expanduser().resolve()
    if not p.is_file():
        return {"ok": False, "error": f"File not found: {p}"}
    old = p.read_text(encoding="utf-8")
    if target not in old:
        return {"ok": False, "error": "Target text not found in file"}
    new = old.replace(target, replacement, 1)
    diff = "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{p.name}",
            tofile=f"b/{p.name}",
            n=3,
        )
    )
    return {"ok": True, "path": str(p), "diff": diff, "newContent": new}


def apply_write(path_str: str, content: str) -> dict[str, Any]:
    p = Path(path_str).expanduser().resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(p), "bytes": len(content.encode("utf-8"))}


def grep_workspace(pattern: str, root: str = ".", max_hits: int = 40) -> dict[str, Any]:
    base = Path(root).expanduser().resolve()
    rg = shutil.which("rg")
    if rg:
        try:
            proc = subprocess.run(
                [rg, "-n", "--max-count", "5", "--no-heading", "--color", "never", "-e", pattern, "--", str(base)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            lines = [ln for ln in proc.stdout.splitlines() if ln.strip()][:max_hits]
            return {"ok": True, "engine": "ripgrep", "hits": len(lines), "lines": lines}
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        regex: re.Pattern[str] | None = re.compile(pattern)
    except re.error:
        regex = None

    hits: list[str] = []
    candidates = [base] if base.is_file() else base.rglob("*")
    for p in candidates:
        try:
            if not p.is_file() or p.stat().st_size > 1_000_000:
                continue
        except OSError:
            continue
        if p != base:
            try:
                rel_parts = p.relative_to(base).parts
            except ValueError:
                rel_parts = p.parts
            if any(part.startswith(".") or part in ("node_modules", "__pycache__") for part in rel_parts):
                continue
        try:
            for idx, ln in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                matched = bool(regex.search(ln)) if regex is not None else (pattern in ln)
                if matched:
                    hits.append(f"{p}:{idx}:{ln.strip()}")
                    if len(hits) >= max_hits:
                        return {"ok": True, "engine": "python", "hits": len(hits), "lines": hits}
        except OSError:
            continue
    return {"ok": True, "engine": "python", "hits": len(hits), "lines": hits}


def shell_argv(cmd: str) -> list[str]:
    """Cross-platform shell invocation (macOS/Linux zsh/bash/sh, Windows PowerShell/cmd)."""
    if os.name == "nt":
        pwsh = shutil.which("pwsh") or shutil.which("powershell")
        if pwsh:
            return [pwsh, "-NoProfile", "-NonInteractive", "-Command", cmd]
        return [os.environ.get("COMSPEC", "cmd.exe"), "/c", cmd]
    for sh_path in ("/bin/zsh", shutil.which("zsh"), "/bin/bash", shutil.which("bash"), "/bin/sh"):
        if sh_path and Path(sh_path).is_file():
            return [sh_path, "-c", cmd]
    return ["/bin/sh", "-c", cmd]


def run_shell_command(cmd: str, cwd: str = ".", timeout: int = 30) -> dict[str, Any]:
    proc = subprocess.run(
        shell_argv(cmd),
        cwd=str(Path(cwd).expanduser().resolve()),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout[-12000:],
        "stderr": proc.stderr[-4000:],
    }


def git_status_summary(cwd: str = ".") -> dict[str, Any]:
    root = str(Path(cwd).expanduser().resolve())
    try:
        st = subprocess.run(["git", "status", "-sb"], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        df = subprocess.run(["git", "diff", "--stat"], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "status": "", "diffStat": "", "stderr": str(exc)}
    return {
        "ok": st.returncode == 0,
        "status": st.stdout.strip(),
        "diffStat": df.stdout.strip(),
        "stderr": st.stderr.strip(),
    }


def run_python_code(code: str, *, require_os_sandbox: bool = False) -> dict[str, Any]:
    try:
        import python_sandbox
        res = python_sandbox.run_python(code, require_os_sandbox=require_os_sandbox)
        return {
            "ok": bool(getattr(res, "ok", False)),
            "stdout": getattr(res, "stdout", ""),
            "stderr": getattr(res, "stderr", ""),
            "error": getattr(res, "error", ""),
        }
    except ImportError:
        if require_os_sandbox:
            return {"ok": False, "stdout": "", "stderr": "", "error": "OS sandbox module not installed in standalone mode."}
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
            tf.write(code)
            tmp = Path(tf.name)
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(tmp)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            return {"ok": proc.returncode == 0, "stdout": proc.stdout[-12000:], "stderr": proc.stderr[-4000:], "error": ""}
        except Exception as exc:
            return {"ok": False, "stdout": "", "stderr": "", "error": str(exc)}
        finally:
            tmp.unlink(missing_ok=True)
    except Exception as exc:
        return {"ok": False, "stdout": "", "stderr": "", "error": str(exc)}


def run_calculator(expr: str) -> dict[str, Any]:
    try:
        import calculator
    except ImportError:
        return {"ok": False, "exact": None, "decimal": None, "error": "Calculator module is only included in a full repo checkout."}
    res = calculator.calculate(expr)
    return {
        "ok": bool(res.ok),
        "exact": getattr(res, "exact", None),
        "decimal": getattr(res, "decimal", None),
        "error": getattr(res, "error", None),
    }


def run_office_action(kind: str, out_path: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        import office_engine
    except ImportError:
        return {"ok": False, "error": "Office document module is only included in a full repo checkout."}
    dest = Path(out_path).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if kind == "xlsx":
        sheets = payload.get("sheets") or {
            "Summary": [
                ["Item", "Qty", "UnitPrice", "Total"],
                ["Node A", 4, 25, "=B2*C2"],
                ["Node B", 6, 40, "=B3*C3"],
                ["Grand Total", "", "", "=SUM(D2:D3)"],
            ]
        }
        info = office_engine.create_xlsx(dest, sheets)
        audit = office_engine.read_and_audit_xlsx(dest)
        return {"ok": True, "path": str(dest), "info": info, "audit": audit}
    if kind == "audit":
        return {"ok": True, "path": str(dest), "audit": office_engine.read_and_audit_xlsx(dest)}
    if kind == "docx":
        title = str(payload.get("title") or "Nalu Local Document")
        paragraphs = payload.get("paragraphs") or ["Generated locally by Nalu CLI with zero cloud dependencies."]
        info = office_engine.create_docx(dest, title=title, paragraphs=paragraphs)
        return {"ok": True, "path": str(dest), "info": info}
    if kind == "pptx":
        slides = payload.get("slides") or [
            {"title": "Nalu Local Deck", "bullets": ["100% Local Proprietary Engine", "Zero Cloud AI APIs"]}
        ]
        info = office_engine.create_pptx(dest, slides)
        return {"ok": True, "path": str(dest), "info": info}
    return {"ok": False, "error": f"Unknown office kind: {kind}"}


_LOCAL_HTML_EXTS = frozenset({".html", ".htm", ".xhtml"})
_SECRET_PATH_RE = re.compile(
    r"(?:^|[/\\])(?:\.env(?:\.[^/\\]+)?|\.ssh|\.aws|\.gnupg|\.kube|\.docker|\.nalu|"
    r"\.netrc|\.npmrc|\.pypirc|id_rsa|id_ed25519|kaggle\.json|cli\.json|credentials?|"
    r".*\.(?:pem|key|p12|pfx|gguf|safetensors|nalum))$",
    re.I,
)


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
    )


def _validate_public_http_url(url: str) -> str:
    """Validate an http(s) URL resolves strictly to public, non-internal IPs (SSRF defense)."""
    if not url or any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in url):
        raise ValueError("Invalid URL: contains whitespace or control characters.")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r} (only http/https allowed).")
    if parsed.username or parsed.password:
        raise ValueError("URL credentials are not allowed.")
    host = (parsed.hostname or "").strip()
    if not host:
        raise ValueError("URL is missing a hostname.")
    if host.lower() in ("localhost", "localhost.localdomain"):
        raise ValueError("Refused loopback host.")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Could not resolve host {host!r}: {exc}") from exc
    if not infos:
        raise ValueError(f"Host {host!r} resolved to no addresses.")
    for _fam, _kind, _proto, _canon, sockaddr in infos:
        addr = str(sockaddr[0]).split("%", 1)[0]
        if _is_forbidden_ip(addr):
            raise ValueError(f"Refused non-public IP address ({addr}) for host {host!r}.")
    return url


class _SafePublicRedirectHandler(HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urljoin(req.full_url, newurl)
        _validate_public_http_url(resolved)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def compile_agent_web(target: str) -> dict[str, Any]:
    try:
        import agent_web_protocol
    except ImportError:
        return {"ok": False, "error": "Agent-Web IR compiler is only included in a full repo checkout."}
    raw = (target or "").strip()
    if not raw:
        return {"ok": False, "error": "Target URL or HTML file path is required."}
    if raw.lower().startswith("file://"):
        return {"ok": False, "error": "Direct file:// URLs are blocked; pass a relative HTML path inside the current folder."}
    is_http = raw.startswith(("http://", "https://"))
    p = Path(raw).expanduser()
    if not is_http and (p.exists() or p.is_symlink() or raw.startswith(("/", ".", "~"))):
        cwd_root = Path.cwd().resolve()
        try:
            real_p = p.resolve(strict=True)
        except OSError:
            return {"ok": False, "error": f"Local file not found: {raw}"}
        if not real_p.is_file():
            return {"ok": False, "error": f"Not a file: {raw}"}
        if not real_p.is_relative_to(cwd_root):
            return {"ok": False, "error": "Refused local file outside the current workspace folder."}
        if real_p.suffix.lower() not in _LOCAL_HTML_EXTS or _SECRET_PATH_RE.search(str(real_p)):
            return {"ok": False, "error": "Local Agent-Web IR only reads non-secret .html/.htm files inside the current workspace."}
        html = real_p.read_text(encoding="utf-8", errors="replace")
        url = f"file://{real_p}"
    else:
        url = raw if is_http else f"https://{raw}"
        try:
            _validate_public_http_url(url)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        req = Request(url, headers={"User-Agent": "NaluCLI/2.0 (Agent-Native-Web-IR)"})
        opener = build_opener(_SafePublicRedirectHandler())
        try:
            with opener.open(req, timeout=12) as resp:
                _validate_public_http_url(resp.geturl())
                html = resp.read(512_000).decode("utf-8", errors="replace")
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
    ir = agent_web_protocol.compile_html_to_agent_ir(html, url=url)
    return {"ok": True, "url": url, "ir": ir}


def inspect_macos_screen() -> dict[str, Any]:
    if sys.platform != "darwin":
        return {"ok": False, "error": "Screen Accessibility grounding is only supported on macOS."}
    try:
        import screen_grounder
    except ImportError:
        return {"ok": False, "error": "Screen Accessibility module is only included in a full repo checkout."}
    return screen_grounder.probe_macos_frontmost_window()


def search_local_vault(query: str, limit: int = 5) -> dict[str, Any]:
    try:
        import reference_engine
    except ImportError:
        return {"ok": False, "error": "Offline vault module is only included in a full repo checkout."}
    vault = reference_engine.get_vault()
    vault.sync()
    hits = vault.search(query, max_hits=limit)
    return {
        "ok": True,
        "vault": str(vault.vault_dir),
        "hits": [
            {"title": h.title, "source": h.source, "score": round(float(h.score), 4), "snippet": h.snippet[:260]}
            for h in hits
        ],
    }


def manage_style(action: str, key: str | None = None, value: str | None = None) -> dict[str, Any]:
    try:
        import tone_and_memory
    except ImportError:
        return {"ok": False, "error": "Style profile module is only included in a full repo checkout."}
    prof_path = TRAINING / "local-data" / "user_style_profile.json"
    mem = tone_and_memory.LocalUserStyleMemory(prof_path)
    if action == "show":
        return {"ok": True, "path": str(prof_path), "profile": mem.profile}
    if action == "set" and key is not None and value is not None:
        mem.profile[key] = value
        mem.save()
        return {"ok": True, "path": str(prof_path), "profile": mem.profile}
    if action == "remember" and value is not None:
        notes = list(mem.profile.get("notes") or [])
        if value not in notes:
            notes.append(value)
        mem.profile["notes"] = notes
        mem.save()
        return {"ok": True, "path": str(prof_path), "profile": mem.profile}
    return {"ok": False, "error": "Usage: style show | set <key> <val> | remember <fact>"}
