#!/usr/bin/env python3
"""Nalu's own local database and vector store.

Pure Python stdlib (SQLite WAL + FTS5 + float32 vectors). Zero third-party
databases, zero cloud vendors. Every signed-in Nalu account gets its own
private folder under ~/.nalu/stores/<account-id>/ with 0700/0600 permissions.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import shlex
import sqlite3
import struct
import sys
import threading
import time
from typing import Any, TextIO
from urllib.error import HTTPError, URLError
from urllib.parse import ParseResult, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

ENGINE_VERSION = "nalu-store-v1"
DEFAULT_API_BASE = "https://n4lu.ai"
DEFAULT_EMBED_DIM = 192
MAX_JSON_BYTES = 50_000_000

_NALU_PUBLIC_HOSTS = frozenset({"n4lu.ai", "www.n4lu.ai", "n4lu.com", "www.n4lu.com"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_STORE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_ALLOWED_COL_TYPES = frozenset({"TEXT", "INTEGER", "REAL", "BLOB", "NUMERIC"})
_RESERVED_COLS = frozenset({"id", "_extra", "created_at", "updated_at"})
_WORD_RE = re.compile(r"[a-z0-9]+")
_HYPHEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)+")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")

_STOPWORDS = frozenset(
    "a an the is are was were be been being to of in on at by for with about "
    "as into from that this these those it its and or but if so than too very "
    "just can will would could should my our your their we you i me us they "
    "them he she do does did have has had not no all any".split()
)

# Compact concept clusters map related plain-English terms into shared vector slots.
_CONCEPT_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("delivery", ("ship", "shipping", "deliver", "delivery", "parcel", "package", "courier", "freight", "dispatch", "transit", "arrival", "arrive", "tracking", "postage", "fulfill", "fulfillment")),
    ("duration", ("time", "day", "days", "hour", "hours", "week", "weeks", "minute", "minutes", "second", "seconds", "duration", "eta", "schedule", "deadline", "delay", "wait", "takes", "take", "took", "long", "quick", "quickly", "soon", "timeline")),
    ("auth", ("login", "signin", "sign", "auth", "authenticate", "authentication", "password", "passcode", "credential", "session", "oauth", "token", "account", "logout", "signup", "sso", "mfa", "otp", "verify")),
    ("defect", ("bug", "error", "err", "fail", "failure", "failed", "crash", "crashed", "broken", "issue", "defect", "fault", "exception", "glitch", "fix", "debug", "broken", "timeout", "corrupt")),
    ("payment", ("pay", "payment", "price", "cost", "invoice", "bill", "billing", "refund", "charge", "subscription", "fee", "money", "budget", "receipt", "checkout", "purchase", "order", "discount")),
    ("database", ("database", "db", "sql", "sqlite", "postgres", "table", "row", "record", "store", "storage", "query", "index", "schema", "backup", "persist", "vault", "migration")),
    ("search", ("search", "find", "lookup", "retrieve", "retrieval", "vector", "embed", "embedding", "semantic", "similar", "similarity", "rank", "ranking", "match", "filter", "fts")),
    ("performance", ("fast", "slow", "speed", "latency", "performance", "optimize", "cache", "memory", "ram", "cpu", "gpu", "throughput", "benchmark", "bottleneck", "scale")),
    ("security", ("security", "secure", "encrypt", "encryption", "secret", "private", "privacy", "permission", "access", "audit", "safe", "vulnerability", "leak", "firewall", "tls", "ssl", "isolate", "isolation")),
    ("deploy", ("deploy", "deployment", "release", "publish", "production", "prod", "staging", "build", "ci", "pipeline", "server", "host", "domain", "launch", "rollout")),
    ("network", ("api", "http", "https", "endpoint", "request", "response", "webhook", "rest", "json", "network", "socket", "url", "connect", "connection", "offline", "sync")),
    ("design", ("ui", "ux", "design", "layout", "theme", "color", "button", "page", "screen", "mobile", "responsive", "dark", "light", "font", "style", "css", "html", "frontend")),
    ("code", ("code", "coding", "program", "script", "function", "class", "module", "package", "library", "refactor", "syntax", "compile", "python", "typescript", "javascript", "rust", "git", "commit", "branch", "merge")),
    ("testing", ("test", "tests", "testing", "unit", "verify", "verification", "check", "assert", "qa", "coverage", "mock", "spec", "regression")),
    ("ai", ("ai", "model", "llm", "train", "training", "checkpoint", "weights", "prompt", "agent", "inference", "chat", "assistant", "neural", "voice", "image", "video")),
    ("support", ("customer", "client", "user", "support", "help", "ticket", "question", "faq", "guide", "onboard", "feedback", "review")),
    ("planning", ("meeting", "call", "standup", "calendar", "agenda", "notes", "team", "manager", "project", "roadmap", "milestone", "plan", "task", "todo", "goal")),
    ("files", ("file", "folder", "directory", "path", "document", "doc", "docs", "readme", "note", "export", "import", "upload", "download", "pdf", "csv", "markdown", "snapshot")),
    ("food", ("food", "recipe", "cook", "cooking", "meal", "dinner", "lunch", "breakfast", "coffee", "tea", "restaurant", "bake", "ingredient", "kitchen", "smoothie", "banana")),
    ("travel", ("travel", "flight", "hotel", "trip", "city", "address", "map", "location", "route", "drive", "airport", "booking")),
    ("health", ("health", "workout", "exercise", "gym", "run", "running", "sleep", "diet", "doctor", "medicine", "wellness")),
    ("finance", ("stock", "market", "trade", "trading", "invest", "portfolio", "revenue", "profit", "tax", "accounting", "bank", "balance")),
    ("messaging", ("email", "mail", "message", "msg", "text", "sms", "phone", "notify", "notification", "alert", "reply", "send")),
    ("create", ("create", "add", "new", "make", "insert", "save", "put", "upsert", "write")),
    ("remove", ("delete", "remove", "drop", "clear", "erase", "forget", "purge", "clean")),
    ("modify", ("update", "edit", "change", "modify", "patch", "rename", "replace")),
)


def _stem(word: str) -> str:
    """Lightweight deterministic English suffix reducer."""
    w = word.lower()
    if len(w) <= 3:
        return w
    for suffix in ("ingly", "edly", "ation", "ition", "ment", "ness", "able", "ible"):
        if len(w) > len(suffix) + 2 and w.endswith(suffix):
            return w[: -len(suffix)]
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith("ing"):
        base = w[:-3]
        if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
            base = base[:-1]
        return base
    if len(w) > 4 and w.endswith("ed"):
        base = w[:-2]
        if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
            base = base[:-1]
        return base
    if len(w) > 4 and w.endswith("es") and not w.endswith(("ses", "xes", "zes", "ches", "shes")):
        return w[:-1]
    if len(w) > 4 and w.endswith("es"):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _build_concept_map() -> dict[str, tuple[str, ...]]:
    mapping: dict[str, list[str]] = {}
    for concept, terms in _CONCEPT_GROUPS:
        for term in terms:
            for key in (term, _stem(term)):
                bucket = mapping.setdefault(key, [])
                if concept not in bucket:
                    bucket.append(concept)
    return {k: tuple(v) for k, v in mapping.items()}


_MODIFIER_CONCEPTS = frozenset({"duration", "create", "remove", "modify"})
_CONCEPT_MAP = _build_concept_map()


# ---------------------------------------------------------------------------
# Private filesystem, validation, and SQLite WAL helpers
# ---------------------------------------------------------------------------

class _NoRedirectHandler(HTTPRedirectHandler):
    """Block HTTP redirects on authenticated and loopback calls."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        if fp is not None:
            try:
                fp.close()
            except OSError:
                pass
        raise HTTPError(req.full_url, code, f"Refused HTTP redirect ({code})", headers, None)


_NO_REDIRECT_OPENER = build_opener(_NoRedirectHandler())
_NOFOLLOW_FLAG = getattr(os, "O_NOFOLLOW", 0)


def _reject_symlink(path: Path, label: str = "path") -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing to follow symlink for {label}: {path}")


def _reject_sqlite_symlinks(path: Path) -> None:
    _reject_symlink(path, "SQLite file")
    for suffix in ("-wal", "-shm", "-journal"):
        _reject_symlink(Path(f"{path}{suffix}"), f"SQLite sidecar ({suffix})")


def _assert_contained(path: Path, root: Path, label: str = "store path") -> Path:
    _reject_symlink(path, label)
    root_real = root.resolve()
    target_real = path.resolve()
    if not target_real.is_relative_to(root_real):
        raise ValueError(f"{label} escapes private vault root: {path}")
    return path


def _mkdir_private(path: Path) -> Path:
    _reject_symlink(path, "directory")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def _touch_private(path: Path) -> Path:
    _reject_symlink(path, "file")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        fd = os.open(str(path), os.O_CREAT | os.O_WRONLY | _NOFOLLOW_FLAG, 0o600)
        os.close(fd)
    if os.name == "posix":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path


def _write_private_text(path: Path, text: str) -> Path:
    """Atomic 0600 text write refusing symlink targets so partial files are never left behind."""
    _reject_symlink(path, "output file")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.part")
    _reject_symlink(part, "temporary file")
    fd = os.open(str(part), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _NOFOLLOW_FLAG, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
    except Exception:
        part.unlink(missing_ok=True)
        raise
    _reject_symlink(path, "output file")
    os.replace(part, path)
    if os.name == "posix":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path


def _validate_store_name(name: str, label: str = "name") -> str:
    cleaned = str(name or "").strip()
    if not _STORE_NAME_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid {label} {name!r}. Use letters, numbers, dashes, or underscores (1-64 chars)."
        )
    return cleaned


def _validate_identifier(name: str, label: str = "identifier", *, allow_internal: bool = False) -> str:
    cleaned = str(name or "").strip()
    if not _IDENT_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid {label} {name!r}. Start with a letter or underscore and use only letters, numbers, or underscores."
        )
    low = cleaned.lower()
    if not allow_internal and (low.startswith("_nalu_") or low.startswith("sqlite_")):
        raise ValueError(f"Reserved {label} {name!r} is not allowed.")
    return cleaned


def _validate_column_type(col_type: str) -> str:
    cleaned = str(col_type or "").strip().upper()
    aliases = {"INT": "INTEGER", "STR": "TEXT", "STRING": "TEXT", "FLOAT": "REAL", "DOUBLE": "REAL", "BOOL": "INTEGER", "BOOLEAN": "INTEGER"}
    cleaned = aliases.get(cleaned, cleaned)
    if cleaned not in _ALLOWED_COL_TYPES:
        allowed = ", ".join(sorted(_ALLOWED_COL_TYPES))
        raise ValueError(f"Unsupported column type {col_type!r}. Choose one of: {allowed}.")
    return cleaned


def _has_unsafe_url_chars(raw: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in raw)


def _parse_strict_url(url: str, label: str) -> tuple[str, ParseResult]:
    raw = str(url or "")
    if _has_unsafe_url_chars(raw):
        raise ValueError(f"Invalid {label}: URL must not contain whitespace or control characters.")
    parsed = urlparse(raw)
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError(f"Invalid {label}: userinfo credentials are not allowed in URLs.")
    if parsed.query or parsed.fragment:
        raise ValueError(f"Invalid {label}: query strings and fragments are not allowed in base URLs.")
    _ = parsed.port  # Validates numeric port range if present.
    return raw.rstrip("/"), parsed


def _validate_api_base(url: str) -> str:
    """Allow only Nalu's own backend hosts or local loopback for dev/testing."""
    if url is None or url == "":
        return DEFAULT_API_BASE
    raw, parsed = _parse_strict_url(url, "backend URL")
    host = (parsed.hostname or "").lower()
    if host in _NALU_PUBLIC_HOSTS and parsed.scheme == "https":
        return raw
    if host in _LOOPBACK_HOSTS and parsed.scheme in ("http", "https"):
        return raw
    raise ValueError(
        f"Unsupported backend URL {url!r}. Only Nalu backends (n4lu.ai, n4lu.com) or local loopback are allowed."
    )


def _validate_loopback_url(url: str) -> str:
    if not url:
        raise ValueError("Local embedding server URL cannot be empty.")
    raw, parsed = _parse_strict_url(url, "loopback URL")
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in _LOOPBACK_HOSTS:
        raise ValueError(f"Local embedding server must be on loopback (127.0.0.1 / localhost); got {url!r}.")
    return raw


def _open_sqlite(path: Path, *, allowed_root: Path | None = None) -> sqlite3.Connection:
    _reject_sqlite_symlinks(path)
    if allowed_root is not None:
        _assert_contained(path, allowed_root, "SQLite store")
    _touch_private(path)
    # Use explicit transactions (isolation_level=None) so writes run under BEGIN IMMEDIATE.
    conn = sqlite3.connect(str(path), timeout=10.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA secure_delete = ON")
        conn.execute("PRAGMA synchronous = NORMAL")
        for attempt in range(12):
            try:
                cur_mode = conn.execute("PRAGMA journal_mode").fetchone()
                if not cur_mode or str(cur_mode[0]).lower() != "wal":
                    conn.execute("PRAGMA journal_mode = WAL")
                break
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if ("locked" in msg or "busy" in msg) and attempt < 11:
                    time.sleep(0.015 * (attempt + 1))
                    continue
                raise
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def _run_write(lock: threading.RLock, conn: sqlite3.Connection, fn: Callable[[], Any]) -> Any:
    """Run a SQLite write inside BEGIN IMMEDIATE so concurrent writers honor busy_timeout."""
    for attempt in range(12):
        retry = False
        with lock:
            begun = False
            try:
                conn.execute("BEGIN IMMEDIATE")
                begun = True
                result = fn()
                conn.execute("COMMIT")
                return result
            except sqlite3.OperationalError as exc:
                if begun:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                msg = str(exc).lower()
                if ("locked" in msg or "busy" in msg) and attempt < 11:
                    retry = True
                else:
                    raise
            except Exception:
                if begun:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise
        if retry:
            time.sleep(0.015 * (attempt + 1) + (threading.get_ident() % 7) * 0.002)
    raise sqlite3.OperationalError("Database remained busy after retries.")


def _clean_text(text: str) -> str:
    return _CTRL_RE.sub("", str(text or "")).strip()


def _parse_cli_value(raw: str) -> Any:
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    if re.fullmatch(r"-?(?:0|[1-9]\d*)", raw):
        return int(raw)
    if re.fullmatch(r"-?\d+\.\d+", raw):
        return float(raw)
    return raw


def _value_matches(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual is expected
    if actual == expected:
        return True
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return float(actual) == float(expected)
    if actual is None or expected is None:
        return False
    return str(actual) == str(expected)


def _format_size(num_bytes: int) -> str:
    size = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{int(num_bytes)} B"


# ---------------------------------------------------------------------------
# Local Semantic Embedder & Float32 Vector Math (usable by nalu_memory too)
# ---------------------------------------------------------------------------

def _hash_slot(key: str, dim: int) -> tuple[int, float]:
    digest = hashlib.blake2b(key.encode("utf-8"), digest_size=8).digest()
    idx = int.from_bytes(digest[:4], "little") % dim
    sign = 1.0 if (digest[4] & 1) == 0 else -1.0
    return idx, sign


def _add_concept_signal(vec: list[float], concept: str, weight: float) -> None:
    """Spread concept energy across 4 deterministic signed slots to avoid collisions."""
    dim = len(vec)
    digest = hashlib.blake2b(f"c:{concept}".encode("utf-8"), digest_size=20).digest()
    per_slot = weight / 2.0  # 4 * (w/2)^2 == w^2
    for i in range(4):
        idx = int.from_bytes(digest[i * 4 : (i + 1) * 4], "little") % dim
        sign = 1.0 if ((digest[16 + i] & 1) == 0) else -1.0
        vec[idx] += sign * per_slot


def _tokenize_for_embed(text: str) -> list[str]:
    low = _clean_text(text).lower()
    if not low:
        return []
    words = _WORD_RE.findall(low)
    # Keep hyphen-joined compounds like "sign-in" -> "signin" alongside split words.
    for compound in _HYPHEN_RE.findall(low):
        joined = compound.replace("-", "")
        if joined and joined not in words:
            words.append(joined)
    filtered = [w for w in words if w not in _STOPWORDS]
    return filtered if filtered else words


def embed_text(text: str, dim: int = DEFAULT_EMBED_DIM) -> list[float]:
    """Build a deterministic unit-normalized float32-ready semantic vector."""
    if dim <= 0:
        raise ValueError("Vector dimension must be a positive integer.")
    tokens = _tokenize_for_embed(text)
    if not tokens:
        return [0.0] * dim

    lex_vec = [0.0] * dim
    concept_vec = [0.0] * dim
    term_counts: dict[str, int] = {}
    concepts_seen: set[str] = set()

    for tok in tokens:
        term_counts[tok] = term_counts.get(tok, 0) + 1

    # Channel 1: lexical features (exact words, stems, prefixes, char 3-grams, bigrams).
    for tok, tf in term_counts.items():
        scale = 1.0 + 0.35 * math.log(tf)
        idx, sign = _hash_slot(f"w:{tok}", dim)
        lex_vec[idx] += sign * (1.6 * scale)

        root = _stem(tok)
        if root != tok:
            r_idx, r_sign = _hash_slot(f"s:{root}", dim)
            lex_vec[r_idx] += r_sign * (1.1 * scale)

        if len(tok) >= 5:
            p_idx, p_sign = _hash_slot(f"p:{tok[:4]}", dim)
            lex_vec[p_idx] += p_sign * (0.6 * scale)

        if len(tok) >= 3:
            padded = f"^{tok}$"
            for i in range(len(padded) - 2):
                g_idx, g_sign = _hash_slot(f"g:{padded[i:i + 3]}", dim)
                lex_vec[g_idx] += g_sign * (0.35 * scale)

        for probe in (tok, root):
            for concept in _CONCEPT_MAP.get(probe, ()):
                concepts_seen.add(concept)

    for i in range(len(tokens) - 1):
        b_idx, b_sign = _hash_slot(f"b:{tokens[i]}_{tokens[i + 1]}", dim)
        lex_vec[b_idx] += b_sign * 1.1

    # Channel 2: semantic concept clusters, normalized separately so longer text does not dilute meaning.
    for concept in concepts_seen:
        weight = 0.55 if concept in _MODIFIER_CONCEPTS else 1.0
        _add_concept_signal(concept_vec, concept, weight)

    lex_norm = math.sqrt(sum(v * v for v in lex_vec))
    con_sq = sum(v * v for v in concept_vec)
    con_denom = math.sqrt(con_sq + 0.5) if con_sq > 0.0 else 1.0

    vec = [0.0] * dim
    lex_scale = (0.75 / lex_norm) if lex_norm > 0.0 else 0.0
    con_scale = (1.25 / con_denom) if con_sq > 0.0 else 0.0
    for i in range(dim):
        vec[i] = lex_vec[i] * lex_scale + concept_vec[i] * con_scale

    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        return [0.0] * dim
    inv = 1.0 / norm
    return [v * inv for v in vec]


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Exact cosine similarity in [-1.0, 1.0]; returns 0.0 for empty or zero vectors."""
    if len(a) != len(b):
        raise ValueError(f"Vector dimensions do not match ({len(a)} vs {len(b)}).")
    if not a:
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    denom = math.sqrt(norm_a * norm_b)
    if denom <= 0.0:
        return 0.0
    score = dot / denom
    return max(-1.0, min(1.0, score))


def pack_vector(vec: Sequence[float]) -> bytes:
    """Pack float sequence into little-endian float32 bytes."""
    if not vec:
        return b""
    return struct.pack(f"<{len(vec)}f", *(float(x) for x in vec))


def unpack_vector(blob: bytes) -> list[float]:
    """Unpack little-endian float32 bytes back into a float list."""
    if not blob:
        return []
    if len(blob) % 4 != 0:
        raise ValueError("Corrupted vector blob: byte length must be a multiple of 4.")
    count = len(blob) // 4
    return list(struct.unpack(f"<{count}f", blob))


def _l2_normalize(values: Sequence[float]) -> list[float]:
    floats = [float(x) for x in values]
    norm = math.sqrt(sum(x * x for x in floats))
    if norm <= 0.0:
        return [0.0] * len(floats)
    inv = 1.0 / norm
    return [x * inv for x in floats]


def _read_local_api_key(nalu_home: Path | None = None) -> str:
    """Read local loopback bearer key from ~/.nalu/local_api_key if present; never leaks it."""
    env_key = os.environ.get("NALU_LOCAL_API_KEY", "")
    if env_key and not _has_unsafe_url_chars(env_key):
        return env_key
    env_home = os.environ.get("NALU_HOME", "").strip()
    base = nalu_home if nalu_home is not None else (Path(env_home) if env_home else Path.home() / ".nalu")
    key_path = base / "local_api_key"
    try:
        if key_path.is_symlink() or not key_path.is_file():
            return ""
        first_line = key_path.read_text(encoding="utf-8").splitlines()[0].strip()
        if first_line and not _has_unsafe_url_chars(first_line):
            return first_line
    except (OSError, IndexError, UnicodeError):
        pass
    return ""


def llama_server_embed(
    text: str,
    *,
    base_url: str | None = None,
    timeout: float = 2.0,
) -> list[float] | None:
    """Optional loopback llama-server /embedding hook; returns None if unavailable."""
    port = os.environ.get("NALU_FAST_CPU_PORT", "18099").strip() or "18099"
    target = base_url if base_url is not None else (os.environ.get("NALU_EMBED_URL") or f"http://127.0.0.1:{port}")
    try:
        safe_base = _validate_loopback_url(target)
    except ValueError:
        return None
    body = json.dumps({"content": _clean_text(text)}).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "nalu-store"}
    local_key = _read_local_api_key()
    if local_key:
        headers["Authorization"] = f"Bearer {local_key}"
    req = Request(
        f"{safe_base}/embedding",
        data=body,
        headers=headers,
        method="POST",
    )
    try:
        with _NO_REDIRECT_OPENER.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read(4_000_000).decode("utf-8", errors="replace"))
    except HTTPError as exc:
        exc.close()
        return None
    except (URLError, OSError, ValueError):
        return None

    raw_vec: Any = None
    if isinstance(data, dict):
        raw_vec = data.get("embedding")
    elif isinstance(data, list) and data and isinstance(data[0], dict):
        raw_vec = data[0].get("embedding")
    if isinstance(raw_vec, list) and raw_vec and isinstance(raw_vec[0], list):
        raw_vec = raw_vec[0]
    if not isinstance(raw_vec, list) or not raw_vec:
        return None
    try:
        return _l2_normalize(raw_vec)
    except (TypeError, ValueError):
        return None


def make_embedder(
    *,
    dim: int = DEFAULT_EMBED_DIM,
    use_llama_server: bool = False,
    llama_url: str | None = None,
    timeout: float = 2.0,
) -> Callable[[str], list[float]]:
    """Return an embedder function, optionally trying local llama-server first."""
    if not use_llama_server:
        return lambda text: embed_text(text, dim=dim)

    def _embed(text: str) -> list[float]:
        remote = llama_server_embed(text, base_url=llama_url, timeout=timeout)
        return remote if remote is not None else embed_text(text, dim=dim)

    return _embed


# ---------------------------------------------------------------------------
# Nalu Backend Account Session & Isolation
# ---------------------------------------------------------------------------

def _read_json_dict(path: Path) -> dict[str, Any]:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        pass
    return {}


class NaluAccountContext:
    """Resolves the active Nalu account session and isolates its private local vault.

    Reads ~/.nalu/cli.json (or NALU_HOME/cli.json) and NALU_TOKEN / NALU_API_BASE.
    Tokens are never printed, logged, or written into stores or exports.
    """

    def __init__(
        self,
        *,
        nalu_home: str | Path | None = None,
        token: str | None = None,
        api_base: str | None = None,
    ) -> None:
        env_home = os.environ.get("NALU_HOME", "").strip()
        self.nalu_home = Path(nalu_home) if nalu_home is not None else (Path(env_home) if env_home else Path.home() / ".nalu")
        self.cli_config_path = self.nalu_home / "cli.json"

        cfg = _read_json_dict(self.cli_config_path)
        file_token = str(cfg.get("token") or cfg.get("accessToken") or cfg.get("sessionToken") or "").strip()

        # Secondary fallback to Nalu's /memory share session if cli.json has no token.
        if not file_token and token is None and not os.environ.get("NALU_TOKEN", "").strip():
            line_cfg = _read_json_dict(self.nalu_home / "chat_memory_line.json")
            file_token = str(line_cfg.get("token") or "").strip()

        if token is not None:
            resolved_token = str(token).strip()
            token_from_file = bool(resolved_token and resolved_token == file_token)
        else:
            env_token = os.environ.get("NALU_TOKEN", "").strip()
            if env_token:
                resolved_token = env_token
                token_from_file = env_token == file_token
            else:
                resolved_token = file_token
                token_from_file = bool(file_token)

        cfg_base = cfg.get("apiBase") or cfg.get("api_base") or cfg.get("site") or cfg.get("url") or ""
        env_base = os.environ.get("NALU_API_BASE")
        if api_base is not None:
            raw_base = api_base
        elif env_base is not None and env_base != "":
            raw_base = env_base
        elif cfg_base != "":
            raw_base = str(cfg_base)
        else:
            raw_base = DEFAULT_API_BASE
        self.api_base = _validate_api_base(raw_base)
        self.api_host = urlparse(self.api_base).netloc or "n4lu.ai"

        # Keep token strictly private.
        self._token = resolved_token

        # Only reuse cached user metadata from cli.json if the active token matches it.
        user_id = ""
        display_name = ""
        if token_from_file:
            user_obj = cfg.get("user") if isinstance(cfg.get("user"), dict) else {}
            user_id = str(user_obj.get("id") or user_obj.get("email") or cfg.get("userId") or cfg.get("email") or "").strip().lower()
            display_name = str(user_obj.get("displayName") or user_obj.get("name") or cfg.get("displayName") or user_id).strip()
        self.user_id = user_id
        self.display_name = display_name

        self.account_id = self._derive_account_id()
        self.stores_root = self.nalu_home / "stores"
        self.store_dir = self.stores_root / self.account_id
        self.db_dir = self.store_dir / "databases"
        self.vector_dir = self.store_dir / "vectors"

    def _derive_account_id(self) -> str:
        if not self._token:
            return "local"
        if self.user_id:
            seed = f"nalu-user-v1:{self.api_host}:{self.user_id}"
        else:
            seed = f"nalu-token-v1:{self.api_host}:{self._token}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
        return f"acct_{digest}"

    @property
    def signed_in(self) -> bool:
        return bool(self._token)

    def _verify_vault_dirs(self) -> None:
        for label, d in (
            ("stores root", self.stores_root),
            ("account vault", self.store_dir),
            ("databases dir", self.db_dir),
            ("vectors dir", self.vector_dir),
        ):
            _reject_symlink(d, label)
        if self.stores_root.exists():
            root_real = self.stores_root.resolve()
            for label, d in (
                ("account vault", self.store_dir),
                ("databases dir", self.db_dir),
                ("vectors dir", self.vector_dir),
            ):
                if d.exists() and not d.resolve().is_relative_to(root_real):
                    raise ValueError(f"{label} escapes private stores root: {d}")
            if self.store_dir.exists():
                vault_real = self.store_dir.resolve()
                for label, d in (("databases dir", self.db_dir), ("vectors dir", self.vector_dir)):
                    if d.exists() and not d.resolve().is_relative_to(vault_real):
                        raise ValueError(f"{label} escapes private account vault: {d}")

    def ensure_dirs(self) -> Path:
        self._verify_vault_dirs()
        _mkdir_private(self.nalu_home)
        _mkdir_private(self.stores_root)
        _mkdir_private(self.store_dir)
        _mkdir_private(self.db_dir)
        _mkdir_private(self.vector_dir)
        self._verify_vault_dirs()
        return self.store_dir

    def _auth_headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "User-Agent": "nalu-store"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def __repr__(self) -> str:
        mode = "account" if self.signed_in else "offline"
        return f"NaluAccountContext(mode={mode!r}, host={self.api_host!r}, account_id={self.account_id!r})"

    def account_status(self, *, verify: bool = False, timeout: float = 3.0) -> dict[str, Any]:
        """Return plain-English account status; never includes any raw token."""
        if not self.signed_in:
            return {
                "signed_in": False,
                "verified": False,
                "mode": "offline",
                "host": self.api_host,
                "account_id": self.account_id,
                "user": "",
                "store_dir": str(self.store_dir),
                "summary": "Local offline account — sign in anytime with nalu auth",
                "error": "",
            }

        verified = False
        user_label = self.display_name or self.user_id
        error = ""
        summary = f"Signed in to {self.api_host} — isolated personal vault"

        if verify:
            body = json.dumps({"action": "me"}).encode("utf-8")
            req = Request(f"{self.api_base}/api/auth", data=body, headers=self._auth_headers(), method="POST")
            try:
                with _NO_REDIRECT_OPENER.open(req, timeout=timeout) as resp:
                    payload = json.loads(resp.read(200_000).decode("utf-8", errors="replace"))
                user_obj = payload.get("user") if isinstance(payload, dict) else None
                if isinstance(user_obj, dict) and user_obj.get("id"):
                    verified = True
                    user_label = str(user_obj.get("displayName") or user_obj.get("id"))
                    summary = f"Signed in to {self.api_host} — isolated personal vault ({user_label})"
                else:
                    error = "Session expired or invalid."
                    summary = f"Session expired on {self.api_host} — sign in again with nalu auth"
            except HTTPError as exc:
                code = exc.code
                exc.close()
                error = f"Backend returned HTTP {code}."
                if code in (401, 403):
                    summary = f"Session expired on {self.api_host} — sign in again with nalu auth"
                else:
                    summary = f"Signed in to {self.api_host} — isolated personal vault (offline right now)"
            except (URLError, OSError, ValueError):
                error = "Backend unreachable; using local vault offline."
                summary = f"Signed in to {self.api_host} — isolated personal vault (offline right now)"

        return {
            "signed_in": True,
            "verified": verified,
            "mode": "account",
            "host": self.api_host,
            "account_id": self.account_id,
            "user": user_label,
            "store_dir": str(self.store_dir),
            "summary": summary,
            "error": error,
        }

    def db_path(self, name: str) -> Path:
        safe = _validate_store_name(name, "database name")
        self.ensure_dirs()
        target = self.db_dir / f"{safe}.sqlite"
        _reject_sqlite_symlinks(target)
        return _assert_contained(target, self.store_dir, "database path")

    def vector_path(self, collection: str) -> Path:
        safe = _validate_store_name(collection, "collection name")
        self.ensure_dirs()
        target = self.vector_dir / f"{safe}.sqlite"
        _reject_sqlite_symlinks(target)
        return _assert_contained(target, self.store_dir, "vector store path")

    def open_db(self, name: str = "default") -> NaluDB:
        return NaluDB(name, account=self)

    def open_vector(
        self,
        collection: str = "default",
        *,
        dim: int = DEFAULT_EMBED_DIM,
        embed_fn: Callable[[str], list[float]] | None = None,
    ) -> NaluVectorStore:
        return NaluVectorStore(collection, account=self, dim=dim, embed_fn=embed_fn)

    def list_databases(self) -> list[dict[str, Any]]:
        self._verify_vault_dirs()
        if not self.db_dir.is_dir():
            return []
        vault_real = self.store_dir.resolve()
        items: list[dict[str, Any]] = []
        for path in sorted(self.db_dir.glob("*.sqlite")):
            if not _STORE_NAME_RE.fullmatch(path.stem):
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(vault_real):
                continue
            db = NaluDB(path.stem, account=self)
            try:
                items.append(db.stats())
            finally:
                db.close()
        return items

    def list_collections(self) -> list[dict[str, Any]]:
        self._verify_vault_dirs()
        if not self.vector_dir.is_dir():
            return []
        vault_real = self.store_dir.resolve()
        items: list[dict[str, Any]] = []
        for path in sorted(self.vector_dir.glob("*.sqlite")):
            if not _STORE_NAME_RE.fullmatch(path.stem):
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(vault_real):
                continue
            store = NaluVectorStore(path.stem, account=self)
            try:
                items.append(store.stats())
            finally:
                store.close()
        return items

    def sync_manifest(self) -> dict[str, Any]:
        """Build an account-scoped integrity manifest for local or Nalu-backend sync."""
        self.ensure_dirs()
        databases: list[dict[str, Any]] = []
        for info in self.list_databases():
            p = Path(info["path"])
            databases.append(
                {
                    "name": info["name"],
                    "tables": info["table_count"],
                    "rows": info["total_rows"],
                    "size_bytes": info["size_bytes"],
                    "sha256": _file_sha256(p),
                    "updated_at": round(p.stat().st_mtime, 3) if p.is_file() else 0.0,
                }
            )
        collections: list[dict[str, Any]] = []
        for info in self.list_collections():
            p = Path(info["path"])
            collections.append(
                {
                    "name": info["collection"],
                    "count": info["count"],
                    "dim": info["dim"],
                    "size_bytes": info["size_bytes"],
                    "sha256": _file_sha256(p),
                    "updated_at": round(p.stat().st_mtime, 3) if p.is_file() else 0.0,
                }
            )
        return {
            "engine": ENGINE_VERSION,
            "account_id": self.account_id,
            "mode": "account" if self.signed_in else "offline",
            "host": self.api_host,
            "generated_at": time.time(),
            "databases": databases,
            "collections": collections,
        }

    def export_snapshot(self, dest_path: str | Path) -> dict[str, Any]:
        """Export every database and vector collection in this account vault to one verified JSON file."""
        self.ensure_dirs()
        dbs_payload: dict[str, Any] = {}
        for info in self.list_databases():
            db = NaluDB(info["name"], account=self)
            try:
                dbs_payload[info["name"]] = db._export_payload()
            finally:
                db.close()

        vecs_payload: dict[str, Any] = {}
        for info in self.list_collections():
            store = NaluVectorStore(info["collection"], account=self)
            try:
                vecs_payload[info["collection"]] = store._export_records(include_vectors=False)
            finally:
                store.close()

        payload = {"databases": dbs_payload, "collections": vecs_payload}
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        checksum = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        envelope = {
            "engine": ENGINE_VERSION,
            "schema_version": 1,
            "account_id": self.account_id,
            "exported_at": time.time(),
            "sha256": checksum,
            "payload": payload,
        }
        out = Path(dest_path).expanduser()
        _write_private_text(out, json.dumps(envelope, indent=2, ensure_ascii=False) + "\n")
        return {
            "path": str(out),
            "account_id": self.account_id,
            "databases": len(dbs_payload),
            "collections": len(vecs_payload),
            "sha256": checksum,
        }

    def import_snapshot(self, src_path: str | Path, *, overwrite: bool = False) -> dict[str, Any]:
        """Verify and import an account snapshot into this account's isolated vault."""
        src = Path(src_path).expanduser()
        if not src.is_file():
            raise FileNotFoundError(f"Snapshot file not found: {src}")
        if src.stat().st_size > MAX_JSON_BYTES:
            raise ValueError("Snapshot file is too large to import safely.")
        envelope = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(envelope, dict) or envelope.get("engine") != ENGINE_VERSION:
            raise ValueError("This file is not a valid Nalu store snapshot.")
        payload = envelope.get("payload")
        expected = str(envelope.get("sha256") or "")
        if not isinstance(payload, dict) or not expected:
            raise ValueError("Snapshot is missing its data or integrity checksum.")
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        actual = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(actual, expected):
            raise ValueError("Snapshot checksum failed: the file was modified or corrupted.")

        self.ensure_dirs()
        db_count = 0
        row_count = 0
        for db_name, db_data in (payload.get("databases") or {}).items():
            safe_name = _validate_store_name(db_name, "database name")
            db = NaluDB(safe_name, account=self)
            try:
                res = db._import_payload(db_data, overwrite=overwrite)
                db_count += 1
                row_count += res["rows"]
            finally:
                db.close()

        col_count = 0
        vec_count = 0
        for col_name, records in (payload.get("collections") or {}).items():
            safe_col = _validate_store_name(col_name, "collection name")
            store = NaluVectorStore(safe_col, account=self)
            try:
                if overwrite:
                    store.clear()
                res = store._import_records(records, deduplicate=not overwrite)
                col_count += 1
                vec_count += res["imported"]
            finally:
                store.close()

        return {
            "account_id": self.account_id,
            "databases": db_count,
            "rows": row_count,
            "collections": col_count,
            "vectors": vec_count,
        }


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def default_account() -> NaluAccountContext:
    return NaluAccountContext()


# ---------------------------------------------------------------------------
# Own-Engine Local Database (NaluDB)
# ---------------------------------------------------------------------------

class NaluDB:
    """Private local SQLite WAL database supporting both typed and flexible tables."""

    def __init__(
        self,
        name: str = "default",
        *,
        account: NaluAccountContext | None = None,
        path: str | Path | None = None,
    ) -> None:
        self.account = account or default_account()
        if path is not None:
            self.path = Path(path).expanduser()
            self.name = self.path.stem
            allowed_root: Path | None = None
        else:
            self.name = _validate_store_name(name, "database name")
            self.path = self.account.db_path(self.name)
            allowed_root = self.account.store_dir
        self._lock = threading.RLock()
        self._conn = _open_sqlite(self.path, allowed_root=allowed_root)
        self._init_catalog()

    def _init_catalog(self) -> None:
        with self._lock:
            exists = self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = '_nalu_tables'"
            ).fetchone()
        if exists is not None:
            return
        ddl = (
            "CREATE TABLE IF NOT EXISTS _nalu_tables ("
            "name TEXT PRIMARY KEY, "
            "mode TEXT NOT NULL, "
            "schema_json TEXT NOT NULL, "
            "created_at REAL NOT NULL)"
        )
        _run_write(self._lock, self._conn, lambda: self._conn.execute(ddl))

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def __enter__(self) -> NaluDB:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _table_meta(self, table: str) -> dict[str, Any] | None:
        safe = _validate_identifier(table, "table name")
        with self._lock:
            row = self._conn.execute(
                "SELECT name, mode, schema_json, created_at FROM _nalu_tables WHERE name = ?",
                (safe,),
            ).fetchone()
        if not row:
            return None
        return {
            "name": row["name"],
            "mode": row["mode"],
            "columns": json.loads(row["schema_json"]),
            "created_at": row["created_at"],
        }

    def create_table(self, table: str, columns: dict[str, str] | None = None) -> dict[str, Any]:
        """Create a flexible JSON table or a typed-column table (idempotent)."""
        safe = _validate_identifier(table, "table name")
        existing = self._table_meta(safe)
        if existing is not None:
            return existing

        now = time.time()
        clean_cols: dict[str, str] = {}
        if columns:
            for col_name, col_type in columns.items():
                c_name = _validate_identifier(col_name, "column name")
                if c_name in _RESERVED_COLS:
                    continue
                clean_cols[c_name] = _validate_column_type(col_type)

        mode = "typed" if clean_cols else "doc"
        if mode == "typed":
            col_defs = ", ".join(f'"{c}" {t}' for c, t in clean_cols.items())
            create_sql = (
                f'CREATE TABLE IF NOT EXISTS "{safe}" ('
                f"id TEXT PRIMARY KEY, {col_defs}, "
                f"_extra TEXT NOT NULL DEFAULT '{{}}', "
                f"created_at REAL NOT NULL, updated_at REAL NOT NULL)"
            )
        else:
            create_sql = (
                f'CREATE TABLE IF NOT EXISTS "{safe}" ('
                f"id TEXT PRIMARY KEY, data TEXT NOT NULL, "
                f"created_at REAL NOT NULL, updated_at REAL NOT NULL)"
            )

        def _tx() -> None:
            self._conn.execute(create_sql)
            self._conn.execute(
                "INSERT OR IGNORE INTO _nalu_tables (name, mode, schema_json, created_at) VALUES (?, ?, ?, ?)",
                (safe, mode, json.dumps(clean_cols), now),
            )

        _run_write(self._lock, self._conn, _tx)
        return {"name": safe, "mode": mode, "columns": clean_cols, "created_at": now}

    def list_tables(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT name FROM _nalu_tables ORDER BY name").fetchall()
        return [str(r["name"]) for r in rows]

    def _decode_row(self, meta: dict[str, Any], row: sqlite3.Row) -> dict[str, Any]:
        if meta["mode"] == "doc":
            record = json.loads(row["data"])
            if not isinstance(record, dict):
                record = {"value": record}
            record["id"] = row["id"]
            return record
        extra = json.loads(row["_extra"])
        record = dict(extra) if isinstance(extra, dict) else {}
        for col in meta["columns"]:
            record[col] = row[col]
        record["id"] = row["id"]
        return record

    def _write_record(
        self,
        table: str,
        record: dict[str, Any],
        *,
        record_id: str | None = None,
        allow_replace: bool,
    ) -> dict[str, Any]:
        if not isinstance(record, dict):
            raise ValueError("Record must be a JSON object (Python dict).")
        safe = _validate_identifier(table, "table name")
        meta = self._table_meta(safe) or self.create_table(safe)
        raw_id = record_id if record_id is not None else record.get("id")
        rec_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else f"rec_{os.urandom(6).hex()}"
        body = {k: v for k, v in record.items() if k != "id"}
        now = time.time()

        def _tx() -> dict[str, Any]:
            check_sql = f'SELECT created_at FROM "{safe}" WHERE id = ?'
            prev = self._conn.execute(check_sql, (rec_id,)).fetchone()
            if prev is not None and not allow_replace:
                raise ValueError(f"Record {rec_id!r} already exists in table {safe!r}.")
            created = float(prev["created_at"]) if prev is not None else now

            if meta["mode"] == "doc":
                payload = json.dumps(body, ensure_ascii=False)
                sql = (
                    f'INSERT OR REPLACE INTO "{safe}" (id, data, created_at, updated_at) '
                    f"VALUES (?, ?, ?, ?)"
                )
                self._conn.execute(sql, (rec_id, payload, created, now))
            else:
                cols = list(meta["columns"].keys())
                extra = {k: v for k, v in body.items() if k not in meta["columns"]}
                col_names = ", ".join(["id", *(f'"{c}"' for c in cols), "_extra", "created_at", "updated_at"])
                placeholders = ", ".join("?" for _ in range(len(cols) + 4))
                values = [rec_id, *(body.get(c) for c in cols), json.dumps(extra, ensure_ascii=False), created, now]
                sql = f'INSERT OR REPLACE INTO "{safe}" ({col_names}) VALUES ({placeholders})'
                self._conn.execute(sql, values)
            return {"id": rec_id, **body}

        return _run_write(self._lock, self._conn, _tx)

    def put(self, table: str, record: dict[str, Any], *, id: str | None = None) -> dict[str, Any]:
        """Insert or update a record; creates the table automatically if needed."""
        return self._write_record(table, record, record_id=id, allow_replace=True)

    def insert(self, table: str, record: dict[str, Any], *, id: str | None = None) -> dict[str, Any]:
        """Insert a new record; raises ValueError if the id already exists."""
        return self._write_record(table, record, record_id=id, allow_replace=False)

    def get(self, table: str, record_id: str) -> dict[str, Any] | None:
        safe = _validate_identifier(table, "table name")
        meta = self._table_meta(safe)
        if meta is None:
            return None
        sql = f'SELECT * FROM "{safe}" WHERE id = ?'
        with self._lock:
            row = self._conn.execute(sql, (str(record_id),)).fetchone()
        return self._decode_row(meta, row) if row is not None else None

    def update(self, table: str, record_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        """Merge fields into an existing record; returns None if the record does not exist."""
        if not isinstance(patch, dict):
            raise ValueError("Update patch must be a dict.")
        existing = self.get(table, record_id)
        if existing is None:
            return None
        merged = {**existing, **patch}
        merged.pop("id", None)
        return self.put(table, merged, id=str(record_id))

    def delete(self, table: str, record_id: str) -> bool:
        safe = _validate_identifier(table, "table name")
        if self._table_meta(safe) is None:
            return False
        sql = f'DELETE FROM "{safe}" WHERE id = ?'
        cur = _run_write(self._lock, self._conn, lambda: self._conn.execute(sql, (str(record_id),)))
        return cur.rowcount > 0

    def query(
        self,
        table: str,
        *,
        where: dict[str, Any] | None = None,
        sort_by: str | None = None,
        descending: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Filter, sort, and paginate records safely without raw SQL strings."""
        safe = _validate_identifier(table, "table name")
        meta = self._table_meta(safe)
        if meta is None:
            return []
        if limit < 0 or offset < 0:
            raise ValueError("limit and offset must be non-negative.")

        sql = f'SELECT * FROM "{safe}" ORDER BY created_at ASC, id ASC'
        with self._lock:
            rows = self._conn.execute(sql).fetchall()

        results: list[tuple[dict[str, Any], float, float]] = []
        for row in rows:
            rec = self._decode_row(meta, row)
            if where:
                matched = True
                for key, expected in where.items():
                    if key not in rec or not _value_matches(rec[key], expected):
                        matched = False
                        break
                if not matched:
                    continue
            results.append((rec, float(row["created_at"]), float(row["updated_at"])))

        if sort_by:
            field = str(sort_by)

            def _sort_key(item: tuple[dict[str, Any], float, float]) -> tuple[int, Any]:
                rec, created, updated = item
                if field == "created_at":
                    return (0, created)
                if field == "updated_at":
                    return (0, updated)
                val = rec.get(field)
                if val is None:
                    return (1, "")
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    return (0, float(val))
                return (0, str(val).lower())

            results.sort(key=_sort_key, reverse=descending)
        elif descending:
            results.reverse()

        sliced = results[offset : offset + limit] if limit > 0 else []
        return [rec for rec, _, _ in sliced]

    def count(self, table: str, *, where: dict[str, Any] | None = None) -> int:
        safe = _validate_identifier(table, "table name")
        if self._table_meta(safe) is None:
            return 0
        if where:
            return len(self.query(safe, where=where, limit=10_000_000))
        sql = f'SELECT COUNT(*) FROM "{safe}"'
        with self._lock:
            row = self._conn.execute(sql).fetchone()
        return int(row[0]) if row else 0

    def stats(self) -> dict[str, Any]:
        tables = self.list_tables()
        per_table = {t: self.count(t) for t in tables}
        with self._lock:
            mode_row = self._conn.execute("PRAGMA journal_mode").fetchone()
        journal = str(mode_row[0]).lower() if mode_row else "unknown"
        size_bytes = self.path.stat().st_size if self.path.is_file() else 0
        return {
            "name": self.name,
            "path": str(self.path),
            "journal_mode": journal,
            "size_bytes": size_bytes,
            "table_count": len(tables),
            "tables": per_table,
            "total_rows": sum(per_table.values()),
        }

    def backup(self, dest_path: str | Path) -> Path:
        """Create an atomic WAL-safe SQLite backup file."""
        dest = Path(dest_path).expanduser()
        _reject_sqlite_symlinks(dest)
        _touch_private(dest)
        dst_conn = sqlite3.connect(str(dest), timeout=5.0)
        try:
            with self._lock:
                self._conn.backup(dst_conn)
        finally:
            dst_conn.close()
        if os.name == "posix":
            try:
                os.chmod(dest, 0o600)
            except OSError:
                pass
        return dest

    def _export_payload(self) -> dict[str, Any]:
        tables_out: dict[str, Any] = {}
        for name in self.list_tables():
            meta = self._table_meta(name)
            if meta is None:
                continue
            tables_out[name] = {
                "mode": meta["mode"],
                "columns": meta["columns"],
                "rows": self.query(name, limit=10_000_000),
            }
        return {"engine": ENGINE_VERSION, "database": self.name, "exported_at": time.time(), "tables": tables_out}

    def export_json(self, dest_path: str | Path) -> dict[str, Any]:
        payload = self._export_payload()
        out = Path(dest_path).expanduser()
        _write_private_text(out, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        total_rows = sum(len(t["rows"]) for t in payload["tables"].values())
        return {"path": str(out), "database": self.name, "tables": len(payload["tables"]), "rows": total_rows}

    def _import_payload(self, data: dict[str, Any], *, overwrite: bool = False) -> dict[str, Any]:
        if not isinstance(data, dict) or not isinstance(data.get("tables"), dict):
            raise ValueError("Invalid database export format: expected a 'tables' mapping.")
        imported_tables = 0
        imported_rows = 0
        for raw_name, tdata in data["tables"].items():
            safe = _validate_identifier(raw_name, "table name")
            if not isinstance(tdata, dict):
                continue
            columns = tdata.get("columns") if isinstance(tdata.get("columns"), dict) else None
            if overwrite and self._table_meta(safe) is not None:
                drop_sql = f'DROP TABLE IF EXISTS "{safe}"'

                def _drop(s: str = drop_sql, n: str = safe) -> None:
                    self._conn.execute(s)
                    self._conn.execute("DELETE FROM _nalu_tables WHERE name = ?", (n,))

                _run_write(self._lock, self._conn, _drop)
            self.create_table(safe, columns=columns or None)
            rows = tdata.get("rows") if isinstance(tdata.get("rows"), list) else []
            for rec in rows:
                if isinstance(rec, dict):
                    self.put(safe, rec)
                    imported_rows += 1
            imported_tables += 1
        return {"database": self.name, "tables": imported_tables, "rows": imported_rows}

    def import_json(self, src_path: str | Path, *, overwrite: bool = False) -> dict[str, Any]:
        src = Path(src_path).expanduser()
        if not src.is_file():
            raise FileNotFoundError(f"Import file not found: {src}")
        if src.stat().st_size > MAX_JSON_BYTES:
            raise ValueError("Import file is too large.")
        data = json.loads(src.read_text(encoding="utf-8"))
        return self._import_payload(data, overwrite=overwrite)


# ---------------------------------------------------------------------------
# Own-Engine Local Vector Store (NaluVectorStore)
# ---------------------------------------------------------------------------

class NaluVectorStore:
    """Private local vector + FTS5 hybrid search engine inside SQLite WAL."""

    def __init__(
        self,
        collection: str = "default",
        *,
        account: NaluAccountContext | None = None,
        path: str | Path | None = None,
        dim: int = DEFAULT_EMBED_DIM,
        embed_fn: Callable[[str], list[float]] | None = None,
    ) -> None:
        if dim <= 0:
            raise ValueError("Vector dimension must be positive.")
        self.account = account or default_account()
        if path is not None:
            self.path = Path(path).expanduser()
            self.collection = self.path.stem
            allowed_root: Path | None = None
        else:
            self.collection = _validate_store_name(collection, "collection name")
            self.path = self.account.vector_path(self.collection)
            allowed_root = self.account.store_dir
        self.dim = dim
        self._embed_fn: Callable[[str], list[float]] = embed_fn or (lambda txt: embed_text(txt, dim=self.dim))
        self._lock = threading.RLock()
        self._conn = _open_sqlite(self.path, allowed_root=allowed_root)
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            ready = self._conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name IN ('_nalu_meta', 'vectors', 'vectors_fts')"
            ).fetchone()
        if ready is not None and int(ready[0]) == 3:
            return
        now = time.time()

        def _tx() -> None:
            self._conn.execute("CREATE TABLE IF NOT EXISTS _nalu_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS vectors ("
                "id TEXT PRIMARY KEY, "
                "text TEXT NOT NULL, "
                "content_hash TEXT NOT NULL, "
                "meta_json TEXT NOT NULL, "
                "dim INTEGER NOT NULL, "
                "vec BLOB NOT NULL, "
                "created_at REAL NOT NULL, "
                "updated_at REAL NOT NULL)"
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_vectors_hash ON vectors(content_hash)")
            self._conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS vectors_fts "
                "USING fts5(id UNINDEXED, text, meta_text, tokenize='unicode61')"
            )
            self._conn.execute("INSERT OR IGNORE INTO _nalu_meta VALUES ('engine', ?)", (ENGINE_VERSION,))
            self._conn.execute("INSERT OR IGNORE INTO _nalu_meta VALUES ('collection', ?)", (self.collection,))
            self._conn.execute("INSERT OR IGNORE INTO _nalu_meta VALUES ('dim', ?)", (str(self.dim),))
            self._conn.execute("INSERT OR IGNORE INTO _nalu_meta VALUES ('created_at', ?)", (str(now),))

        _run_write(self._lock, self._conn, _tx)

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def __enter__(self) -> NaluVectorStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @staticmethod
    def _content_hash(text: str) -> str:
        norm = " ".join(_clean_text(text).split())
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()

    @staticmethod
    def _meta_text(metadata: dict[str, Any]) -> str:
        parts = [f"{k} {v}" for k, v in metadata.items() if v is not None]
        return " ".join(parts)

    def _compute_embedding(self, text: str) -> list[float]:
        vec = [float(x) for x in self._embed_fn(text)]
        if not vec:
            raise ValueError("Embedder returned an empty vector.")
        return vec

    def upsert(
        self,
        text: str,
        *,
        id: str | None = None,
        metadata: dict[str, Any] | None = None,
        deduplicate: bool = True,
        vector: Sequence[float] | None = None,
    ) -> dict[str, Any]:
        """Store or update text, metadata, float32 vector, and FTS5 index atomically."""
        cleaned = _clean_text(text)
        if not cleaned:
            raise ValueError("Cannot store empty text in a vector collection.")
        meta = dict(metadata) if metadata else {}
        c_hash = self._content_hash(cleaned)
        now = time.time()

        # Pre-compute vector outside the write lock when a fresh insert is likely.
        pinned_id = str(id).strip() if id is not None and str(id).strip() else None
        pre_vec: list[float] | None = [float(x) for x in vector] if vector is not None else None
        if pre_vec is None:
            need_embed = True
            if deduplicate:
                with self._lock:
                    if pinned_id is None:
                        hit = self._conn.execute(
                            "SELECT 1 FROM vectors WHERE content_hash = ? LIMIT 1", (c_hash,)
                        ).fetchone()
                    else:
                        hit = self._conn.execute(
                            "SELECT 1 FROM vectors WHERE id = ? AND content_hash = ? LIMIT 1",
                            (pinned_id, c_hash),
                        ).fetchone()
                need_embed = hit is None
            if need_embed:
                pre_vec = self._compute_embedding(cleaned)

        def _tx() -> dict[str, Any]:
            if deduplicate:
                if pinned_id is None:
                    existing = self._conn.execute(
                        "SELECT id, meta_json, dim FROM vectors WHERE content_hash = ? LIMIT 1",
                        (c_hash,),
                    ).fetchone()
                else:
                    existing = self._conn.execute(
                        "SELECT id, meta_json, dim FROM vectors WHERE id = ? AND content_hash = ? LIMIT 1",
                        (pinned_id, c_hash),
                    ).fetchone()
                if existing is not None:
                    prev_meta = json.loads(existing["meta_json"])
                    merged = {**prev_meta, **meta} if isinstance(prev_meta, dict) else meta
                    ex_id = str(existing["id"])
                    self._conn.execute(
                        "UPDATE vectors SET meta_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(merged, ensure_ascii=False), now, ex_id),
                    )
                    self._conn.execute("DELETE FROM vectors_fts WHERE id = ?", (ex_id,))
                    self._conn.execute(
                        "INSERT INTO vectors_fts (id, text, meta_text) VALUES (?, ?, ?)",
                        (ex_id, cleaned, self._meta_text(merged)),
                    )
                    return {
                        "id": ex_id,
                        "text": cleaned,
                        "metadata": merged,
                        "content_hash": c_hash,
                        "dim": int(existing["dim"]),
                        "deduplicated": True,
                    }

            item_id = pinned_id or f"vec_{os.urandom(6).hex()}"
            vec = pre_vec if pre_vec is not None else self._compute_embedding(cleaned)
            blob = pack_vector(vec)
            meta_json = json.dumps(meta, ensure_ascii=False)
            meta_txt = self._meta_text(meta)
            prev = self._conn.execute("SELECT created_at FROM vectors WHERE id = ?", (item_id,)).fetchone()
            created = float(prev["created_at"]) if prev is not None else now
            self._conn.execute(
                "INSERT OR REPLACE INTO vectors "
                "(id, text, content_hash, meta_json, dim, vec, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (item_id, cleaned, c_hash, meta_json, len(vec), blob, created, now),
            )
            self._conn.execute("DELETE FROM vectors_fts WHERE id = ?", (item_id,))
            self._conn.execute(
                "INSERT INTO vectors_fts (id, text, meta_text) VALUES (?, ?, ?)",
                (item_id, cleaned, meta_txt),
            )
            return {
                "id": item_id,
                "text": cleaned,
                "metadata": meta,
                "content_hash": c_hash,
                "dim": len(vec),
                "deduplicated": False,
            }

        return _run_write(self._lock, self._conn, _tx)

    def get(self, item_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, text, content_hash, meta_json, dim, created_at, updated_at FROM vectors WHERE id = ?",
                (str(item_id),),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "text": row["text"],
            "content_hash": row["content_hash"],
            "metadata": json.loads(row["meta_json"]),
            "dim": int(row["dim"]),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def delete(self, item_id: str) -> bool:
        def _tx() -> int:
            cur = self._conn.execute("DELETE FROM vectors WHERE id = ?", (str(item_id),))
            self._conn.execute("DELETE FROM vectors_fts WHERE id = ?", (str(item_id),))
            return cur.rowcount

        return bool(_run_write(self._lock, self._conn, _tx))

    def clear(self) -> int:
        def _tx() -> int:
            cur = self._conn.execute("DELETE FROM vectors")
            self._conn.execute("DELETE FROM vectors_fts")
            return cur.rowcount

        return int(_run_write(self._lock, self._conn, _tx))

    def count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM vectors").fetchone()
        return int(row[0]) if row else 0

    def list_collections(self) -> list[dict[str, Any]]:
        return self.account.list_collections()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            mode_row = self._conn.execute("PRAGMA journal_mode").fetchone()
            dim_row = self._conn.execute("SELECT dim FROM vectors LIMIT 1").fetchone()
            meta_dim = self._conn.execute("SELECT value FROM _nalu_meta WHERE key = 'dim'").fetchone()
        stored_dim = int(dim_row["dim"]) if dim_row else (int(meta_dim["value"]) if meta_dim else self.dim)
        return {
            "collection": self.collection,
            "path": str(self.path),
            "count": self.count(),
            "dim": stored_dim,
            "journal_mode": str(mode_row[0]).lower() if mode_row else "unknown",
            "size_bytes": self.path.stat().st_size if self.path.is_file() else 0,
        }

    @staticmethod
    def _meta_matches(metadata: dict[str, Any], where: dict[str, Any] | None) -> bool:
        if not where:
            return True
        for key, expected in where.items():
            if key not in metadata or not _value_matches(metadata[key], expected):
                return False
        return True

    def _fts_rank_map(self, query: str, allowed_ids: set[str]) -> dict[str, tuple[int, float]]:
        terms = [w for w in dict.fromkeys(_WORD_RE.findall(query.lower())) if len(w) >= 2 and w not in _STOPWORDS][:12]
        if not terms:
            terms = list(dict.fromkeys(_WORD_RE.findall(query.lower())))[:8]
        if not terms:
            return {}
        match_expr = " OR ".join(f'"{t}"' for t in terms)
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT id, bm25(vectors_fts) AS rank_score FROM vectors_fts "
                    "WHERE vectors_fts MATCH ? ORDER BY rank_score LIMIT 200",
                    (match_expr,),
                ).fetchall()
        except sqlite3.OperationalError:
            return {}
        ranked: dict[str, tuple[int, float]] = {}
        pos = 0
        for r in rows:
            item_id = str(r["id"])
            if item_id not in allowed_ids:
                continue
            pos += 1
            ranked[item_id] = (pos, float(r["rank_score"]))
        return ranked

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        where: dict[str, Any] | None = None,
        min_score: float = 0.0,
        mode: str = "hybrid",
    ) -> list[dict[str, Any]]:
        """Search by meaning + keywords using exact cosine similarity and BM25 FTS5 RRF."""
        cleaned = _clean_text(query)
        if not cleaned or top_k <= 0:
            return []
        if mode not in ("hybrid", "vector", "keyword"):
            raise ValueError("Search mode must be 'hybrid', 'vector', or 'keyword'.")

        with self._lock:
            rows = self._conn.execute(
                "SELECT id, text, content_hash, meta_json, dim, vec, created_at, updated_at FROM vectors"
            ).fetchall()

        records: dict[str, dict[str, Any]] = {}
        blobs: dict[str, bytes] = {}
        for row in rows:
            meta = json.loads(row["meta_json"])
            if not isinstance(meta, dict):
                meta = {}
            if not self._meta_matches(meta, where):
                continue
            item_id = str(row["id"])
            records[item_id] = {
                "id": item_id,
                "text": row["text"],
                "content_hash": row["content_hash"],
                "metadata": meta,
                "dim": int(row["dim"]),
                "created_at": float(row["created_at"]),
                "updated_at": float(row["updated_at"]),
            }
            blobs[item_id] = bytes(row["vec"])

        if not records:
            return []

        q_vec = self._compute_embedding(cleaned) if mode in ("hybrid", "vector") else []
        q_dim = len(q_vec)

        cos_scores: dict[str, float] = {}
        if mode in ("hybrid", "vector"):
            for item_id, rec in records.items():
                if rec["dim"] != q_dim:
                    continue
                cos_scores[item_id] = cosine_similarity(q_vec, unpack_vector(blobs[item_id]))

        fts_ranks: dict[str, tuple[int, float]] = {}
        if mode in ("hybrid", "keyword"):
            fts_ranks = self._fts_rank_map(cleaned, set(records.keys()))

        if mode == "vector":
            ranked = sorted(cos_scores.items(), key=lambda kv: (-kv[1], kv[0]))
            out: list[dict[str, Any]] = []
            for item_id, cos in ranked:
                if cos < min_score:
                    continue
                out.append({**records[item_id], "score": round(cos, 4), "cosine": round(cos, 4), "match_type": "semantic"})
                if len(out) >= top_k:
                    break
            return out

        if mode == "keyword":
            ranked_fts = sorted(fts_ranks.items(), key=lambda kv: (kv[1][0], kv[0]))
            out = []
            for item_id, (_, bm25_val) in ranked_fts:
                kw_score = 1.0 - (1.0 / (1.0 + abs(bm25_val)))
                if kw_score < min_score:
                    continue
                out.append({**records[item_id], "score": round(kw_score, 4), "bm25": round(bm25_val, 4), "match_type": "keyword"})
                if len(out) >= top_k:
                    break
            return out

        # Hybrid mode: Reciprocal Rank Fusion (RRF) blended with exact cosine similarity.
        rrf_k = 30.0
        vec_ranked = sorted(((i, s) for i, s in cos_scores.items() if s > 0.02), key=lambda kv: (-kv[1], kv[0]))
        vec_pos = {item_id: idx + 1 for idx, (item_id, _) in enumerate(vec_ranked)}
        q_terms = {w for w in _WORD_RE.findall(cleaned.lower()) if len(w) >= 2 and w not in _STOPWORDS}

        candidate_ids = set(vec_pos.keys()) | set(fts_ranks.keys())
        scored: list[tuple[float, float, str, str, float, float | None]] = []
        max_rrf = 1.0 / (rrf_k + 1.0)

        for item_id in candidate_ids:
            cos = max(0.0, cos_scores.get(item_id, 0.0))
            v_rank = vec_pos.get(item_id)
            f_info = fts_ranks.get(item_id)
            v_rrf = (0.65 / (rrf_k + v_rank)) if v_rank is not None else 0.0

            f_rrf = 0.0
            bm25_val: float | None = None
            if f_info is not None:
                f_rank, bm25_val = f_info
                doc_words = set(_WORD_RE.findall(records[item_id]["text"].lower()))
                coverage = (len(q_terms & doc_words) / len(q_terms)) if q_terms else 1.0
                coverage = max(0.15, min(1.0, coverage * coverage))
                f_rrf = (0.35 * coverage) / (rrf_k + f_rank)

            rrf_raw = v_rrf + f_rrf
            rrf_norm = min(1.0, rrf_raw / max_rrf)
            final = 0.72 * cos + 0.28 * rrf_norm
            if final < min_score:
                continue
            mtype = "hybrid" if (v_rank is not None and f_info is not None) else ("semantic" if v_rank is not None else "keyword")
            scored.append((final, cos, item_id, mtype, rrf_raw, bm25_val))

        scored.sort(key=lambda t: (-t[0], -t[1], t[2]))
        results: list[dict[str, Any]] = []
        for final, cos, item_id, mtype, rrf_raw, bm25_val in scored[:top_k]:
            entry: dict[str, Any] = {
                **records[item_id],
                "score": round(final, 4),
                "cosine": round(cos, 4),
                "rrf": round(rrf_raw, 6),
                "match_type": mtype,
            }
            if bm25_val is not None:
                entry["bm25"] = round(bm25_val, 4)
            results.append(entry)
        return results

    def _export_records(self, *, include_vectors: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, text, content_hash, meta_json, dim, vec, created_at, updated_at "
                "FROM vectors ORDER BY created_at ASC, id ASC"
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item: dict[str, Any] = {
                "id": r["id"],
                "text": r["text"],
                "metadata": json.loads(r["meta_json"]),
                "content_hash": r["content_hash"],
                "created_at": float(r["created_at"]),
                "updated_at": float(r["updated_at"]),
            }
            if include_vectors:
                item["vector"] = [round(v, 6) for v in unpack_vector(bytes(r["vec"]))]
            out.append(item)
        return out

    def export_jsonl(self, dest_path: str | Path, *, include_vectors: bool = False) -> dict[str, Any]:
        records = self._export_records(include_vectors=include_vectors)
        lines = [json.dumps(rec, ensure_ascii=False) for rec in records]
        out = Path(dest_path).expanduser()
        _write_private_text(out, ("\n".join(lines) + "\n") if lines else "")
        return {"path": str(out), "collection": self.collection, "count": len(records)}

    def _import_records(self, records: Sequence[dict[str, Any]], *, deduplicate: bool = True) -> dict[str, Any]:
        imported = 0
        deduped = 0
        skipped = 0
        for rec in records:
            if not isinstance(rec, dict) or not str(rec.get("text") or "").strip():
                skipped += 1
                continue
            vec = rec.get("vector")
            use_vec = vec if isinstance(vec, list) and len(vec) == self.dim else None
            meta = rec.get("metadata") if isinstance(rec.get("metadata"), dict) else {}
            rec_id = str(rec["id"]).strip() if rec.get("id") else None
            if deduplicate and rec_id:
                c_hash = self._content_hash(str(rec["text"]))
                with self._lock:
                    dup = self._conn.execute(
                        "SELECT id FROM vectors WHERE content_hash = ? LIMIT 1", (c_hash,)
                    ).fetchone()
                if dup is not None:
                    rec_id = str(dup["id"])
            res = self.upsert(
                str(rec["text"]),
                id=rec_id,
                metadata=meta,
                deduplicate=deduplicate,
                vector=use_vec,
            )
            if res["deduplicated"]:
                deduped += 1
            else:
                imported += 1
        return {"collection": self.collection, "imported": imported, "deduplicated": deduped, "skipped": skipped}

    def import_jsonl(self, src_path: str | Path, *, deduplicate: bool = True) -> dict[str, Any]:
        src = Path(src_path).expanduser()
        if not src.is_file():
            raise FileNotFoundError(f"JSONL file not found: {src}")
        if src.stat().st_size > MAX_JSON_BYTES:
            raise ValueError("JSONL file is too large.")
        records: list[dict[str, Any]] = []
        for lineno, line in enumerate(src.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except ValueError as exc:
                raise ValueError(f"Invalid JSON on line {lineno}: {exc}") from exc
            if isinstance(obj, dict):
                records.append(obj)
        return self._import_records(records, deduplicate=deduplicate)


def account_status(*, verify: bool = False, account: NaluAccountContext | None = None) -> dict[str, Any]:
    return (account or default_account()).account_status(verify=verify)


def sync_manifest(account: NaluAccountContext | None = None) -> dict[str, Any]:
    return (account or default_account()).sync_manifest()


def export_snapshot(dest_path: str | Path, *, account: NaluAccountContext | None = None) -> dict[str, Any]:
    return (account or default_account()).export_snapshot(dest_path)


def import_snapshot(
    src_path: str | Path, *, overwrite: bool = False, account: NaluAccountContext | None = None
) -> dict[str, Any]:
    return (account or default_account()).import_snapshot(src_path, overwrite=overwrite)


def list_databases(account: NaluAccountContext | None = None) -> list[dict[str, Any]]:
    return (account or default_account()).list_databases()


def list_collections(account: NaluAccountContext | None = None) -> list[dict[str, Any]]:
    return (account or default_account()).list_collections()


# ---------------------------------------------------------------------------
# Plain-English CLI Handlers (`nalu db ...` & `nalu vector ...`)
# ---------------------------------------------------------------------------

def _normalize_argv(argv: Sequence[str] | str | None) -> list[str]:
    if argv is None:
        return []
    if isinstance(argv, str):
        return shlex.split(argv)
    return [str(a) for a in argv]


def _parse_kv_pairs(pairs: Sequence[str]) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    for raw in pairs:
        if "=" not in raw:
            raise ValueError(f"Expected key=value format, got {raw!r}.")
        k, v = raw.split("=", 1)
        key = k.strip()
        if not key:
            raise ValueError(f"Key cannot be empty in {raw!r}.")
        parsed[key] = _parse_cli_value(v.strip())
    return parsed


def _split_flags(
    tokens: Sequence[str],
    *,
    value_flags: set[str],
    multi_flags: set[str],
    bool_flags: set[str],
) -> tuple[list[str], dict[str, str], dict[str, list[str]], set[str]]:
    pos: list[str] = []
    singles: dict[str, str] = {}
    multis: dict[str, list[str]] = {f: [] for f in multi_flags}
    bools: set[str] = set()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in bool_flags:
            bools.add(tok)
            i += 1
            continue
        if tok in value_flags:
            if i + 1 >= len(tokens):
                raise ValueError(f"Missing value after {tok}.")
            singles[tok] = tokens[i + 1]
            i += 2
            continue
        if tok in multi_flags:
            if i + 1 >= len(tokens):
                raise ValueError(f"Missing value after {tok}.")
            multis[tok].append(tokens[i + 1])
            i += 2
            continue
        if tok.startswith("--") and "=" in tok:
            flag, val = tok.split("=", 1)
            if flag in value_flags:
                singles[flag] = val
                i += 1
                continue
            if flag in multi_flags:
                multis[flag].append(val)
                i += 1
                continue
        if tok.startswith("-"):
            raise ValueError(f"Unknown option {tok!r}.")
        pos.append(tok)
        i += 1
    return pos, singles, multis, bools


def _print_db_help(out: TextIO) -> None:
    out.write(
        "Nalu Local Database — private, offline SQLite tables tied to your Nalu account.\n\n"
        "Commands:\n"
        "  nalu db status                           Show your account vault and database summary\n"
        "  nalu db list                             List your databases\n"
        "  nalu db create <db> [table]              Create a new database\n"
        "  nalu db put <db> <table> <json>          Save a record (creates table automatically)\n"
        "  nalu db get <db> <table> <id>            Read one record by id\n"
        "  nalu db query <db> <table> [--where k=v] Find matching records\n"
        "  nalu db delete <db> <table> <id>         Delete one record\n"
        "  nalu db export <db> <file>               Back up a database to JSON\n"
        "  nalu db import <db> <file>               Restore a database from JSON\n"
    )


def _print_vector_help(out: TextIO) -> None:
    out.write(
        "Nalu Vector Store — search notes and knowledge by meaning, 100% locally.\n\n"
        "Commands:\n"
        "  nalu vector status                              Show your account vault and vector stores\n"
        "  nalu vector list                                List your vector collections\n"
        "  nalu vector create <name>                       Create a new collection\n"
        "  nalu vector add <name> <text> [--id X] [--meta k=v]  Save text for semantic search\n"
        "  nalu vector search <name> <query> [--top 5]     Find the closest matches by meaning\n"
        "  nalu vector delete <name> <id>                  Remove one stored item\n"
        "  nalu vector export <name> <file>                Export a collection to JSONL\n"
        "  nalu vector import <name> <file>                Import items from JSONL\n"
    )


def handle_db_command(
    argv: Sequence[str] | str | None = None,
    *,
    account: NaluAccountContext | None = None,
    stream: TextIO | None = None,
) -> int:
    """Plain-English CLI handler for `nalu db ...` and `/db ...`."""
    out = stream or sys.stdout
    try:
        tokens = _normalize_argv(argv)
    except ValueError as exc:
        out.write(f"Could not read command: {exc}\n")
        return 2

    if not tokens:
        tokens = ["status"]

    cmd = tokens[0].lower()
    rest = tokens[1:]

    if cmd in ("help", "-h", "--help"):
        _print_db_help(out)
        return 0

    ctx = account or default_account()

    try:
        if cmd == "status":
            _, _, _, flags = _split_flags(rest, value_flags=set(), multi_flags=set(), bool_flags={"--verify"})
            st = ctx.account_status(verify="--verify" in flags)
            dbs = ctx.list_databases()
            total_rows = sum(d["total_rows"] for d in dbs)
            out.write(f"Account:   {st['summary']}\n")
            out.write(f"Vault:     {st['store_dir']}\n")
            out.write(f"Databases: {len(dbs)} ({total_rows} total record{'s' if total_rows != 1 else ''})\n")
            if not dbs:
                out.write("Get started: nalu db create notes\n")
            return 0

        if cmd == "list":
            dbs = ctx.list_databases()
            if not dbs:
                out.write("No databases yet. Create one with: nalu db create <name>\n")
                return 0
            out.write(f"Your databases ({len(dbs)}):\n")
            for d in dbs:
                t_cnt = d["table_count"]
                r_cnt = d["total_rows"]
                out.write(
                    f"  - {d['name']}  ({t_cnt} table{'s' if t_cnt != 1 else ''}, "
                    f"{r_cnt} record{'s' if r_cnt != 1 else ''}, {_format_size(d['size_bytes'])})\n"
                )
            return 0

        if cmd == "create":
            if not rest:
                out.write("Usage: nalu db create <db> [table]\n")
                return 2
            db = NaluDB(rest[0], account=ctx)
            try:
                if len(rest) >= 2:
                    db.create_table(rest[1])
                    out.write(f"Created database '{db.name}' with table '{rest[1]}' in your private vault.\n")
                else:
                    out.write(f"Created database '{db.name}' in your private vault ({db.path}).\n")
                out.write(f"Next: nalu db put {db.name} items '{{\"title\": \"First note\"}}'\n")
            finally:
                db.close()
            return 0

        if cmd == "tables":
            if not rest:
                out.write("Usage: nalu db tables <db>\n")
                return 2
            db = NaluDB(rest[0], account=ctx)
            try:
                st = db.stats()
                if not st["tables"]:
                    out.write(f"Database '{db.name}' has no tables yet.\n")
                    return 0
                out.write(f"Tables in '{db.name}':\n")
                for tname, cnt in st["tables"].items():
                    out.write(f"  - {tname} ({cnt} record{'s' if cnt != 1 else ''})\n")
            finally:
                db.close()
            return 0

        if cmd == "put":
            pos, singles, _, _ = _split_flags(rest, value_flags={"--id"}, multi_flags=set(), bool_flags=set())
            if len(pos) < 3:
                out.write("Usage: nalu db put <db> <table> <json> [--id <id>]\n")
                return 2
            db_name, table_name = pos[0], pos[1]
            raw_json = " ".join(pos[2:])
            try:
                obj = json.loads(raw_json)
            except ValueError:
                out.write('Please pass a valid JSON object, e.g. \'{"name": "Ada", "plan": "pro"}\'.\n')
                return 2
            if not isinstance(obj, dict):
                out.write("Record must be a JSON object wrapped in { ... }.\n")
                return 2
            db = NaluDB(db_name, account=ctx)
            try:
                saved = db.put(table_name, obj, id=singles.get("--id"))
            finally:
                db.close()
            out.write(f"Saved record '{saved['id']}' in {db_name}.{table_name}.\n")
            return 0

        if cmd == "get":
            if len(rest) < 3:
                out.write("Usage: nalu db get <db> <table> <id>\n")
                return 2
            db = NaluDB(rest[0], account=ctx)
            try:
                rec = db.get(rest[1], rest[2])
            finally:
                db.close()
            if rec is None:
                out.write(f"No record with id '{rest[2]}' in {rest[0]}.{rest[1]}.\n")
                return 1
            out.write(json.dumps(rec, indent=2, ensure_ascii=False) + "\n")
            return 0

        if cmd == "query":
            pos, singles, multis, flags = _split_flags(
                rest,
                value_flags={"--sort", "--limit"},
                multi_flags={"--where"},
                bool_flags={"--desc", "--json"},
            )
            if len(pos) < 2:
                out.write("Usage: nalu db query <db> <table> [--where k=v] [--sort field] [--limit 20]\n")
                return 2
            where = _parse_kv_pairs(multis["--where"]) if multis["--where"] else None
            try:
                limit = int(singles.get("--limit", "50"))
            except ValueError:
                out.write("Please provide a whole number for --limit (for example: --limit 10).\n")
                return 2
            db = NaluDB(pos[0], account=ctx)
            try:
                rows = db.query(pos[1], where=where, sort_by=singles.get("--sort"), descending="--desc" in flags, limit=limit)
            finally:
                db.close()
            if "--json" in flags:
                out.write(json.dumps(rows, indent=2, ensure_ascii=False) + "\n")
                return 0
            if not rows:
                out.write(f"No matching records in {pos[0]}.{pos[1]}.\n")
                return 0
            out.write(f"Found {len(rows)} record{'s' if len(rows) != 1 else ''} in {pos[0]}.{pos[1]}:\n")
            for r in rows:
                fields = ", ".join(f"{k}={v}" for k, v in r.items() if k != "id")
                out.write(f"  - [{r['id']}] {fields}\n")
            return 0

        if cmd == "delete":
            if len(rest) < 3:
                out.write("Usage: nalu db delete <db> <table> <id>\n")
                return 2
            db = NaluDB(rest[0], account=ctx)
            try:
                removed = db.delete(rest[1], rest[2])
            finally:
                db.close()
            if not removed:
                out.write(f"No record with id '{rest[2]}' found in {rest[0]}.{rest[1]}.\n")
                return 1
            out.write(f"Deleted record '{rest[2]}' from {rest[0]}.{rest[1]}.\n")
            return 0

        if cmd == "export":
            if len(rest) < 2:
                out.write("Usage: nalu db export <db> <file>\n")
                return 2
            db = NaluDB(rest[0], account=ctx)
            try:
                res = db.export_json(rest[1])
            finally:
                db.close()
            out.write(
                f"Exported database '{res['database']}' ({res['tables']} table(s), "
                f"{res['rows']} record(s)) to {res['path']}.\n"
            )
            return 0

        if cmd == "import":
            pos, _, _, flags = _split_flags(rest, value_flags=set(), multi_flags=set(), bool_flags={"--overwrite"})
            if len(pos) < 2:
                out.write("Usage: nalu db import <db> <file> [--overwrite]\n")
                return 2
            db = NaluDB(pos[0], account=ctx)
            try:
                res = db.import_json(pos[1], overwrite="--overwrite" in flags)
            finally:
                db.close()
            out.write(
                f"Imported {res['rows']} record(s) across {res['tables']} table(s) into '{res['database']}'.\n"
            )
            return 0

        if cmd == "backup":
            if len(rest) < 2:
                out.write("Usage: nalu db backup <db> <file>\n")
                return 2
            db = NaluDB(rest[0], account=ctx)
            try:
                dest = db.backup(rest[1])
            finally:
                db.close()
            out.write(f"Backed up database '{rest[0]}' to {dest}.\n")
            return 0

        out.write(f"Unknown db command '{cmd}'. Run 'nalu db help' to see available commands.\n")
        return 2
    except (ValueError, FileNotFoundError, OSError, sqlite3.Error) as exc:
        out.write(f"Error: {exc}\n")
        return 1


def handle_vector_command(
    argv: Sequence[str] | str | None = None,
    *,
    account: NaluAccountContext | None = None,
    stream: TextIO | None = None,
) -> int:
    """Plain-English CLI handler for `nalu vector ...` and `/vector ...`."""
    out = stream or sys.stdout
    try:
        tokens = _normalize_argv(argv)
    except ValueError as exc:
        out.write(f"Could not read command: {exc}\n")
        return 2

    if not tokens:
        tokens = ["status"]

    cmd = tokens[0].lower()
    rest = tokens[1:]

    if cmd in ("help", "-h", "--help"):
        _print_vector_help(out)
        return 0

    ctx = account or default_account()

    try:
        if cmd == "status":
            _, _, _, flags = _split_flags(rest, value_flags=set(), multi_flags=set(), bool_flags={"--verify"})
            st = ctx.account_status(verify="--verify" in flags)
            cols = ctx.list_collections()
            total_items = sum(c["count"] for c in cols)
            out.write(f"Account:     {st['summary']}\n")
            out.write(f"Vault:       {st['store_dir']}\n")
            out.write(f"Collections: {len(cols)} ({total_items} stored item{'s' if total_items != 1 else ''})\n")
            out.write(f"Engine:      Nalu local hybrid search ({DEFAULT_EMBED_DIM}-dim float32 + FTS5)\n")
            if not cols:
                out.write("Get started: nalu vector create docs\n")
            return 0

        if cmd == "list":
            cols = ctx.list_collections()
            if not cols:
                out.write("No vector collections yet. Create one with: nalu vector create <name>\n")
                return 0
            out.write(f"Your vector collections ({len(cols)}):\n")
            for c in cols:
                cnt = c["count"]
                out.write(
                    f"  - {c['collection']}  ({cnt} item{'s' if cnt != 1 else ''}, "
                    f"{c['dim']}-dim, {_format_size(c['size_bytes'])})\n"
                )
            return 0

        if cmd == "create":
            if not rest:
                out.write("Usage: nalu vector create <name>\n")
                return 2
            store = NaluVectorStore(rest[0], account=ctx)
            try:
                out.write(f"Created vector collection '{store.collection}' in your private vault.\n")
                out.write(f'Next: nalu vector add {store.collection} "Shipping takes 2 business days"\n')
            finally:
                store.close()
            return 0

        if cmd == "add":
            pos, singles, multis, flags = _split_flags(
                rest,
                value_flags={"--id"},
                multi_flags={"--meta"},
                bool_flags={"--no-dedup"},
            )
            if len(pos) < 2:
                out.write("Usage: nalu vector add <name> <text> [--id <id>] [--meta k=v]\n")
                return 2
            col_name = pos[0]
            text = " ".join(pos[1:])
            meta = _parse_kv_pairs(multis["--meta"]) if multis["--meta"] else None
            store = NaluVectorStore(col_name, account=ctx)
            try:
                res = store.upsert(text, id=singles.get("--id"), metadata=meta, deduplicate="--no-dedup" not in flags)
            finally:
                store.close()
            if res["deduplicated"]:
                out.write(f"Already stored in '{col_name}' as '{res['id']}' (metadata updated).\n")
            else:
                out.write(f"Saved item '{res['id']}' in '{col_name}'.\n")
            return 0

        if cmd == "search":
            pos, singles, multis, flags = _split_flags(
                rest,
                value_flags={"--top", "--mode"},
                multi_flags={"--meta", "--where"},
                bool_flags={"--json"},
            )
            if len(pos) < 2:
                out.write("Usage: nalu vector search <name> <query> [--top 5] [--meta k=v]\n")
                return 2
            col_name = pos[0]
            query = " ".join(pos[1:])
            try:
                top_k = int(singles.get("--top", "5"))
            except ValueError:
                out.write("Please provide a whole number for --top (for example: --top 5).\n")
                return 2
            mode = singles.get("--mode", "hybrid").lower()
            raw_filters = multis["--meta"] + multis["--where"]
            where = _parse_kv_pairs(raw_filters) if raw_filters else None
            store = NaluVectorStore(col_name, account=ctx)
            try:
                hits = store.search(query, top_k=top_k, where=where, mode=mode)
            finally:
                store.close()
            if "--json" in flags:
                out.write(json.dumps(hits, indent=2, ensure_ascii=False) + "\n")
                return 0
            if not hits:
                out.write(f"No matching items found in '{col_name}'.\n")
                return 0
            out.write(f"Top {len(hits)} match{'es' if len(hits) != 1 else ''} in '{col_name}':\n")
            for idx, h in enumerate(hits, 1):
                pct = int(round(max(0.0, min(1.0, h["score"])) * 100))
                preview = " ".join(h["text"].split())
                if len(preview) > 120:
                    preview = preview[:117] + "..."
                meta_str = ""
                if h["metadata"]:
                    meta_str = "  [" + ", ".join(f"{k}={v}" for k, v in h["metadata"].items()) + "]"
                out.write(f"  {idx}. ({pct}% · {h['match_type']}) {h['id']}: {preview}{meta_str}\n")
            return 0

        if cmd == "delete":
            if len(rest) < 2:
                out.write("Usage: nalu vector delete <name> <id>\n")
                return 2
            store = NaluVectorStore(rest[0], account=ctx)
            try:
                removed = store.delete(rest[1])
            finally:
                store.close()
            if not removed:
                out.write(f"No item with id '{rest[1]}' found in '{rest[0]}'.\n")
                return 1
            out.write(f"Deleted item '{rest[1]}' from '{rest[0]}'.\n")
            return 0

        if cmd == "export":
            pos, _, _, flags = _split_flags(rest, value_flags=set(), multi_flags=set(), bool_flags={"--vectors"})
            if len(pos) < 2:
                out.write("Usage: nalu vector export <name> <file> [--vectors]\n")
                return 2
            store = NaluVectorStore(pos[0], account=ctx)
            try:
                res = store.export_jsonl(pos[1], include_vectors="--vectors" in flags)
            finally:
                store.close()
            out.write(f"Exported {res['count']} item(s) from '{res['collection']}' to {res['path']}.\n")
            return 0

        if cmd == "import":
            pos, _, _, flags = _split_flags(rest, value_flags=set(), multi_flags=set(), bool_flags={"--no-dedup"})
            if len(pos) < 2:
                out.write("Usage: nalu vector import <name> <file>\n")
                return 2
            store = NaluVectorStore(pos[0], account=ctx)
            try:
                res = store.import_jsonl(pos[1], deduplicate="--no-dedup" not in flags)
            finally:
                store.close()
            out.write(
                f"Imported {res['imported']} item(s) into '{res['collection']}' "
                f"({res['deduplicated']} already existed, {res['skipped']} skipped).\n"
            )
            return 0

        out.write(f"Unknown vector command '{cmd}'. Run 'nalu vector help' to see available commands.\n")
        return 2
    except (ValueError, FileNotFoundError, OSError, sqlite3.Error) as exc:
        out.write(f"Error: {exc}\n")
        return 1


__all__ = [
    "DEFAULT_API_BASE",
    "DEFAULT_EMBED_DIM",
    "ENGINE_VERSION",
    "NaluAccountContext",
    "NaluDB",
    "NaluVectorStore",
    "account_status",
    "cosine_similarity",
    "default_account",
    "embed_text",
    "export_snapshot",
    "handle_db_command",
    "handle_vector_command",
    "import_snapshot",
    "list_collections",
    "list_databases",
    "llama_server_embed",
    "make_embedder",
    "pack_vector",
    "sync_manifest",
    "unpack_vector",
]


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "db":
        raise SystemExit(handle_db_command(args[1:]))
    if args and args[0] == "vector":
        raise SystemExit(handle_vector_command(args[1:]))
    _print_db_help(sys.stdout)
    sys.stdout.write("\n")
    _print_vector_help(sys.stdout)
