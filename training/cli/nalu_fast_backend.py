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
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

THIS_FILE = Path(__file__).resolve()
TRAINING = THIS_FILE.parent.parent
_NALU_HOME = Path(os.environ.get("NALU_HOME") or (Path.home() / ".nalu"))
RUNS = (TRAINING / "runs") if (TRAINING / "runs").is_dir() else (_NALU_HOME / "runs")
TEACHERS_DIR = TRAINING / "assist" / "uncensored_teachers"


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    """Cross-platform exclusive file lock (fcntl on macOS/Linux, lockfile/msvcrt on Windows)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as lk:
        if fcntl is not None:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lk.fileno(), fcntl.LOCK_UN)
        else:
            try:
                import msvcrt  # type: ignore[import-not-found]
                lk.seek(0)
                msvcrt.locking(lk.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    lk.seek(0)
                    msvcrt.locking(lk.fileno(), msvcrt.LK_UNLCK, 1)
            except Exception:
                yield

DEFAULT_WARM_PORT = int(os.environ.get("NALU_FAST_CPU_PORT", "18099"))
AGENT_PORT = int(os.environ.get("NALU_AGENT_PORT", "18117"))
CONSULT_PORT = int(os.environ.get("NALU_CONSULT_PORT", "18125"))
SWARM_EXTRA_PORT = int(os.environ.get("NALU_SWARM_EXTRA_PORT", "18126"))
SWARM_PORTS: tuple[int, ...] = (DEFAULT_WARM_PORT, AGENT_PORT, CONSULT_PORT, SWARM_EXTRA_PORT)
PID_FILE = RUNS / "nalu-fast-cpu.pid"
LOCK_FILE = RUNS / "nalu-fast-cpu.lock"
LOG_FILE = RUNS / "nalu-fast-cpu.log"

_SPAWNED_PROCS: dict[int, subprocess.Popen[Any]] = {}
_SPAWNED_LOCK = threading.Lock()
_SWARM_LEASE_LOCK = threading.Lock()
_SWARM_INFLIGHT: dict[int, int] = {}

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
    hdrs = _auth_headers()
    try:
        with urlopen(Request(f"{base}/health", headers=hdrs), timeout=timeout) as resp:
            if resp.status != 200:
                return None
    except HTTPError as exc:
        exc.close()
        return None
    except Exception:
        return None
    active_alias = ""
    try:
        with urlopen(Request(f"{base}/v1/models", headers=hdrs), timeout=timeout) as resp:
            data = json.loads(resp.read(200_000).decode("utf-8", errors="replace"))
            models = data.get("data") or []
            if models and isinstance(models[0], dict):
                active_alias = str(models[0].get("id") or "")
    except HTTPError as exc:
        exc.close()
    except Exception:
        pass
    return {"url": base, "role": active_alias, "port": port}


_COMMANDS: dict[int, tuple[float, str]] = {}
_LLAMA_DEV_CACHE: tuple[float, float | None] | None = None
_LLAMA_SEC_FLAGS_CACHE: dict[str, tuple[bool, bool, bool]] = {}


def local_api_key_file() -> Path:
    """Path to per-user 0600 loopback bearer key shared across local llama-server processes."""
    home = Path(os.environ.get("NALU_HOME") or (Path.home() / ".nalu"))
    return home / "local_api_key"


def ensure_local_api_key(*, create: bool = True) -> tuple[Path, str]:
    """Read or atomically create a 0600 per-user loopback bearer token for llama-server."""
    p = local_api_key_file()
    if p.is_file() and not p.is_symlink():
        try:
            os.chmod(p, 0o600)
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            tok = next((ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")), "")
            if len(tok) >= 16:
                return p, tok
        except OSError:
            pass
    if not create:
        return p, ""
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(p.parent, 0o700)
    except OSError:
        pass
    tok = secrets.token_urlsafe(32)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, (tok + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p, tok


def _auth_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    hdrs = dict(extra or {})
    _, tok = ensure_local_api_key(create=False)
    if tok and "Authorization" not in hdrs:
        hdrs["Authorization"] = f"Bearer {tok}"
    return hdrs


def _llama_security_flags(srv: str) -> list[str]:
    """Probe `llama-server --help` (cached) and return supported CORS-lock and `--api-key-file` flags."""
    srv_s = str(srv or "")
    if not srv_s:
        return []
    caps = _LLAMA_SEC_FLAGS_CACHE.get(srv_s)
    if caps is None:
        if not Path(srv_s).is_file():
            caps = (False, False, False)
        else:
            try:
                proc = subprocess.run(
                    [srv_s, "--help"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=4,
                )
                txt = (proc.stdout or "") + "\n" + (proc.stderr or "")
                caps = (
                    "--cors-origins" in txt,
                    "--no-cors-credentials" in txt,
                    "--api-key-file" in txt,
                )
            except (OSError, subprocess.SubprocessError):
                caps = (False, False, False)
        _LLAMA_SEC_FLAGS_CACHE[srv_s] = caps
    has_cors_orig, has_no_cred, has_key_file = caps
    flags: list[str] = []
    if has_cors_orig:
        flags.extend(["--cors-origins", "localhost"])
    if has_no_cred:
        flags.append("--no-cors-credentials")
    if has_key_file:
        try:
            key_path, tok = ensure_local_api_key(create=True)
            if tok and key_path.is_file():
                flags.extend(["--api-key-file", str(key_path)])
        except OSError:
            pass
    return flags

AGENT_ROLE_ORDER = (
    "compact",
    "qwen35_9b_obl",
    "qwen25_coder_7b_obl",
    "gemma4_12b_obl",
    "llama_cpu",
    "gemma_cpu",
    "qwen3_4b_obl",
    "micro",
)


def _command(pid: int, fresh: bool = False) -> str:
    """Return the command line of `pid`, cached briefly to avoid repeated process lookups."""
    kept = _COMMANDS.get(pid)
    if kept and not fresh and time.monotonic() - kept[0] < 15:
        return kept[1]
    pid_i = int(pid)
    cmd = ""
    if pid_i > 0:
        if os.name == "nt":
            try:
                cmd = subprocess.run(
                    [
                        "powershell", "-NoProfile", "-NonInteractive", "-Command",
                        f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid_i}').CommandLine",
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=4,
                ).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                cmd = ""
        else:
            try:
                cmd = subprocess.run(
                    ["ps", "-ww", "-o", "command=", "-p", str(pid_i)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                ).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                cmd = ""
    _COMMANDS[pid_i] = (time.monotonic(), cmd)
    return cmd


def _pid_file(port: int) -> Path:
    return PID_FILE if port == DEFAULT_WARM_PORT else RUNS / f"nalu-warm-{port}.pid"


def _lock_file(port: int) -> Path:
    return LOCK_FILE if port == DEFAULT_WARM_PORT else RUNS / f"nalu-warm-{port}.lock"


def _is_port_listening(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _cmd_matches_port(cmd: str, port: int) -> bool:
    if "llama-server" not in (cmd or "").lower():
        return False
    return bool(re.search(rf"--port(?:=|\s+){int(port)}\b", cmd))


def _managed_device(port: int = DEFAULT_WARM_PORT) -> str:
    """Where our own warm server runs: 'gpu', 'cpu', or '' when it is not ours."""
    try:
        cmd = _command(int(_pid_file(port).read_text(encoding="utf-8").split()[0]))
    except (OSError, ValueError, IndexError):
        return ""
    return "" if not _cmd_matches_port(cmd, port) else ("cpu" if "-ngl 0" in cmd else "gpu")


def _swap_used_gb() -> float | None:
    """Return current macOS swap used in GiB, or None if unavailable."""
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run(
            ["sysctl", "-n", "vm.swapusage"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        ).stdout
        m = re.search(r"used\s*=\s*([\d.]+)([MG])", out)
        if not m:
            return None
        val = float(m.group(1))
        return val if m.group(2) == "G" else val / 1024.0
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _available_ram_gb() -> float | None:
    """Return available system RAM in GB across macOS, Linux, and Windows."""
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["vm_stat"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            ).stdout
            page = int(re.search(r"page size of (\d+)", out)[1])
            return sum(int(re.search(rf"Pages {k}:\s+(\d+)", out)[1]) for k in ("free", "inactive", "purgeable")) * page / 1e9
        except (OSError, subprocess.SubprocessError, TypeError, ValueError):
            return None
    if os.name == "nt":
        try:
            import ctypes

            class _MemStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _MemStatus(dwLength=ctypes.sizeof(_MemStatus))
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return st.ullAvailPhys / 1e9
        except Exception:
            return None
        return None
    try:
        info = Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace")
        m = re.search(r"^MemAvailable:\s+(\d+)\s+kB", info, re.M)
        if m:
            return int(m.group(1)) / 1_000_000.0
    except OSError:
        pass
    return None


def _probe_discrete_gpu_free_gb() -> float | None:
    """Detect free VRAM (GiB) on NVIDIA/Vulkan/ROCm/SYCL GPUs on Windows and Linux."""
    global _LLAMA_DEV_CACHE
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            out = subprocess.run(
                [nvidia_smi, "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
            ).stdout
            vals = [float(ln.strip()) for ln in out.splitlines() if ln.strip().replace(".", "", 1).isdigit()]
            if vals:
                return max(vals) / 1024.0
        except (OSError, subprocess.SubprocessError, ValueError):
            pass

    if _LLAMA_DEV_CACHE and time.monotonic() - _LLAMA_DEV_CACHE[0] < 60.0:
        return _LLAMA_DEV_CACHE[1]
    free_gb: float | None = None
    try:
        srv = _ensure_hub().find_llama_server()
        if srv:
            out = subprocess.run(
                [srv, "--list-devices"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            ).stdout
            best_mib = 0.0
            for ln in out.splitlines():
                if not re.search(r"\b(CUDA|Vulkan|ROCm|HIP|SYCL|Metal)\d*\b", ln, re.I):
                    continue
                m_free = re.search(r"(\d+)\s*MiB\s*free", ln, re.I)
                if m_free:
                    best_mib = max(best_mib, float(m_free.group(1)))
                    continue
                m_tot = re.search(r"\((\d+)\s*MiB", ln, re.I)
                if m_tot:
                    best_mib = max(best_mib, float(m_tot.group(1)) * 0.8)
            if best_mib > 0:
                free_gb = best_mib / 1024.0
    except Exception:
        free_gb = None
    _LLAMA_DEV_CACHE = (time.monotonic(), free_gb)
    return free_gb


def _total_ram_gb() -> float | None:
    """Return total system RAM in GB across macOS, Linux, and Windows."""
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["sysctl", "-n", "hw.memsize"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
            ).stdout.strip()
            return int(out) / 1e9 if out.isdigit() else None
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
    if os.name == "nt":
        try:
            import ctypes

            class _MemStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _MemStatus(dwLength=ctypes.sizeof(_MemStatus))
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return st.ullTotalPhys / 1e9
        except Exception:
            return None
        return None
    try:
        info = Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace")
        m = re.search(r"^MemTotal:\s+(\d+)\s+kB", info, re.M)
        if m:
            return int(m.group(1)) / 1_000_000.0
    except OSError:
        pass
    return None


def _tiny_env_enabled() -> bool:
    return os.environ.get("NALU_TINY_MODE", "").strip().lower() in ("1", "true", "yes", "on")


def detect_host_resources() -> dict[str, Any]:
    """Snapshot host CPU cores, RAM, swap, and free discrete GPU VRAM."""
    ram_total = _total_ram_gb()
    ram_avail = _available_ram_gb()
    swap_gb = _swap_used_gb()
    vram_free = None if sys.platform == "darwin" else _probe_discrete_gpu_free_gb()
    tiny = _tiny_env_enabled() or (ram_avail is not None and ram_avail < 8.0) or (vram_free is not None and vram_free < 6.0)
    return {
        "cpu_cores": int(os.cpu_count() or 1),
        "ram_total_gb": round(ram_total, 1) if ram_total is not None else None,
        "ram_avail_gb": round(ram_avail, 1) if ram_avail is not None else None,
        "gpu_vram_free_gb": round(vram_free, 1) if vram_free is not None else None,
        "swap_used_gb": round(swap_gb, 1) if swap_gb is not None else None,
        "tiny_mode": bool(tiny),
    }


def _is_tiny_mode(size_gb: float = 0.0, device: str = "cpu") -> bool:
    """True when tiny-hardware streaming/KV-quant flags should be enabled."""
    if _tiny_env_enabled():
        return True
    ram_avail = _available_ram_gb()
    if ram_avail is not None and ram_avail < max(8.0, float(size_gb) + 2.5):
        return True
    if device == "gpu" and sys.platform != "darwin":
        vram_free = _probe_discrete_gpu_free_gb()
        if vram_free is not None and vram_free < float(size_gb) + 2.0:
            return True
    return False


def _pick_gpu_layers(size_gb: float, vram_free_gb: float | None = None) -> str:
    """Choose 'all' when VRAM fits, honoring NALU_NGL or computing partial layer offload on tight GPUs."""
    env_ngl = os.environ.get("NALU_NGL", "").strip().lower()
    if env_ngl == "all" or env_ngl.isdigit():
        return env_ngl
    if sys.platform == "darwin" or size_gb <= 0.0:
        return "all"
    vram = _probe_discrete_gpu_free_gb() if vram_free_gb is None else vram_free_gb
    if vram is None or vram >= size_gb + 1.5:
        return "all"
    if vram < 1.5:
        return "0"
    ratio = max(0.15, min(0.9, (vram - 0.8) / max(size_gb, 1.0)))
    return str(max(6, min(64, int(round(ratio * 40)))))


def _process_nice(pid: int) -> int | None:
    """Return POSIX nice value for `pid`, or None if unavailable."""
    if os.name == "nt" or int(pid) <= 1:
        return None
    try:
        out = subprocess.run(
            ["ps", "-o", "nice=", "-p", str(int(pid))],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
        ).stdout.strip()
        return int(out) if out else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _port_throttled(port: int) -> bool:
    """True if our managed server on `port` was reniced heavily (e.g. NI>=10 by a power governor)."""
    try:
        pid = int(_pid_file(port).read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return False
    if not _cmd_matches_port(_command(pid), port):
        return False
    ni = _process_nice(pid)
    return ni is not None and ni >= 10


def _port_needs_security_recycle(port: int) -> bool:
    """True if our managed llama-server on `port` predates CORS/bearer auth and should auto-recycle."""
    try:
        pid = int(_pid_file(port).read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return False
    cmd = _command(pid)
    if not _cmd_matches_port(cmd, port):
        return False
    parts = cmd.split()
    if not parts or not Path(parts[0]).is_file():
        return False
    sec_flags = _llama_security_flags(parts[0])
    if "--api-key-file" in sec_flags and "--api-key-file" not in cmd:
        return True
    if "--cors-origins" in sec_flags and "--cors-origins" not in cmd:
        return True
    return False


def _pick_device(size_gb: float, port: int = DEFAULT_WARM_PORT) -> str:
    """Pick GPU when memory is healthy; allow tiny primary chat (<=4 GB) on Metal GPU alongside trainers."""
    asked = os.environ.get("NALU_FAST_DEVICE", "").strip().lower()
    if asked in ("cpu", "gpu"):
        return asked
    lock_held = False
    trainers_active = False
    try:
        hub = _ensure_hub()
        lock_held = bool(hub._gpu_exclusive_lock_held())
        trainers_active = bool(hub.find_active_gpu_trainers())
    except Exception:
        pass
    if lock_held:
        return "cpu"

    is_tiny_chat = (port == DEFAULT_WARM_PORT) and (0.0 < float(size_gb) <= 4.0)
    is_light_agent = (port in (AGENT_PORT, CONSULT_PORT, SWARM_EXTRA_PORT)) and (0.0 < float(size_gb) <= 6.0)
    if trainers_active and not (sys.platform == "darwin" and (is_tiny_chat or is_light_agent)):
        return "cpu"

    if sys.platform == "darwin":
        free = _available_ram_gb()
        swap_gb = _swap_used_gb()
        cur_dev = _managed_device(port)
        already_gpu = cur_dev == "gpu"
        # A server already resident on `port` (cpu or gpu) already accounts for `size_gb` in unified RAM.
        eff_free = (free + size_gb) if (cur_dev in ("cpu", "gpu") and free is not None) else free
        # On Apple Silicon unified memory, tiny primary chat (<=4 GB) uses the same ~2.6 GB RAM on
        # Metal GPU (-ngl all) as on CPU while running 5-50x faster (~100ms TTFT).
        if is_tiny_chat:
            total_gb = _total_ram_gb()
            if already_gpu or (eff_free is not None and eff_free >= 1.5) or (total_gb is not None and total_gb >= 16.0):
                return "gpu"
            return "cpu"
        # Lightweight coding agent (<=6 GB on AGENT_PORT, e.g. 9B compact) runs on Metal GPU when
        # RAM headroom is healthy (>= size_gb + 4 GB), and NEVER self-downgrades once already loaded on GPU.
        if is_light_agent:
            if already_gpu:
                return "gpu" if (free is None or free >= 2.0) else "cpu"
            if trainers_active:
                return "gpu" if (eff_free is not None and eff_free >= size_gb + 4.0) else "cpu"
        # Heavy models (>6 GB) stay strictly guarded against high swap and tight memory.
        swap_ok = (swap_gb is None) or (swap_gb <= 8.0) or (eff_free is not None and eff_free >= size_gb + 8.0)
        if already_gpu:
            return "gpu" if (swap_ok and (free is None or free >= 2.0)) else "cpu"
        if not swap_ok:
            return "cpu"
        return "gpu" if (eff_free is not None and eff_free > size_gb + 4.0) else "cpu"

    if _managed_device(port) == "gpu":
        return "gpu"
    vram_gb = _probe_discrete_gpu_free_gb()
    return "gpu" if (vram_gb is not None and vram_gb > size_gb + 1.5) else "cpu"


def server_context_size(port: int = DEFAULT_WARM_PORT, *, default: int = 4096) -> int:
    """Read live n_ctx from loopback llama-server /props, falling back to its -c flag or default."""
    try:
        with urlopen(Request(f"http://127.0.0.1:{int(port)}/props", headers=_auth_headers()), timeout=0.45) as resp:
            data = json.loads(resp.read(200_000).decode("utf-8", errors="replace"))
            n_ctx = int((data.get("default_generation_settings") or {}).get("n_ctx") or data.get("n_ctx") or 0)
            if n_ctx > 0:
                return n_ctx
    except HTTPError as exc:
        exc.close()
    except Exception:
        pass
    try:
        pid = int(_pid_file(port).read_text(encoding="utf-8").split()[0])
        m = re.search(r"(?:^|\s)-c(?:=|\s+)(\d+)\b", _command(pid))
        if m:
            return int(m.group(1))
    except (OSError, ValueError, IndexError):
        pass
    return default


def server_info(port: int = DEFAULT_WARM_PORT) -> dict[str, Any] | None:
    """Return {'url', 'role', 'port', 'ctx', 'device'} for a live warm server, or None."""
    st = probe_warm_server(port)
    if not st:
        return None
    fallback_ctx = 16384 if port == AGENT_PORT else 4096
    return {
        **st,
        "ctx": server_context_size(port, default=fallback_ctx),
        "device": _managed_device(port) or "cpu",
    }


def _answering(port: int) -> bool:
    """True while the server is in the middle of a reply, perhaps for another window."""
    try:
        with urlopen(Request(f"http://127.0.0.1:{port}/slots", headers=_auth_headers()), timeout=0.6) as r:
            return any(s.get("is_processing") for s in json.load(r))
    except HTTPError as exc:
        exc.close()
        return False
    except Exception:
        return False


def _stop_managed_pid(port: int = DEFAULT_WARM_PORT) -> None:
    pid_file = _pid_file(port)
    pid = 0
    if pid_file.is_file():
        try:
            raw = pid_file.read_text(encoding="utf-8").strip()
            pid = int(raw.splitlines()[0]) if raw else 0
        except Exception:
            pid = 0
    proc: subprocess.Popen[Any] | None = None
    if pid > 1:
        with _SPAWNED_LOCK:
            proc = _SPAWNED_PROCS.pop(pid, None)
    if proc is not None:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            except OSError:
                pass
        _COMMANDS.pop(pid, None)
    elif pid > 1 and _cmd_matches_port(_command(pid, fresh=True), port):  # verify both binary and port so recycled PIDs or unrelated servers are never touched
        try:
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                if os.name != "nt":
                    try:
                        waited_pid, _ = os.waitpid(pid, os.WNOHANG)
                        if waited_pid == pid:
                            break
                    except ChildProcessError:
                        pass
                try:
                    os.kill(pid, 0)
                    time.sleep(0.1)
                except OSError:
                    break
            else:
                if hasattr(signal, "SIGKILL"):
                    try:
                        os.kill(pid, signal.SIGKILL)  # a frozen server does not hear the polite request
                    except OSError:
                        pass
                if os.name != "nt":
                    try:
                        os.waitpid(pid, os.WNOHANG)
                    except ChildProcessError:
                        pass
        except OSError:
            pass
        _COMMANDS.pop(pid, None)
    try:
        pid_file.unlink(missing_ok=True)
    except Exception:
        pass
    if pid > 1:
        sock_deadline = time.monotonic() + 2.0
        while time.monotonic() < sock_deadline and _is_port_listening(port):
            time.sleep(0.05)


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


def _port_in_use(port: int) -> bool:
    """True while this process or another process actively holds or queries `port`."""
    return (port in _HELD) or _other_users(port) or _answering(port)


def _is_port_leased(port: int) -> bool:
    with _SWARM_LEASE_LOCK:
        return _SWARM_INFLIGHT.get(port, 0) > 0


def _lease_swarm_port(port: int) -> bool:
    """Atomically claim `port` for a concurrent swarm request if no local thread holds it."""
    with _SWARM_LEASE_LOCK:
        if _SWARM_INFLIGHT.get(port, 0) > 0:
            return False
        _SWARM_INFLIGHT[port] = 1
        return True


def _release_swarm_port(port: int) -> None:
    with _SWARM_LEASE_LOCK:
        cur = _SWARM_INFLIGHT.get(port, 0)
        if cur <= 1:
            _SWARM_INFLIGHT.pop(port, None)
        else:
            _SWARM_INFLIGHT[port] = cur - 1


def swarm_ports_status() -> list[dict[str, Any]]:
    """Probe all SWARM_PORTS concurrently and return live warm server snapshots."""
    def _one(port: int) -> dict[str, Any] | None:
        info = server_info(port)
        if not info:
            return None
        info["busy"] = bool(_is_port_leased(port) or _answering(port))
        return info

    with ThreadPoolExecutor(max_workers=len(SWARM_PORTS)) as pool:
        results = list(pool.map(_one, SWARM_PORTS))
    return [r for r in results if r is not None]


def pick_parallel_consult_port(
    role: str,
    *,
    size_gb: float = 5.0,
    reasoning_budget: int = 0,
    allow_agent_port: bool = True,
) -> tuple[dict[str, Any] | None, int, bool]:
    """Select an idle warm server for `role` or lease a free parallel consult port in SWARM_PORTS.

    Returns `(existing_server_or_None, chosen_port, leased)`. Caller must call
    `_release_swarm_port(chosen_port)` in a `finally` block when `leased` is True.
    """
    if reasoning_budget == 0:
        cand_ports = [CONSULT_PORT, SWARM_EXTRA_PORT, DEFAULT_WARM_PORT]
        if allow_agent_port and not _port_in_use(AGENT_PORT):
            cand_ports.append(AGENT_PORT)
        for cand_port in cand_ports:
            if _is_port_leased(cand_port):
                continue
            st = probe_warm_server(cand_port)
            if st and st.get("role") == role and not _answering(cand_port):
                want_dev = _pick_device(size_gb, cand_port)
                cur_dev = _managed_device(cand_port)
                if cur_dev in ("", want_dev) and _lease_swarm_port(cand_port):
                    return st, cand_port, True

    consult_pool = (CONSULT_PORT, SWARM_EXTRA_PORT)
    for port in consult_pool:
        if not _is_port_leased(port) and not _answering(port) and _lease_swarm_port(port):
            return None, port, True
    for port in consult_pool:
        if _lease_swarm_port(port):
            return None, port, True
    return None, CONSULT_PORT, False


def _reaper_lock_file(port: int) -> Path:
    return RUNS / f"nalu-warm-{port}.reaper.lock"


def _reaper_pid_file(port: int) -> Path:
    return RUNS / f"nalu-warm-{port}.reaper.pid"


def _reaper_running(port: int) -> bool:
    """True if a singleton `_reap` helper is already alive for `port`."""
    lock_file = _reaper_lock_file(port)
    if lock_file.is_file() and fcntl is not None:
        try:
            with lock_file.open("a+", encoding="utf-8") as lk:
                try:
                    fcntl.flock(lk.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(lk.fileno(), fcntl.LOCK_UN)
                except BlockingIOError:
                    return True
        except OSError:
            pass
    pid_file = _reaper_pid_file(port)
    if pid_file.is_file():
        try:
            pid = int(pid_file.read_text(encoding="utf-8").strip().splitlines()[0])
        except (OSError, ValueError, IndexError):
            pid = 0
        if pid > 1 and pid != os.getpid():
            try:
                os.kill(pid, 0)
                if "_reap" in _command(pid, fresh=True):
                    return True
            except OSError:
                pass
        try:
            pid_file.unlink(missing_ok=True)
        except OSError:
            pass
    return False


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
    # Kept warm for the next command: update the singleton release timestamp and spawn at most one
    # detached reaper per port so repeated CLI exits never accumulate duplicate sleeping `_reap` processes.
    try:
        RUNS.mkdir(parents=True, exist_ok=True)
        stamp = RUNS / f"nalu-warm-{port}.released"
        stamp.write_text(f"{time.time()}\n", encoding="utf-8")
        if _reaper_running(port):
            return
        popen_kw: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "env": {**os.environ, "NALU_AGENT_KEEP_SECONDS": "0"},
        }
        if os.name != "nt":
            popen_kw["start_new_session"] = True
        else:
            popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        proc = subprocess.Popen(
            [
                sys.executable, "-B", "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); import nalu_fast_backend as b; b._reap(int(sys.argv[2]), float(sys.argv[3]))",
                str(Path(__file__).resolve().parent), str(port), str(keep),
            ],
            **popen_kw,
        )
        proc_pid = getattr(proc, "pid", None)
        if isinstance(proc_pid, int) and proc_pid > 1:
            try:
                _reaper_pid_file(port).write_text(f"{proc_pid}\n", encoding="utf-8")
            except OSError:
                pass
    except OSError:
        _stop_managed_pid(port)


def _keep_seconds() -> float:
    try:
        return max(0.0, min(3600.0, float(os.environ.get("NALU_AGENT_KEEP_SECONDS", "0") or 0)))
    except ValueError:
        return 0.0


def _reap(port: int, keep: float) -> None:
    """Singleton detached helper: sleeps until `keep` seconds after the latest release timestamp, then stops the idle server."""
    RUNS.mkdir(parents=True, exist_ok=True)
    lock_file = _reaper_lock_file(port)
    pid_file = _reaper_pid_file(port)
    stamp = RUNS / f"nalu-warm-{port}.released"
    try:
        lk = lock_file.open("a+", encoding="utf-8")
    except OSError:
        return
    try:
        if fcntl is not None:
            try:
                fcntl.flock(lk.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
        try:
            pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
        except OSError:
            pass
        while True:
            try:
                raw = stamp.read_text(encoding="utf-8").strip()
                released_at = float(raw.splitlines()[0])
            except (OSError, ValueError, IndexError):
                return
            remaining = (released_at + keep) - time.time()
            if remaining > 0:
                time.sleep(min(remaining, 15.0))
                continue
            try:
                latest_raw = stamp.read_text(encoding="utf-8").strip()
                if latest_raw != raw:
                    continue
            except OSError:
                return
            if _other_users(port):
                return
            if _answering(port):
                time.sleep(min(max(keep, 1.0), 15.0))
                continue
            with _exclusive_lock(_lock_file(port)):
                try:
                    latest_raw = stamp.read_text(encoding="utf-8").strip()
                    if latest_raw != raw:
                        continue
                except OSError:
                    return
                if _other_users(port):
                    return
                if _answering(port):
                    continue
                _stop_managed_pid(port)
                stamp.unlink(missing_ok=True)
                return
    finally:
        try:
            if pid_file.is_file() and pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
                pid_file.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            if fcntl is not None:
                fcntl.flock(lk.fileno(), fcntl.LOCK_UN)
        finally:
            lk.close()


def stop_warm_server(port: int = DEFAULT_WARM_PORT) -> bool:
    """Stop a persistent warm Nalu fast server if running."""
    RUNS.mkdir(parents=True, exist_ok=True)
    with _exclusive_lock(_lock_file(port)):
        was_up = probe_warm_server(port) is not None or _pid_file(port).is_file()
        _stop_managed_pid(port)
        return was_up


def _first_words(url: str, role: str) -> None:
    """One unseen word, so the slow first pass is over before the user's own question."""
    try:
        _stream_once(url, [{"role": "user", "content": "Hi"}], role=role, max_tokens=1, timeout_sec=20)
    except Exception:
        pass


DEFAULT_GPU_CACHE_RAM_MB = 256
DEFAULT_CPU_CACHE_RAM_MB = 0
DEFAULT_AGENT_CACHE_RAM_MB = 256


def _cache_ram_mib(device: str, *, port: int = DEFAULT_WARM_PORT) -> int:
    """Bounded llama.cpp `--cache-ram` MiB cap (keeps AGENT_PORT prompt prefix hot while preventing 8 GiB swap bloat)."""
    raw = os.environ.get("NALU_FAST_CACHE_RAM_MB", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    if port == AGENT_PORT:
        return DEFAULT_AGENT_CACHE_RAM_MB
    return DEFAULT_GPU_CACHE_RAM_MB if device == "gpu" else DEFAULT_CPU_CACHE_RAM_MB


def _build_warm_server_cmd(
    srv: str,
    model_path: str | Path,
    *,
    port: int,
    ctx: int,
    role: str,
    device: str,
    threads: int = 6,
    reasoning_budget: int = 0,
    size_gb: float = 0.0,
    tiny_mode: bool | None = None,
) -> list[str]:
    cache_ram_mb = _cache_ram_mib(device, port=port)
    use_tiny = _is_tiny_mode(size_gb, device) if tiny_mode is None else bool(tiny_mode)
    if device == "gpu":
        ngl = _pick_gpu_layers(size_gb) if use_tiny else "all"
        dev_flags = ["-ngl", ngl, "-fa", "on", "-t", "2"] if ngl != "0" else ["-ngl", "0", "-t", str(threads), "-tb", str(threads)]
    else:
        dev_flags = ["-ngl", "0", "-t", str(threads), "-tb", str(threads)]
    cmd = [
        srv,
        "-m", str(model_path),
        "--host", "127.0.0.1",
        "--port", str(port),
        "-c", str(ctx),
        "-np", "1",
        "--cache-ram", str(cache_ram_mb),
        "--alias", role,
        "--jinja",
        # "all", not 99: trainers wait for a server started with 99, and must not wait for this one.
        *dev_flags,
    ]
    if use_tiny:
        # llama-server streams weights via mmap by default (no --no-mmap); add Q8_0 KV cache + flash attn for tiny hosts.
        if "-fa" not in cmd:
            cmd.extend(["-fa", "on"])
        cmd.extend(["-ctk", "q8_0", "-ctv", "q8_0"])
    if reasoning_budget == 0:
        cmd.extend(["--reasoning", "off", "--reasoning-budget", "0"])
    else:
        cmd.extend(["--reasoning", "on", "--reasoning-budget", str(reasoning_budget)])
    cmd.extend(_llama_security_flags(srv))
    return cmd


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

    cpu_safe_order = (
        "micro",
        "qwen3_4b_obl",
        "qwen25_coder_7b_obl",
        "compact",
        "gemma_cpu",
        "llama_cpu",
        "qwen35_9b_obl",
        "cyber_ornith_9b_obl",
        "glm4_9b_obl",
        "gemma4_12b_obl",
        "vision_cpu",
    )
    requested = (role or "auto").strip()
    if requested.lower() == "nalu":
        requested = "auto"
    if requested != "auto":
        if requested not in reg["roles"]:
            raise ValueError(f"Unknown model role: {requested}")
        if not reg["roles"][requested].get("cpuSafeDuringGpuTraining"):
            fallback = next((c for c in cpu_safe_order if c in reg["roles"] and hub.is_role_downloaded(reg, c)), "micro")
            requested = fallback
    else:
        for cand in cpu_safe_order:
            if cand in reg["roles"] and hub.is_role_downloaded(reg, cand):
                requested = cand
                break

    if requested == "auto" or not hub.is_role_downloaded(reg, requested):
        raise RuntimeError(f"No downloaded CPU-safe local model found for role '{requested}'. Run `nalu model download micro`.")

    # Fast lock-free probe first (~2ms)
    device = _pick_device(float(reg["roles"][requested].get("sizeGb") or 5), port)

    def fits(st: dict[str, Any] | None, check_port: int = port) -> bool:
        if not st or not (st["role"] == requested or (role in ("auto", "nalu") and st["role"] in cpu_safe_order)):
            return False
        if _port_needs_security_recycle(check_port) and not _other_users(check_port):
            return False
        if check_port == DEFAULT_WARM_PORT and _port_throttled(check_port) and not _other_users(check_port):
            return False
        here = _managed_device(check_port)
        return here in ("", device) or (here == "gpu" and _answering(check_port))  # a crawling CPU server is replaced even in the middle of a reply

    existing = probe_warm_server(port)
    if not fresh and fits(existing, port):
        return {
            "url": existing["url"],
            "role": existing["role"] or requested,
            "port": port,
            "ctx": server_context_size(port, default=16384 if port == AGENT_PORT else 4096),
            "device": _managed_device(port) or device,
            "coldBoot": False,
        }

    RUNS.mkdir(parents=True, exist_ok=True)
    with _exclusive_lock(_lock_file(port)):
        if fresh:
            _stop_managed_pid(port)
        existing = probe_warm_server(port)
        if not fresh and fits(existing, port):
            return {
                "url": existing["url"],
                "role": existing["role"] or requested,
                "port": port,
                "ctx": server_context_size(port, default=16384 if port == AGENT_PORT else 4096),
                "device": _managed_device(port) or device,
                "coldBoot": False,
            }

        # Avoid killing another process's active in-flight stream on a shared warm port
        chosen_port = port
        if existing is not None and _answering(port) and _other_users(port):
            chosen_port = -1
        else:
            # Stop any previous or stale/unresponsive managed server on this port before rebinding
            if existing is not None or _pid_file(port).is_file():
                _stop_managed_pid(port)
            if _is_port_listening(port):
                chosen_port = -1

        if chosen_port == -1:
            reserved = set(SWARM_PORTS)
            for alt in range(port + 1, port + 16):
                if alt in reserved:
                    continue
                alt_st = probe_warm_server(alt)
                if not fresh and fits(alt_st, alt):
                    return {
                        "url": alt_st["url"],
                        "role": alt_st["role"] or requested,
                        "port": alt,
                        "ctx": server_context_size(alt, default=4096),
                        "device": _managed_device(alt) or device,
                        "coldBoot": False,
                    }
                if _pid_file(alt).is_file() and not _answering(alt) and not _other_users(alt):
                    _stop_managed_pid(alt)
                if not _is_port_listening(alt):
                    chosen_port = alt
                    break
            if chosen_port == -1:
                raise RuntimeError(f"All local warm ports ({port}..{port + 15}) are busy.")

        srv = hub.find_llama_server()
        if not srv:
            raise RuntimeError("llama-server not found. Install llama.cpp (macOS: `brew install llama.cpp`, Windows: `winget install ggml.llamacpp`, or run `nalu install-guide`).")
        model_path = hub.role_primary_path(reg, requested)
        if not model_path.is_file():
            raise RuntimeError(f"Model file missing for '{requested}': {model_path}")

        info = reg["roles"][requested]
        # 4096 ctx + 6 P-core threads keeps RAM tight (~2.8GB) & avoids slow E-core contention;
        # AGENT_PORT gets up to 16384 ctx (capped to model's native gpuCtx) for multi-file repo editing.
        ctx = min(int(info.get("gpuCtx", 16384)), 16384) if chosen_port == AGENT_PORT else min(int(info.get("defaultCtx", 8192)), 4096)
        threads = min(6, max(2, (os.cpu_count() or 6) // 2)) if os.name == "nt" else 6
        cmd = _build_warm_server_cmd(
            srv,
            model_path,
            port=chosen_port,
            ctx=ctx,
            role=requested,
            device=device,
            threads=threads,
            reasoning_budget=reasoning_budget,
            size_gb=float(info.get("sizeGb") or 0.0),
        )

        # Invalidate any stale idle-release timestamp so a sleeping reaper never kills the newly launched server
        try:
            (RUNS / f"nalu-warm-{chosen_port}.released").unlink(missing_ok=True)
        except OSError:
            pass

        lf = LOG_FILE.open("a", encoding="utf-8")
        try:
            lf.write(f"\n=== [warm-cpu] launching role={requested} device={device} port={chosen_port} ctx={ctx} cache_ram_mb={_cache_ram_mib(device, port=chosen_port)} ===\n")
            lf.flush()
            popen_kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": lf, "stderr": subprocess.STDOUT}
            if os.name != "nt":
                popen_kw["start_new_session"] = True
            else:
                popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            proc = subprocess.Popen(cmd, **popen_kw)
        finally:
            lf.close()

        with _SPAWNED_LOCK:
            _SPAWNED_PROCS[proc.pid] = proc
        _pid_file(chosen_port).write_text(f"{proc.pid}\n{requested}\n", encoding="utf-8")

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                with _SPAWNED_LOCK:
                    _SPAWNED_PROCS.pop(proc.pid, None)
                _pid_file(chosen_port).unlink(missing_ok=True)
                raise RuntimeError(f"Warm llama-server exited early (rc={proc.returncode}). Inspect {LOG_FILE}")
            st = probe_warm_server(chosen_port, timeout=0.6)
            if st is not None:
                _first_words(st["url"], requested)
                return {
                    "url": st["url"],
                    "role": requested,
                    "port": chosen_port,
                    "ctx": ctx,
                    "device": device,
                    "coldBoot": True,
                }
            time.sleep(0.25)
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        with _SPAWNED_LOCK:
            _SPAWNED_PROCS.pop(proc.pid, None)
        _pid_file(chosen_port).unlink(missing_ok=True)
        raise RuntimeError(f"Timed out waiting for warm llama-server '{requested}' on port {chosen_port}")


class _ThinkStreamFilter:
    """Incrementally separates `<think>...</think>` blocks from answer tokens and streams thoughts live."""

    def __init__(self, *, show_think: bool = False, on_thought: Callable[[str], None] | None = None) -> None:
        self.show_think = show_think
        self.on_thought = on_thought
        self._in_think = False
        self._buf = ""
        self.thought_parts: list[str] = []

    def _record_thought(self, piece: str) -> None:
        if not piece:
            return
        self.thought_parts.append(piece)
        if self.on_thought is not None:
            self.on_thought(piece)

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
                    self._record_thought(self._buf[:idx])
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
                    self._record_thought(self._buf[:-hold])
                    self._buf = self._buf[-hold:]
                else:
                    self._record_thought(self._buf)
                    self._buf = ""
                break
        return "".join(out)

    def flush(self) -> str:
        if self.show_think:
            rem, self._buf = self._buf, ""
            return rem
        if self._in_think:
            self._record_thought(self._buf)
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
    """Promote the strongest downloaded coding model onto AGENT_PORT (16K ctx) across macOS, Windows, and Linux."""
    hub = _ensure_hub()
    reg = hub.load_registry()
    req = (role or "auto").strip()
    if req.lower() in ("auto", "nalu"):
        # Reuse an already-healthy warm 16K coding model on AGENT_PORT instead of dropping to 4K micro
        # if swap or free RAM fluctuates transiently.
        warm_agent = probe_warm_server(AGENT_PORT)
        if (
            warm_agent
            and warm_agent.get("role") in AGENT_ROLE_ORDER
            and warm_agent.get("role") != "micro"
            and not _port_needs_security_recycle(AGENT_PORT)
        ):
            warm_role = str(warm_agent["role"])
            warm_dev = _managed_device(AGENT_PORT)
            warm_info = reg.get("roles", {}).get(warm_role) or {}
            want_dev = _pick_device(float(warm_info.get("sizeGb") or 5.5), AGENT_PORT)
            if warm_dev == "gpu" or want_dev != "gpu" or _answering(AGENT_PORT):
                _hold(AGENT_PORT)
                return {
                    "url": warm_agent["url"],
                    "role": warm_role,
                    "port": AGENT_PORT,
                    "ctx": server_context_size(AGENT_PORT, default=16384),
                    "device": warm_dev or want_dev,
                    "coldBoot": False,
                }
        for cand in AGENT_ROLE_ORDER:
            info = reg.get("roles", {}).get(cand)
            if not info or not hub.is_role_downloaded(reg, cand):
                continue
            size_gb = float(info.get("sizeGb") or 5.5)
            if cand == "micro":
                break
            can_gpu = _pick_device(size_gb, AGENT_PORT) == "gpu"
            free_ram = _available_ram_gb()
            swap_gb = _swap_used_gb()
            can_cpu = (
                bool(info.get("cpuSafeDuringGpuTraining"))
                and size_gb <= 6.5
                and (swap_gb is None or swap_gb <= 8.0)
                and (free_ram is None or free_ram > size_gb + 3.0)
            )
            if can_gpu or can_cpu:
                try:
                    srv = ensure_warm_cpu_server(cand, port=AGENT_PORT)
                    _hold(AGENT_PORT)
                    return srv
                except Exception:
                    continue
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
                with urlopen(Request(f"{self.url}/health", headers=_auth_headers()), timeout=3):
                    missed = 0
            except HTTPError as exc:
                exc.close()
                missed += 1
            except Exception:
                missed += 1
            if missed >= 3 and not self.over.is_set():
                _stop_managed_pid(self.port)  # ends the silent wait: the reader sees the line drop and starts again
                return


class _FallbackUserCancelled(Exception):
    """Fallback cancellation error when nalu_logo is not imported."""


def _cancelled_cls() -> type[Exception]:
    try:
        import nalu_logo as _ui
        cls = getattr(_ui, "UserCancelled", None)
        if isinstance(cls, type) and issubclass(cls, Exception):
            return cls
    except Exception:
        pass
    return _FallbackUserCancelled


def stream_chat_completion(
    base_url: str,
    messages: list[dict[str, Any]],
    *,
    role: str = "micro",
    on_chunk: Callable[[str], None] | None = None,
    on_thought: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    register_abort: Callable[[Callable[[], None]], None] | None = None,
    **options: Any,
) -> dict[str, Any]:
    """One reply. If the server dies or freezes it is started again once; Esc cancellation aborts immediately without retry."""
    cancelled_err = _cancelled_cls()
    if cancel_event is not None and cancel_event.is_set():
        raise cancelled_err("Interrupted (Esc)")
    shown: list[str] = []

    def pass_on(piece: str) -> None:
        shown.append(piece)
        if on_chunk is not None:
            on_chunk(piece)

    port = int(base_url.rstrip("/").rsplit(":", 1)[-1])
    ours = port in SWARM_PORTS or _managed_device(port) != ""
    for attempt in (1, 2):
        try:
            res = _stream_once(
                base_url,
                messages,
                role=role,
                on_chunk=pass_on,
                on_thought=on_thought,
                cancel_event=cancel_event,
                register_abort=register_abort,
                watch=ours,
                **options,
            )
            res["streamed"] = on_chunk is not None
            return res
        except cancelled_err:
            raise
        except HTTPError as exc:
            raise RuntimeError(f"The model refused this: {exc.read(300).decode('utf-8', 'replace')}") from None
        except (OSError, HTTPException) as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise cancelled_err("Interrupted (Esc)") from None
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


def _is_stuck_repeating(text: str, *, min_line_len: int = 40, min_block_len: int = 60, repeats: int = 4) -> tuple[bool, int]:
    """Detect degenerate streaming repetition (>=4 consecutive identical >=40-char lines or >=60-char blocks).

    Returns `(is_stuck, keep_prefix_len)` where `keep_prefix_len` trims back to one clean copy.
    """
    if len(text) < min_line_len * repeats:
        return False, len(text)

    # 1. Exact >=40-char non-empty line repeated >=4 consecutive times at the tail.
    tail_off = max(0, len(text) - 3200)
    tail = text[tail_off:]
    line_spans: list[tuple[str, int, int]] = []
    pos = 0
    for raw_ln in tail.splitlines(keepends=True):
        s_ln = raw_ln.strip()
        if s_ln:
            line_spans.append((s_ln, pos, pos + len(raw_ln)))
        pos += len(raw_ln)
    if len(line_spans) >= repeats:
        last_ln = line_spans[-1][0]
        if len(last_ln) >= min_line_len:
            run = 1
            for k in range(len(line_spans) - 2, -1, -1):
                if line_spans[k][0] == last_ln:
                    run += 1
                else:
                    break
            if run >= repeats:
                first_end = line_spans[len(line_spans) - run][2]
                return True, tail_off + first_end

    # 2. Exact >=60-char multi-line/inline block repeated >=4 consecutive times at the tail.
    if len(tail) >= min_block_len * repeats:
        anchor = tail[-min_block_len:]
        search_end = len(tail) - min_block_len
        while search_end >= min_block_len:
            hit = tail.rfind(anchor, 0, search_end)
            if hit == -1:
                break
            period = (len(tail) - min_block_len) - hit
            if period >= min_block_len and len(tail) >= period * repeats:
                unit = tail[-period:]
                if tail.endswith(unit * repeats):
                    cut = len(tail)
                    while cut >= period and tail[cut - period : cut] == unit:
                        cut -= period
                    return True, tail_off + cut + period
            search_end = hit
    return False, len(text)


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
    on_thought: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    register_abort: Callable[[Callable[[], None]], None] | None = None,
    timeout_sec: float = 120.0,
    extra: dict[str, Any] | None = None,
    watch: bool = False,
) -> dict[str, Any]:
    """Stream thoughts and answer tokens live over SSE from a warm local llama-server."""
    cancelled_err = _cancelled_cls()
    if cancel_event is not None and cancel_event.is_set():
        raise cancelled_err("Interrupted (Esc)")
    payload: dict[str, Any] = {
        "model": role,
        "messages": messages,
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
        "top_p": float(top_p),
        "repeat_penalty": 1.12,
        "repeat_last_n": 128,
        "stream": True,
        **(extra or {}),
    }
    body_bytes = json.dumps(payload).encode("utf-8")
    headers = _auth_headers({"Content-Type": "application/json", "Accept": "text/event-stream"})

    t0 = time.monotonic()
    ttft: float | None = None
    first_emitted = False

    def _mark_first() -> None:
        nonlocal first_emitted, ttft
        if not first_emitted:
            first_emitted = True
            ttft = round(time.monotonic() - t0, 2)
            if on_first_token is not None:
                on_first_token()

    def _emit_thought(raw_piece: str) -> None:
        safe = sanitize_stream_chunk(raw_piece)
        if not safe:
            return
        _mark_first()
        if on_thought is not None:
            on_thought(safe)

    filt = _ThinkStreamFilter(show_think=show_think, on_thought=_emit_thought)
    visible_parts: list[str] = []
    reasoning_parts: list[str] = []

    guard = _Watch(base_url) if watch else None
    finished = False
    repetition_trimmed = False
    chars_since_rep_check = 0
    total_visible_chars = 0
    done_ev = threading.Event()
    conn: HTTPConnection | None = None

    def _abort_conn() -> None:
        c = conn
        if c is None:
            return
        sock = getattr(c, "sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        try:
            c.close()
        except Exception:
            pass

    if cancel_event is not None or register_abort is not None:
        parsed = urlparse(base_url.rstrip("/"))
        host = parsed.hostname or "127.0.0.1"
        port_i = parsed.port or 80
        conn = HTTPConnection(host, port_i, timeout=timeout_sec)
        if register_abort is not None:
            register_abort(_abort_conn)
        if cancel_event is not None:
            def _watch_cancel() -> None:
                while not done_ev.is_set():
                    if cancel_event.wait(0.05):
                        _abort_conn()
                        return
            threading.Thread(target=_watch_cancel, daemon=True).start()
        try:
            conn.request("POST", "/v1/chat/completions", body=body_bytes, headers=headers)
            resp: Any = conn.getresponse()
            if resp.status >= 400:
                err_body = resp.read(300)
                raise HTTPError(f"{base_url.rstrip('/')}/v1/chat/completions", resp.status, resp.reason, resp.headers, None)
        except BaseException:
            done_ev.set()
            _abort_conn()
            if guard:
                guard.over.set()
            if cancel_event is not None and cancel_event.is_set():
                raise cancelled_err("Interrupted (Esc)") from None
            raise
    else:
        req = Request(f"{base_url.rstrip('/')}/v1/chat/completions", data=body_bytes, headers=headers, method="POST")
        try:
            resp = urlopen(req, timeout=timeout_sec)
        except BaseException:
            done_ev.set()
            if guard:
                guard.over.set()
            raise

    try:
        with resp:
            for raw_line in _lines(resp, guard):
                if cancel_event is not None and cancel_event.is_set():
                    raise cancelled_err("Interrupted (Esc)")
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
                    rc_str = str(rc)
                    reasoning_parts.append(rc_str)
                    _emit_thought(rc_str)
                piece = delta.get("content")
                if piece:
                    clean_piece = filt.feed(str(piece))
                    if clean_piece:
                        safe = sanitize_stream_chunk(clean_piece)
                        if safe:
                            _mark_first()
                            visible_parts.append(safe)
                            total_visible_chars += len(safe)
                            chars_since_rep_check += len(safe)
                            if total_visible_chars >= 160 and ("\n" in safe or chars_since_rep_check >= 32):
                                chars_since_rep_check = 0
                                joined_now = "".join(visible_parts)
                                stuck, keep_n = _is_stuck_repeating(joined_now)
                                if stuck:
                                    visible_parts = [joined_now[:keep_n]]
                                    repetition_trimmed = True
                                    finished = True
                                    _abort_conn()
                                    break
                            if on_chunk is not None:
                                on_chunk(safe)
    except BaseException:
        if cancel_event is not None and cancel_event.is_set():
            raise cancelled_err("Interrupted (Esc)") from None
        raise
    finally:
        done_ev.set()
        if conn is not None:
            _abort_conn()

    if cancel_event is not None and cancel_event.is_set():
        raise cancelled_err("Interrupted (Esc)")
    if not finished:
        raise ConnectionError("the reply broke off")
    tail = "" if repetition_trimmed else sanitize_stream_chunk(filt.flush())
    if tail:
        _mark_first()
        visible_parts.append(tail)
        if on_chunk is not None:
            on_chunk(tail)

    reply = "".join(visible_parts).strip()
    thought = ("".join(reasoning_parts) or "".join(filt.thought_parts)).strip()
    if not reply:
        reply = sanitize_stream_chunk(thought).strip() or "Hey! I'm online and ready — what would you like to work on?"
        _mark_first()
        if on_chunk is not None:
            on_chunk(reply)

    elapsed = round(time.monotonic() - t0, 2)
    port = int(base_url.rstrip("/").rsplit(":", 1)[-1])
    out_res: dict[str, Any] = {
        "ok": True,
        "reply": reply,
        "thought": thought,
        "pod": f"{role}@{_managed_device(port) or 'cpu'}",
        "elapsedSec": elapsed,
        "ttftSec": ttft if ttft is not None else elapsed,
        "streamed": bool(on_chunk is not None),
        "verified": False,
    }
    if repetition_trimmed:
        out_res["repetitionTrimmed"] = True
    return out_res
