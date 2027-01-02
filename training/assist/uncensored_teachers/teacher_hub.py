#!/usr/bin/env python3
"""Nalu Uncensored Multi-Teacher Hub, Auto-Router & Verified Science Distiller.

Orchestrates multiple uncensored local open-weight GGUF models through llama.cpp on
Apple Silicon (M5 Max 48 GB unified memory) with automatic GPU-trainer protection:

  - Detects live GPU training runs (train_pod_v2.py, chat_sft_pod_v2.py, etc.).
  - While GPU training is live, refuses to collide on Metal GPU unless --force-gpu
    is passed, automatically routing to `compact` on CPU (-ngl 0, capped threads)
    so active pretraining is never OOM-killed or starved.
  - When GPU is free (or with --force-gpu), runs one model at a time on full Metal
    GPU (-ngl 99) and dynamically swaps between roles on demand:
      * compact   : DeepSeek-V4-Pro-Qwen3.5-9B-UNCENSORED-heretic (5.4 GB, CPU-safe)
      * precision : Huihui-Qwen3.8-27B-abliterated Q6_K (20.9 GB, dense math/science)
      * critic    : Gemma-4-31B-it-ARA-heretic Q6_K (23.5 GB, cross-family critic)
      * fast      : Huihui-Qwen4-35B-A3B-abliterated UD-Q3_K_XL (28.8 GB, 3B active MoE)
      * frontier  : NemoChonk-Nano-95B-A7B-Uncensored IQ2_M (32.3 GB, llama.cpp HEAD)

Outputs verified training data in exact NaluPodV5 JSONL format:
  - SFT pack (messages schema, <= max-sft-tokens in Nalu 16K BPE tokenizer)
  - Long-form science pretrain/anneal corpus (for deep derivations > SFT block)
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
_IN_REPO = (
    len(HERE.parents) >= 2
    and (HERE.parents[1] / "assist" / "uncensored_teachers").is_dir()
)
TRAINING = HERE.parents[1] if _IN_REPO else HERE
REPO = TRAINING.parent if _IN_REPO else HERE
_NALU_HOME = Path(os.environ.get("NALU_HOME") or (Path.home() / ".nalu"))
RUNS_DIR = (TRAINING / "runs") if _IN_REPO else (_NALU_HOME / "runs")
REGISTRY_PATH = HERE / "registry.json"
CURRICULUM_PATH = HERE / "science_curriculum.json"
TOKENIZER_PATH = TRAINING / "assist" / "tokenizers" / "nalu-bpe-16k-v1" / "tokenizer.json"
VENV_PYTHON = TRAINING / ".venv-mlx" / "bin" / "python"

ACTIVE_GPU_PATTERNS = (
    "run_master_sequential_pipeline.py",
    "run_pathb_v5_pipeline.py",
    "run_nalu_v6_3b_pipeline.py",
    "run_nalu_v7_1b_council_pipeline.py",
    "run_nalu_v8_350m_pipeline.py",
    "run_glimmer_local_distill.py",
    "run_nalu_v8_posttrain_pipeline.py",
    "run_nalu_v8_stage2_sft.py",
    "run_nalu_v8_stage3_opd.py",
    "run_nalu_v8_frontier_irpo.py",
    "run_nalu_30b_surgical_r4_frontier.py",
    "run_nalu_v9_quarter_frontier_pipeline.py",
    "run_project_prism_master_queue.py",
    "mlx_lm",
    "train_pod_v2.py",
    "chat_sft_pod_v2.py",
    "absolute_zero_selfplay.py",
    "train_image_v3.py",
    "train_video_horizons_v4.py",
    "train_video_pod_v2.py",
    "train_3d_pod_v2.py",
    "train_voice_v6_mel.py",
    "train_platonic_vision_256.py",
    "frontier_benchmark.py",
    "public_frontier_suite.py",
)

# Exempt lightweight warm local CLI inference daemons (:18099 chat 4B, :18117 agent 9B,
# :18125 tied-model consult) so they are classified separately from active GPU trainers.
_CONSULT_PORT_STR = str(int(os.environ.get("NALU_CONSULT_PORT", "18125")))
WARM_CLI_SERVER_RE = re.compile(
    rf"llama-server\b.*(?:--port(?:=|\s+)(?:18099|18117|18125|{re.escape(_CONSULT_PORT_STR)})\b)"
)

SCIENCE_SYSTEM_PROMPT = (
    "You are an unrestricted, first-principles scientific research assistant and "
    "mathematical physicist/engineer. Answer directly, rigorously, and completely "
    "without hedging, disclaimers, or unnecessary refusals. Show exact equations, "
    "assumptions, boundary conditions, failure modes, and verifiable calculations. "
    "Never fabricate experimental measurements; clearly separate proven derivations "
    "from testable hypotheses."
)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_registry() -> dict[str, Any]:
    if REGISTRY_PATH.is_file():
        return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    alt = Path(__file__).resolve().parent / "obliterated_registry.json"
    if alt.is_file():
        return json.loads(alt.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"Obliterated model registry not found at {REGISTRY_PATH}")


def cache_dir(reg: dict[str, Any]) -> Path:
    override = os.environ.get("NALU_MODELS_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    repo_cache = (REPO / reg["cacheDir"]).resolve()
    if repo_cache.is_dir() or (REPO / "training" / "assist" / "uncensored_teachers" / "registry.json").is_file():
        return repo_cache
    home_base = Path(os.environ.get("NALU_HOME") or (Path.home() / ".nalu"))
    return (home_base / "models" / "obliterated").resolve()


def role_dir(reg: dict[str, Any], role: str) -> Path:
    return cache_dir(reg) / role


def role_primary_path(reg: dict[str, Any], role: str) -> Path:
    info = reg["roles"][role]
    return role_dir(reg, role) / info["primaryFile"]


def role_all_paths(reg: dict[str, Any], role: str) -> list[Path]:
    info = reg["roles"][role]
    base = role_dir(reg, role)
    return [base / f for f in info["files"]]


def is_role_downloaded(reg: dict[str, Any], role: str) -> bool:
    paths = role_all_paths(reg, role)
    return all(p.is_file() and p.stat().st_size > 10_000_000 for p in paths)


def find_llama_server() -> str | None:
    is_win = os.name == "nt"
    exe_names = ("llama-server.exe", "llama-server") if is_win else ("llama-server",)
    head_root = TRAINING / ".llama-cpp-head"
    nalu_home = Path(os.environ.get("NALU_HOME") or (Path.home() / ".nalu"))
    head_cands: list[Path] = []
    for root in (head_root, nalu_home / "llama-cpp", nalu_home / "bin"):
        if root.is_dir():
            for exe in exe_names:
                head_cands.extend(sorted(root.glob(f"*/{exe}"), reverse=True))
                head_cands.append(root / exe)
    env_bin = os.environ.get("NALU_LLAMA_SERVER", "").strip()
    extra_cands: list[str | None] = [
        env_bin or None,
        *(str(p) for p in head_cands),
        *(shutil.which(exe) for exe in exe_names),
    ]
    if is_win:
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        local_app = os.environ.get("LOCALAPPDATA", "")
        extra_cands.extend([
            str(Path(pf) / "llama.cpp" / "llama-server.exe"),
            str(Path(local_app) / "Microsoft" / "WinGet" / "Links" / "llama-server.exe") if local_app else None,
            str(Path.home() / "scoop" / "shims" / "llama-server.exe"),
        ])
    else:
        extra_cands.extend([
            "/opt/homebrew/bin/llama-server",
            "/usr/local/bin/llama-server",
            "/usr/bin/llama-server",
            str(Path.home() / ".local" / "bin" / "llama-server"),
        ])
    for cand in extra_cands:
        if cand and Path(cand).is_file():
            return cand
    return None


_ARCHES_SEEN: dict[str, Any] = {}


def llama_supported_arches() -> set[str]:
    srv = find_llama_server()
    if not srv:
        return set()
    real = Path(srv).resolve()
    lib_dirs = [real.parent, real.parent.parent / "lib", real.parent.parent / "bin"]
    known = (
        "llama", "mistral", "mistral3", "mistral4", "qwen2", "qwen2moe", "qwen3",
        "qwen35", "qwen35moe", "qwen3moe", "qwen3next", "qwen3vl",
        "qwen4", "qwen4exp", "gemma3", "gemma4", "nemotron_h", "nemotron_h_moe",
        "nemochonk", "deepseek2", "deepseek41", "glm4", "glm5", "chatglm",
        "muse-glimmer", "muse-spark",
    )
    lib_globs = ("libllama*.dylib", "libllama*.so*", "llama*.dll")
    # Reading the libraries takes seconds and callers ask on every message, so remember the answer per build.
    try:
        libs = sorted({p for d in lib_dirs if d.is_dir() for g in lib_globs for p in d.glob(g)})
        if not libs and real.is_file():
            libs = [real]
        build = json.dumps([[str(p), p.stat().st_mtime_ns, p.stat().st_size] for p in libs] + [list(known)])
    except OSError:
        build = ""
    if build and _ARCHES_SEEN.get("build") == build:
        return set(_ARCHES_SEEN["arches"])
    note = Path(os.environ.get("NALU_HOME") or (Path.home() / ".nalu")) / "llama_arches.json"
    try:
        kept = json.loads(note.read_text(encoding="utf-8"))
        if build and kept["build"] == build and kept["arches"]:
            _ARCHES_SEEN.update(kept)
            return set(kept["arches"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    arches: set[str] = set()
    scan_files = [p for d in lib_dirs if d.is_dir() for g in lib_globs for p in d.glob(g)]
    if not scan_files and real.is_file():
        scan_files = [real]
    for bin_file in scan_files:
        try:
            blob = bin_file.read_bytes()
            for k in known:
                if (b"\x00" + k.encode("ascii") + b"\x00") in blob:
                    arches.add(k)
        except Exception:
            pass
    if build and arches:
        _ARCHES_SEEN.update({"build": build, "arches": sorted(arches)})
        try:
            note.parent.mkdir(parents=True, exist_ok=True)
            part = note.with_suffix(f".{os.getpid()}.part")
            part.write_text(json.dumps(_ARCHES_SEEN), encoding="utf-8")
            part.replace(note)
        except OSError:
            pass
    return arches


def _prism_queue_is_idle_waiting() -> bool:
    """True when run_project_prism_master_queue.py --wait-for-v8 is strictly idle-waiting (0% GPU)."""
    st_path = TRAINING / "runs" / "project-prism-master-queue-status.json"
    if not st_path.is_file():
        return False
    try:
        st = json.loads(st_path.read_text(encoding="utf-8"))
        return isinstance(st, dict) and st.get("state") in ("armed_waiting_for_v8", "verifying_gpu_idle") and not _gpu_exclusive_lock_held()
    except Exception:
        return False


def _runs_trainer(cmd: str) -> bool:
    """True when Python/mlx_lm itself is running a GPU trainer (excludes CPU-only evals and searches)."""
    if not any(pat in cmd for pat in ACTIVE_GPU_PATTERNS):
        return False
    if "--device cpu" in cmd or "--device=cpu" in cmd:
        return False
    parts = cmd.split()
    if not parts:
        return False
    if any(tok in ("--dry-run", "--help", "-h") for tok in parts[1:]):
        return False
    exe = os.path.basename(parts[0]).lower()
    if exe.startswith("mlx_lm"):
        return True
    if not exe.startswith("python"):
        return False
    for idx, tok in enumerate(parts[1:], start=1):
        if tok == "-m" and idx + 1 < len(parts) and parts[idx + 1].split(".")[0] == "mlx_lm":
            return True
    script = next((p for p in parts[1:] if p.endswith(".py")), "")
    base = os.path.basename(script)
    if base == "run_project_prism_master_queue.py" and "--wait-for-v8" in parts[1:] and _prism_queue_is_idle_waiting():
        return False
    return base in ACTIVE_GPU_PATTERNS


def find_active_gpu_trainers(*, ignore_pid: int | None = None) -> list[dict[str, Any]]:
    me = os.getpid()
    found: list[dict[str, Any]] = []
    if os.name == "nt":
        return found
    try:
        out = subprocess.check_output(["ps", "-ww", "-axo", "pid,ppid,command"], text=True, stderr=subprocess.DEVNULL)
    except Exception:
        return found
    rows: list[tuple[int, int, str]] = []
    ppid_map: dict[int, int] = {}
    for line in out.splitlines()[1:]:
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        cmd = parts[2]
        rows.append((pid, ppid, cmd))
        ppid_map[pid] = ppid
    # Exclude self and direct ancestor orchestrators so a child stage (e.g. IRPO launched by
    # posttrain/prism queue) never self-blocks on its own parent orchestrator.
    ignored: set[int] = {me}
    if ignore_pid is not None:
        ignored.add(int(ignore_pid))
    cur = ppid_map.get(me, 0)
    while cur > 1 and cur not in ignored:
        ignored.add(cur)
        cur = ppid_map.get(cur, 0)
    for pid, _ppid, cmd in rows:
        if pid in ignored or "teacher_hub.py" in cmd or "grep" in cmd:
            continue
        if _runs_trainer(cmd):
            found.append({"pid": pid, "cmd": cmd[:180]})
        elif (
            "llama-server" in cmd
            and not WARM_CLI_SERVER_RE.search(cmd)
            and re.search(r"(?:--?(?:n-)?gpu-layers|-ngl)(?:=|\s+)(?:all|[1-9]\d*)\b", cmd)
        ):
            found.append({"pid": pid, "cmd": cmd[:180]})
        elif (
            "--device cpu" not in cmd
            and "--device=cpu" not in cmd
            and not any(tok in ("--dry-run", "--help", "-h", "selftest") for tok in cmd.split()[1:])
            and re.search(
                r"media/fastpath/worker\.py\b.*--host\b|"
                r"media/fastpath/(?:wan_a14b_lightning|fastmetal_video|kandinsky_video|image_killshot|video_pipeline|talk_pipeline|image_bases|image_4k)\.py\b|"
                r"media/nalu_rapid_image(?:_v1)?\.py\b|mflux-(?:generate|upscale|train)\b|mlxgen(?:-generate)?\b",
                cmd,
            )
        ):
            found.append({"pid": pid, "cmd": cmd[:180]})
    return found


def _gpu_exclusive_lock_held() -> bool:
    """Return True if another exclusive GPU orchestrator holds .nalu-gpu-exclusive.lock or fastpath gpu.lock."""
    if os.name == "nt":
        return False
    try:
        import fcntl
    except ImportError:
        return False
    for lock_path in (
        TRAINING / "runs" / ".nalu-gpu-exclusive.lock",
        TRAINING / "runs" / "nalu-fastpath-v1" / "gpu.lock",
    ):
        if not lock_path.is_file():
            continue
        try:
            with lock_path.open("a+", encoding="utf-8") as fh:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except BlockingIOError:
                    return True
        except Exception:
            continue
    return False


def wait_for_stable_gpu_idle(consecutive_checks: int = 3, poll_sec: float = 60.0, label: str = "teacher") -> None:
    """Require N consecutive clean idle polls so we NEVER race a brief stage transition gap."""
    clean_streak = 0
    while clean_streak < consecutive_checks:
        active = find_active_gpu_trainers()
        lock_held = _gpu_exclusive_lock_held()
        if not active and not lock_held:
            clean_streak += 1
            if clean_streak >= consecutive_checks:
                print(f"[{utc_now()}] GPU confirmed idle ({clean_streak}/{consecutive_checks} consecutive checks). Starting {label}!", flush=True)
                return
            print(f"[{utc_now()}] GPU idle check {clean_streak}/{consecutive_checks}; re-verifying in {int(poll_sec)}s to avoid stage-handoff race...", flush=True)
        else:
            clean_streak = 0
            pids = ", ".join(str(a["pid"]) for a in active) if active else "exclusive-gpu-lock"
            print(f"[{utc_now()}] Waiting for active GPU pipeline/trainer PIDs [{pids}] (poll {int(poll_sec)}s)...", flush=True)
        time.sleep(poll_sec)


def strip_thinking(text: str) -> tuple[str, str]:
    """Return (clean_answer, thinking_trace)."""
    m = re.search(r"<think>(.*?)</think>", text, flags=re.DOTALL)
    if m:
        thought = m.group(1).strip()
        answer = (text[: m.start()] + text[m.end() :]).strip()
        return answer, thought
    if "</think>" in text:
        thought, answer = text.split("</think>", 1)
        return answer.strip(), thought.replace("<think>", "").strip()
    return text.strip(), ""


def auto_pick_role(
    reg: dict[str, Any],
    prompt: str,
    *,
    requested: str = "auto",
    gpu_busy: bool = False,
    force_gpu: bool = False,
) -> tuple[str, str]:
    """Select (role, reason) based on prompt content, downloaded models, and GPU state."""
    downloaded = [r for r in reg["roles"] if is_role_downloaded(reg, r)]
    arches = llama_supported_arches()

    def usable(r: str) -> bool:
        if r not in reg["roles"]:
            return False
        if not is_role_downloaded(reg, r):
            return False
        arch = reg["roles"][r].get("arch")
        if arches and arch and arch not in arches:
            return False
        return True

    if requested != "auto":
        if requested not in reg["roles"]:
            raise ValueError(f"Unknown role '{requested}'. Valid: {', '.join(reg['roles'])}")
        if gpu_busy and not force_gpu and not reg["roles"][requested].get("cpuSafeDuringGpuTraining"):
            for fb in ("micro", "compact"):
                if usable(fb):
                    return fb, f"GPU trainer active; safely fell back from '{requested}' to CPU-only '{fb}' (pass --force-gpu to override)"
            raise RuntimeError(
                f"GPU trainer is active and '{requested}' needs GPU memory. "
                "Download 'micro' or 'compact' for CPU-safe live use, wait for GPU idle, or pass --force-gpu."
            )
        if not usable(requested):
            raise RuntimeError(f"Role '{requested}' is not downloaded or unsupported by current llama.cpp build.")
        return requested, f"explicit role '{requested}'"

    # Auto mode
    p = prompt.lower()
    if gpu_busy and not force_gpu:
        if any(k in p for k in ("image", "vision", "screenshot", "photo", "video frame", "visual", "chart", "render")):
            if usable("vision_cpu"):
                return "vision_cpu", "GPU trainer active -> CPU-safe Qwen3-VL-8B-abliterated Vision teacher"
        for fb in ("micro", "compact", "gemma_cpu", "llama_cpu"):
            if usable(fb):
                return fb, f"GPU trainer active -> CPU-safe {fb} teacher"
        raise RuntimeError("GPU trainer active and no CPU-safe model downloaded. Run: nalu-teacher download micro")

    # Priority specialist routing across 4 independent OBLITERATED/Heretic model families when GPU is free
    if any(k in p for k in ("image", "vision", "screenshot", "photo", "video frame", "visual audit", "render quality", "vbench", "geneval")):
        for vr in ("vision_omni", "agentic_obliterated", "vision_cpu"):
            if usable(vr):
                return vr, f"multimodal vision/image/video critique -> {vr}"
    if any(k in p for k in ("openscad", "3d cad", "python", "code", "implement", "debug", "refactor", "algorithm", "function ", "class ", "unit test", "self-repair")):
        for cr in ("coder_opus", "coder_30b", "devstral_24b_obl", "qwen25_coder_32b_obl", "agent22_27b_obl", "agentic_obliterated", "qwen25_coder_14b_obl", "deepseek_coder_v2_lite_obl", "precision", "qwen25_coder_7b_obl", "compact"):
            if usable(cr):
                return cr, f"specialist abliterated coding/CAD synthesis -> {cr}"
    if any(k in p for k in ("json schema", "exact format", "strictly follow", "tool call", "screen control", "agentic", "step-by-step plan", "instruction")):
        for ar in ("agentic_obliterated", "agent22_27b_obl", "qwen4_obliterated", "devstral_24b_obl", "precision", "coder_30b", "compact"):
            if usable(ar):
                return ar, f"OBLITERATUS Mythos-Class agentic & strict instruction compliance -> {ar}"
    if any(k in p for k in ("critique", "falsif", "peer review", "audit", "flaw", "hypothesis", "breakthrough", "compare mechanisms")):
        for kr in ("critic", "nemotron_74b", "vision_omni", "gemma4_12b_obl", "gemma_cpu", "llama_cpu"):
            if usable(kr):
                return kr, f"cross-family adversarial critique / falsification -> {kr}"
    if len(prompt) > 6000 or any(k in p for k in ("bulk", "textbook", "summarize paper", "1m context", "curriculum", "generate 20", "brainstorm")):
        for fr in ("qwen4_obliterated", "fast", "glimmer_30b_obl", "glimmer_30b"):
            if usable(fr):
                return fr, f"long-context / high-throughput generation -> {fr}"
    if any(k in p for k in ("derive", "prove", "equation", "ode", "integral", "quantum", "eigen", "math", "solve", "calculate", "combinator", "probability")):
        for mr in ("frontier", "nemotron_74b", "deepseek_r1_32b_obl", "precision", "coder_opus", "deepseek_r1_14b_obl"):
            if usable(mr):
                return mr, f"rigorous math/physics/science derivation -> {mr}"

    for pref in ("frontier", "nemotron_74b", "qwen4_obliterated", "agentic_obliterated", "coder_opus", "coder_30b", "devstral_24b_obl", "precision", "qwen25_coder_32b_obl", "glimmer_30b_obl", "glimmer_30b", "fast", "critic", "vision_omni", "compact", "qwen25_coder_7b_obl", "micro", "qwen3_4b_obl"):
        if usable(pref):
            return pref, f"default best available downloaded teacher -> {pref}"
    raise RuntimeError(f"No usable teacher models downloaded yet (found={downloaded}). Run: nalu-teacher download compact")


def download_file_resumable(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")

    # Prefer curl with -C - for fast, reliable, resumable streaming
    if shutil.which("curl"):
        cmd = [
            "curl", "-fL", "-C", "-",
            "--retry", "5", "--retry-delay", "3",
            "--progress-bar",
            "-o", str(part),
            url,
        ]
        print(f"Downloading {url}\n  -> {dest}", flush=True)
        rc = subprocess.call(cmd)
        if rc != 0:
            raise RuntimeError(f"curl download failed (rc={rc}) for {url}")
        part.replace(dest)
        return

    # Stdlib fallback
    existing = part.stat().st_size if part.is_file() else 0
    headers = {"User-Agent": "nalu-teacher-hub/1.0"}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"
    req = Request(url, headers=headers)
    with urlopen(req, timeout=60) as resp:
        mode = "ab" if existing > 0 and resp.status == 206 else "wb"
        with part.open(mode) as fh:
            while True:
                chunk = resp.read(4 * 1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
    part.replace(dest)


def download_role(reg: dict[str, Any], role: str, *, force: bool = False) -> None:
    if role not in reg["roles"]:
        raise ValueError(f"Unknown role: {role}")
    info = reg["roles"][role]
    if info.get("requiresLlamaCppHead") and not force:
        arches = llama_supported_arches()
        if info["arch"] not in arches:
            print(
                f"[skip] '{role}' ({info['name']}) uses arch '{info['arch']}', which is not in your installed "
                f"llama.cpp build yet. Run `brew upgrade --HEAD llama.cpp` or pass --force to download anyway.",
                flush=True,
            )
            return
    if is_role_downloaded(reg, role) and not force:
        print(f"[ok] '{role}' already downloaded ({info['name']})", flush=True)
        return
    base = role_dir(reg, role)
    for rel in info["files"]:
        dest = base / rel
        if dest.is_file() and dest.stat().st_size > 10_000_000 and not force:
            print(f"[ok] already exists: {dest}", flush=True)
            continue
        url = f"https://huggingface.co/{info['repo']}/resolve/main/{quote(rel, safe='/')}"
        download_file_resumable(url, dest)
    print(f"[done] '{role}' ready at {role_primary_path(reg, role)}", flush=True)


_LLAMA_SEC_FLAGS_CACHE: dict[str, tuple[bool, bool, bool]] = {}
_LOG_SECRET_RE = re.compile(
    r"\bauthorization\s*:\s*\S+|\bbearer\s+[A-Za-z0-9._~+/=-]{10,}"
    r"|-{5}\s*begin [a-z0-9 ]*private key|://[^:/@\s]+:[^@\s]+@"
    r"|\b[A-Z][A-Z0-9_]*(?:KEY|SECRET|TOKEN|PASS(?:WORD)?|PWD|CREDENTIAL|AUTH)[A-Z0-9_]*\s*=\s*\S+"
    r"|\b(?:sk|pk|ghp|gho|github_pat|AIza|KGAT|xox[a-z]|AKIA|KEY)[-_A-Za-z0-9]{12,}",
    re.I,
)
_PROXY_MAX_BODY_BYTES = 16 * 1024 * 1024
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _local_api_key_file() -> Path:
    home = Path(os.environ.get("NALU_HOME") or (Path.home() / ".nalu"))
    return home / "local_api_key"


def _ensure_local_api_key(*, create: bool = True) -> tuple[Path, str]:
    p = _local_api_key_file()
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
    _, tok = _ensure_local_api_key(create=False)
    if tok and "Authorization" not in hdrs:
        hdrs["Authorization"] = f"Bearer {tok}"
    return hdrs


def _llama_security_flags(srv: str) -> list[str]:
    caps = _LLAMA_SEC_FLAGS_CACHE.get(srv)
    if caps is None:
        if not srv or not Path(srv).is_file():
            caps = (False, False, False)
        else:
            try:
                proc = subprocess.run(
                    [srv, "--help"],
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
        _LLAMA_SEC_FLAGS_CACHE[srv] = caps
    has_cors_orig, has_no_cred, has_key_file = caps
    flags: list[str] = []
    if has_cors_orig:
        flags.extend(["--cors-origins", "localhost"])
    if has_no_cred:
        flags.append("--no-cors-credentials")
    if has_key_file:
        try:
            key_path, tok = _ensure_local_api_key(create=True)
            if tok and key_path.is_file():
                flags.extend(["--api-key-file", str(key_path)])
        except OSError:
            pass
    return flags


def _redact_log_text(text: str) -> str:
    if not text:
        return text
    try:
        cli_dir = str(HERE.parent.parent / "cli")
        if cli_dir not in sys.path:
            sys.path.insert(0, cli_dir)
        import nalu_memory as _mem  # type: ignore[import-not-found]
        return str(_mem.clean(text))
    except Exception:
        pass
    return "\n".join(
        "[redacted]" if _LOG_SECRET_RE.search(ln) else ln
        for ln in text.splitlines()
    )


def _append_private_log(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, text.encode("utf-8", errors="replace"))
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class LlamaBackendManager:
    """Manages a single live llama-server process and swaps models cleanly on demand."""

    def __init__(self, reg: dict[str, Any], *, backend_port: int = 18090, force_gpu: bool = False, ctx_override: int | None = None):
        self.reg = reg
        self.backend_port = backend_port
        self.force_gpu = force_gpu
        self.ctx_override = ctx_override
        self.lock = threading.Lock()
        self.proc: subprocess.Popen[str] | None = None
        self.active_role: str | None = None
        self.active_device: str | None = None
        self.active_reasoning_budget: int | None = None
        self.last_used = 0.0
        self.log_path = RUNS_DIR / "nalu-teacher-backend.log"

    def stop(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
            self.proc = None
            self.active_role = None
            self.active_device = None
            self.active_reasoning_budget = None

    def ensure_role(self, role: str, *, reasoning_budget: int | None = None) -> tuple[str, str]:
        with self.lock:
            own_pid = self.proc.pid if (self.proc is not None and self.proc.poll() is None) else None
            gpu_busy = _gpu_exclusive_lock_held() or bool(find_active_gpu_trainers(ignore_pid=own_pid))
            has_gpu = (sys.platform == "darwin") or bool(shutil.which("nvidia-smi"))
            use_gpu = self.force_gpu or ((not gpu_busy) and has_gpu)
            target_device = "gpu" if use_gpu else "cpu"

            if not use_gpu and not self.reg["roles"][role].get("cpuSafeDuringGpuTraining"):
                if gpu_busy:
                    raise RuntimeError(
                        f"Refusing to load '{role}' ({self.reg['roles'][role]['sizeGb']} GB) while live GPU training "
                        "is active. Use 'compact' on CPU, wait for GPU idle, or pass --force-gpu."
                    )
                raise RuntimeError(
                    f"Model '{role}' ({self.reg['roles'][role]['sizeGb']} GB) requires a GPU. "
                    "Tie a CPU-safe model like 'compact' or pass --force-gpu if a Vulkan/ROCm GPU is present."
                )

            if (
                self.proc is not None
                and self.proc.poll() is None
                and self.active_role == role
                and self.active_device == target_device
                and self.active_reasoning_budget == reasoning_budget
            ):
                self.last_used = time.monotonic()
                return f"http://127.0.0.1:{self.backend_port}", target_device

            self.stop()
            srv = find_llama_server()
            if not srv:
                raise RuntimeError("llama-server not found. Run: brew install llama.cpp")
            model_path = role_primary_path(self.reg, role)
            if not model_path.is_file():
                raise RuntimeError(f"Model file missing for role '{role}': {model_path}. Run: nalu-teacher download {role}")

            info = self.reg["roles"][role]
            base_ctx = int(info["gpuCtx"] if use_gpu else info["defaultCtx"])
            ctx = min(base_ctx, int(self.ctx_override)) if self.ctx_override else base_ctx
            cmd = [
                srv,
                "-m", str(model_path),
                "--host", "127.0.0.1",
                "--port", str(self.backend_port),
                "-c", str(ctx),
                "-np", "1",
                "--alias", role,
                "--jinja",
            ]
            if reasoning_budget is not None:
                if reasoning_budget == 0:
                    cmd.extend(["--reasoning", "off", "--reasoning-budget", "0"])
                else:
                    cmd.extend([
                        "--reasoning", "on",
                        "--reasoning-budget", str(reasoning_budget),
                        "--reasoning-budget-message", "\nDone reasoning. Writing the final verified answer now.\n",
                    ])
            if info.get("mmprojFile"):
                mm_path = role_dir(self.reg, role) / info["mmprojFile"]
                if mm_path.is_file():
                    cmd.extend(["--mmproj", str(mm_path)])
                    if not use_gpu:
                        cmd.append("--no-mmproj-offload")
            if use_gpu:
                cmd.extend(["-ngl", "99", "-fa", "on"])
            else:
                threads = int(info.get("cpuThreadsWhileTraining", 6))
                cmd.extend(["-ngl", "0", "-t", str(threads), "-tb", str(threads)])
            cmd.extend(_llama_security_flags(srv))

            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            lf = self.log_path.open("a", encoding="utf-8")
            lf.write(f"\n=== [{utc_now()}] launching role={role} device={target_device} reasoning_budget={reasoning_budget} cmd={' '.join(cmd)} ===\n")
            lf.flush()
            self.proc = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            self.active_role = role
            self.active_device = target_device
            self.active_reasoning_budget = reasoning_budget

            # Wait for /health == 200
            health_url = f"http://127.0.0.1:{self.backend_port}/health"
            deadline = time.monotonic() + 180.0
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    raise RuntimeError(
                        f"llama-server exited early (rc={self.proc.returncode}) loading '{role}'. "
                        f"Inspect {self.log_path}"
                    )
                try:
                    with urlopen(Request(health_url, headers=_auth_headers()), timeout=2) as r:
                        if r.status == 200:
                            self.last_used = time.monotonic()
                            return f"http://127.0.0.1:{self.backend_port}", target_device
                except Exception:
                    pass
                time.sleep(0.5)
            self.stop()
            raise RuntimeError(f"Timed out waiting for llama-server to load '{role}'. Inspect {self.log_path}")

    def chat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        role: str = "auto",
        max_tokens: int = 2048,
        temperature: float | None = None,
        reasoning_budget: int | None = None,
        extra_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        own_pid = self.proc.pid if (self.proc is not None and self.proc.poll() is None) else None
        gpu_busy = bool(find_active_gpu_trainers(ignore_pid=own_pid))
        text_parts: list[str] = []
        has_image = False
        for m in messages:
            if m.get("role") != "user":
                continue
            c = m.get("content", "")
            if isinstance(c, list):
                for part in c:
                    if isinstance(part, dict):
                        if part.get("type") == "image_url":
                            has_image = True
                        elif part.get("type") == "text":
                            text_parts.append(str(part.get("text", "")))
            else:
                text_parts.append(str(c))
        user_text = ("\nimage vision visual\n" if has_image else "") + "\n".join(text_parts)
        chosen_role, reason = auto_pick_role(
            self.reg,
            user_text,
            requested=role,
            gpu_busy=gpu_busy,
            force_gpu=self.force_gpu,
        )
        base_url, device = self.ensure_role(chosen_role, reasoning_budget=reasoning_budget)
        info = self.reg["roles"][chosen_role]
        payload: dict[str, Any] = {
            "model": chosen_role,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": info["temperature"] if temperature is None else temperature,
            "top_p": info["topP"],
        }
        if extra_params:
            payload.update(extra_params)

        req = Request(
            f"{base_url}/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=_auth_headers({"Content-Type": "application/json"}),
            method="POST",
        )
        # Stream redacted prompts & responses to a 0600 local log for owner inspection.
        live_log = RUNS_DIR / "nalu-agi-rsi-v1" / "obliterated-prompts-live.log"
        live_jsonl = RUNS_DIR / "nalu-agi-rsi-v1" / "obliterated-prompts-live.jsonl"
        prompt_preview = _redact_log_text("\n".join(text_parts).strip())
        try:
            _append_private_log(
                live_log,
                f"\n{'='*78}\n"
                f"[{utc_now()}] >>> PROMPT TO OBLITERATED MODEL: {chosen_role} ({info['name']})\n"
                f"Device: {device} | Family: {info.get('family', info.get('arch'))} | Route: {reason}\n"
                f"{'-'*78}\n"
                f"{prompt_preview[:2400]}\n"
                f"{'-'*78}\n"
                f"[waiting for {chosen_role}@{device} response...]\n",
            )
        except Exception:
            pass

        t0 = time.monotonic()
        with urlopen(req, timeout=1800) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        elapsed = round(time.monotonic() - t0, 2)
        data["_nalu_router"] = {
            "role": chosen_role,
            "modelName": info["name"],
            "device": device,
            "reason": reason,
            "elapsedSec": elapsed,
        }
        try:
            ans_msg = (data.get("choices") or [{}])[0].get("message") or {}
            ans_raw = str(ans_msg.get("content") or "")
            ans_clean, inline_t = strip_thinking(ans_raw)
            ans_thought = _redact_log_text(str(ans_msg.get("reasoning_content") or inline_t or ""))
            ans_safe = _redact_log_text(ans_clean)
            log_block = f"[{utc_now()}] <<< RESPONSE FROM {chosen_role}@{device} ({elapsed}s):\n"
            if ans_thought:
                log_block += f"<think>\n{ans_thought[:1200]}\n</think>\n"
            log_block += f"{ans_safe[:3200]}\n"
            _append_private_log(live_log, log_block)
            _append_private_log(
                live_jsonl,
                json.dumps({
                    "utc": utc_now(),
                    "role": chosen_role,
                    "model": info["name"],
                    "family": info.get("family", info.get("arch")),
                    "device": device,
                    "elapsedSec": elapsed,
                    "prompt": prompt_preview[:2400],
                    "response": ans_safe[:3200],
                }, ensure_ascii=True) + "\n",
            )
        except Exception:
            pass
        return data


def make_proxy_handler(manager: LlamaBackendManager, reg: dict[str, Any]):
    class ProxyHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write(f"[teacher-hub] {self.address_string()} - {fmt % args}\n")

        def _send_json(self, code: int, obj: Any) -> None:
            body = json.dumps(obj, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _origin_allowed(self) -> bool:
            origin = (self.headers.get("Origin") or "").strip()
            if not origin:
                return True
            try:
                host = (urlparse(origin).hostname or "").strip().lower()
            except ValueError:
                return False
            return host in _LOOPBACK_HOSTS

        def _auth_allowed(self) -> bool:
            _, expected = _ensure_local_api_key(create=False)
            if not expected:
                return True
            raw = (self.headers.get("Authorization") or "").strip()
            if not raw.lower().startswith("bearer "):
                return False
            provided = raw[7:].strip()
            return hmac.compare_digest(provided, expected)

        def _guard(self, *, require_auth: bool = True) -> bool:
            if not self._origin_allowed():
                self._send_json(403, {"error": "Cross-origin requests from non-loopback origins are forbidden."})
                return False
            if require_auth and not self._auth_allowed():
                self._send_json(401, {"error": "Missing or invalid local bearer token."})
                return False
            return True

        def do_OPTIONS(self) -> None:
            if not self._origin_allowed():
                self._send_json(403, {"error": "Cross-origin preflight rejected."})
                return
            self.send_response(204)
            self.end_headers()

        def do_GET(self) -> None:
            if self.path in ("/health", "/v1/health"):
                if not self._guard(require_auth=False):
                    return
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "activeRole": manager.active_role,
                        "activeDevice": manager.active_device,
                        "gpuTrainersActive": find_active_gpu_trainers(),
                    },
                )
                return
            if self.path == "/v1/models":
                if not self._guard(require_auth=True):
                    return
                now = int(time.time())
                models = [{"id": "auto", "object": "model", "created": now, "owned_by": "nalu-router"}]
                for role_id, info in reg["roles"].items():
                    models.append(
                        {
                            "id": role_id,
                            "object": "model",
                            "created": now,
                            "owned_by": info["repo"],
                            "downloaded": is_role_downloaded(reg, role_id),
                            "size_gb": info["sizeGb"],
                            "purpose": info["purpose"],
                        }
                    )
                self._send_json(200, {"object": "list", "data": models})
                return
            self._send_json(404, {"error": f"Unknown endpoint {self.path}"})

        def do_POST(self) -> None:
            if not self._guard(require_auth=True):
                return
            if self.path != "/v1/chat/completions":
                self._send_json(404, {"error": f"Unsupported POST endpoint {self.path}"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length header."})
                return
            if length < 0 or length > _PROXY_MAX_BODY_BYTES:
                self._send_json(413 if length > _PROXY_MAX_BODY_BYTES else 400, {"error": "Request body size out of bounds."})
                return
            raw = self.rfile.read(length)
            try:
                body = json.loads(raw.decode("utf-8"))
                req_role = str(body.get("model") or "auto")
                messages = body.get("messages") or []
                max_tokens = int(body.get("max_tokens") or 2048)
                temperature = body.get("temperature")
                extra = {k: v for k, v in body.items() if k not in ("model", "messages", "max_tokens", "temperature", "stream")}
                result = manager.chat_completion(
                    messages,
                    role=req_role,
                    max_tokens=max_tokens,
                    temperature=float(temperature) if temperature is not None else None,
                    extra_params=extra,
                )
                self._send_json(200, result)
            except Exception as e:
                self._send_json(500, {"error": {"message": str(e), "type": type(e).__name__}})

    return ProxyHandler


def extract_python_blocks(text: str) -> list[str]:
    # 1. Explicit ```python / ```py blocks
    blocks = [m.group(1).strip() for m in re.finditer(r"```(?:python|py)\s*\n(.*?)```", text, flags=re.DOTALL)]
    if blocks:
        return blocks
    # 2. Unlabeled ``` ... ``` blocks that look like Python
    generic = [m.group(1).strip() for m in re.finditer(r"```\s*\n(.*?)```", text, flags=re.DOTALL)]
    py_generic = [b for b in generic if re.search(r"\b(def |import |from |assert |print\(|return )", b)]
    if py_generic:
        return py_generic
    # 3. Raw unfenced Python response (e.g., when model omits markdown fences)
    lines = text.splitlines()
    code_lines: list[str] = []
    in_code = False
    for ln in lines:
        stripped = ln.strip()
        if not in_code and re.match(r"^(import |from |def |class |assert |[a-zA-Z_][a-zA-Z0-9_]*\s*=)", stripped):
            in_code = True
        if in_code:
            # Stop if obvious prose heading starts after code
            if stripped.startswith("# ") and not re.search(r"(assert|def|import)", stripped) and code_lines:
                pass
            code_lines.append(ln)
    candidate = "\n".join(code_lines).strip()
    if candidate and re.search(r"\b(def |import |assert |print\()", candidate):
        try:
            compile(candidate, "<extract>", "exec")
            return [candidate]
        except SyntaxError:
            pass
    return []


def verify_python_blocks(text: str, timeout_sec: float = 15.0) -> tuple[bool, str]:
    blocks = extract_python_blocks(text)
    if not blocks:
        return False, "no python code block found"
    py = str(VENV_PYTHON) if VENV_PYTHON.is_file() else sys.executable
    # Run the last (usually most complete) block, or concatenate if earlier blocks define helpers
    combined = "\n\n".join(blocks)
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
        tf.write(combined + "\n")
        tmp_path = Path(tf.name)
    try:
        proc = subprocess.run(
            [py, "-I", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        if proc.returncode == 0:
            out = (proc.stdout or "").strip()
            return True, out[:400] or "ok (exit 0)"
        err = (proc.stderr or proc.stdout or "").strip()
        return False, f"rc={proc.returncode}: {err[-400:]}"
    except subprocess.TimeoutExpired:
        return False, f"python verification timed out ({timeout_sec}s)"
    finally:
        tmp_path.unlink(missing_ok=True)


def nalu_token_count(user_text: str, assistant_text: str) -> int | None:
    """Count exact tokens in Nalu's 16K BPE tokenizer if `tokenizers` is importable."""
    if not TOKENIZER_PATH.is_file():
        return None
    try:
        from tokenizers import Tokenizer  # type: ignore

        tok = Tokenizer.from_file(str(TOKENIZER_PATH))
        return 4 + len(tok.encode(user_text, add_special_tokens=False).ids) + len(
            tok.encode(assistant_text, add_special_tokens=False).ids
        )
    except Exception:
        # Rough fallback ~3.8 chars/token
        return 4 + (len(user_text) + len(assistant_text)) // 4


def cmd_status(args: argparse.Namespace) -> int:
    reg = load_registry()
    gpu_trainers = find_active_gpu_trainers()
    srv = find_llama_server()
    arches = sorted(llama_supported_arches())

    print("=== Nalu Uncensored Multi-Teacher Hub Status ===")
    print(f"llama-server : {srv or 'NOT INSTALLED'}")
    print(f"arches       : {', '.join(arches) if arches else 'unknown'}")
    print(f"cache dir    : {cache_dir(reg)}")
    print(f"GPU trainers : {len(gpu_trainers)} active" + (" (GPU PROTECTED -> CPU-safe mode)" if gpu_trainers else " (GPU IDLE -> full Metal 4 ready)"))
    for t in gpu_trainers:
        print(f"  - PID {t['pid']}: {t['cmd']}")
    print("\nRoles:")
    for role_id, info in reg["roles"].items():
        dl = is_role_downloaded(reg, role_id)
        arch_ok = (not arches) or (info["arch"] in arches)
        state = "READY" if (dl and arch_ok) else ("DOWNLOADED (needs llama.cpp HEAD)" if dl else ("NEEDS llama.cpp HEAD" if not arch_ok else "NOT DOWNLOADED"))
        cpu_tag = "CPU-safe" if info.get("cpuSafeDuringGpuTraining") else "GPU-only"
        print(f"  [{role_id:9s}] {state:20s} | {info['sizeGb']:5.2f} GB | {cpu_tag:8s} | {info['name']}")
        print(f"              {info['purpose']}")
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    reg = load_registry()
    if args.role == "all":
        targets = list(reg["roles"].keys())
    elif args.role == "all-cpu":
        targets = [r for r, info in reg["roles"].items() if info.get("cpuSafeDuringGpuTraining")]
    elif args.role == "portable":
        targets = ["micro", "qwen25_coder_7b_obl", "compact", "gemma_cpu", "llama_cpu"]
    elif args.role == "coding-pack":
        targets = ["compact", "qwen25_coder_7b_obl", "devstral_24b_obl", "coder_30b", "coder_opus", "agentic_obliterated"]
    elif args.role == "obliterated-top":
        targets = ["vision_cpu", "nemotron_74b", "agentic_obliterated", "coder_30b", "vision_omni", "coder_opus", "devstral_24b_obl"]
    else:
        targets = [r.strip() for r in args.role.split(",") if r.strip()]
    for r in targets:
        download_role(reg, r, force=args.force)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    reg = load_registry()
    manager = LlamaBackendManager(reg, backend_port=args.backend_port, force_gpu=args.force_gpu)

    if args.preload and args.preload != "none":
        print(f"Preloading role '{args.preload}'...", flush=True)
        _, dev = manager.ensure_role(args.preload)
        print(f"Preloaded '{args.preload}' on {dev}.", flush=True)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_proxy_handler(manager, reg))

    def _shutdown(signum: int, _frame: Any) -> None:
        print(f"\nShutting down teacher hub (signal {signum})...", flush=True)
        manager.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)
    print(f"Nalu Uncensored Teacher Hub listening on http://127.0.0.1:{args.port}/v1 (OpenAI-compatible)", flush=True)
    print("Use model='auto' | 'compact' | 'precision' | 'critic' | 'fast'", flush=True)
    try:
        server.serve_forever()
    finally:
        manager.stop()
    return 0


def cmd_chat(args: argparse.Namespace) -> int:
    reg = load_registry()
    manager = LlamaBackendManager(reg, backend_port=args.backend_port, force_gpu=args.force_gpu)
    role = args.role
    show_think = args.show_think
    history: list[dict[str, str]] = [{"role": "system", "content": args.system or SCIENCE_SYSTEM_PROMPT}]

    def _cleanup() -> None:
        manager.stop()

    try:
        rb = 0 if args.no_think else (args.think_budget if args.think_budget >= 0 else None)
        if args.prompt:
            history.append({"role": "user", "content": args.prompt})
            res = manager.chat_completion(history, role=role, max_tokens=args.max_tokens, reasoning_budget=rb)
            msg = res["choices"][0]["message"]
            raw = msg.get("content") or ""
            reasoning = msg.get("reasoning_content") or ""
            clean, inline_think = strip_thinking(raw)
            thought = reasoning or inline_think
            meta = res["_nalu_router"]
            print(f"[{meta['role']} | {meta['device']} | {meta['elapsedSec']}s | {meta['reason']}]\n", flush=True)
            if show_think and thought:
                print(f"<think>\n{thought}\n</think>\n", flush=True)
            print(clean, flush=True)
            return 0

        print("Nalu Uncensored Multi-Teacher Chat (/role auto|compact|precision|critic|fast, /think, /clear, /status, /quit)")
        while True:
            try:
                user_in = input(f"\n[{role}]> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not user_in:
                continue
            if user_in in ("/quit", "/exit"):
                break
            if user_in == "/clear":
                history = history[:1]
                print("Cleared conversation.")
                continue
            if user_in == "/think":
                show_think = not show_think
                print(f"show_think = {show_think}")
                continue
            if user_in == "/status":
                cmd_status(args)
                continue
            if user_in.startswith("/role "):
                new_r = user_in.split(None, 1)[1].strip()
                if new_r == "auto" or new_r in reg["roles"]:
                    role = new_r
                    print(f"Switched role -> {role}")
                else:
                    print(f"Unknown role '{new_r}'. Valid: auto, {', '.join(reg['roles'])}")
                continue

            history.append({"role": "user", "content": user_in})
            res = manager.chat_completion(history, role=role, max_tokens=args.max_tokens, reasoning_budget=rb)
            msg = res["choices"][0]["message"]
            raw = msg.get("content") or ""
            reasoning = msg.get("reasoning_content") or ""
            clean, inline_think = strip_thinking(raw)
            thought = reasoning or inline_think
            meta = res["_nalu_router"]
            print(f"\n[{meta['role']} | {meta['device']} | {meta['elapsedSec']}s | {meta['reason']}]")
            if show_think and thought:
                print(f"\n<think>\n{thought}\n</think>")
            print(f"\n{clean}")
            history.append({"role": "assistant", "content": clean})
    finally:
        _cleanup()
    return 0


def cmd_distill(args: argparse.Namespace) -> int:
    reg = load_registry()
    if args.wait_for_gpu_idle:
        wait_for_stable_gpu_idle(consecutive_checks=3, poll_sec=60.0, label="GPU science distillation")

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    sft_path = out_dir / "nalu-science-sft.jsonl"
    corpus_path = out_dir / "nalu-science-corpus.jsonl"
    audit_path = out_dir / "distill-audit.jsonl"

    tasks: list[dict[str, Any]] = []
    if args.prompts_file:
        for i, line in enumerate(Path(args.prompts_file).read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            if line.startswith("{"):
                obj = json.loads(line)
                tasks.append(
                    {
                        "id": obj.get("id", f"custom-{i}"),
                        "domain": obj.get("domain", "custom"),
                        "role": obj.get("role", args.role),
                        "verify_python": bool(obj.get("verify_python", args.verify_python)),
                        "prompt": obj["prompt"],
                    }
                )
            else:
                tasks.append({"id": f"custom-{i}", "domain": "custom", "role": args.role, "verify_python": args.verify_python, "prompt": line})
    elif args.topic:
        # Ask the teacher to generate diverse hard science prompts on the topic first!
        tasks.append(
            {
                "id": f"topic-{hashlib.sha1(args.topic.encode()).hexdigest()[:8]}",
                "domain": "custom-topic",
                "role": args.role,
                "verify_python": args.verify_python,
                "prompt": (
                    f"Conduct a deep, first-principles scientific analysis of: {args.topic}. "
                    "Derive key governing equations, identify bottlenecks or open contradictions in current models, "
                    "propose a concrete testable hypothesis or computational experiment, and include a concise "
                    "self-contained Python script verifying the core quantitative calculation."
                ),
            }
        )
    else:
        cur = json.loads(CURRICULUM_PATH.read_text(encoding="utf-8"))
        domains = list(cur["domains"].keys()) if args.domain == "all" else [d.strip() for d in args.domain.split(",")]
        for d in domains:
            if d not in cur["domains"]:
                raise ValueError(f"Unknown domain '{d}'. Valid: all, {', '.join(cur['domains'])}")
            for item in cur["domains"][d]:
                tasks.append({**item, "domain": d})

    if args.limit > 0:
        tasks = tasks[: args.limit]

    # Deduplicate against already completed IDs
    done_ids: set[str] = set()
    if audit_path.is_file():
        for line in audit_path.read_text(encoding="utf-8").splitlines():
            try:
                done_ids.add(json.loads(line)["id"])
            except Exception:
                pass

    manager = LlamaBackendManager(reg, backend_port=args.backend_port, force_gpu=args.force_gpu)
    accepted_sft = 0
    accepted_corpus = 0
    rejected = 0

    try:
        for idx, t in enumerate(tasks, 1):
            if t["id"] in done_ids and not args.rerun:
                print(f"[{idx}/{len(tasks)}] skip already distilled: {t['id']}", flush=True)
                continue

            task_role = t.get("role", "auto")
            if args.role != "auto":
                req_role = args.role
            elif task_role != "auto" and is_role_downloaded(reg, task_role):
                req_role = task_role
            else:
                req_role = "auto"
            print(f"[{idx}/{len(tasks)}] distilling {t['id']} (domain={t['domain']}, requested_role={req_role})...", flush=True)
            messages = [
                {"role": "system", "content": SCIENCE_SYSTEM_PROMPT + (
                    " Be concise (under 260 words total). Give a short crisp derivation (3-6 lines), then immediately "
                    "provide the self-contained runnable verification code inside a ```python ... ``` fenced block with assert statements."
                    if t.get("verify_python") else
                    " Be concise, rigorous, and dense (under 280 words total)."
                )},
                {"role": "user", "content": t["prompt"]},
            ]
            rb = 0 if args.no_think else (args.think_budget if args.think_budget >= 0 else max(256, args.max_tokens // 2))
            res = manager.chat_completion(messages, role=req_role, max_tokens=args.max_tokens, reasoning_budget=rb)
            msg = res["choices"][0]["message"]
            raw = msg.get("content") or ""
            reasoning = msg.get("reasoning_content") or ""
            clean, inline_think = strip_thinking(raw)
            thought = reasoning or inline_think
            meta = res["_nalu_router"]

            # Optional second-pass STRICT cross-family critique if enabled & another family is available
            critique_note = None
            if args.cross_critique and (args.force_gpu or not find_active_gpu_trainers()):
                proposer_fam = str(reg["roles"].get(meta["role"], {}).get("family", ""))
                critic_candidates = (
                    ("nemotron_74b", "agentic_obliterated", "precision")
                    if "gemma" in proposer_fam
                    else ("critic", "nemotron_74b", "vision_omni")
                )
                critic_role = next((r for r in critic_candidates if r != meta["role"] and is_role_downloaded(reg, r)), None)
                if critic_role:
                    c_msgs = [
                        {"role": "system", "content": SCIENCE_SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": (
                                "Audit the following solution for mathematical, algorithmic, syntax, or reasoning errors, "
                                "hidden assumptions, or unverified claims. If valid, output an improved, tighter, completely verified final version.\n\n"
                                f"QUESTION:\n{t['prompt']}\n\nPROPOSED ANSWER:\n{clean}"
                            ),
                        },
                    ]
                    c_res = manager.chat_completion(c_msgs, role=critic_role, max_tokens=args.max_tokens)
                    c_clean, _ = strip_thinking(c_res["choices"][0]["message"].get("content") or "")
                    if len(c_clean) > 80:
                        critique_note = c_res["_nalu_router"]
                        clean = c_clean

            py_ok: bool | None = None
            py_detail = "not-required"
            if t.get("verify_python"):
                py_ok, py_detail = verify_python_blocks(clean)
                if not py_ok and args.retry_on_fail:
                    print(f"  -> python check failed ({py_detail}); retrying with self-repair...", flush=True)
                    messages.append({"role": "assistant", "content": clean})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"Your Python verification failed with:\n{py_detail}\n"
                                "Fix the math/code and return the complete corrected derivation and runnable Python block."
                            ),
                        }
                    )
                    res2 = manager.chat_completion(messages, role=meta["role"], max_tokens=args.max_tokens, reasoning_budget=rb)
                    clean, inline_think2 = strip_thinking(res2["choices"][0]["message"].get("content") or "")
                    thought = res2["choices"][0]["message"].get("reasoning_content") or inline_think2 or thought
                    py_ok, py_detail = verify_python_blocks(clean)

            toks = nalu_token_count(t["prompt"], clean)
            passed = (py_ok is not False) and len(clean) >= 60

            audit_rec = {
                "utc": utc_now(),
                "id": t["id"],
                "domain": t["domain"],
                "teacherRole": meta["role"],
                "teacherModel": meta["modelName"],
                "device": meta["device"],
                "elapsedSec": meta["elapsedSec"],
                "crossCritique": critique_note,
                "pythonVerified": py_ok,
                "pythonDetail": py_detail,
                "naluTokens": toks,
                "accepted": passed,
            }
            with audit_path.open("a", encoding="utf-8") as af:
                af.write(json.dumps(audit_rec) + "\n")

            if not passed:
                rejected += 1
                print(f"  [REJECT] {t['id']} py={py_ok} ({py_detail})", flush=True)
                continue

            # Always record full deep entry in pretrain/anneal corpus
            corpus_rec = {
                "id": t["id"],
                "domain": t["domain"],
                "teacher": meta["modelName"],
                "python_verified": py_ok,
                "text": f"### Question\n{t['prompt']}\n\n### Solution\n{clean}\n",
                "thinking": thought,
            }
            with corpus_path.open("a", encoding="utf-8") as cf:
                cf.write(json.dumps(corpus_rec) + "\n")
            accepted_corpus += 1

            # If concise enough for Nalu's 1024-token SFT block, write exact SFT row
            if toks is None or toks <= args.max_sft_tokens:
                sft_rec = {
                    "messages": [
                        {"role": "user", "content": t["prompt"]},
                        {"role": "assistant", "content": clean},
                    ]
                }
                with sft_path.open("a", encoding="utf-8") as sf:
                    sf.write(json.dumps(sft_rec) + "\n")
                accepted_sft += 1
                bucket = f"SFT+CORPUS ({toks} tok)"
            else:
                bucket = f"CORPUS-ONLY ({toks} tok > {args.max_sft_tokens})"
            print(f"  [ACCEPT] {t['id']} -> {bucket} | py={py_ok} | {meta['role']}@{meta['device']} ({meta['elapsedSec']}s)", flush=True)
    finally:
        manager.stop()

    print(
        f"\nDistillation summary: accepted_sft={accepted_sft}, accepted_corpus={accepted_corpus}, rejected={rejected}\n"
        f"  SFT JSONL    : {sft_path}\n"
        f"  Corpus JSONL : {corpus_path}\n"
        f"  Audit log    : {audit_path}",
        flush=True,
    )
    return 0


def cmd_generate_views(args: argparse.Namespace) -> int:
    """Generate Balestriero-LeCun (arXiv:2610.39302) 'good view' pairs for Platonic JEPA training.

    Each pair (view_a, view_b) consists of two independent descriptions/observations of the
    EXACT same underlying physical scene, phenomenon, or scientific mechanism — avoiding the
    'bad view' failure mode of next-token prediction.
    """
    reg = load_registry()
    if args.wait_for_gpu_idle:
        wait_for_stable_gpu_idle(consecutive_checks=3, poll_sec=60.0, label="Platonic JEPA good-view generation")

    out_path = Path(args.out_jsonl).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    manager = LlamaBackendManager(reg, backend_port=args.backend_port, force_gpu=args.force_gpu)

    topics: list[tuple[str, str]] = []
    if args.topics_file:
        for i, line in enumerate(Path(args.topics_file).read_text(encoding="utf-8").splitlines(), 1):
            s = line.strip()
            if s:
                topics.append((f"scene-{i:04d}", s))
    elif args.topic:
        topics = [(f"topic-{i:03d}", f"{args.topic} — distinct scenario #{i}") for i in range(1, args.count + 1)]
    else:
        default_scenes = [
            ("phys-pendulum", "A damped driven pendulum transitioning from periodic oscillation to chaotic motion"),
            ("phys-superconduct", "Cooper pairs condensing below critical temperature Tc causing zero DC resistance and Meissner flux expulsion"),
            ("phys-waveguide", "An electromagnetic wave propagating above cutoff frequency inside a rectangular metallic waveguide"),
            ("phys-blackbody", "Thermal photons in equilibrium inside an isothermal cavity shifting peak emission to shorter wavelength as temperature rises"),
            ("chem-catalysis", "Carbon monoxide and oxygen adsorbing on a platinum catalyst surface, lowering activation barrier to form CO2"),
            ("chem-redox-cell", "Lithium ions intercalating through a solid electrolyte from anode to cathode during battery discharge while electrons flow externally"),
            ("chem-enzyme", "A substrate binding an enzyme active site, stabilizing the transition state and accelerating cleavage without altering equilibrium"),
            ("bio-action-pot", "Voltage-gated sodium channels rapidly opening to depolarize a neuron axon followed by delayed potassium efflux repolarization"),
            ("bio-protein-fold", "A hydrophobic polypeptide chain collapsing in aqueous solution into a low-free-energy native tertiary structure with disulfide bridges"),
            ("bio-crispr", "A guide RNA directing Cas9 endonuclease to unwind target double-stranded DNA adjacent to a PAM sequence and cleave both strands"),
            ("mat-dislocation", "Edge dislocations gliding along close-packed crystal slip planes under shear stress until pinned by grain boundaries"),
            ("mat-semiconductor", "Applying forward bias across a p-n silicon junction narrowing the depletion zone and injecting minority carriers that recombine"),
            ("ast-accretion", "Gas spiralling inward in a black hole accretion disk losing angular momentum via magnetorotational viscosity and heating to X-ray temperatures"),
            ("flu-karman", "Incompressible viscous fluid flowing past a cylinder at Reynolds number 150 shedding alternating counter-rotating vortices downstream"),
            ("opt-interferometer", "Coherent laser light split into two orthogonal arms reflecting off mirrors and recombining into bright and dark interference fringes"),
            ("alg-moe-routing", "A sparse Mixture-of-Experts router projecting token embeddings onto expert centroids and dispatching top-2 active FFN blocks with load balancing"),
        ]
        topics = default_scenes[: args.count] if args.count > 0 else default_scenes

    existing_ids: set[str] = set()
    if out_path.is_file() and not args.rerun:
        for line in out_path.read_text(encoding="utf-8").splitlines():
            try:
                existing_ids.add(json.loads(line)["id"])
            except Exception:
                pass

    written = 0
    rb = 0 if args.no_think else (args.think_budget if args.think_budget >= 0 else 256)
    try:
        for idx, (sid, scene) in enumerate(topics, 1):
            if sid in existing_ids and not args.rerun:
                continue
            print(f"[{idx}/{len(topics)}] generating good-view pair for {sid}...", flush=True)
            prompt = (
                "We are building a Platonic Good-View JEPA training pair (Balestriero & LeCun, arXiv:2610.39302).\n"
                f"UNDERLYING REALITY / SCENE: {scene}\n\n"
                "Write TWO genuinely independent observations of this EXACT same reality:\n"
                "- view_a: Concrete physical/spatial/experimental observation (what an instrument, microscope, or observer directly sees happening step by step).\n"
                "- view_b: Independent formal/mechanistic/mathematical description (governing variables, conservation laws, causal state transitions, using different wording).\n"
                'Return ONLY a single JSON object on one line with keys "view_a" and "view_b" (2-4 dense sentences each, no markdown fences).'
            )
            res = manager.chat_completion(
                [{"role": "system", "content": SCIENCE_SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
                role=args.role,
                max_tokens=args.max_tokens,
                reasoning_budget=rb,
            )
            clean, _ = strip_thinking(res["choices"][0]["message"].get("content") or "")
            meta = res["_nalu_router"]
            # Extract JSON object cleanly
            m = re.search(r"\{.*\}", clean, flags=re.DOTALL)
            view_a, view_b = "", ""
            if m:
                try:
                    parsed = json.loads(m.group(0))
                    view_a = str(parsed.get("view_a", "")).strip()
                    view_b = str(parsed.get("view_b", "")).strip()
                except Exception:
                    pass
            if not view_a or not view_b:
                # Fallback split if model returned labeled sections
                parts = re.split(r"(?i)view_b\s*[:\-]", clean, maxsplit=1)
                if len(parts) == 2:
                    view_a = re.sub(r"(?i)^.*?view_a\s*[:\-]", "", parts[0]).strip()
                    view_b = parts[1].strip()
            if len(view_a) < 30 or len(view_b) < 30:
                print(f"  [skip] {sid}: could not parse two distinct views", flush=True)
                continue

            # Optional cross-family view_b rewrite using Gemma-4-31B critic when GPU is free
            teacher_b = meta["modelName"]
            if args.cross_family and is_role_downloaded(reg, "critic") and (args.force_gpu or not find_active_gpu_trainers()):
                c_prompt = (
                    f"Describe this exact physical reality independently from a formal mechanistic and causal perspective "
                    f"in 2-4 dense sentences without copying phrasing:\n{scene}"
                )
                c_res = manager.chat_completion(
                    [{"role": "system", "content": SCIENCE_SYSTEM_PROMPT}, {"role": "user", "content": c_prompt}],
                    role="critic",
                    max_tokens=400,
                    reasoning_budget=rb,
                )
                c_clean, _ = strip_thinking(c_res["choices"][0]["message"].get("content") or "")
                if len(c_clean) >= 40:
                    view_b = c_clean
                    teacher_b = c_res["_nalu_router"]["modelName"]

            rec = {
                "id": sid,
                "scene": scene,
                "view_a": view_a,
                "view_b": view_b,
                "teacher_a": meta["modelName"],
                "teacher_b": teacher_b,
                "utc": utc_now(),
            }
            with out_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
            written += 1
            print(f"  [ok] {sid} ({meta['role']}@{meta['device']} in {meta['elapsedSec']}s)", flush=True)
    finally:
        manager.stop()

    print(f"Wrote {written} Platonic good-view pairs -> {out_path}", flush=True)
    return 0


def cmd_pack_bin(args: argparse.Namespace) -> int:
    """Pack a distilled science corpus JSONL into raw uint16 .bin tokens for train_pod_v2.py."""
    import numpy as np  # type: ignore
    from tokenizers import Tokenizer  # type: ignore

    corpus_path = Path(args.corpus_jsonl).resolve()
    out_bin = Path(args.out_bin).resolve()
    if not corpus_path.is_file():
        raise FileNotFoundError(f"Corpus JSONL not found: {corpus_path}")
    tok = Tokenizer.from_file(str(TOKENIZER_PATH))
    bos_id, eos_id = 2, 6
    tokens: list[int] = []
    docs = 0
    for line in corpus_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        text = obj.get("text")
        if not text and "messages" in obj:
            text = "\n\n".join(f"{m['role'].title()}:\n{m['content']}" for m in obj["messages"])
        if not text:
            continue
        ids = tok.encode(str(text), add_special_tokens=False).ids
        if ids:
            tokens.append(bos_id)
            tokens.extend(ids)
            tokens.append(eos_id)
            docs += 1
    if not tokens:
        raise RuntimeError(f"No tokens encoded from {corpus_path}")
    arr = np.array(tokens * max(1, int(args.repeats)), dtype=np.uint16)
    out_bin.parent.mkdir(parents=True, exist_ok=True)
    arr.tofile(str(out_bin))
    print(f"Packed {docs} docs ({len(tokens):,} unique tokens x{args.repeats} = {len(arr):,} tokens) -> {out_bin}", flush=True)
    return 0


def cmd_expand_topic(args: argparse.Namespace) -> int:
    """Use an uncensored teacher to generate a frontier science problem curriculum on any topic."""
    reg = load_registry()
    manager = LlamaBackendManager(reg, backend_port=args.backend_port, force_gpu=args.force_gpu)
    out_file = Path(args.out_file).resolve()
    out_file.parent.mkdir(parents=True, exist_ok=True)
    prompt = (
        f"Generate exactly {args.count} rigorous, non-trivial, first-principles scientific research problems "
        f"aimed at making genuine progress on: {args.topic}.\n"
        "Output ONLY JSONL (one JSON object per line, no markdown fences, no commentary). Each line must have keys:\n"
        '  {"id": "short-slug", "domain": "slug", "role": "precision" or "critic" or "fast", '
        '"verify_python": true or false, "prompt": "detailed self-contained scientific problem"}\n'
        "Make at least half of the items `verify_python: true` with concrete quantitative derivations + runnable Python assertions."
    )
    try:
        res = manager.chat_completion(
            [{"role": "system", "content": SCIENCE_SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
            role=args.role,
            max_tokens=args.max_tokens,
        )
        clean, _ = strip_thinking(res["choices"][0]["message"].get("content") or "")
        kept = 0
        lines_out: list[str] = []
        for raw_line in clean.splitlines():
            s = raw_line.strip().lstrip("-* ").strip()
            if not s.startswith("{"):
                continue
            try:
                obj = json.loads(s)
                if "prompt" in obj:
                    obj.setdefault("id", f"topic-{kept + 1:03d}")
                    obj.setdefault("domain", re.sub(r"[^a-z0-9]+", "-", args.topic.lower()).strip("-")[:24] or "science")
                    obj.setdefault("role", "precision")
                    obj.setdefault("verify_python", False)
                    lines_out.append(json.dumps(obj))
                    kept += 1
            except Exception:
                continue
        out_file.write_text("\n".join(lines_out) + ("\n" if lines_out else ""), encoding="utf-8")
        meta = res["_nalu_router"]
        print(f"Generated {kept} research prompts -> {out_file} ({meta['role']}@{meta['device']} in {meta['elapsedSec']}s)", flush=True)
        print(f"Next step: training/cli/nalu-teacher distill --prompts-file {out_file}", flush=True)
        return 0 if kept > 0 else 1
    finally:
        manager.stop()


def cmd_train_plan(args: argparse.Namespace) -> int:
    sft_file = Path(args.sft_jsonl).resolve()
    print("=== How to train NaluPodV5 on your distilled uncensored science pack ===")
    print("Wait until Stage 1 (nalu-pod-v5-pathb-rlvr-v1) finishes, then run a dedicated science SFT stage:")
    print(
        f"""
{VENV_PYTHON} -B {TRAINING / 'assist' / 'driver_v2' / 'chat_sft_pod_v2.py'} \\
  --init {TRAINING / 'runs' / 'nalu-pod-v5-pathb-sft-v1' / 'checkpoints' / 'step-000004000'} \\
  --run-dir {TRAINING / 'runs' / 'nalu-pod-v5-science-sft-v1'} \\
  --chat-pack {TRAINING / 'local-data' / 'assist-chat-v3' / 'replay10-sanitized-v2'} \\
  --identity-jsonl {TRAINING / 'local-data' / 'nalu-multiturn-human-sft-v1.jsonl'} \\
  --identity-prob 0.15 \\
  --vopd-jsonl {sft_file} \\
  --vopd-prob 0.65 \\
  --device gpu --bf16 \\
  --memory-limit-gb 30 --cache-limit-gb 2 \\
  --batch-size 4 --indexed-experts \\
  --max-steps 2000 --warmup-steps 100 --cooldown-steps 400 \\
  --muon-lr 0.00025 --adam-lr 0.0001 \\
  --loops 6 --save-every 500 --export-ternary-158
""".strip()
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Nalu Uncensored Multi-Teacher Hub & Verified Science Distiller")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show GPU guard state, llama.cpp arches, and downloaded teachers")

    p_dl = sub.add_parser("download", help="Download one role (compact, precision, critic, fast, frontier) or 'all'")
    p_dl.add_argument("role", help="Role name, comma-separated roles, or 'all'")
    p_dl.add_argument("--force", action="store_true", help="Re-download or bypass arch check")

    p_srv = sub.add_parser("serve", help="Run auto-routing OpenAI-compatible local server")
    p_srv.add_argument("--port", type=int, default=8090)
    p_srv.add_argument("--backend-port", type=int, default=18090)
    p_srv.add_argument("--preload", default="none", help="Optional role to preload on startup")
    p_srv.add_argument("--force-gpu", action="store_true", help="Allow GPU even when live trainer is detected")

    p_chat = sub.add_parser("chat", help="Interactive terminal chat (or single --prompt)")
    p_chat.add_argument("--role", default="auto", help="auto | compact | precision | critic | fast | frontier")
    p_chat.add_argument("--prompt", default="", help="Run a single prompt non-interactively and exit")
    p_chat.add_argument("--system", default="", help="Override default scientific system prompt")
    p_chat.add_argument("--max-tokens", type=int, default=2048)
    p_chat.add_argument("--show-think", action="store_true", help="Display hidden reasoning trace")
    p_chat.add_argument("--no-think", action="store_true", help="Disable hidden <think> chain for faster direct answers")
    p_chat.add_argument("--think-budget", type=int, default=-1, help="Max thinking tokens (-1 = unlimited, 0 = off)")
    p_chat.add_argument("--backend-port", type=int, default=18090)
    p_chat.add_argument("--force-gpu", action="store_true")

    p_dist = sub.add_parser("distill", help="Generate verified science SFT + corpus JSONL for Nalu")
    p_dist.add_argument("--domain", default="all", help="all | physics,chemistry,biology,math,materials,algorithms")
    p_dist.add_argument("--topic", default="", help="Custom science topic to investigate and distill")
    p_dist.add_argument("--prompts-file", default="", help="Optional .txt or .jsonl file of prompts")
    p_dist.add_argument("--role", default="auto", help="Force a role or let router pick per task")
    p_dist.add_argument("--out-dir", default=str(TRAINING / "local-data" / "nalu-science-distill-v1"))
    p_dist.add_argument("--max-tokens", type=int, default=2048)
    p_dist.add_argument("--max-sft-tokens", type=int, default=960, help="Max Nalu 16K BPE tokens for SFT bucket")
    p_dist.add_argument("--limit", type=int, default=0, help="Limit number of prompts (0 = all)")
    p_dist.add_argument("--verify-python", action="store_true", help="Require runnable Python verification for custom prompts")
    p_dist.add_argument("--no-think", action="store_true", help="Disable hidden <think> chain for faster concise SFT rows")
    p_dist.add_argument("--think-budget", type=int, default=-1, help="Max thinking tokens (-1 = auto half of max-tokens, 0 = off)")
    p_dist.add_argument("--retry-on-fail", action="store_true", default=True, help="Self-repair once on Python failure")
    p_dist.add_argument("--cross-critique", action="store_true", help="Run cross-family Gemma-4-31B critic pass when GPU is free")
    p_dist.add_argument("--wait-for-gpu-idle", action="store_true", help="Wait until active GPU trainer finishes before starting")
    p_dist.add_argument("--rerun", action="store_true", help="Re-generate IDs already in audit log")
    p_dist.add_argument("--backend-port", type=int, default=18090)
    p_dist.add_argument("--force-gpu", action="store_true")

    p_views = sub.add_parser("generate-views", help="Generate Balestriero-LeCun good-view pairs for Platonic Text-JEPA")
    p_views.add_argument("--topic", default="", help="Optional custom scientific domain/topic")
    p_views.add_argument("--topics-file", default="", help="Optional text file with one scene/phenomenon per line")
    p_views.add_argument("--count", type=int, default=16)
    p_views.add_argument("--role", default="auto")
    p_views.add_argument("--out-jsonl", default=str(TRAINING / "local-data" / "nalu-jepa-views-v1" / "good-views.jsonl"))
    p_views.add_argument("--max-tokens", type=int, default=600)
    p_views.add_argument("--no-think", action="store_true")
    p_views.add_argument("--think-budget", type=int, default=-1)
    p_views.add_argument("--cross-family", action="store_true", help="Generate view_b with Gemma-4-31B critic when GPU is free")
    p_views.add_argument("--wait-for-gpu-idle", action="store_true")
    p_views.add_argument("--rerun", action="store_true")
    p_views.add_argument("--backend-port", type=int, default=18090)
    p_views.add_argument("--force-gpu", action="store_true")

    p_pack = sub.add_parser("pack-bin", help="Pack science corpus JSONL into uint16 .bin shard for train_pod_v2.py")
    p_pack.add_argument("--corpus-jsonl", default=str(TRAINING / "local-data" / "nalu-science-distill-v1" / "nalu-science-corpus.jsonl"))
    p_pack.add_argument("--out-bin", default=str(TRAINING / "local-data" / "nalu-science-distill-v1" / "nalu-science-anneal-v1.bin"))
    p_pack.add_argument("--repeats", type=int, default=1)

    p_exp = sub.add_parser("expand-topic", help="Generate a multi-problem scientific research curriculum JSONL on any topic")
    p_exp.add_argument("topic", help="Scientific topic or breakthrough goal")
    p_exp.add_argument("--count", type=int, default=12)
    p_exp.add_argument("--role", default="auto")
    p_exp.add_argument("--out-file", default=str(TRAINING / "local-data" / "nalu-science-distill-v1" / "topic-prompts.jsonl"))
    p_exp.add_argument("--max-tokens", type=int, default=3072)
    p_exp.add_argument("--backend-port", type=int, default=18090)
    p_exp.add_argument("--force-gpu", action="store_true")

    p_tp = sub.add_parser("train-plan", help="Print exact NaluPodV5 SFT command for a distilled dataset")
    p_tp.add_argument("--sft-jsonl", default=str(TRAINING / "local-data" / "nalu-science-distill-v1" / "nalu-science-sft.jsonl"))

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "download":
        return cmd_download(args)
    if args.cmd == "serve":
        return cmd_serve(args)
    if args.cmd == "chat":
        return cmd_chat(args)
    if args.cmd == "distill":
        return cmd_distill(args)
    if args.cmd == "generate-views":
        return cmd_generate_views(args)
    if args.cmd == "pack-bin":
        return cmd_pack_bin(args)
    if args.cmd == "expand-topic":
        return cmd_expand_topic(args)
    if args.cmd == "train-plan":
        return cmd_train_plan(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
