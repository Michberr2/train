#!/usr/bin/env python3
"""Persistent Warm Local CPU Backend + Live Token Streaming for Nalu CLI & nalu-obl.

Eliminates the ~20s llama-server cold boot by maintaining a single lightweight,
GPU-safe (-ngl 0) warm loopback server on 127.0.0.1:18099 (default) shared across
`nalu` and `nalu-obl` sessions, plus Server-Sent Events (SSE) live token streaming
for sub-second time-to-first-token and 1-3s conversational replies.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time
from typing import Any, Callable
from urllib.request import Request, urlopen

THIS_FILE = Path(__file__).resolve()
TRAINING = THIS_FILE.parent.parent
RUNS = TRAINING / "runs"
TEACHERS_DIR = TRAINING / "assist" / "uncensored_teachers"

DEFAULT_WARM_PORT = int(os.environ.get("NALU_FAST_CPU_PORT", "18099"))
PID_FILE = RUNS / "nalu-fast-cpu.pid"
LOCK_FILE = RUNS / "nalu-fast-cpu.lock"
LOG_FILE = RUNS / "nalu-fast-cpu.log"

_SAFE_CTRL_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|"
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
)


def sanitize_stream_chunk(text: str) -> str:
    """Strip ANSI escape sequences and dangerous control chars while preserving newlines & tabs."""
    return _SAFE_CTRL_RE.sub("", text)


def _ensure_hub() -> Any:
    if str(TEACHERS_DIR) not in sys.path:
        sys.path.insert(0, str(TEACHERS_DIR))
    import teacher_hub as hub  # noqa: E402
    return hub


def probe_warm_server(port: int = DEFAULT_WARM_PORT, timeout: float = 0.45) -> dict[str, Any] | None:
    """Return {'url', 'role', 'port'} if a healthy llama-server is already warm on loopback port."""
    base = f"http://127.0.0.1:{port}"
    try:
        with urlopen(f"{base}/health", timeout=timeout) as resp:
            if resp.status != 200:
                return None
    except Exception:
        return None
    active_alias = ""
    try:
        with urlopen(f"{base}/v1/models", timeout=timeout) as resp:
            data = json.loads(resp.read(200_000).decode("utf-8", errors="replace"))
            models = data.get("data") or []
            if models and isinstance(models[0], dict):
                active_alias = str(models[0].get("id") or "")
    except Exception:
        pass
    return {"url": base, "role": active_alias, "port": port}


def _stop_managed_pid() -> None:
    if not PID_FILE.is_file():
        return
    try:
        raw = PID_FILE.read_text(encoding="utf-8").strip()
        pid = int(raw.splitlines()[0]) if raw else 0
    except Exception:
        pid = 0
    if pid > 1:
        try:
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                    time.sleep(0.1)
                except OSError:
                    break
        except OSError:
            pass
    try:
        PID_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def stop_warm_server() -> bool:
    """Stop the persistent warm Nalu fast CPU server if running."""
    RUNS.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w", encoding="utf-8") as lk:
        fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
        try:
            was_up = probe_warm_server(DEFAULT_WARM_PORT) is not None or PID_FILE.is_file()
            _stop_managed_pid()
            return was_up
        finally:
            fcntl.flock(lk.fileno(), fcntl.LOCK_UN)


def ensure_warm_cpu_server(
    role: str = "auto",
    *,
    port: int = DEFAULT_WARM_PORT,
    reasoning_budget: int = 0,
    timeout_sec: float = 90.0,
) -> dict[str, Any]:
    """Ensure a persistent warm GPU-safe CPU llama-server is listening on loopback port.

    - Fast path (~2ms): reuses already-warm server on 127.0.0.1:port with zero cold boot.
    - Cold path (once per reboot/model switch): starts detached `llama-server` (-ngl 0, -c 4096,
      -t 8) so every future `nalu` and `nalu-obl` command responds in 1-3 seconds.
    """
    hub = _ensure_hub()
    reg = hub.load_registry()

    cpu_safe_order = ("micro", "gemma_cpu", "llama_cpu", "compact")
    requested = (role or "auto").strip()
    if requested != "auto":
        if requested not in reg["roles"]:
            raise ValueError(f"Unknown model role: {requested}")
        if not reg["roles"][requested].get("cpuSafeDuringGpuTraining"):
            requested = "micro"
    else:
        for cand in cpu_safe_order:
            if cand in reg["roles"] and hub.is_role_downloaded(reg, cand):
                requested = cand
                break

    if requested == "auto" or not hub.is_role_downloaded(reg, requested):
        raise RuntimeError(f"No downloaded CPU-safe local model found for role '{requested}'.")

    # Fast lock-free probe first (~2ms)
    existing = probe_warm_server(port)
    if existing and (existing["role"] == requested or (role == "auto" and existing["role"] in cpu_safe_order)):
        return {
            "url": existing["url"],
            "role": existing["role"] or requested,
            "port": port,
            "coldBoot": False,
        }

    RUNS.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w", encoding="utf-8") as lk:
        fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
        try:
            existing = probe_warm_server(port)
            if existing and (existing["role"] == requested or (role == "auto" and existing["role"] in cpu_safe_order)):
                return {
                    "url": existing["url"],
                    "role": existing["role"] or requested,
                    "port": port,
                    "coldBoot": False,
                }

            # If our managed server is running a different model on this port, swap it cleanly
            if existing is not None:
                _stop_managed_pid()
                time.sleep(0.25)

            # Check if port is occupied by an unmanaged process; if so, pick an adjacent loopback port
            chosen_port = port
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                if s.connect_ex(("127.0.0.1", chosen_port)) == 0:
                    for alt in range(port + 1, port + 15):
                        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s2:
                            if s2.connect_ex(("127.0.0.1", alt)) != 0:
                                chosen_port = alt
                                break

            srv = hub.find_llama_server()
            if not srv:
                raise RuntimeError("llama-server not found. Run: brew install llama.cpp")
            model_path = hub.role_primary_path(reg, requested)
            if not model_path.is_file():
                raise RuntimeError(f"Model file missing for '{requested}': {model_path}")

            info = reg["roles"][requested]
            # 4096 ctx + 6 P-core threads keeps RAM tight (~2.8GB) & avoids slow E-core contention
            ctx = min(int(info.get("defaultCtx", 8192)), 4096)
            threads = 6
            cmd = [
                srv,
                "-m", str(model_path),
                "--host", "127.0.0.1",
                "--port", str(chosen_port),
                "-c", str(ctx),
                "-np", "1",
                "--alias", requested,
                "--jinja",
                "-ngl", "0",
                "-t", str(threads),
                "-tb", str(threads),
            ]
            if reasoning_budget == 0:
                cmd.extend(["--reasoning", "off", "--reasoning-budget", "0"])
            else:
                cmd.extend(["--reasoning", "on", "--reasoning-budget", str(reasoning_budget)])

            lf = LOG_FILE.open("a", encoding="utf-8")
            try:
                lf.write(f"\n=== [warm-cpu] launching role={requested} port={chosen_port} threads={threads} ctx={ctx} ===\n")
                lf.flush()
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=lf,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            finally:
                lf.close()

            if chosen_port == port:
                PID_FILE.write_text(f"{proc.pid}\n{requested}\n", encoding="utf-8")

            deadline = time.monotonic() + timeout_sec
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"Warm llama-server exited early (rc={proc.returncode}). Inspect {LOG_FILE}")
                st = probe_warm_server(chosen_port, timeout=0.6)
                if st is not None:
                    return {
                        "url": st["url"],
                        "role": requested,
                        "port": chosen_port,
                        "coldBoot": True,
                    }
                time.sleep(0.25)
            raise RuntimeError(f"Timed out waiting for warm llama-server '{requested}' on port {chosen_port}")
        finally:
            fcntl.flock(lk.fileno(), fcntl.LOCK_UN)


class _ThinkStreamFilter:
    """Incrementally strips `<think>...</think>` blocks from streamed tokens without leaking partial tags."""

    def __init__(self, *, show_think: bool = False) -> None:
        self.show_think = show_think
        self._in_think = False
        self._buf = ""
        self.thought_parts: list[str] = []

    def feed(self, chunk: str) -> str:
        if self.show_think:
            return chunk
        self._buf += chunk
        out: list[str] = []
        while self._buf:
            if not self._in_think:
                idx = self._buf.find("<think>")
                if idx != -1:
                    if idx > 0:
                        out.append(self._buf[:idx])
                    self._buf = self._buf[idx + len("<think>"):]
                    self._in_think = True
                    continue
                # Hold back possible partial "<think>" prefix at end of chunk
                hold = 0
                for k in range(1, len("<think>")):
                    if self._buf.endswith("<think>"[:k]):
                        hold = k
                        break
                if hold:
                    out.append(self._buf[:-hold])
                    self._buf = self._buf[-hold:]
                else:
                    out.append(self._buf)
                    self._buf = ""
                break
            else:
                idx = self._buf.find("</think>")
                if idx != -1:
                    self.thought_parts.append(self._buf[:idx])
                    self._buf = self._buf[idx + len("</think>"):]
                    self._in_think = False
                    # Trim leading whitespace right after </think>
                    self._buf = self._buf.lstrip("\r\n")
                    continue
                hold = 0
                for k in range(1, len("</think>")):
                    if self._buf.endswith("</think>"[:k]):
                        hold = k
                        break
                if hold:
                    self.thought_parts.append(self._buf[:-hold])
                    self._buf = self._buf[-hold:]
                else:
                    self.thought_parts.append(self._buf)
                    self._buf = ""
                break
        return "".join(out)

    def flush(self) -> str:
        if self.show_think:
            rem, self._buf = self._buf, ""
            return rem
        if self._in_think:
            self.thought_parts.append(self._buf)
            self._buf = ""
            return ""
        rem, self._buf = self._buf, ""
        return rem


def stream_chat_completion(
    base_url: str,
    messages: list[dict[str, Any]],
    *,
    role: str = "micro",
    max_tokens: int = 1024,
    temperature: float = 0.55,
    top_p: float = 0.95,
    show_think: bool = False,
    on_first_token: Callable[[], None] | None = None,
    on_chunk: Callable[[str], None] | None = None,
    timeout_sec: float = 120.0,
) -> dict[str, Any]:
    """Stream chat completion over SSE from a warm local llama-server with sub-second TTFT."""
    payload: dict[str, Any] = {
        "model": role,
        "messages": messages,
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
        "top_p": float(top_p),
        "stream": True,
    }
    req = Request(
        f"{base_url.rstrip('/')}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )

    t0 = time.monotonic()
    ttft: float | None = None
    first_emitted = False
    filt = _ThinkStreamFilter(show_think=show_think)
    visible_parts: list[str] = []
    reasoning_parts: list[str] = []

    with urlopen(req, timeout=timeout_sec) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                obj = json.loads(data_str)
            except Exception:
                continue
            choices = obj.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            rc = delta.get("reasoning_content")
            if rc:
                reasoning_parts.append(str(rc))
            piece = delta.get("content")
            if piece:
                clean_piece = filt.feed(str(piece))
                if clean_piece:
                    safe = sanitize_stream_chunk(clean_piece)
                    if safe:
                        if not first_emitted:
                            first_emitted = True
                            ttft = round(time.monotonic() - t0, 2)
                            if on_first_token is not None:
                                on_first_token()
                        visible_parts.append(safe)
                        if on_chunk is not None:
                            on_chunk(safe)

    tail = sanitize_stream_chunk(filt.flush())
    if tail:
        if not first_emitted:
            first_emitted = True
            ttft = round(time.monotonic() - t0, 2)
            if on_first_token is not None:
                on_first_token()
        visible_parts.append(tail)
        if on_chunk is not None:
            on_chunk(tail)

    reply = "".join(visible_parts).strip()
    thought = ("".join(reasoning_parts) or "".join(filt.thought_parts)).strip()
    if not reply:
        reply = sanitize_stream_chunk(thought).strip() or "Hey! I'm online and ready — what would you like to work on?"
        if not first_emitted:
            if on_first_token is not None:
                on_first_token()
            if on_chunk is not None:
                on_chunk(reply)

    elapsed = round(time.monotonic() - t0, 2)
    return {
        "ok": True,
        "reply": reply,
        "thought": thought,
        "pod": f"{role}@cpu",
        "elapsedSec": elapsed,
        "ttftSec": ttft if ttft is not None else elapsed,
        "streamed": bool(on_chunk is not None),
        "verified": False,
    }
