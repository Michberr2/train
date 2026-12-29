#!/usr/bin/env python3
"""Persistent Warm Local Backend + Live Token Streaming for Nalu CLI & nalu-obl.

The model stays loaded on the GPU; it starts on the CPU (-ngl 0) only when memory is short.
Eliminates the ~20s llama-server cold boot by maintaining a single lightweight
warm loopback server on 127.0.0.1:18099 (default) shared across
`nalu` and `nalu-obl` sessions, plus Server-Sent Events (SSE) live token streaming
for sub-second time-to-first-token and 1-3s conversational replies.
"""
from __future__ import annotations

import atexit
import fcntl
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator
from urllib.error import HTTPError
from urllib.request import Request, urlopen

THIS_FILE = Path(__file__).resolve()
TRAINING = THIS_FILE.parent.parent
RUNS = TRAINING / "runs"
TEACHERS_DIR = TRAINING / "assist" / "uncensored_teachers"

DEFAULT_WARM_PORT = int(os.environ.get("NALU_FAST_CPU_PORT", "18099"))
AGENT_PORT = int(os.environ.get("NALU_AGENT_PORT", "18117"))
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


_COMMANDS: dict[int, tuple[float, str]] = {}


def _command(pid: int, fresh: bool = False) -> str:
    """The command line of a process. `ps` takes a fifth of a second here and this is asked on every reply, so an
    answer is kept for a few seconds; whoever is about to signal the process asks afresh."""
    kept = _COMMANDS.get(pid)
    if kept and not fresh and time.monotonic() - kept[0] < 15:
        return kept[1]
    try:
        cmd = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        cmd = ""
    _COMMANDS[pid] = (time.monotonic(), cmd)
    return cmd


def _pid_file(port: int) -> Path:
    return PID_FILE if port == DEFAULT_WARM_PORT else RUNS / f"nalu-warm-{port}.pid"


def _managed_device(port: int = DEFAULT_WARM_PORT) -> str:
    """Where our own warm server runs: gpu, cpu, or "" when it is not ours."""
    try:
        cmd = _command(int(_pid_file(port).read_text(encoding="utf-8").split()[0]))
    except (OSError, ValueError, IndexError):
        return ""
    return "" if "llama-server" not in cmd else "cpu" if "-ngl 0" in cmd else "gpu"


def _pick_device(size_gb: float, port: int = DEFAULT_WARM_PORT) -> str:
    """The GPU, also beside a trainer (the owner's choice, 2026-12-26), unless memory is short. NALU_FAST_DEVICE=cpu overrides."""
    asked = os.environ.get("NALU_FAST_DEVICE", "").strip().lower()
    if asked in ("cpu", "gpu"):
        return asked
    if _managed_device(port) == "gpu":
        return "gpu"  # already loaded, so its memory is already counted
    try:
        out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5).stdout
        page = int(re.search(r"page size of (\d+)", out)[1])
        free = sum(int(re.search(rf"Pages {k}:\s+(\d+)", out)[1]) for k in ("free", "inactive", "purgeable")) * page / 1e9
    except (OSError, subprocess.SubprocessError, TypeError, ValueError):
        return "cpu"
    return "gpu" if free > size_gb + 4 else "cpu"


def _answering(port: int) -> bool:
    """True while the server is in the middle of a reply, perhaps for another window."""
    try:
        with urlopen(f"http://127.0.0.1:{port}/slots", timeout=0.6) as r:
            return any(s.get("is_processing") for s in json.load(r))
    except Exception:
        return False


def _stop_managed_pid(port: int = DEFAULT_WARM_PORT) -> None:
    pid_file = _pid_file(port)
    if not pid_file.is_file():
        return
    try:
        raw = pid_file.read_text(encoding="utf-8").strip()
        pid = int(raw.splitlines()[0]) if raw else 0
    except Exception:
        pid = 0
    if pid > 1 and "llama-server" in _command(pid, fresh=True):  # after a restart the number can belong to something else
        try:
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                    time.sleep(0.1)
                except OSError:
                    break
            else:
                os.kill(pid, signal.SIGKILL)  # a frozen server does not hear the polite request
        except OSError:
            pass
    try:
        pid_file.unlink(missing_ok=True)
    except Exception:
        pass


_HELD: set[int] = set()


def _users_dir(port: int) -> Path:
    return RUNS / f"nalu-warm-{port}.users"


def _hold(port: int) -> None:
    """Notes that this window uses the server, so another window that closes leaves it running."""
    try:
        d = _users_dir(port)
        d.mkdir(parents=True, exist_ok=True)
        (d / str(os.getpid())).write_text("", encoding="utf-8")
    except OSError:
        pass
    if port not in _HELD:
        _HELD.add(port)
        atexit.register(_let_go, port)


def _other_users(port: int) -> bool:
    """True while another live process still uses the server. Notes left by processes that are gone are cleared."""
    found = False
    try:
        notes = list(_users_dir(port).iterdir())
    except OSError:
        return False
    for note in notes:
        try:
            pid = int(note.name)
        except ValueError:
            continue
        if pid == os.getpid():
            continue
        try:
            os.kill(pid, 0)
            found = True
        except PermissionError:
            found = True
        except OSError:
            try:
                note.unlink()
            except OSError:
                pass
    return found


def _let_go(port: int) -> None:
    """At exit: stops the server only when no other window uses it and it is not in the middle of a reply."""
    try:
        (_users_dir(port) / str(os.getpid())).unlink(missing_ok=True)
    except OSError:
        pass
    if _other_users(port) or _answering(port):
        return
    keep = _keep_seconds()
    if keep <= 0:
        _stop_managed_pid(port)
        return
    # Kept warm for the next command: starting the model again costs seconds and its memory of the prompt. A small
    # detached helper stops it once nobody has used it for `keep` seconds. Only the program that asks for this
    # (NALU_AGENT_KEEP_SECONDS) gets it; without the setting the server stops at exit as before.
    try:
        stamp = RUNS / f"nalu-warm-{port}.released"
        stamp.write_text(str(time.time()), encoding="utf-8")
        subprocess.Popen([sys.executable, "-B", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import nalu_fast_backend as b; b._reap(int(sys.argv[2]), float(sys.argv[3]))", str(Path(__file__).resolve().parent), str(port), str(keep)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env={**os.environ, "NALU_AGENT_KEEP_SECONDS": "0"})
    except OSError:
        _stop_managed_pid(port)


def _keep_seconds() -> float:
    try:
        return max(0.0, min(3600.0, float(os.environ.get("NALU_AGENT_KEEP_SECONDS", "0") or 0)))
    except ValueError:
        return 0.0


def _reap(port: int, keep: float) -> None:
    """Runs detached after a command ends: stops the kept server when nothing has used or released it since."""
    stamp = RUNS / f"nalu-warm-{port}.released"
    try:
        mine = stamp.read_text(encoding="utf-8")
    except OSError:
        return
    time.sleep(keep)
    try:
        if stamp.read_text(encoding="utf-8") != mine:  # a later command released it again: its own helper decides
            return
    except OSError:
        return
    if _other_users(port) or _answering(port):
        return
    _stop_managed_pid(port)
    stamp.unlink(missing_ok=True)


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


def _first_words(url: str, role: str) -> None:
    """One unseen word, so the slow first pass is over before the user's own question."""
    try:
        _stream_once(url, [{"role": "user", "content": "Hi"}], role=role, max_tokens=1, timeout_sec=20)
    except Exception:
        pass


def ensure_warm_cpu_server(
    role: str = "auto",
    *,
    port: int = DEFAULT_WARM_PORT,
    reasoning_budget: int = 0,
    timeout_sec: float = 90.0,
    fresh: bool = False,
) -> dict[str, Any]:
    """Ensure the persistent warm llama-server is listening: on the GPU, or on the CPU when memory is short.

    - Fast path (~2ms): reuses already-warm server on 127.0.0.1:port with zero cold boot.
    - Cold path (once per reboot/model switch): starts detached `llama-server` (-c 4096) so every future `nalu` and `nalu-obl` command responds in 1-3 seconds.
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
    device = _pick_device(float(reg["roles"][requested].get("sizeGb") or 5), port)

    def fits(st: dict[str, Any] | None) -> bool:
        if not st or not (st["role"] == requested or (role == "auto" and st["role"] in cpu_safe_order)):
            return False
        here = _managed_device(port)
        return here in ("", device) or here == "gpu" and _answering(port)  # a crawling CPU server is replaced even in the middle of a reply

    existing = probe_warm_server(port)
    if not fresh and fits(existing):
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
            if fresh:
                _stop_managed_pid(port)
            existing = probe_warm_server(port)
            if fits(existing):
                return {
                    "url": existing["url"],
                    "role": existing["role"] or requested,
                    "port": port,
                    "coldBoot": False,
                }

            # If our managed server is running a different model on this port, swap it cleanly
            if existing is not None:
                _stop_managed_pid(port)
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
            ctx = min(int(info.get("defaultCtx", 8192)), 4096) if port != AGENT_PORT else 16384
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
                # "all", not 99: trainers wait for a server started with 99, and must not wait for this one.
                *(["-ngl", "all", "-t", "2"] if device == "gpu" else ["-ngl", "0", "-t", str(threads), "-tb", str(threads)]),
            ]
            if reasoning_budget == 0:
                cmd.extend(["--reasoning", "off", "--reasoning-budget", "0"])
            else:
                cmd.extend(["--reasoning", "on", "--reasoning-budget", str(reasoning_budget)])

            lf = LOG_FILE.open("a", encoding="utf-8")
            try:
                lf.write(f"\n=== [warm-cpu] launching role={requested} device={device} port={chosen_port} ctx={ctx} ===\n")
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

            _pid_file(chosen_port).write_text(f"{proc.pid}\n{requested}\n", encoding="utf-8")

            deadline = time.monotonic() + timeout_sec
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    _pid_file(chosen_port).unlink(missing_ok=True)
                    raise RuntimeError(f"Warm llama-server exited early (rc={proc.returncode}). Inspect {LOG_FILE}")
                st = probe_warm_server(chosen_port, timeout=0.6)
                if st is not None:
                    _first_words(st["url"], requested)
                    return {
                        "url": st["url"],
                        "role": requested,
                        "port": chosen_port,
                        "coldBoot": True,
                    }
                time.sleep(0.25)
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            _pid_file(chosen_port).unlink(missing_ok=True)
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


def keep_recent(history: list[dict[str, Any]], *, max_tokens: int, ctx: int = 4096) -> None:
    """Forgets the oldest half of a chat once it nears the model's limit.

    Dropping one message per turn would change the start of the prompt every time and make the
    server read the whole chat again; dropping many at once keeps replies quick in between.
    """
    room = max(600, ctx - max_tokens - 200) * 3
    size = lambda: sum(len(str(m.get("content") or "")) for m in history)  # noqa: E731
    if size() <= room:
        return
    while len(history) > 1 and size() > room // 2:
        del history[0]
    while len(history) > 1 and history[0].get("role") != "user":
        del history[0]


def agent_server(role: str = "auto") -> dict[str, Any]:
    """The 9B model for agent work, which it does clearly better than the 4B. Short of memory, the chat model does it."""
    hub = _ensure_hub()
    reg = hub.load_registry()
    if role == "auto" and "compact" in reg["roles"] and hub.is_role_downloaded(reg, "compact") and _pick_device(6.5, AGENT_PORT) == "gpu":
        try:
            srv = ensure_warm_cpu_server("compact", port=AGENT_PORT)
            _hold(AGENT_PORT)
            return srv
        except Exception:
            pass
    return ensure_warm_cpu_server(role=role)


class _Watch:
    """Notices a server that has frozen in the middle of a reply. A busy one still answers /health, so it is left alone."""

    def __init__(self, base_url: str) -> None:
        self.url, self.port = base_url.rstrip("/"), int(base_url.rstrip("/").rsplit(":", 1)[-1])
        self.heard, self.over = time.monotonic(), threading.Event()
        threading.Thread(target=self._look, daemon=True).start()

    def _look(self) -> None:
        missed = 0
        while not self.over.wait(1.0):
            if time.monotonic() - self.heard < 4:
                missed = 0
                continue
            try:
                with urlopen(f"{self.url}/health", timeout=3):
                    missed = 0
            except Exception:
                missed += 1
            if missed >= 3 and not self.over.is_set():
                _stop_managed_pid(self.port)  # ends the silent wait: the reader sees the line drop and starts again
                return


def stream_chat_completion(base_url: str, messages: list[dict[str, Any]], *, role: str = "micro", on_chunk: Callable[[str], None] | None = None, **options: Any) -> dict[str, Any]:
    """One reply. If the server dies or freezes it is started again and asked again, once, and the user only sees a pause."""
    shown: list[str] = []

    def pass_on(piece: str) -> None:
        shown.append(piece)
        if on_chunk is not None:
            on_chunk(piece)

    port = int(base_url.rstrip("/").rsplit(":", 1)[-1])
    ours = port in (DEFAULT_WARM_PORT, AGENT_PORT)
    for attempt in (1, 2):
        try:
            res = _stream_once(base_url, messages, role=role, on_chunk=pass_on, watch=ours, **options)
            res["streamed"] = on_chunk is not None
            return res
        except HTTPError as exc:
            raise RuntimeError(f"The model refused this: {exc.read(300).decode('utf-8', 'replace')}") from None
        except (OSError, HTTPException) as exc:
            if shown:
                note = "\n\n(The model stopped here. Ask again to get the rest.)"
                if on_chunk is not None:
                    on_chunk(note)
                return {"ok": True, "reply": "".join(shown).strip() + note, "thought": "", "pod": role, "elapsedSec": 0, "ttftSec": 0, "streamed": on_chunk is not None, "verified": False, "cut": True}
            if attempt == 2 or not ours:
                raise RuntimeError(f"The model did not answer ({exc}). Its log is {LOG_FILE}") from None
            base_url = ensure_warm_cpu_server(role, port=port, fresh=True)["url"]
    raise AssertionError("not reached")


def _lines(resp: Any, guard: _Watch | None) -> Iterator[bytes]:
    try:
        for line in resp:
            if guard:
                guard.heard = time.monotonic()
            yield line
    finally:
        if guard:
            guard.over.set()


def _stream_once(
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
    extra: dict[str, Any] | None = None,
    watch: bool = False,
) -> dict[str, Any]:
    """Stream chat completion over SSE from a warm local llama-server with sub-second TTFT."""
    payload: dict[str, Any] = {
        "model": role,
        "messages": messages,
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
        "top_p": float(top_p),
        "stream": True,
        **(extra or {}),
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

    guard = _Watch(base_url) if watch else None
    finished = False
    try:
        resp = urlopen(req, timeout=timeout_sec)
    except BaseException:
        if guard:
            guard.over.set()
        raise
    with resp:
        for raw_line in _lines(resp, guard):
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                finished = True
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

    if not finished:
        raise ConnectionError("the reply broke off")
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
        "pod": f"{role}@{_managed_device() or 'cpu'}",
        "elapsedSec": elapsed,
        "ttftSec": ttft if ttft is not None else elapsed,
        "streamed": bool(on_chunk is not None),
        "verified": False,
    }
