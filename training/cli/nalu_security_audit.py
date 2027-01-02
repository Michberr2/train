#!/usr/bin/env python3
"""Nalu Defensive-Only Local Security & Code Hygiene Auditor.

STRICTLY DEFENSIVE SCOPE:
  Scans local source files and directories that you own for accidental secret exposure,
  injection/XSS risks, insecure cryptography, TLS verification bypasses, overly loose
  credential file permissions, and hidden prompt-injection patterns in local inputs.
  Contains ZERO offensive, scanning-remote-targets, or exploitation capabilities.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re
import stat
from typing import Any

SEVERITY_ORDER = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1, "INFO": 0}

SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    ".venv-mlx",
    ".venv-coreml",
    ".model-cache",
    "dist",
    "build",
    ".next",
    ".nalu-backups",
    ".pytest_cache",
}

SCAN_EXTENSIONS = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".html", ".htm", ".css", ".json", ".yaml", ".yml",
    ".toml", ".sh", ".zsh", ".bash", ".env", ".md", ".txt", ".sql",
}

SENSITIVE_FILENAMES = {".env", ".env.local", ".env.production", "access_token", "kaggle.json", "id_rsa", "id_ed25519"}
SENSITIVE_EXTENSIONS = {".pem", ".key", ".p12", ".pfx"}
NO_IGNORE_EXTENSIONS = {".md", ".txt", ".html", ".htm", ".json"}

MAX_FILE_BYTES = 1_500_000

_TERM_CTRL_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|"
    r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
)
_IGNORE_COMMENT_RE = re.compile(r"(?:#|//)\s*nalu-sec-ignore\b")


@dataclass(frozen=True)
class SecurityFinding:
    rule_id: str
    severity: str
    category: str
    file: str
    line: int
    message: str
    remediation: str
    preview: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _redact_secret(line: str) -> str:
    """Strictly redact potential secret material and terminal controls before showing a preview."""
    redacted = _TERM_CTRL_RE.sub("", line)
    # Redact PEM private key blocks completely
    redacted = re.sub(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*",
        "***REDACTED_PRIVATE_KEY***",
        redacted,
        flags=re.IGNORECASE,
    )
    # Redact known cloud/API token prefixes exposing 0 raw secret characters
    redacted = re.sub(
        r"\b(sk-(?:proj-|live-|test-)?|pk-(?:live-|test-)?|ghp_|gho_|github_pat_|AIza|AKIA|KGAT_|xox[baprs]-)[-A-Za-z0-9_.+=/]{6,}",
        r"\1***REDACTED***",
        redacted,
    )
    # Redact Bearer / Basic authorization tokens
    redacted = re.sub(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}", r"\1 ***REDACTED***", redacted, flags=re.IGNORECASE)
    # Redact credentials inside connection URLs (scheme://user:pass@host)
    redacted = re.sub(r"(://[^:/@\s]+:)[^@\s]+(@)", r"\1***REDACTED***\2", redacted)
    # Redact quoted or unquoted assignments (including JSON-quoted keys like "api_key": "...")
    redacted = re.sub(
        r"""((?:api[_-]?key|api[_-]?secret|client[_-]?secret|private[_-]?key|secret|access[_-]?token|auth[_-]?token|token|db[_-]?password|password|passwd)['"]?\s*[:=]\s*)(?:(['"])(?:(?=(\\?))\3.)*?(?:\2|$)|[^\s,;]+)""",
        r"\1***REDACTED***",
        redacted,
        flags=re.IGNORECASE,
    )
    return redacted.strip()[:140]


@dataclass(frozen=True)
class _Rule:
    rule_id: str
    severity: str
    category: str
    pattern: re.Pattern[str]
    message: str
    remediation: str
    extensions: frozenset[str] | None = None
    skip_if_matches: re.Pattern[str] | None = None


RULES: tuple[_Rule, ...] = (
    # --- Hardcoded Secrets & Tokens ---
    _Rule(
        rule_id="SEC-SECRET-KEY",
        severity="CRITICAL",
        category="secrets",
        pattern=re.compile(
            r"(?:AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,}|"
            r"AIza[0-9A-Za-z\-_]{35}|sk-(?:proj-|live-|test-)?[A-Za-z0-9]{20,}|"
            r"KGAT_[0-9a-fA-F]{24,}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)"
        ),
        message="Potential hardcoded API key, token, or private key detected in source.",
        remediation="Move credentials into environment variables or a chmod-600 secrets file outside git, and rotate the exposed credential.",
    ),
    _Rule(
        rule_id="SEC-SECRET-ASSIGN",
        severity="HIGH",
        category="secrets",
        pattern=re.compile(
            r"""\b(?:api_key|api_secret|client_secret|access_token|auth_token|db_password|password)['"]?\s*[:=]\s*['"][^'"\s]{12,}['"]""",
            re.IGNORECASE,
        ),
        message="Hardcoded secret-like literal assigned directly in code.",
        remediation="Read secret values from os.environ / process.env instead of hardcoding literals.",
        skip_if_matches=re.compile(r"(?:example|placeholder|changeme|dummy|your_|xxx|REDACTED|\$\{)", re.IGNORECASE),
    ),
    # --- Command & Code Injection ---
    _Rule(
        rule_id="SEC-PY-EVAL-EXEC",
        severity="HIGH",
        category="code-injection",
        pattern=re.compile(r"(?<![.\w])(?:eval|exec)\s*\("),
        message="Dynamic eval/exec call detected; dangerous if reachable by untrusted input.",
        remediation="Replace with ast.literal_eval, explicit dispatch tables, or structured parsers.",
        extensions=frozenset({".py"}),
    ),
    _Rule(
        rule_id="SEC-SUBPROCESS-SHELL",
        severity="HIGH",
        category="command-injection",
        pattern=re.compile(r"\bsubprocess\.(?:run|Popen|call|check_output|check_call)\s*\(.*shell\s*=\s*True"),
        message="subprocess invoked with shell=True (command injection risk if arguments include user input).",
        remediation="Pass an explicit argument list (`['cmd', arg1, arg2]`) with `shell=False`.",
        extensions=frozenset({".py"}),
    ),
    _Rule(
        rule_id="SEC-OS-SYSTEM",
        severity="MEDIUM",
        category="command-injection",
        pattern=re.compile(r"\bos\.system\s*\("),
        message="os system shell call detected; prefer subprocess.run([...], shell=False).",
        remediation="Use subprocess.run with an argument list and explicit timeout/error handling.",
        extensions=frozenset({".py"}),
    ),
    _Rule(
        rule_id="SEC-UNSAFE-DESER",
        severity="HIGH",
        category="deserialization",
        pattern=re.compile(r"\b(?:pickle\.loads?|yaml\.load\s*\((?![^)]*SafeLoader)|marshal\.loads?)\b"),
        message="Unsafe deserialization call (pickle/marshal/yaml unsafe loader).",
        remediation="Use JSON, safetensors, or yaml.safe_load for untrusted data.",
        extensions=frozenset({".py"}),
    ),
    # --- Web & Frontend Defensive Security ---
    _Rule(
        rule_id="SEC-DOM-XSS",
        severity="HIGH",
        category="xss",
        pattern=re.compile(r"(?:\.innerHTML\s*=|\.outerHTML\s*=|\bdocument\.write\s*\(|\bdangerouslySetInnerHTML\b)"),
        message="Direct HTML injection sink detected (XSS risk if value is not strictly sanitized).",
        remediation="Prefer textContent / React JSX escaping, or sanitize with a trusted allowlist sanitizer (e.g. DOMPurify).",
        extensions=frozenset({".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".html", ".htm"}),
    ),
    _Rule(
        rule_id="SEC-JS-EVAL",
        severity="HIGH",
        category="code-injection",
        pattern=re.compile(r"(?:\beval\s*\(|\bnew\s+Function\s*\()"),
        message="Dynamic JavaScript evaluation call detected.",
        remediation="Eliminate dynamic code evaluation and use JSON.parse or structured handlers.",
        extensions=frozenset({".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".html"}),
    ),
    _Rule(
        rule_id="SEC-TABNABBING",
        severity="LOW",
        category="web-hygiene",
        pattern=re.compile(r"""<a\b(?![^>]*\brel\s*=\s*['"][^'"]*noopener)[^>]*\btarget\s*=\s*['"]_blank['"]""", re.IGNORECASE),
        message='Anchor uses target="_blank" without rel="noopener noreferrer".',
        remediation='Add rel="noopener noreferrer" to external target="_blank" links.',
        extensions=frozenset({".html", ".htm", ".jsx", ".tsx"}),
    ),
    # --- SQL & Transport / Crypto Hygiene ---
    _Rule(
        rule_id="SEC-SQL-INTERP",
        severity="HIGH",
        category="sql-injection",
        pattern=re.compile(
            r"""\b(?:execute|executemany|query)\s*\(\s*(?:f['"]\s*(?:SELECT|INSERT|UPDATE|DELETE)\b|`[^`]*\b(?:SELECT|INSERT|UPDATE|DELETE)\b[^`]*\$\{|['"][^'"]*\b(?:SELECT|INSERT|UPDATE|DELETE)\b[^'"]*['"]\s*\+)""",
            re.IGNORECASE,
        ),
        message="Potential SQL string interpolation detected inside query execution.",
        remediation="Use parameterized queries (`?` / `$1` placeholders) instead of string interpolation.",
        extensions=frozenset({".py", ".js", ".mjs", ".ts", ".tsx"}),
    ),
    _Rule(
        rule_id="SEC-TLS-BYPASS",
        severity="HIGH",
        category="transport",
        pattern=re.compile(r"(?:verify\s*=\s*False|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['\"]?0|ssl\._create_unverified_context)"),
        message="TLS certificate verification disabled.",
        remediation="Keep TLS verification enabled and configure proper CA bundles instead of disabling verification.",
        extensions=frozenset({".py", ".js", ".mjs", ".ts", ".sh", ".zsh"}),
    ),
    _Rule(
        rule_id="SEC-WEAK-PASSWORD-HASH",
        severity="MEDIUM",
        category="crypto",
        pattern=re.compile(r"\bhashlib\.(?:md5|sha1)\s*\(.*(?:pass|pwd|secret|token)", re.IGNORECASE),
        message="Weak hash algorithm (MD5/SHA-1) used near password or secret material.",
        remediation="Use Argon2id, scrypt, or PBKDF2-HMAC-SHA256 for password hashing.",
        extensions=frozenset({".py"}),
    ),
    # --- Prompt-Injection Defense for Local AI Inputs ---
    _Rule(
        rule_id="SEC-PROMPT-INJECTION",
        severity="MEDIUM",
        category="prompt-injection-defense",
        pattern=re.compile(
            r"(?:ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions|disregard\s+system\s+prompt|"
            r"[\u200b\u200c\u200d\u2060\ufeff\u202a-\u202e])",
            re.IGNORECASE,
        ),
        message="Prompt-injection phrase or hidden zero-width/bidi control characters detected in content.",
        remediation="Treat external documents as untrusted data, strip invisible Unicode controls, and isolate instructions from data.",
        extensions=frozenset({".html", ".htm", ".md", ".txt", ".json"}),
    ),
)


def _is_binary_bytes(sample: bytes) -> bool:
    return b"\x00" in sample


def scan_file(path: Path) -> list[SecurityFinding]:
    """Scan a single local file defensively for security defects."""
    findings: list[SecurityFinding] = []
    if not path.is_file():
        return findings

    # Check loose permissions on sensitive credential files
    ext = path.suffix.lower()
    if path.name in SENSITIVE_FILENAMES or ext in SENSITIVE_EXTENSIONS:
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
            if mode & 0o077:
                findings.append(
                    SecurityFinding(
                        rule_id="SEC-FILE-PERMS",
                        severity="HIGH",
                        category="permissions",
                        file=str(path),
                        line=1,
                        message=f"Sensitive file has overly permissive mode {oct(mode)} (readable by group/others).",
                        remediation=f"Restrict permissions with `chmod 600 {path.name}`.",
                        preview=f"mode={oct(mode)}",
                    )
                )
        except OSError:
            pass

    if ext not in SCAN_EXTENSIONS and ext not in SENSITIVE_EXTENSIONS and path.name not in SENSITIVE_FILENAMES:
        return findings

    try:
        size = path.stat().st_size
        if size == 0 or size > MAX_FILE_BYTES:
            return findings
        raw = path.read_bytes()
    except OSError:
        return findings

    if _is_binary_bytes(raw[:4096]):
        return findings

    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()

    can_ignore_file = ext not in NO_IGNORE_EXTENSIONS
    for lineno, line in enumerate(lines, 1):
        line_ignored = can_ignore_file and bool(_IGNORE_COMMENT_RE.search(line))
        for rule in RULES:
            if line_ignored and rule.rule_id != "SEC-PROMPT-INJECTION":
                continue
            if rule.extensions is not None and ext not in rule.extensions:
                continue
            if not rule.pattern.search(line):
                continue
            if rule.skip_if_matches is not None and rule.skip_if_matches.search(line):
                continue
            preview = "[redacted secret material]" if rule.rule_id == "SEC-SECRET-KEY" else _redact_secret(line)
            findings.append(
                SecurityFinding(
                    rule_id=rule.rule_id,
                    severity=rule.severity,
                    category=rule.category,
                    file=str(path),
                    line=lineno,
                    message=rule.message,
                    remediation=rule.remediation,
                    preview=preview,
                )
            )
    return findings


def scan_path(target: str | Path, *, max_files: int = 2000) -> dict[str, Any]:
    """Recursively scan a local file or directory with strictly defensive rules."""
    try:
        root = Path(target).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "error": f"Could not resolve path: {exc}", "findings": []}
    if not root.exists():
        return {"ok": False, "error": f"Path not found: {root}", "findings": []}

    findings: list[SecurityFinding] = []
    files_scanned = 0
    if root.is_file():
        findings.extend(scan_file(root))
        files_scanned = 1
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for fname in sorted(filenames):
                if files_scanned >= max_files:
                    break
                p = Path(dirpath) / fname
                if p.is_symlink():
                    continue
                ext = p.suffix.lower()
                if ext not in SCAN_EXTENSIONS and ext not in SENSITIVE_EXTENSIONS and fname not in SENSITIVE_FILENAMES:
                    continue
                findings.extend(scan_file(p))
                files_scanned += 1
            if files_scanned >= max_files:
                break

    findings.sort(key=lambda f: (-SEVERITY_ORDER.get(f.severity, 0), f.file, f.line))
    counts = {sev: 0 for sev in ("CRITICAL", "HIGH", "MEDIUM", "LOW")}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1

    return {
        "ok": True,
        "scope": "defensive-local-only",
        "target": str(root),
        "filesScanned": files_scanned,
        "totalFindings": len(findings),
        "counts": counts,
        "findings": [f.to_dict() for f in findings],
    }


def exceeds_threshold(report: dict[str, Any], fail_on: str | None) -> bool:
    if not fail_on:
        return False
    min_rank = SEVERITY_ORDER.get(fail_on.upper(), 99)
    return any(SEVERITY_ORDER.get(f.get("severity", "INFO"), 0) >= min_rank for f in report.get("findings", []))
