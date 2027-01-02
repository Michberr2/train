"""Direct 100% Local Proprietary Multimodal Synthesis for Nalu CLI (Voice, Image, Video, 3D).

Auto-discovers the strongest local Nalu checkpoints on disk (upgrading automatically as
the sequential master pipeline completes Voice V6, Image V4, Video V4, and 3D V2).
Defaults to CPU when GPU training is active so it NEVER disturbs live GPU pretraining.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

try:
    import mlx.core as mx
except Exception:
    mx = None  # type: ignore[assignment]
try:
    import numpy as np
except Exception:
    np = None  # type: ignore[assignment]
try:
    from tokenizers import Tokenizer
except Exception:
    Tokenizer = None  # type: ignore[assignment]

TRAINING = Path(__file__).resolve().parents[1]
DRIVER_V2 = TRAINING / "assist" / "driver_v2"
TOOLS_DIR = TRAINING / "assist" / "tools"
RUNS = TRAINING / "runs"
TOKENIZER_PATH = TRAINING / "assist" / "tokenizers" / "nalu-bpe-16k-v1" / "tokenizer.json"
DEFAULT_OUT_ROOT = TRAINING / "diagnostics" / "nalu-cli-outputs"

for _p in (str(DRIVER_V2), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _ckpt_ok(p: Path) -> bool:
    return (p / "weights.safetensors").is_file() and (p / "manifest.json").is_file()


def _read_json(p: Path) -> dict[str, Any]:
    try:
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _best_from_run(run_dir: Path) -> Path | None:
    best = _read_json(run_dir / "best-validation.json").get("checkpoint")
    if best and _ckpt_ok(Path(best)):
        return Path(best)
    ckpts = run_dir / "checkpoints"
    if ckpts.is_dir():
        cands = sorted((p for p in ckpts.glob("step-*") if _ckpt_ok(p)), key=lambda p: p.name)
        if cands:
            return cands[-1]
    return None


def resolve_checkpoints() -> dict[str, dict[str, Any]]:
    """Return the exact newest verified local checkpoints across all 5 modalities."""
    # 1. Language / Coding
    v5_rlvr = RUNS / "nalu-pod-v5-pathb-rlvr-v1" / "checkpoint"
    v5_pre = RUNS / "nalu-pod-v5-pathb-pretrain-v1" / "status.json"
    v5_st = _read_json(v5_pre)
    lang_ckpt = v5_rlvr if _ckpt_ok(v5_rlvr) else (RUNS / "nalu-federation" / "specialists.json")

    # 2. Voice
    voice_ckpt = _best_from_run(RUNS / "nalu-voice-v6-pathb") or _best_from_run(RUNS / "nalu-pod-v5-voice-tier2-v1")
    vocos_gan = RUNS / "nalu-pod-v4-duplex-v1" / "vocos-v4-gan" / "step-0010000"
    vocos_v3 = RUNS / "nalu-pod-v5-voice-tier2-v1" / "vocos" / "step-0030000"
    vocos_ckpt = vocos_gan if _ckpt_ok(vocos_gan) else (vocos_v3 if _ckpt_ok(vocos_v3) else None)

    # 3. Image
    image_ckpt = _best_from_run(RUNS / "nalu-image-v4-pathb") or _best_from_run(RUNS / "nalu-pod-v3-image-tier2-v1")

    # 4. Video
    video_ckpt = _best_from_run(RUNS / "nalu-video-v4-pathb") or _best_from_run(RUNS / "nalu-pod-v3-video-tier2-v1")

    # 5. 3D
    d3_ckpt = _best_from_run(RUNS / "nalu-3d-v2-pathb")

    return {
        "coding_text": {
            "ready": lang_ckpt.exists(),
            "checkpoint": str(lang_ckpt),
            "liveV5Training": {
                "step": v5_st.get("step"),
                "maxSteps": v5_st.get("maxSteps"),
                "valLoss": v5_st.get("valLoss"),
                "tokensPerSecond": v5_st.get("tokensPerSecond"),
            } if v5_st else None,
        },
        "voice": {
            "ready": bool(voice_ckpt and vocos_ckpt),
            "acoustic": str(voice_ckpt) if voice_ckpt else None,
            "vocoder": str(vocos_ckpt) if vocos_ckpt else None,
            "vocoderType": "VocosV4-GAN" if vocos_ckpt == vocos_gan else "VocosV3",
        },
        "image": {
            "ready": bool(image_ckpt),
            "checkpoint": str(image_ckpt) if image_ckpt else None,
            "parameters": _read_json(image_ckpt / "manifest.json").get("parameters") if image_ckpt else None,
        },
        "video": {
            "ready": bool(video_ckpt),
            "checkpoint": str(video_ckpt) if video_ckpt else None,
            "parameters": _read_json(video_ckpt / "manifest.json").get("parameters") if video_ckpt else None,
        },
        "3d": {
            "ready": True,
            "mode": "neural-vecset-v2" if d3_ckpt else "parametric-cad+mesh3d-verifier (neural 3D V2 queued in Stage 6)",
            "checkpoint": str(d3_ckpt) if d3_ckpt else None,
        },
    }


def _set_device(device: str) -> str:
    if mx is None:
        raise RuntimeError("Apple Silicon MLX is required for local Nalu multimodal (voice/image/video/3D) synthesis on this machine.")
    dev = "gpu" if device == "gpu" else "cpu"
    mx.set_default_device(mx.gpu if dev == "gpu" else mx.cpu)
    return dev


def synthesize_voice(
    text: str,
    *,
    out_path: str | None = None,
    steps: int = 16,
    speed: float = 1.0,
    seed: int = 42,
    play: bool = False,
    device: str = "cpu",
) -> dict[str, Any]:
    import nalu_voice_v2 as v2
    import nalu_voice_v3 as v3

    info = resolve_checkpoints()["voice"]
    if not info["ready"]:
        return {"ok": False, "error": "No trained Nalu voice checkpoint found on disk"}

    t0 = time.monotonic()
    dev = _set_device(device)
    ac, phonemizer = v3.load_voice_v3(Path(info["acoustic"]))
    voc = v3.load_vocos_v3(Path(info["vocoder"]))
    if dev == "cpu":
        ac.set_dtype(mx.float32)
        voc.set_dtype(mx.float32)
    mx.eval(ac.parameters(), voc.parameters())

    phones = phonemizer.text_to_phones(text)
    pids = phonemizer.encode(phones)
    mel = ac.synthesize_mel(pids, speed=speed, flow_steps=steps, seed=seed)
    wav = voc.mel_to_wav(mel)

    dest = Path(out_path).expanduser().resolve() if out_path else (DEFAULT_OUT_ROOT / f"nalu-voice-{_ts()}.wav")
    dest.parent.mkdir(parents=True, exist_ok=True)
    v2.write_wav_mono(dest, wav)
    dur_s = round(len(wav) / float(v2.SAMPLE_RATE), 2)
    elapsed = round(time.monotonic() - t0, 2)

    played = False
    if play and shutil.which("afplay"):
        subprocess.run(["afplay", str(dest)], check=False)
        played = True

    return {
        "ok": True,
        "modality": "voice",
        "path": str(dest),
        "durationSec": dur_s,
        "elapsedSec": elapsed,
        "device": dev,
        "acoustic": info["acoustic"],
        "vocoder": info["vocoderType"],
        "played": played,
    }


def generate_image(
    prompt: str,
    *,
    out_path: str | None = None,
    steps: int = 16,
    cfg_scale: float = 5.0,
    seed: int = 42,
    device: str = "cpu",
    open_preview: bool = False,
    engine: str = "nalu-scratch",
    model: str | None = None,
    tier: str = "fast_hero",
    width: int = 1024,
    height: int = 576,
    anchor: bool = False,
    uhd: bool = False,
    stub: bool = False,
    debug_internal: bool = False,
) -> dict[str, Any]:
    if engine == "killshot" or (model and model.startswith("nalu-image-1")):
        fastpath_dir = str(TRAINING / "media" / "fastpath")
        if fastpath_dir not in sys.path:
            sys.path.insert(0, fastpath_dir)
        import image_killshot

        dest = Path(out_path).expanduser().resolve() if out_path else (DEFAULT_OUT_ROOT / f"nalu-image-{_ts()}.png")
        rec = image_killshot.run_killshot_image(
            prompt,
            dest,
            tier=tier,
            model=model,
            seed=seed,
            width=width,
            height=height,
            export_anchor=anchor,
            upscale_4k=uhd,
            stub=stub,
            debug_internal=debug_internal,
        )
        if open_preview and shutil.which("open"):
            subprocess.run(["open", str(dest)], check=False)
        return {
            "ok": True,
            "modality": "image",
            "engine": "Nalu Media Engine 1.0" if not debug_internal else "killshot",
            "model": rec.get("model", "nalu-image-1-pro"),
            "tier": tier,
            "path": rec["output"],
            "resolution": f"{width}x{height}",
            "winner": rec["winner"],
            "elapsedSec": rec["elapsed_sec"],
            "anchorPack": rec.get("anchor_pack"),
            "uhd4k": rec.get("uhd_4k"),
        }

    import nalu_image_v2 as img2
    import nalu_image_v3 as img3

    info = resolve_checkpoints()["image"]
    if not info["ready"]:
        return {"ok": False, "error": "No trained Nalu image checkpoint found on disk"}

    t0 = time.monotonic()
    dev = _set_device(device)
    ckpt = Path(info["checkpoint"])
    model = img3.load_image_pod_v3(ckpt)
    if dev == "cpu":
        model.set_dtype(mx.float32)
    mx.eval(model.parameters())

    tok = Tokenizer.from_file(str(TOKENIZER_PATH))
    max_len = model.config.max_text_tokens
    ids = tok.encode(prompt, add_special_tokens=False).ids[:max_len] or [1]
    arr = np.zeros((1, max_len), dtype=np.int32)
    arr[0, : len(ids)] = ids
    imgs = model.sample_images(mx.array(arr, dtype=mx.int32), steps=steps, cfg_scale=cfg_scale, seed=seed)

    dest = Path(out_path).expanduser().resolve() if out_path else (DEFAULT_OUT_ROOT / f"nalu-image-{_ts()}.png")
    dest.parent.mkdir(parents=True, exist_ok=True)
    img2.write_png_rgb(dest, imgs[0])
    elapsed = round(time.monotonic() - t0, 2)

    if open_preview and shutil.which("open"):
        subprocess.run(["open", str(dest)], check=False)

    return {
        "ok": True,
        "modality": "image",
        "path": str(dest),
        "resolution": f"{imgs[0].shape[1]}x{imgs[0].shape[0]}",
        "steps": steps,
        "cfgScale": cfg_scale,
        "seed": seed,
        "elapsedSec": elapsed,
        "device": dev,
        "checkpoint": str(ckpt),
        "parameters": info["parameters"],
    }


def generate_video(
    prompt: str,
    *,
    out_path: str | None = None,
    steps: int = 12,
    cfg_scale: float = 3.0,
    seed: int = 42,
    interpolate: bool = False,
    device: str = "cpu",
    open_preview: bool = False,
) -> dict[str, Any]:
    import nalu_image_v2 as img2
    import nalu_motion_adapter as motion
    import video_midpoints

    info = resolve_checkpoints()["video"]
    if not info["ready"]:
        return {"ok": False, "error": "No trained Nalu video checkpoint found on disk"}

    t0 = time.monotonic()
    dev = _set_device(device)
    ckpt = Path(info["checkpoint"])
    video, strength = motion.load_adapter(ckpt)
    if dev == "cpu":
        video.prior.set_dtype(mx.float32)
        video.dtype = mx.float32
        mx.eval(video.prior.parameters(), video.adapter.parameters())

    tok = Tokenizer.from_file(str(TOKENIZER_PATH))
    max_len = video.prior.config.max_text_tokens
    ids = tok.encode(prompt, add_special_tokens=False).ids[:max_len] or [1]
    arr = np.zeros((1, max_len), dtype=np.int32)
    arr[0, : len(ids)] = ids
    clip = video.sample_clip(mx.array(arr, dtype=mx.int32), seed=seed, steps=steps, cfg_scale=cfg_scale, strength=strength)

    fps = 6
    if interpolate and video_midpoints.DEST.is_dir():
        try:
            weights, _meta = video_midpoints.load()
            clip = video_midpoints.insert(clip, weights)
            fps = 12
        except Exception:
            pass

    DEFAULT_OUT_ROOT.mkdir(parents=True, exist_ok=True)
    stem = f"nalu-video-{_ts()}"
    mp4_dest = Path(out_path).expanduser().resolve() if out_path else (DEFAULT_OUT_ROOT / f"{stem}.mp4")
    mp4_dest.parent.mkdir(parents=True, exist_ok=True)
    if mp4_dest.exists():
        mp4_dest.unlink()
    strip_dest = mp4_dest.with_suffix(".strip.png")
    strip = np.concatenate([clip[i] for i in range(clip.shape[0])], axis=1)
    img2.write_png_rgb(strip_dest, strip)
    mp4_written = False
    try:
        mp4_written = video_midpoints.write_preview(mp4_dest, clip, fps=fps)
    except Exception:
        mp4_written = False

    elapsed = round(time.monotonic() - t0, 2)
    if open_preview and shutil.which("open"):
        subprocess.run(["open", str(mp4_dest if mp4_written else strip_dest)], check=False)

    return {
        "ok": True,
        "modality": "video",
        "mp4Path": str(mp4_dest) if mp4_written else None,
        "filmstripPath": str(strip_dest),
        "frames": int(clip.shape[0]),
        "resolution": f"{clip.shape[2]}x{clip.shape[1]}",
        "fps": fps,
        "steps": steps,
        "strength": strength,
        "elapsedSec": elapsed,
        "device": dev,
        "checkpoint": str(ckpt),
    }


def _parametric_obj_text(shape: str) -> str:
    """Generate clean, strictly watertight manifold .obj geometry."""
    s = shape.lower().strip()
    if s in ("box", "cube", "bracket"):
        verts = [
            (-1.0, -1.0, -1.0), (1.0, -1.0, -1.0), (1.0, 1.0, -1.0), (-1.0, 1.0, -1.0),
            (-1.0, -1.0,  1.0), (1.0, -1.0,  1.0), (1.0, 1.0,  1.0), (-1.0, 1.0,  1.0),
        ]
        if s == "bracket":
            verts = [(x * 1.6, y * 0.4, z * 0.8) for x, y, z in verts]
        faces = [
            (1, 3, 2), (1, 4, 3), (5, 6, 7), (5, 7, 8),
            (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6),
            (3, 4, 8), (3, 8, 7), (4, 1, 5), (4, 5, 8),
        ]
        lines = [f"# Nalu Parametric Watertight 3D ({s})"]
        lines += [f"v {x:.5f} {y:.5f} {z:.5f}" for x, y, z in verts]
        lines += [f"f {a} {b} {c}" for a, b, c in faces]
        return "\n".join(lines) + "\n"

    # Torus or fluted vase (strictly closed watertight manifold)
    nu, nv = 24, 16
    verts_l: list[tuple[float, float, float]] = []
    faces_l: list[tuple[int, int, int]] = []
    if s == "torus":
        R, r = 1.0, 0.35
        for i in range(nu):
            u = 2.0 * math.pi * i / nu
            for j in range(nv):
                v = 2.0 * math.pi * j / nv
                x = (R + r * math.cos(v)) * math.cos(u)
                y = (R + r * math.cos(v)) * math.sin(u)
                z = r * math.sin(v)
                verts_l.append((x, y, z))
        for i in range(nu):
            ni = (i + 1) % nu
            for j in range(nv):
                nj = (j + 1) % nv
                a = i * nv + j + 1
                b = ni * nv + j + 1
                c = ni * nv + nj + 1
                d = i * nv + nj + 1
                faces_l.append((a, b, c))
                faces_l.append((a, c, d))
    else:
        # Closed sphere/vase/gear-hub revolution mesh with top & bottom poles (watertight)
        rings = 14
        segs = 24
        verts_l.append((0.0, -1.0, 0.0))  # bottom pole = 1
        for i in range(1, rings):
            phi = -0.5 * math.pi + math.pi * i / rings
            y = math.sin(phi)
            rad = math.cos(phi)
            if s == "vase":
                rad *= 0.72 + 0.28 * math.sin(3.0 * y)
            elif s == "gear":
                rad *= 0.85
            for j in range(segs):
                th = 2.0 * math.pi * j / segs
                r_eff = rad * (1.0 + 0.14 * math.cos(12.0 * th)) if s == "gear" else rad
                verts_l.append((r_eff * math.cos(th), y, r_eff * math.sin(th)))
        verts_l.append((0.0, 1.0, 0.0))  # top pole = len(verts_l)
        top_idx = len(verts_l)
        for j in range(segs):
            nj = (j + 1) % segs
            faces_l.append((1, 2 + nj, 2 + j))
        for i in range(rings - 2):
            r0 = 2 + i * segs
            r1 = 2 + (i + 1) * segs
            for j in range(segs):
                nj = (j + 1) % segs
                faces_l.append((r0 + j, r0 + nj, r1 + nj))
                faces_l.append((r0 + j, r1 + nj, r1 + j))
        last_r = 2 + (rings - 2) * segs
        for j in range(segs):
            nj = (j + 1) % segs
            faces_l.append((last_r + j, last_r + nj, top_idx))

    lines = [f"# Nalu Parametric Watertight 3D ({s})"]
    lines += [f"v {x:.5f} {y:.5f} {z:.5f}" for x, y, z in verts_l]
    lines += [f"f {a} {b} {c}" for a, b, c in faces_l]
    return "\n".join(lines) + "\n"


def generate_3d(
    prompt: str,
    *,
    shape: str = "auto",
    out_path: str | None = None,
    steps: int = 16,
    seed: int = 42,
    device: str = "cpu",
) -> dict[str, Any]:
    import nalu_tool_runtime

    t0 = time.monotonic()
    info = resolve_checkpoints()["3d"]
    dest = Path(out_path).expanduser().resolve() if out_path else (DEFAULT_OUT_ROOT / f"nalu-3d-{_ts()}.obj")
    dest.parent.mkdir(parents=True, exist_ok=True)

    engine = "parametric-watertight-cad"
    if info["checkpoint"] and shape == "auto":
        import nalu_3d_v2 as d3
        dev = _set_device(device)
        ckpt = Path(info["checkpoint"])
        man = _read_json(ckpt / "manifest.json")
        model = d3.Nalu3DPodV2(d3.Pod3DV2Config(**man["config"]))
        model.load_weights(str(ckpt / "weights.safetensors"))
        if dev == "cpu":
            model.set_dtype(mx.float32)
        mx.eval(model.parameters())
        tok = Tokenizer.from_file(str(TOKENIZER_PATH))
        ids = tok.encode(prompt, add_special_tokens=False).ids[:32] or [1]
        arr = np.zeros((1, 32), dtype=np.int32)
        arr[0, : len(ids)] = ids
        verts = model.sample_mesh(mx.array(arr, dtype=mx.int32), steps=steps, seed=seed)
        d3.export_grid_to_obj(dest, verts, grid_n=model.config.grid_n)
        engine = f"Nalu3DPodV2 ({ckpt.name})"
    else:
        low = prompt.lower()
        picked = shape
        if picked == "auto":
            for cand in ("torus", "gear", "bracket", "box", "cube", "vase"):
                if cand in low:
                    picked = cand
                    break
            else:
                picked = "vase"
        dest.write_text(_parametric_obj_text(picked), encoding="utf-8")
        engine = f"parametric-watertight-cad ({picked})"

    verify = nalu_tool_runtime.execute_tool(
        "mesh3d_verify", {"obj": dest.read_text(encoding="utf-8")}, workspace_dir=dest.parent
    )
    return {
        "ok": True,
        "modality": "3d",
        "path": str(dest),
        "engine": engine,
        "verification": verify,
        "elapsedSec": round(time.monotonic() - t0, 2),
    }
