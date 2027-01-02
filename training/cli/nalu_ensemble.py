#!/usr/bin/env python3
"""Nalu Primary + Obliterated Multi-Model Tying & Coding Fusion Engine.

Keeps **Nalu** as the primary model up front (solo by default when opening `nalu`),
and lets the user tie one or multiple local OBLITERATED / Abliterated / Heretic models
onto Nalu via `/model` (or `--tie`) to multiply coding, debugging, review, and reasoning
ability:

  - Solo up front: `nalu` runs directly with zero extra overhead.
  - `/model` studio: interactive picker + direct commands (`tie`, `untie`, `solo`,
    `primary`, `mode`, `preset`, `download`, `save`, `load`, `verbose`).
  - Real multi-model coding fusion:
      1. Architectural / bug-fix blueprint from tied coding specialist(s)
      2. Failure escalation when tests/builds fail repeatedly
      3. Adversarial cross-family diff audit before finishing edits
      4. Multi-model chat/code synthesis (`auto`, `architect`, `council`, `verify`, `direct`)
  - Hardware-safe on every computer (Mac, Windows/Dell, Linux): sequentially swaps
    models cleanly without OOMing and respects live GPU training locks.
"""
from __future__ import annotations

import ast
import atexit
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import inspect
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

CLI_DIR = Path(__file__).resolve().parent
TRAINING_DIR = CLI_DIR.parent
TEACHERS_DIR = TRAINING_DIR / "assist" / "uncensored_teachers"
for _p in (str(CLI_DIR), str(TEACHERS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import nalu_fast_backend as fast_cpu  # noqa: E402
import nalu_logo as ui  # noqa: E402

try:
    import teacher_hub as _hub  # noqa: E402
except Exception:
    _hub = None  # type: ignore[assignment]

FUSION_MODES = ("auto", "architect", "council", "verify", "direct")
CONSULT_PORT = int(os.environ.get("NALU_CONSULT_PORT", "18125"))

PRESETS: dict[str, dict[str, Any]] = {
    "coding": {
        "about": "Flagship coding & repo-editing stack (ties top SWE/agentic obliterated models to Nalu)",
        "mode": "auto",
        "prefer": ["coder_opus", "coder_30b", "devstral_24b_obl", "agentic_obliterated", "qwen25_coder_32b_obl", "qwen4_obliterated", "compact", "qwen25_coder_7b_obl"],
        "maxCount": 3,
    },
    "coding-cpu": {
        "about": "CPU-safe multi-family coding + review stack (works on any laptop & during GPU training)",
        "mode": "auto",
        "prefer": ["compact", "qwen25_coder_7b_obl", "gemma_cpu", "llama_cpu", "micro"],
        "cpuOnly": True,
        "maxCount": 3,
    },
    "max": {
        "about": "Maximum cross-family horsepower (Opus coder + Nemotron 74B + Qwen4 + Gemma 31B critic)",
        "mode": "council",
        "prefer": ["coder_opus", "nemotron_74b", "qwen4_obliterated", "critic", "devstral_24b_obl"],
        "maxCount": 4,
    },
    "council-cpu": {
        "about": "Cross-family CPU-safe council (DeepSeek-Qwen + Gemma-4 + Llama-3.1)",
        "mode": "council",
        "prefer": ["compact", "gemma_cpu", "llama_cpu", "cyber_ornith_9b_obl", "glm4_9b_obl"],
        "cpuOnly": True,
        "maxCount": 3,
    },
    "research": {
        "about": "Deep math, systems & science stack (NemoChonk 95B + Nemotron 74B + Critic)",
        "mode": "council",
        "prefer": ["frontier", "nemotron_74b", "deepseek_r1_32b_obl", "precision", "critic"],
        "maxCount": 3,
    },
    "vision": {
        "about": "Multimodal UI/screenshot audit + coding stack",
        "mode": "auto",
        "prefer": ["vision_omni", "agentic_obliterated", "vision_cpu", "compact"],
        "maxCount": 2,
    },
    "portable": {
        "about": "Lightweight laptop stack (2.5-5.4 GB models for 8-16 GB Mac/Windows/Dell)",
        "mode": "auto",
        "prefer": ["micro", "qwen25_coder_7b_obl", "qwen3_4b_obl", "gemma_cpu", "llama_cpu"],
        "cpuOnly": True,
        "maxCount": 2,
    },
}

PROMPT_INTENTS = (
    "coding",
    "debugging",
    "architecture",
    "math_logic",
    "writing_strategy",
    "analysis",
    "general",
)

_DEBUG_CUE_RE = re.compile(
    r"\b(debug|debugging|traceback|stack ?trace|exception|segfault|crash(?:es|ing|ed)?|"
    r"race condition|deadlock|memory leak|off-by-one|null pointer|failing test|"
    r"bug(?:s|gy)?|fix (?:this|the|all|my) (?:bug|error|crash|code|function|script)|"
    r"why (?:does|is) .*(?:fail|crash|throw|return|break))\b",
    re.I,
)
_ARCH_CUE_RE = re.compile(
    r"\b(architect(?:ure|ural)?|system design|distributed|microservice(?:s)?|monolith|"
    r"scal(?:e|ing|able|ability)|shard(?:ing)?|replicat(?:e|ion)|consensus|raft|paxos|"
    r"cap theorem|eventual consistency|load balanc(?:er|ing)|message queue|kafka|redis|"
    r"rate limit(?:er|ing)|caching|cache invalidation|database schema|schema design|"
    r"backend stack|tech stack|infrastructure|latency|throughput|fault toleran\w+|"
    r"high availability|webhook|pub/?sub|event[- ]driven|cqrs|data pipeline)\b",
    re.I,
)
_MATH_LOGIC_CUE_RE = re.compile(
    r"\b(prove|proof|derive|derivation|equation|integral|derivative|differential|"
    r"eigenvalue|matrix|probability|expected value|bayes(?:ian)?|combinator\w+|"
    r"permutation|recurrence|big-?o|time complexity|space complexity|asymptotic|"
    r"modulo|prime number|riddle|logic puzzle|paradox|syllogism|contradiction|deduce|"
    r"knights? and knaves?|monty hall|pigeonhole|induction|closed[- ]form|solve for)\b",
    re.I,
)
_MATH_WORD_PROBLEM_RE = re.compile(
    r"(?:\b\d+(?:\.\d+)?\s*(?:%|percent|dollars?|cents?|hours?|minutes?|seconds?|km|miles?|mph|liters?|coins?|balls?|switches?|bulbs?|boxes?|doors?|people|workers|machines|trains?)\b"
    r"|\$\d+(?:\.\d+)?)"
    r".*\b(how many|how much|how long|what is the|what are the|find the|probability|chance|ratio|total|cost|left|remaining|minimum|maximum|more than|twice as|half as)\b"
    r"|\b(how many|how much|what is the probability|what is the expected)\b.*\b\d+\b",
    re.I | re.S,
)
_CODING_CUE_RE = re.compile(
    r"\b(code|refactor|implement|function|class|method|test|pytest|unittest|"
    r"typescript|javascript|python|rust|golang|sql|regex|api|endpoint|repo|diff|patch|edit|"
    r"build|compile|deploy|algorithm|component|module|script|cli|grok|codex|claude|"
    r"data structure|lru cache|binary search|merge_intervals|parser|decorator|async|await)\b",
    re.I,
)
_EXPLICIT_CODE_ASK_RE = re.compile(
    r"\b(write|implement|refactor|code|python|javascript|typescript|rust|golang|sql|"
    r"function|class|def |import |debug|bug|error|traceback|unittest|pytest|algorithm|"
    r"endpoint|regex|patch|script)\b",
    re.I,
)
_WRITING_STRATEGY_CUE_RE = re.compile(
    r"\b(launch brief|executive (?:brief|summary|memo)|go[- ]to[- ]market|\bgtm\b|"
    r"positioning|pitch(?: deck)?|press release|announcement|newsletter|blog post|"
    r"copywriting|headline|tagline|marketing|messaging|narrative|memo|proposal|"
    r"email to|cold email|roadmap|strategy doc|essay|speech|script for|rewrite this|"
    r"draft (?:a|an|the)|write (?:a|an) (?:crisp|concise|short|brief|persuasive|executive|launch|product|strategy))\b",
    re.I,
)
_ANALYSIS_CUE_RE = re.compile(
    r"\b(should (?:i|we|a|an|the)|trade[- ]?offs?|pros and cons|compare|comparison|"
    r"evaluate|assess|recommend(?:ation)?|worth it|decision|prioritiz\w+|bottleneck|"
    r"risks? (?:and|of)|which (?:option|approach|stack|framework|database|strategy)|"
    r"what(?:'s| is) the best (?:way|approach|stack|strategy)|critique|analyze|analyse|"
    r"versus|\bvs\.?\b)\b",
    re.I,
)

_INTENT_SPECS: dict[str, dict[str, str]] = {
    "debugging": {
        "lead_label": "root-cause debugger",
        "lead_role": (
            "principal debugging engineer (identify the exact root cause, failure mechanism, minimal verified fix, "
            "and boundary/regression test; never hand-wave)"
        ),
        "critic_label": "adversarial bug & edge-case critic",
        "critic_role": (
            "adversarial debugger (verify the proposed root cause is actually right, catch hidden secondary bugs, "
            "race conditions, boundary inputs, and missing regression cases)"
        ),
        "synthesis_rule": (
            "Give the exact root cause, minimal bug-free fix, and key edge cases cleanly. "
            "Strictly preserve any requested code signatures, language, or output format."
        ),
    },
    "coding": {
        "lead_label": "coding architect",
        "lead_role": (
            "principal software engineer (deliver clean, modular, production-grade code with exact edge-case handling: "
            "empty inputs, zero/negative values, duplicates, boundaries, and optimal time/space complexity)"
        ),
        "critic_label": "adversarial code & edge-case critic",
        "critic_role": (
            "adversarial code reviewer (hunt off-by-one bugs, broken edge cases, missing imports, type/signature mismatches, "
            "complexity pitfalls, and subtle failure modes in the first proposal)"
        ),
        "synthesis_rule": (
            "Produce the cleanest, verified, bug-free implementation integrating every valid edge-case fix. "
            "Strictly honor exact function/class signatures, language, and formatting constraints."
        ),
    },
    "architecture": {
        "lead_label": "systems architect",
        "lead_role": (
            "staff systems architect (read between the lines of the user's real scale, team, latency, reliability, "
            "and operational constraints; give a decisive recommendation, concrete architecture, and real failure modes)"
        ),
        "critic_label": "tradeoff & failure-mode critic",
        "critic_role": (
            "skeptical staff architect (challenge over-engineering, single points of failure, consistency/latency traps, "
            "hidden operational cost, and migration risks in the first proposal)"
        ),
        "synthesis_rule": (
            "Frame the core architectural decision crisply from the user's real constraints, give a clear recommendation, "
            "state concrete tradeoffs and failure modes, and respect any saved user stack/format preferences."
        ),
    },
    "math_logic": {
        "lead_label": "math & logic reasoner",
        "lead_role": (
            "rigorous mathematician & logician (define variables explicitly, solve step by step from first principles, "
            "check every arithmetic/algebraic step twice, and guard against intuitive trap answers)"
        ),
        "critic_label": "formal logic & arithmetic verifier",
        "critic_role": (
            "independent mathematical verifier (re-solve the problem from scratch WITHOUT trusting the first specialist's "
            "arithmetic or assumptions; catch trap intuitions, sign errors, double-counting, or hidden edge cases, and "
            "verify the exact final number/conclusion by substitution)"
        ),
        "synthesis_rule": (
            "Double-check every arithmetic and logical step by plugging the final answer back into the problem statement. "
            "If specialists disagree, trust the verified derivation and state the exact answer clearly and concisely."
        ),
    },
    "writing_strategy": {
        "lead_label": "editorial & strategy lead",
        "lead_role": (
            "sharp executive strategist & editor (capture the real audience, positioning, and strategic leverage; "
            "write punchy, concrete, zero-buzzword prose that strictly obeys EVERY section, bullet, tone, and word-count constraint)"
        ),
        "critic_label": "clarity & constraint editor",
        "critic_role": (
            "ruthless editor & constraint auditor (verify EVERY explicit constraint — exact section count, bullet count, "
            "word limit, JSON/schema, tone, audience — cut generic corporate filler, and sharpen weak claims)"
        ),
        "synthesis_rule": (
            "Deliver publication-ready, concrete, zero-fluff writing. STRICTLY verify and obey every explicit constraint "
            "(word limits, bullet counts, exact sections, tone, or saved user preferences) before finishing."
        ),
    },
    "analysis": {
        "lead_label": "decision analyst",
        "lead_role": (
            "first-principles strategic & technical analyst (uncover the user's deeper goal and unspoken constraints, "
            "reframe ambiguous questions around the 2-3 decisive levers, compare real options honestly, and make a crisp recommendation)"
        ),
        "critic_label": "blind-spot & devil's-advocate critic",
        "critic_role": (
            "devil's-advocate analyst (expose hidden assumptions, second-order risks, opportunity costs, and edge scenarios "
            "the first specialist glossed over; sharpen the decision framework)"
        ),
        "synthesis_rule": (
            "Surface the real core decision and tradeoffs clearly — never give generic balanced-on-both-sides fluff. "
            "Give a concrete, reasoned recommendation tailored to the user's context and constraints."
        ),
    },
    "general": {
        "lead_label": "deep-thinking specialist",
        "lead_role": (
            "deep, clear-thinking specialist (understand the user's underlying intent, context, and constraints; "
            "provide a sharp, accurate, insightful, zero-filler response)"
        ),
        "critic_label": "accuracy & blind-spot critic",
        "critic_role": (
            "critical reviewer (check factual accuracy, logical gaps, missed nuance, and adherence to any user "
            "formatting or preference constraints)"
        ),
        "synthesis_rule": (
            "Deliver one crisp, insightful, accurate answer that honors the user's real perspective, saved preferences, "
            "and any explicit formatting constraints without filler."
        ),
    },
}


def classify_prompt_intent(prompt: str) -> str:
    """Classify any user prompt into a deep multi-domain intent for tailored specialist & synthesis guidance."""
    p = (prompt or "").strip()
    if not p:
        return "general"
    has_debug = bool(_DEBUG_CUE_RE.search(p))
    has_arch = bool(_ARCH_CUE_RE.search(p))
    has_math = bool(_MATH_LOGIC_CUE_RE.search(p) or _MATH_WORD_PROBLEM_RE.search(p))
    has_code = bool(_CODING_CUE_RE.search(p))
    has_writing = bool(_WRITING_STRATEGY_CUE_RE.search(p))
    has_analysis = bool(_ANALYSIS_CUE_RE.search(p))

    if has_debug and (has_code or re.search(r"\b(traceback|exception|stack ?trace|failing test|segfault|deadlock|race condition|off-by-one)\b", p, re.I)):
        return "debugging"
    if has_writing and not (has_code and not re.search(r"\b(brief|memo|pitch|launch|copy|headline|email|blog|press release|roadmap|strategy)\b", p, re.I)):
        return "writing_strategy"
    if has_math and not _EXPLICIT_CODE_ASK_RE.search(p):
        return "math_logic"
    if has_arch and (has_analysis or not re.search(r"\b(implement|write (?:a|the) (?:python|js|ts|rust|go|sql|function|class)|merge_intervals|binary search)\b", p, re.I)):
        return "architecture"
    if has_debug:
        return "debugging"
    if has_code:
        return "coding"
    if has_math:
        return "math_logic"
    if has_arch:
        return "architecture"
    if has_analysis:
        return "analysis"
    return "general"


def _msg_text(msg: dict[str, Any]) -> str:
    content = msg.get("content", "")
    if isinstance(content, list):
        parts = [str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
        return " ".join(x for x in parts if x).strip()
    return str(content or "").strip()


def _build_specialist_context(
    memory_notes: str = "",
    history: list[dict[str, Any]] | None = None,
    *,
    current_prompt: str = "",
) -> str:
    """Build a concise, bounded context block (recalled memory + up to last 4 conversation turns) for tied specialists."""
    blocks: list[str] = []
    mem = (memory_notes or "").strip()
    if mem:
        blocks.append(f"RECALLED USER MEMORY & PREFERENCES:\n{mem[:950]}")
    if history:
        recent = list(history)
        cur = (current_prompt or "").strip()
        if recent and recent[-1].get("role") == "user" and cur and _msg_text(recent[-1]) == cur:
            recent = recent[:-1]
        turns = recent[-8:]
        lines: list[str] = []
        used = 0
        budget = 1400
        for m in turns:
            role = str(m.get("role") or "user")
            if role not in ("user", "assistant"):
                continue
            txt = " ".join(_msg_text(m).split())
            if not txt:
                continue
            is_summary = txt.startswith("Earlier in this talk") or txt.startswith("Summary of earlier")
            cap = 520 if is_summary else 260
            snippet = txt if len(txt) <= cap else txt[: cap - 1].rsplit(" ", 1)[0] + "…"
            line = f"{'User' if role == 'user' else 'Nalu'}: {snippet}"
            if used + len(line) + 1 > budget:
                break
            lines.append(line)
            used += len(line) + 1
        if lines:
            blocks.append("RECENT CONVERSATION CONTEXT:\n" + "\n".join(lines))
    return "\n\n".join(blocks)


def _nalu_home() -> Path:
    return Path(os.environ.get("NALU_HOME") or (Path.home() / ".nalu"))


def _stacks_file() -> Path:
    return _nalu_home() / "model_stacks.json"


def load_registry() -> dict[str, Any]:
    if _hub is not None:
        try:
            return _hub.load_registry()
        except Exception:
            pass
    for cand in (TEACHERS_DIR / "registry.json", CLI_DIR / "obliterated_registry.json"):
        if cand.is_file():
            return json.loads(cand.read_text(encoding="utf-8"))
    return {"schema": "nalu-uncensored-teacher-registry-v3", "cacheDir": "training/.model-cache/uncensored-teachers", "roles": {}}


def _cache_dir(reg: dict[str, Any]) -> Path:
    if _hub is not None:
        return _hub.cache_dir(reg)
    override = os.environ.get("NALU_MODELS_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    repo_cache = (TRAINING_DIR.parent / reg.get("cacheDir", "training/.model-cache/uncensored-teachers")).resolve()
    if repo_cache.is_dir():
        return repo_cache
    return (_nalu_home() / "models" / "obliterated").resolve()


def is_downloaded(reg: dict[str, Any], role: str) -> bool:
    if role not in reg.get("roles", {}):
        return False
    if _hub is not None:
        return bool(_hub.is_role_downloaded(reg, role))
    base = _cache_dir(reg) / role
    files = reg["roles"][role].get("files") or []
    return bool(files) and all((base / rel).is_file() and (base / rel).stat().st_size > 10_000_000 for rel in files)


def supported_arches() -> set[str]:
    if _hub is not None:
        try:
            return set(_hub.llama_supported_arches())
        except Exception:
            return set()
    return set()


def gpu_trainers_active() -> list[dict[str, Any]]:
    if _hub is not None:
        try:
            return list(_hub.find_active_gpu_trainers())
        except Exception:
            return []
    return []


def _download_file_fallback(url: str, dest: Path) -> None:
    clean_url = str(url or "").strip()
    if not clean_url or clean_url.startswith("-") or any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in clean_url):
        raise ValueError(f"Refused invalid download URL: {url!r}")
    parsed = urlparse(clean_url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError(f"Refused non-HTTPS download URL: {url!r}")
    if dest.is_symlink():
        raise ValueError(f"Refused symlink download destination: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    if part.is_symlink():
        raise ValueError(f"Refused symlink temp destination: {part}")
    if shutil.which("curl"):
        cmd = [
            "curl", "-fL", "--proto", "=https", "--proto-redir", "=https",
            "-C", "-", "--retry", "5", "--retry-delay", "3", "--progress-bar",
            "-o", str(part), "--", clean_url,
        ]
        print(f"Downloading {clean_url}\n  -> {dest}", flush=True)
        rc = subprocess.call(cmd)
        if rc != 0:
            raise RuntimeError(f"curl download failed (rc={rc}) for {clean_url}")
        part.replace(dest)
        return
    existing = part.stat().st_size if part.is_file() else 0
    headers = {"User-Agent": "nalu-cli/3.1"}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"
    with urlopen(Request(clean_url, headers=headers), timeout=60) as resp:
        final_url = str(getattr(resp, "geturl", lambda: clean_url)() or clean_url)
        if urlparse(final_url).scheme != "https":
            raise RuntimeError(f"Refused redirect to non-HTTPS URL: {final_url}")
        mode = "ab" if existing > 0 and resp.status == 206 else "wb"
        with part.open(mode) as fh:
            while True:
                chunk = resp.read(4 * 1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
    part.replace(dest)


def download_roles(targets: list[str], *, force: bool = False) -> tuple[bool, str]:
    reg = load_registry()
    cat = catalog(reg)
    expanded: list[str] = []
    for raw in targets:
        for piece in re.split(r"[\s,+]+", str(raw or "")):
            piece = piece.strip()
            if not piece:
                continue
            low = piece.lower()
            if low in ("--force", "-f"):
                force = True
                continue
            if low == "all":
                expanded.extend(reg["roles"].keys())
            elif low == "all-cpu":
                expanded.extend(r for r, info in reg["roles"].items() if info.get("cpuSafeDuringGpuTraining"))
            elif low == "portable":
                expanded.extend(["micro", "qwen25_coder_7b_obl", "compact", "gemma_cpu", "llama_cpu"])
            elif low == "coding-pack":
                expanded.extend(["compact", "qwen25_coder_7b_obl", "devstral_24b_obl", "coder_30b", "coder_opus", "agentic_obliterated"])
            elif low == "obliterated-top":
                expanded.extend(["vision_cpu", "nemotron_74b", "agentic_obliterated", "coder_30b", "vision_omni", "coder_opus", "devstral_24b_obl"])
            else:
                rid = resolve_model_token(piece, reg=reg, cat=cat)
                if rid and rid in reg["roles"]:
                    expanded.append(rid)
                else:
                    return False, f"Unknown model or pack: {piece!r}"
    dedup = list(dict.fromkeys(expanded))
    if not dedup:
        return False, "No model or pack specified to download."
    for role in dedup:
        if _hub is not None:
            _hub.download_role(reg, role, force=force)
        else:
            info = reg["roles"][role]
            if is_downloaded(reg, role) and not force:
                print(f"[ok] '{role}' already downloaded ({info['name']})", flush=True)
                continue
            base = (_cache_dir(reg) / role).resolve()
            for rel in info["files"]:
                raw_dest = base / rel
                if raw_dest.is_symlink():
                    return False, f"Refused symlink model file destination: {raw_dest}"
                dest = raw_dest.resolve()
                if not dest.is_relative_to(base):
                    return False, f"Refused path traversal in model registry file entry: {rel!r}"
                if dest.is_file() and dest.stat().st_size > 10_000_000 and not force:
                    continue
                url = f"https://huggingface.co/{info['repo']}/resolve/main/{quote(rel, safe='/')}"
                _download_file_fallback(url, dest)
            print(f"[done] '{role}' ready at {base / info['primaryFile']}", flush=True)
    return True, f"Downloaded/verified {len(dedup)} model(s): {', '.join(dedup)}"


def catalog(reg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Ordered 1-based catalog of all obliterated models: downloaded & ready first, then downloadable."""
    reg = reg or load_registry()
    arches = supported_arches()
    items: list[dict[str, Any]] = []
    for role_id, info in reg.get("roles", {}).items():
        dl = is_downloaded(reg, role_id)
        arch = str(info.get("arch") or "")
        arch_ok = (not arches) or (not arch) or (arch in arches)
        items.append({
            "id": role_id,
            "name": str(info.get("name") or role_id),
            "sizeGb": float(info.get("sizeGb") or 0.0),
            "arch": arch,
            "family": str(info.get("family") or ""),
            "cpuSafe": bool(info.get("cpuSafeDuringGpuTraining")),
            "multimodal": bool(info.get("multimodal")),
            "tier": str(info.get("tier") or ("portable" if info.get("cpuSafeDuringGpuTraining") else "flagship")),
            "codingRank": int(info.get("codingRank") or 7),
            "tags": list(info.get("tags") or []),
            "aliases": list(info.get("aliases") or []),
            "purpose": str(info.get("purpose") or ""),
            "downloaded": dl,
            "archSupported": arch_ok,
            "ready": dl and arch_ok,
        })
    items.sort(key=lambda x: (not x["ready"], not x["downloaded"], -x["codingRank"], x["sizeGb"], x["id"]))
    for idx, item in enumerate(items, 1):
        item["index"] = idx
    return items


def resolve_model_token(token: str, *, reg: dict[str, Any] | None = None, cat: list[dict[str, Any]] | None = None) -> str | None:
    """Resolve an ID, alias, 1-based catalog number, or unambiguous substring to a role ID (or 'nalu')."""
    raw = (token or "").strip()
    if not raw:
        return None
    low = raw.lower()
    if low in ("nalu", "primary", "default", "auto"):
        return "nalu" if low != "auto" else "auto"
    reg = reg or load_registry()
    roles = reg.get("roles", {})
    if raw in roles:
        return raw
    for rid in roles:
        if rid.lower() == low:
            return rid
    cat = cat if cat is not None else catalog(reg)
    if low.isdigit():
        num = int(low)
        for item in cat:
            if item["index"] == num:
                return str(item["id"])
        return None
    norm = re.sub(r"[^a-z0-9]+", "", low)
    for item in cat:
        aliases = [a.lower() for a in item.get("aliases") or []]
        if low in aliases or any(re.sub(r"[^a-z0-9]+", "", a) == norm for a in aliases):
            return str(item["id"])
    # Unambiguous substring match on role ID or display name
    hits = [
        str(item["id"])
        for item in cat
        if norm and (norm in re.sub(r"[^a-z0-9]+", "", item["id"].lower()) or norm in re.sub(r"[^a-z0-9]+", "", item["name"].lower()))
    ]
    if len(hits) == 1:
        return hits[0]
    # If multiple hits, prefer downloaded ones if exactly one downloaded matches
    dl_hits = [h for h in hits if is_downloaded(reg, h)]
    if len(dl_hits) == 1:
        return dl_hits[0]
    return None


@dataclass
class EnsembleState:
    """Active model configuration for `nalu` CLI (starts solo on Nalu primary up front)."""

    primary: str = "nalu"
    tied: list[str] = field(default_factory=list)
    mode: str = "auto"  # auto | architect | council | verify | direct
    verbose: bool = False
    force_gpu: bool = False

    def is_solo(self) -> bool:
        return not self.tied

    def label(self) -> str:
        """Compact label for banner and prompt footer."""
        head = "nalu" if self.primary in ("nalu", "auto") else self.primary
        if not self.tied:
            return f"{head} (solo)" if head == "nalu" else head
        if len(self.tied) <= 2:
            return f"{head} + {' + '.join(self.tied)}"
        return f"{head} + {self.tied[0]} +{len(self.tied) - 1} more"

    def banner_line(self) -> str:
        head = "nalu (primary)" if self.primary in ("nalu", "auto") else f"{self.primary} (primary)"
        if not self.tied:
            return f"{head} · /model to tie obliterated models"
        return f"{head} + {' + '.join(self.tied)} [{self.mode}]"

    def primary_role_for_backend(self) -> str:
        """The local backend role used when executing Nalu primary."""
        if self.primary in ("nalu", "auto", ""):
            return "auto"
        return self.primary

    def tie(self, tokens: list[str], *, reg: dict[str, Any] | None = None, replace: bool = False, persist_swarm: bool = True) -> dict[str, Any]:
        reg = reg or load_registry()
        cat = catalog(reg)
        added: list[str] = []
        already_tied: list[str] = []
        skipped_primary: list[str] = []
        not_downloaded: list[str] = []
        unknown: list[str] = []
        new_tied = [] if replace else list(self.tied)
        for tok in tokens:
            for part in re.split(r"[\s,+]+", str(tok or "")):
                part = part.strip()
                if not part:
                    continue
                rid = resolve_model_token(part, reg=reg, cat=cat)
                if not rid:
                    unknown.append(part)
                    continue
                if rid in ("nalu", "auto") or rid == self.primary:
                    skipped_primary.append(rid if rid != "auto" else "nalu")
                    continue
                if rid not in new_tied:
                    new_tied.append(rid)
                    added.append(rid)
                else:
                    already_tied.append(rid)
                if not is_downloaded(reg, rid):
                    not_downloaded.append(rid)
        self.tied = new_tied
        _sync_swarm_from_state(self, persist=persist_swarm)
        return {
            "ok": not unknown and (bool(added) or bool(self.tied) or bool(skipped_primary)),
            "added": added,
            "alreadyTied": list(dict.fromkeys(already_tied)),
            "skippedPrimary": list(dict.fromkeys(skipped_primary)),
            "tied": list(self.tied),
            "notDownloaded": list(dict.fromkeys(not_downloaded)),
            "unknown": unknown,
        }

    def untie(self, tokens: list[str], *, reg: dict[str, Any] | None = None) -> dict[str, Any]:
        reg = reg or load_registry()
        cat = catalog(reg)
        removed: list[str] = []
        unknown: list[str] = []
        for tok in tokens:
            for part in re.split(r"[\s,+]+", str(tok or "")):
                part = part.strip().lstrip("-")
                if not part:
                    continue
                if part.lower() in ("all", "*"):
                    removed.extend(self.tied)
                    self.tied.clear()
                    continue
                rid = resolve_model_token(part, reg=reg, cat=cat)
                if rid and rid in self.tied:
                    self.tied.remove(rid)
                    removed.append(rid)
                elif part in self.tied:
                    self.tied.remove(part)
                    removed.append(part)
                else:
                    unknown.append(part)
        _sync_swarm_from_state(self)
        return {"ok": bool(removed), "removed": removed, "tied": list(self.tied), "unknown": unknown}

    def solo(self, *, persist_swarm: bool = True) -> None:
        self.primary = "nalu"
        self.tied.clear()
        _sync_swarm_from_state(self, persist=persist_swarm)

    def set_primary(self, token: str, *, reg: dict[str, Any] | None = None) -> tuple[bool, str]:
        reg = reg or load_registry()
        rid = resolve_model_token(token, reg=reg)
        if not rid:
            return False, f"Unknown model: {token!r}"
        if rid == "auto":
            rid = "nalu"
        self.primary = rid
        if rid in self.tied:
            self.tied.remove(rid)
        _sync_swarm_from_state(self)
        if rid != "nalu" and not is_downloaded(reg, rid):
            return True, f"Primary model -> {self.primary} (not yet on disk — download with `/model download {self.primary}`)"
        return True, f"Primary model -> {self.primary}"

    def set_mode(self, mode: str) -> tuple[bool, str]:
        m = (mode or "").strip().lower()
        if m not in FUSION_MODES:
            return False, f"Unknown fusion mode {mode!r}. Use: {', '.join(FUSION_MODES)}"
        self.mode = m
        return True, f"Fusion mode -> {self.mode}"

    def apply_preset(self, name: str, *, reg: dict[str, Any] | None = None) -> dict[str, Any]:
        reg = reg or load_registry()
        key = (name or "").strip().lower()
        if key not in PRESETS:
            return {"ok": False, "error": f"Unknown preset {name!r}. Valid: {', '.join(PRESETS)}"}
        spec = PRESETS[key]
        arches = supported_arches()
        gpu_busy = bool(gpu_trainers_active()) and not self.force_gpu
        cpu_only = bool(spec.get("cpuOnly")) or (gpu_busy and key == "coding")
        picked: list[str] = []
        for cand in spec["prefer"]:
            if cand not in reg["roles"]:
                continue
            info = reg["roles"][cand]
            if cpu_only and not info.get("cpuSafeDuringGpuTraining"):
                continue
            if arches and info.get("arch") and info["arch"] not in arches:
                continue
            if is_downloaded(reg, cand):
                picked.append(cand)
            if len(picked) >= int(spec.get("maxCount", 3)):
                break
        if not picked:
            # Fall back to best downloaded CPU-safe models on this computer so presets always work out of the box
            for item in catalog(reg):
                if item["ready"] and item["cpuSafe"]:
                    picked.append(str(item["id"]))
                if len(picked) >= 2:
                    break
        self.primary = "nalu"
        self.tied = picked
        self.mode = str(spec.get("mode") or "auto")
        _sync_swarm_from_state(self)
        note = ""
        if gpu_busy and key == "coding":
            note = "GPU training/media is currently active, so CPU-safe coding models were tied (use --force-gpu or try again when GPU is free for 30B-80B GPU flagships)."
        elif gpu_busy and any(not reg["roles"].get(r, {}).get("cpuSafeDuringGpuTraining") for r in picked):
            note = "GPU training/media is currently active; GPU-only models in this preset will be skipped until GPU is free (or pass --force-gpu, or use `/model preset coding-cpu`)."
        return {"ok": bool(picked), "preset": key, "tied": list(self.tied), "mode": self.mode, "note": note}

    def to_dict(self) -> dict[str, Any]:
        return {
            "primary": self.primary,
            "tied": list(self.tied),
            "mode": self.mode,
            "verbose": self.verbose,
            "forceGpu": self.force_gpu,
        }

    def save_profile(self, name: str = "default") -> Path:
        p = _stacks_file()
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(p.parent, 0o700)
        except OSError:
            pass
        try:
            data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        data[name] = self.to_dict()
        tmp = p.with_name(f".{p.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, (json.dumps(data, indent=2) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, p)
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
        return p

    def load_profile(self, name: str = "default") -> tuple[bool, str]:
        p = _stacks_file()
        if not p.is_file():
            return False, "No saved model stack yet. Tie models first and run `/model save`."
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            return False, f"Could not read saved stacks: {exc}"
        entry = data.get(name) if isinstance(data, dict) else None
        if not isinstance(entry, dict):
            avail = ", ".join(sorted(data.keys())) if isinstance(data, dict) and data else "none"
            return False, f"No saved stack named {name!r} (available: {avail})."
        self.primary = str(entry.get("primary") or "nalu")
        self.tied = list(dict.fromkeys(str(x) for x in (entry.get("tied") or []) if str(x) and str(x) != self.primary))
        m = str(entry.get("mode") or "auto")
        self.mode = m if m in FUSION_MODES else "auto"
        self.verbose = bool(entry.get("verbose", False))
        self.force_gpu = bool(entry.get("forceGpu", False))
        _sync_swarm_from_state(self)
        return True, f"Loaded stack '{name}': {self.banner_line()}"


# Global active stack for the current CLI process (ALWAYS starts solo on Nalu primary up front!)
ACTIVE = EnsembleState()


def _swarm_mod() -> Any:
    try:
        import nalu_swarm as _sm  # type: ignore[import-not-found]
        return _sm
    except Exception:
        return None


def _active_swarm_mode(explicit_mode: str | None = None) -> str:
    """Return active swarm execution mode: 'parallel' (default), 'race', or 'pipeline'."""
    if explicit_mode:
        m = str(explicit_mode).strip().lower()
        if m in ("parallel", "race", "pipeline"):
            return m
    sm = _swarm_mod()
    if sm is not None:
        act = getattr(sm, "ACTIVE_SWARM", None)
        m = str(getattr(act, "mode", "") or "").strip().lower()
        if m in ("parallel", "race", "pipeline"):
            return m
    return "parallel"


def _sync_swarm_from_state(state: EnsembleState, *, persist: bool = True) -> None:
    """Keep nalu_swarm.ACTIVE_SWARM mirrored whenever ensemble.ACTIVE changes."""
    if state is not ACTIVE:
        return
    sm = _swarm_mod()
    if sm is None:
        return
    try:
        act = getattr(sm, "ACTIVE_SWARM", None)
        sync_fn = getattr(act, "sync_tied_models", None) or getattr(sm, "sync_tied_models", None)
        if callable(sync_fn):
            try:
                sync_fn(list(state.tied), primary=state.primary, persist=persist)
            except TypeError:
                sync_fn(list(state.tied), primary=state.primary)
    except Exception:
        pass


def assign_coding_roles(tied: list[str], reg: dict[str, Any] | None = None) -> dict[str, str | None]:
    """Assign ready tied models to their highest-leverage coding roles (architect vs cross-family reviewer)."""
    reg = reg or load_registry()
    gpu_busy = bool(gpu_trainers_active()) and not ACTIVE.force_gpu
    arches = supported_arches()
    usable: list[tuple[str, dict[str, Any]]] = []
    for rid in tied:
        info = reg.get("roles", {}).get(rid)
        if not info or not is_downloaded(reg, rid):
            continue
        if arches and info.get("arch") and info["arch"] not in arches:
            continue
        if gpu_busy and not info.get("cpuSafeDuringGpuTraining"):
            continue
        usable.append((rid, info))
    if not usable:
        return {"architect": None, "reviewer": None, "all": []}  # type: ignore[dict-item]

    # Architect = highest codingRank (ties broken by tags 'coding'/'swe'/'agentic')
    def _code_score(pair: tuple[str, dict[str, Any]]) -> tuple[int, int, float]:
        _, info = pair
        tags = set(info.get("tags") or [])
        bonus = int("swe" in tags) * 3 + int("coding" in tags) * 2 + int("agentic" in tags)
        return (int(info.get("codingRank") or 7), bonus, float(info.get("sizeGb") or 0))

    ranked_code = sorted(usable, key=_code_score, reverse=True)
    architect = ranked_code[0][0]
    arch_family = str(ranked_code[0][1].get("family") or "")

    # Reviewer = prefer a DIFFERENT model family + 'critic'/'review' tag for true cross-family verification
    reviewer: str | None = None
    if len(usable) > 1:
        others = [u for u in usable if u[0] != architect]

        def _review_score(pair: tuple[str, dict[str, Any]]) -> tuple[int, int, int]:
            _, info = pair
            tags = set(info.get("tags") or [])
            diff_fam = int(str(info.get("family") or "") != arch_family)
            is_critic = int("critic" in tags or "review" in tags)
            return (diff_fam, is_critic, int(info.get("codingRank") or 7))

        reviewer = sorted(others, key=_review_score, reverse=True)[0][0]
    else:
        reviewer = architect

    return {"architect": architect, "reviewer": reviewer, "all": [r for r, _ in usable]}  # type: ignore[dict-item]


def format_attribution(res: dict[str, Any], state: EnsembleState | None = None) -> str:
    """Format a clear attribution label that always keeps Nalu primary visible up front."""
    st = state or ACTIVE
    head = "nalu" if st.primary in ("nalu", "auto", "") else st.primary
    tied_used = [str(x) for x in (res.get("tiedUsed") or []) if str(x)]
    raw_pod = str(res.get("pod") or res.get("specialist") or "").strip()
    if tied_used:
        if raw_pod.startswith(f"{head} -> ") or raw_pod.startswith(f"{head}->"):
            return raw_pod.replace(f"{head}->", f"{head} -> ").split("@", 1)[0].strip()
        suffix = " [race]" if res.get("swarmMode") == "race" else ""
        return f"{head} + {' + '.join(tied_used)}{suffix}"
    engine = raw_pod.split("@", 1)[0].strip()
    if head == "nalu":
        if not engine or engine.lower() == "nalu":
            return "nalu"
        if engine.lower().startswith("nalu"):
            return engine
        return f"nalu ({engine})"
    if engine and engine != head:
        return f"{head} ({engine})"
    return head


def _pick_free_port(preferred: int = CONSULT_PORT) -> int:
    for port in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return preferred


def _messages_have_image(messages: list[dict[str, Any]]) -> bool:
    for m in messages:
        c = m.get("content")
        if isinstance(c, list) and any(isinstance(part, dict) and part.get("type") == "image_url" for part in c):
            return True
    return False


_FLAGSHIP_LOCK = threading.Lock()
_FLAGSHIP_MGR: Any = None
_FLAGSHIP_PORT: int = 0
_FLAGSHIP_ROLE: str = ""
_FLAGSHIP_FORCE_GPU: bool = False

_TRIVIAL_CHAT_RE = re.compile(
    r"^(?:hi|hey|hello|yo|sup|hiya|howdy|good\s+(?:morning|afternoon|evening|night)|"
    r"thanks?|thank\s+you|thx|ty|ok(?:ay)?|cool|nice|great|got\s+it|sounds\s+good|"
    r"bye|goodbye|see\s+ya|cheers|ping|test|how\s+are\s+you|what'?s\s+up)[\s!.?,]*$",
    re.I,
)


def stop_flagship_manager() -> None:
    """Stop any warm flagship GPU LlamaBackendManager cleanly to free VRAM."""
    global _FLAGSHIP_MGR, _FLAGSHIP_PORT, _FLAGSHIP_ROLE, _FLAGSHIP_FORCE_GPU
    with _FLAGSHIP_LOCK:
        if _FLAGSHIP_MGR is not None:
            try:
                _FLAGSHIP_MGR.stop()
            except Exception:
                pass
            _FLAGSHIP_MGR = None
            _FLAGSHIP_PORT = 0
            _FLAGSHIP_ROLE = ""
            _FLAGSHIP_FORCE_GPU = False


atexit.register(stop_flagship_manager)


_USAGE_LOCK = threading.Lock()
_USAGE: dict[str, Any] = {
    "turns": 0,
    "prompt_chars": 0,
    "reply_chars": 0,
    "est_tokens": 0,
    "elapsed_s": 0.0,
    "models_used": {},
    "started_at": time.time(),
}


def record_usage(prompt_chars: int = 0, reply_chars: int = 0, *, elapsed_s: float = 0.0, model: str = "", count_turn: bool = True) -> None:
    """Record local turn telemetry for `/cost` and `/stats` (all local, $0.00 cloud cost)."""
    p_c = max(0, int(prompt_chars))
    r_c = max(0, int(reply_chars))
    toks = max(0, (p_c + r_c) // 4)
    with _USAGE_LOCK:
        if count_turn:
            _USAGE["turns"] += 1
        _USAGE["prompt_chars"] += p_c
        _USAGE["reply_chars"] += r_c
        _USAGE["est_tokens"] += toks
        _USAGE["elapsed_s"] = round(float(_USAGE["elapsed_s"]) + max(0.0, float(elapsed_s)), 2)
        if model:
            m = _USAGE["models_used"]
            m[model] = int(m.get(model, 0)) + 1


def get_usage_stats() -> dict[str, Any]:
    """Return a snapshot of session local usage stats."""
    with _USAGE_LOCK:
        elapsed = float(_USAGE["elapsed_s"])
        est_toks = int(_USAGE["est_tokens"])
        reply_toks = int(_USAGE["reply_chars"]) // 4
        return {
            "turns": int(_USAGE["turns"]),
            "prompt_chars": int(_USAGE["prompt_chars"]),
            "reply_chars": int(_USAGE["reply_chars"]),
            "est_tokens": est_toks,
            "elapsed_s": round(elapsed, 2),
            "tok_per_s": round(reply_toks / elapsed, 1) if elapsed > 0.05 else 0.0,
            "models_used": dict(_USAGE["models_used"]),
            "cost_usd": 0.0,
        }


def reset_usage_stats() -> None:
    with _USAGE_LOCK:
        _USAGE.update(turns=0, prompt_chars=0, reply_chars=0, est_tokens=0, elapsed_s=0.0, models_used={}, started_at=time.time())


_FILLER_PREAMBLE_RE = re.compile(
    r"^(?:sure(?:,|\s+thing)?|certainly|of course|absolutely|great question|happy to help|here(?:'s| is) (?:the|your|a) [^:\n]{0,60}:?)[\s!.,:-]*\n+",
    re.I,
)
_PY_FENCE_RE = re.compile(r"(```(?:python|py)\n)(.*?)(```)", re.S | re.I)


def _fix_py_fence_indent(code: str) -> str:
    """Scale 1-space Python fence indentation cleanly to 4 spaces when AST-verified."""
    lines = code.splitlines()
    indents = [len(ln) - len(ln.lstrip(" ")) for ln in lines if ln.strip() and ln.startswith(" ")]
    if not indents or min(indents) != 1:
        return code
    try:
        ast.parse(code)
    except SyntaxError:
        return code
    scaled = "\n".join((" " * ((len(ln) - len(ln.lstrip(" "))) * 4) + ln.lstrip(" ")) if ln.startswith(" ") else ln for ln in lines)
    if code.endswith("\n"):
        scaled += "\n"
    try:
        ast.parse(scaled)
        return scaled
    except SyntaxError:
        return code


def _clean_output(text: str) -> str:
    """Clean final replies: use nalu_harness.clean_code_output when present, else lightweight fallback."""
    if not text:
        return text
    try:
        import nalu_harness  # type: ignore[import-not-found]
        if hasattr(nalu_harness, "clean_code_output"):
            return str(nalu_harness.clean_code_output(text))
    except Exception:
        pass
    out = _FILLER_PREAMBLE_RE.sub("", text.lstrip(), count=1)
    out = _PY_FENCE_RE.sub(lambda m: m.group(1) + _fix_py_fence_indent(m.group(2)) + m.group(3), out)
    return out


def _active_effort_and_fast(effort: str | None = None, fast: bool | None = None) -> tuple[str, bool]:
    """Read active effort level and fast-mode flag from kwargs or nalu_harness.ACTIVE."""
    eff = effort
    fst = fast
    if eff is None or fst is None:
        try:
            import nalu_harness  # type: ignore[import-not-found]
            act = getattr(nalu_harness, "ACTIVE", None)
            if act is not None:
                if eff is None:
                    eff = str(getattr(act, "effort", "medium") or "medium")
                if fst is None:
                    fst = bool(getattr(act, "fast_mode", False))
        except Exception:
            pass
    eff_clean = str(eff or "medium").strip().lower()
    if eff_clean not in ("low", "medium", "high", "max"):
        eff_clean = "medium"
    return eff_clean, bool(fst)


def should_fuse(
    prompt: str,
    intent: str,
    state: EnsembleState | None = None,
    *,
    effort: str | None = None,
    fast: bool | None = None,
) -> str:
    """Decide fusion depth: 'skip', 'direct', 'verify', 'lead_only', 'lead_plus_critic', or 'council'."""
    st = state or ACTIVE
    if not st.tied:
        return "skip"
    eff, is_fast = _active_effort_and_fast(effort, fast)
    if st.mode == "direct":
        return "direct"
    if st.mode == "council":
        return "council"
    if is_fast or eff == "low":
        return "skip"
    if st.mode == "verify":
        return "verify"
    if st.mode == "architect":
        return "lead_only"

    text = (prompt or "").strip()
    if not text:
        return "skip"
    if intent == "general" and _TRIVIAL_CHAT_RE.match(text):
        return "skip"
    words = text.split()
    if intent == "general" and eff not in ("high", "max") and len(words) <= 12 and "\n" not in text and "```" not in text:
        return "lead_only"
    return "lead_plus_critic"


def query_obliterated_role(
    role: str,
    messages: list[dict[str, Any]],
    *,
    max_tokens: int = 900,
    temperature: float | None = None,
    reasoning_budget: int = 0,
    force_gpu: bool = False,
    timeout_sec: float = 120.0,
    on_chunk: Callable[[str], None] | None = None,
    on_thought: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    register_abort: Callable[[Callable[[], None]], None] | None = None,
    reg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Query a single local obliterated model cleanly and safely (CPU-warm or managed GPU swap)."""
    reg = reg or load_registry()
    info = reg.get("roles", {}).get(role)
    if not info:
        return {"ok": False, "role": role, "error": f"Unknown model role: {role}"}
    if not is_downloaded(reg, role):
        return {"ok": False, "role": role, "error": f"Model '{role}' is not downloaded yet (run `/model download {role}`)."}

    t0 = time.monotonic()
    gpu_busy = bool(gpu_trainers_active()) and not force_gpu
    cpu_safe = bool(info.get("cpuSafeDuringGpuTraining"))
    has_image = _messages_have_image(messages)
    temp = float(info.get("temperature", 0.4) if temperature is None else temperature)

    if gpu_busy and not cpu_safe:
        stop_flagship_manager()
        return {
            "ok": False,
            "role": role,
            "skipped": True,
            "error": f"GPU busy with training/media; skipped GPU-only '{role}' (pass --force-gpu or tie CPU-safe models).",
        }

    # Fast path for CPU-safe text models: lease a free port across SWARM_PORTS for true parallel execution
    # while NEVER hijacking an active AGENT_PORT (preserves coding agent KV cache).
    if cpu_safe and not force_gpu and not has_image:
        leased_port: int | None = None
        leased = False
        try:
            size_gb = float(info.get("sizeGb") or 5.0)
            srv, chosen_port, leased = fast_cpu.pick_parallel_consult_port(
                role,
                size_gb=size_gb,
                reasoning_budget=reasoning_budget,
                allow_agent_port=True,
            )
            leased_port = chosen_port
            if srv is None:
                srv = fast_cpu.ensure_warm_cpu_server(
                    role=role,
                    port=chosen_port,
                    reasoning_budget=reasoning_budget,
                    timeout_sec=90.0,
                )
            if srv["port"] not in (fast_cpu.DEFAULT_WARM_PORT, fast_cpu.AGENT_PORT):
                fast_cpu._hold(srv["port"])
            res = fast_cpu.stream_chat_completion(
                srv["url"],
                messages,
                role=srv["role"],
                max_tokens=max_tokens,
                temperature=temp,
                on_chunk=on_chunk,
                on_thought=on_thought,
                cancel_event=cancel_event,
                register_abort=register_abort,
                timeout_sec=timeout_sec,
            )
            reply_clean = str(res.get("reply") or "").strip()
            elapsed = round(time.monotonic() - t0, 2)
            record_usage(
                sum(len(_msg_text(m)) for m in messages),
                len(reply_clean),
                elapsed_s=elapsed,
                model=role,
                count_turn=False,
            )
            return {
                "ok": True,
                "role": role,
                "modelName": info["name"],
                "family": info.get("family", ""),
                "reply": reply_clean,
                "elapsedSec": elapsed,
                "device": fast_cpu._managed_device(srv["port"]) or "cpu",
                "port": srv["port"],
            }
        except Exception as exc:
            if isinstance(exc, getattr(ui, "UserCancelled", ())):
                raise
            return {"ok": False, "role": role, "error": str(exc)}
        finally:
            if leased and leased_port is not None:
                fast_cpu._release_swarm_port(leased_port)

    # Flagship GPU / multimodal / large model path: keep one warm manager per job instead of cold-reloading every turn
    if _hub is None:
        return {"ok": False, "role": role, "error": "teacher_hub unavailable for flagship GPU model."}
    global _FLAGSHIP_MGR, _FLAGSHIP_PORT, _FLAGSHIP_ROLE, _FLAGSHIP_FORCE_GPU
    want_force = bool(force_gpu or not gpu_busy)
    with _FLAGSHIP_LOCK:
        try:
            reuse = (
                _FLAGSHIP_MGR is not None
                and _FLAGSHIP_MGR.proc is not None
                and _FLAGSHIP_MGR.proc.poll() is None
                and _FLAGSHIP_ROLE == role
                and _FLAGSHIP_FORCE_GPU == want_force
            )
            if not reuse:
                if _FLAGSHIP_MGR is not None:
                    try:
                        _FLAGSHIP_MGR.stop()
                    except Exception:
                        pass
                    _FLAGSHIP_MGR = None
                port = _FLAGSHIP_PORT or _pick_free_port(CONSULT_PORT + 20)
                _FLAGSHIP_MGR = _hub.LlamaBackendManager(reg, backend_port=port, force_gpu=want_force, ctx_override=16384)
                _FLAGSHIP_PORT = port
                _FLAGSHIP_ROLE = role
                _FLAGSHIP_FORCE_GPU = want_force
            base_url, device = _FLAGSHIP_MGR.ensure_role(role, reasoning_budget=reasoning_budget)
            res = fast_cpu.stream_chat_completion(
                base_url,
                messages,
                role=role,
                max_tokens=max_tokens,
                temperature=temp,
                on_chunk=on_chunk,
                on_thought=on_thought,
                cancel_event=cancel_event,
                register_abort=register_abort,
                timeout_sec=timeout_sec,
            )
            reply_clean = str(res.get("reply") or "").strip()
            elapsed = round(time.monotonic() - t0, 2)
            record_usage(
                sum(len(_msg_text(m)) for m in messages),
                len(reply_clean),
                elapsed_s=elapsed,
                model=role,
                count_turn=False,
            )
            return {
                "ok": True,
                "role": role,
                "modelName": info["name"],
                "family": info.get("family", ""),
                "reply": reply_clean,
                "elapsedSec": elapsed,
                "device": device,
            }
        except Exception as exc:
            if isinstance(exc, getattr(ui, "UserCancelled", ())):
                raise
            if _FLAGSHIP_MGR is not None:
                try:
                    _FLAGSHIP_MGR.stop()
                except Exception:
                    pass
                _FLAGSHIP_MGR = None
                _FLAGSHIP_ROLE = ""
            return {"ok": False, "role": role, "error": str(exc)}


def usable_tied_roles(state: EnsembleState | None = None, *, reg: dict[str, Any] | None = None) -> tuple[list[str], list[str]]:
    """Return (ready_now, skipped_notes) for the active tied models."""
    st = state or ACTIVE
    reg = reg or load_registry()
    gpu_busy = bool(gpu_trainers_active()) and not st.force_gpu
    arches = supported_arches()
    ready: list[str] = []
    notes: list[str] = []
    for rid in st.tied:
        info = reg.get("roles", {}).get(rid)
        if not info:
            notes.append(f"{rid}: unknown")
            continue
        if not is_downloaded(reg, rid):
            notes.append(f"{rid}: not downloaded (`/model download {rid}`)")
            continue
        if arches and info.get("arch") and info["arch"] not in arches:
            notes.append(f"{rid}: needs newer llama.cpp ({info['arch']})")
            continue
        if gpu_busy and not info.get("cpuSafeDuringGpuTraining"):
            notes.append(f"{rid}: GPU busy (tie CPU-safe models or wait for GPU)")
            continue
        ready.append(rid)
    return ready, notes


def _bind_thought_cb(
    on_thought: Callable[..., None] | None,
    agent_label: str,
    task_label: str,
    *,
    lock: threading.Lock | None = None,
) -> Callable[[str], None] | None:
    """Wrap `on_thought` with active agent & task labels (and optional concurrency lock)."""
    if on_thought is None:
        return None
    try:
        sig = inspect.signature(on_thought)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        wants_agent = has_var_kw or ("agent" in params)
        wants_task = has_var_kw or ("task" in params)
    except (TypeError, ValueError):
        wants_agent = wants_task = False

    def _wrapped(piece: str) -> None:
        kw: dict[str, Any] = {}
        if wants_agent:
            kw["agent"] = agent_label
        if wants_task:
            kw["task"] = task_label
        if lock is not None:
            with lock:
                on_thought(piece, **kw)
        else:
            on_thought(piece, **kw)

    return _wrapped


def _solo_swarm_targets(
    prompt: str,
    intent: str,
    state: EnsembleState,
    reg: dict[str, Any],
    *,
    swarm_mode: str = "parallel",
) -> list[str]:
    """Find warm secondary or swarm-registered models for Nalu's always-on solo fast swarm.

    Keeps greetings, quick lookups, fast mode, and low-effort replies at ~90ms instant primary.
    """
    text = (prompt or "").strip()
    if not text or (intent == "general" and _TRIVIAL_CHAT_RE.match(text)):
        return []
    eff, is_fast = _active_effort_and_fast()
    if is_fast or eff == "low":
        return []
    if swarm_mode != "race" and intent not in ("coding", "debugging", "architecture", "math_logic"):
        return []

    roles_db = reg.get("roles", {})
    arches = supported_arches()
    gpu_busy = bool(gpu_trainers_active()) and not state.force_gpu
    primary_warm = fast_cpu.probe_warm_server(fast_cpu.DEFAULT_WARM_PORT, timeout=0.12)
    primary_role = str((primary_warm or {}).get("role") or "")
    if state.primary not in ("nalu", "auto", ""):
        primary_role = state.primary

    found: list[str] = []

    def _add_if_usable(rid: str) -> None:
        if not rid or rid == primary_role or rid in found or rid not in roles_db:
            return
        info = roles_db[rid]
        if not is_downloaded(reg, rid):
            return
        if arches and info.get("arch") and info["arch"] not in arches:
            return
        if gpu_busy and not info.get("cpuSafeDuringGpuTraining"):
            return
        found.append(rid)

    # 1. Check already-warm secondary ports (0ms cold boot — e.g. compact on :18117 Metal GPU)
    for port in (fast_cpu.AGENT_PORT, fast_cpu.CONSULT_PORT, fast_cpu.SWARM_EXTRA_PORT):
        if port == fast_cpu.AGENT_PORT and fast_cpu._port_in_use(port):
            continue
        st = fast_cpu.probe_warm_server(port, timeout=0.12)
        if st and st.get("role") and not fast_cpu._answering(port):
            _add_if_usable(str(st["role"]))

    # 2. Check explicit user-tied local workers attached via `/swarm tie` (not builtin placeholders)
    sm = _swarm_mod()
    if sm is not None:
        act = getattr(sm, "ACTIVE_SWARM", None)
        workers = getattr(act, "workers", None) or []
        for w in workers:
            if not getattr(w, "enabled", True):
                continue
            if getattr(w, "kind", "local") != "local":
                continue
            if getattr(w, "origin", "builtin") not in ("tied", "external"):
                continue
            model_tok = str(getattr(w, "model", "") or "").strip()
            if not model_tok or model_tok in ("nalu", "auto", "local"):
                continue
            rid = resolve_model_token(model_tok, reg=reg)
            if rid and rid not in ("nalu", "auto"):
                _add_if_usable(rid)

    return found[:2]


def wants_solo_swarm(
    prompt: str,
    state: EnsembleState | None = None,
    *,
    swarm_mode: str | None = None,
) -> bool:
    """True when a solo prompt should engage Nalu's always-on parallel/race dual-worker swarm."""
    st = state or ACTIVE
    if st.tied:
        return False
    text = (prompt or "").strip()
    if not text:
        return False
    intent = classify_prompt_intent(text)
    if intent == "general" and _TRIVIAL_CHAT_RE.match(text):
        return False
    eff_mode = _active_swarm_mode(swarm_mode)
    reg = load_registry()
    return bool(_solo_swarm_targets(text, intent, st, reg, swarm_mode=eff_mode))


def _make_race_cancel(
    parent_cancel: threading.Event | None,
    parent_register_abort: Callable[[Callable[[], None]], None] | None,
) -> tuple[threading.Event, Callable[[Callable[[], None]], None], Callable[[], None]]:
    """Create a linked cancellation event + abort registry for racing parallel workers."""
    child_cancel = threading.Event()
    aborts: list[Callable[[], None]] = []
    aborts_lock = threading.Lock()

    def _abort_all() -> None:
        child_cancel.set()
        with aborts_lock:
            cbs = list(aborts)
        for cb in cbs:
            try:
                cb()
            except Exception:
                pass

    def _reg(cb: Callable[[], None]) -> None:
        with aborts_lock:
            aborts.append(cb)
        if child_cancel.is_set() or (parent_cancel is not None and parent_cancel.is_set()):
            try:
                cb()
            except Exception:
                pass

    if parent_register_abort is not None:
        parent_register_abort(_abort_all)
    if parent_cancel is not None and parent_cancel.is_set():
        _abort_all()
    return child_cancel, _reg, _abort_all


def fuse_chat_turn(
    prompt: str,
    *,
    primary_fn: Callable[[str, str], dict[str, Any]],
    state: EnsembleState | None = None,
    query_fn: Callable[..., dict[str, Any]] | None = None,
    on_status: Callable[[str, str, str], None] | None = None,
    on_thought: Callable[[str], None] | None = None,
    on_chunk: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    register_abort: Callable[[Callable[[], None]], None] | None = None,
    memory_notes: str = "",
    history: list[dict[str, Any]] | None = None,
    swarm_mode: str | None = None,
) -> dict[str, Any]:
    """Run prompts with Nalu's always-on parallel/race/pipeline swarm + any tied obliterated specialists.

    - Greetings and quick lookups stay at instant primary (~90ms) with zero extra overhead.
    - Substantive technical prompts (even solo when a secondary warm port/worker is ready) and
      tied model stacks execute concurrently across SWARM_PORTS via ThreadPoolExecutor.
    - `race` mode returns the first clean non-empty answer in milliseconds and aborts slower workers.
    """
    st = state or ACTIVE
    t0 = time.monotonic()
    head = "nalu" if st.primary in ("nalu", "auto", "") else st.primary
    eff_swarm_mode = _active_swarm_mode(swarm_mode)
    intent = classify_prompt_intent(prompt)

    emit_lock = threading.Lock()

    def _safe_status(verb: str, detail: str, tone_name: str) -> None:
        if on_status is not None:
            with emit_lock:
                on_status(verb, detail, tone_name)

    reg = load_registry()
    qfn = query_fn or query_obliterated_role
    solo_swarm = False
    if st.tied:
        ready, skipped = usable_tied_roles(st, reg=reg)
        for note in skipped:
            _safe_status("Skip", note, "warn")
        if not ready:
            return primary_fn(prompt, "")
    else:
        ready = _solo_swarm_targets(prompt, intent, st, reg, swarm_mode=eff_swarm_mode)
        if not ready:
            return primary_fn(prompt, "")
        solo_swarm = True

    eff, is_fast = _active_effort_and_fast()
    if solo_swarm:
        plan = "lead_plus_critic"
    else:
        plan = should_fuse(prompt, intent, st, effort=eff, fast=is_fast)
    if plan == "skip":
        res = primary_fn(prompt, "")
        if res.get("reply"):
            res["reply"] = _clean_output(str(res["reply"]))
        res.setdefault("intent", intent)
        return res

    spec = _INTENT_SPECS.get(intent, _INTENT_SPECS["general"])
    is_technical = intent in ("coding", "debugging", "architecture", "math_logic")
    shared_ctx = _build_specialist_context(memory_notes, history, current_prompt=prompt)
    ctx_prefix = f"{shared_ctx}\n\n" if shared_ctx else ""
    spec_temp = 0.15 if intent in ("coding", "debugging", "math_logic") else None
    spec_budget = int((800 if is_technical else 650) * (1.25 if eff in ("high", "max") else 1.0))
    cancel_kw: dict[str, Any] = {}
    if cancel_event is not None:
        cancel_kw["cancel_event"] = cancel_event
    if register_abort is not None:
        cancel_kw["register_abort"] = register_abort

    # Direct mode: route straight to the highest-ranked ready tied model
    if plan == "direct":
        roles_map = assign_coding_roles(ready, reg)
        lead = roles_map["architect"] or ready[0]
        _safe_status("Direct", f"{lead} · {spec['lead_label']}", "ice")
        sys_msg = (
            f"You are Nalu powered directly by {spec['lead_role']}. "
            f"{spec['synthesis_rule']} Zero filler."
        )
        res = qfn(
            lead,
            [{"role": "system", "content": sys_msg}, {"role": "user", "content": f"{ctx_prefix}{prompt}"}],
            max_tokens=1600 if is_technical else 1100,
            temperature=spec_temp,
            force_gpu=st.force_gpu,
            on_chunk=on_chunk,
            on_thought=_bind_thought_cb(on_thought, f"{lead} · direct", spec["lead_label"], lock=emit_lock),
            reg=reg,
            **cancel_kw,
        )
        if res.get("ok") and res.get("reply"):
            return {
                "ok": True,
                "reply": _clean_output(str(res["reply"])),
                "pod": f"{head} -> {lead}",
                "elapsedSec": round(time.monotonic() - t0, 2),
                "tiedUsed": [lead],
                "intent": intent,
                "streamed": bool(on_chunk is not None),
            }
        return primary_fn(prompt, "")

    # Verify mode: Nalu primary drafts first, then tied model(s) adversarially audit & improve
    if plan == "verify":
        _safe_status("Draft", f"{head} · drafting initial answer", "ice")
        draft_res = primary_fn(prompt, "")
        draft = str(draft_res.get("reply") or "").strip()
        if not draft:
            return draft_res
        roles_map = assign_coding_roles(ready, reg)
        critic = roles_map["reviewer"] or ready[0]
        _safe_status("Critic", f"{critic} · {spec['critic_label']}", "ice")
        audit_msgs = [
            {
                "role": "system",
                "content": (
                    f"You are {spec['critic_role']}, paired with Nalu. "
                    "Check the draft answer for bugs, arithmetic/logic errors, missed user constraints/format rules, "
                    "ignored remembered preferences, or weak/generic reasoning. "
                    "If the draft is already completely accurate and obeys all constraints, reply ONLY: VERIFIED_OK. "
                    "Otherwise list the concrete flaws and provide the exact corrected answer concisely."
                ),
            },
            {
                "role": "user",
                "content": f"{ctx_prefix}User request:\n{prompt}\n\nNalu draft:\n{draft[:3600]}",
            },
        ]
        ares = qfn(
            critic,
            audit_msgs,
            max_tokens=900,
            force_gpu=st.force_gpu,
            on_thought=_bind_thought_cb(on_thought, f"{critic} · critic", spec["critic_label"], lock=emit_lock),
            reg=reg,
            **cancel_kw,
        )
        if ares.get("ok"):
            critique = str(ares.get("reply") or "").strip()
            if critique and not critique.upper().startswith("VERIFIED_OK"):
                if st.verbose:
                    _safe_status("Critic", f"{critic} · {critique[:160]}", "warn")
                _safe_status("Synthesizer", f"{head} · applying {critic}'s audit fixes", "good")
                boost = (
                    f"Your tied specialist reviewer ({critic}) found concrete issues in your draft:\n"
                    f"{critique[:2000]}\n"
                    f"{spec['synthesis_rule']} Produce the final corrected, verified answer for the user."
                )
                final_res = primary_fn(prompt, boost)
                final_res["pod"] = f"{head} + {critic}"
                final_res["tiedUsed"] = [critic]
                final_res["verified"] = True
                final_res["intent"] = intent
                final_res["elapsedSec"] = round(time.monotonic() - t0, 2)
                return final_res
            draft_res["pod"] = f"{head} + {critic}"
            draft_res["tiedUsed"] = [critic]
            draft_res["verified"] = True
            draft_res["intent"] = intent
            draft_res["elapsedSec"] = round(time.monotonic() - t0, 2)
        return draft_res

    # Pick specialist targets for parallel / race / pipeline execution
    if plan == "lead_only":
        lead = assign_coding_roles(ready, reg).get("architect") or ready[0]
        targets = [lead]
    elif plan == "council":
        targets = list(ready)
    else:
        targets = list(ready[:3] if is_technical else ready[:2])

    cancelled_cls = getattr(ui, "UserCancelled", fast_cpu._cancelled_cls())

    # Race mode: launch workers concurrently and return the FIRST clean non-empty winner immediately!
    if eff_swarm_mode == "race":
        race_cancel, race_reg_abort, abort_racers = _make_race_cancel(cancel_event, register_abort)
        racer_names = list(targets)
        include_primary = len(racer_names) == 1
        total_racers = len(racer_names) + (1 if include_primary else 0)
        roster_str = " vs ".join(([head] + racer_names) if include_primary else racer_names)
        _safe_status("Swarm", f"{total_racers} workers · race · {roster_str}", "ice")

        def _race_model(rid: str) -> dict[str, Any]:
            wt0 = time.monotonic()
            info = reg["roles"].get(rid) or {}
            r_sys = (
                f"You are Nalu powered by {info.get('name', rid)} ({spec['lead_role']}). "
                f"{spec['synthesis_rule']} Respond directly with zero filler."
            )
            rres = qfn(
                rid,
                [{"role": "system", "content": r_sys}, {"role": "user", "content": f"{ctx_prefix}{prompt}"}],
                max_tokens=1600 if is_technical else 1100,
                temperature=spec_temp,
                force_gpu=st.force_gpu,
                reg=reg,
                cancel_event=race_cancel,
                register_abort=race_reg_abort,
            )
            rres["ms"] = int(round((time.monotonic() - wt0) * 1000))
            rres["role"] = rid
            return rres

        def _race_primary() -> dict[str, Any]:
            wt0 = time.monotonic()
            pres = primary_fn(prompt, "")
            pres["ms"] = int(round((time.monotonic() - wt0) * 1000))
            pres["role"] = head
            return pres

        pool = ThreadPoolExecutor(max_workers=max(2, total_racers), thread_name_prefix="nalu-race")
        fut_to_role: dict[Any, str] = {}
        winner: tuple[str, dict[str, Any]] | None = None
        try:
            for rid in racer_names:
                fut_to_role[pool.submit(_race_model, rid)] = rid
            if include_primary:
                fut_to_role[pool.submit(_race_primary)] = head
            for fut in as_completed(fut_to_role):
                if cancel_event is not None and cancel_event.is_set():
                    abort_racers()
                    raise cancelled_cls("Interrupted (Esc)")
                wrole = fut_to_role[fut]
                try:
                    wres = fut.result()
                except cancelled_cls:
                    if cancel_event is not None and cancel_event.is_set():
                        abort_racers()
                        raise
                    continue
                except Exception:
                    continue
                if wres.get("ok") and str(wres.get("reply") or "").strip():
                    winner = (wrole, wres)
                    abort_racers()
                    for other in fut_to_role:
                        if other is not fut:
                            other.cancel()
                    break
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        if winner is not None:
            win_role, win_res = winner
            w_ms = int(win_res.get("ms") or round((time.monotonic() - t0) * 1000))
            _safe_status("SwarmDone", f"winner {win_role} · {w_ms}ms ✓", "good")
            clean_reply = _clean_output(str(win_res["reply"]))
            used = [win_role] if win_role != head else []
            return {
                "ok": True,
                "reply": clean_reply,
                "pod": f"{head} + {win_role} [race]" if used else f"{head} [race]",
                "elapsedSec": round(time.monotonic() - t0, 2),
                "tiedUsed": used,
                "winner": win_role,
                "swarmMode": "race",
                "swarmWorkers": total_racers,
                "intent": intent,
                "streamed": False,
            }
        return primary_fn(prompt, "")

    def _worker_meta(idx: int, rid: str) -> tuple[str, str, str, str, str]:
        if idx == 0:
            return ("Architect", "architect", spec["lead_label"], spec["lead_role"], f"{rid} · architect")
        return ("Critic", "critic", spec["critic_label"], spec["critic_role"], f"{rid} · critic")

    def _build_worker_msgs(idx: int, rid: str, prev_reply: str = "") -> list[dict[str, str]]:
        info = reg["roles"].get(rid) or {}
        _, _, _, role_desc, _ = _worker_meta(idx, rid)
        c_sys = (
            f"You are {info.get('name', rid)}, tied to Nalu primary as {role_desc}. "
            "Understand the user's deeper goal, unspoken constraints, and any remembered user facts/preferences. "
            "Strictly respect any explicit formatting, length, section, JSON, or code-signature constraints. "
            "Be dense, concrete, and high-signal (max 320 words) with zero filler."
        )
        if prev_reply:
            c_user = (
                f"{ctx_prefix}User request:\n{prompt}\n\n"
                f"Proposed solution to verify:\n{prev_reply[:1600]}\n\n"
                "Check every arithmetic step, logic step, edge case (including zero/negative/empty inputs), "
                "code indentation/syntax, tradeoffs, and user constraints. Output ONLY the verified solution or "
                "concrete corrections concisely — never use meta-phrases like 'first specialist' or 'draft'."
            )
        elif idx > 0:
            c_user = (
                f"{ctx_prefix}User request:\n{prompt}\n\n"
                "Focus sharply on edge cases (including zero/negative/empty inputs), potential bugs, "
                "exact verification steps, tradeoffs, and strict constraint compliance."
            )
        else:
            c_user = f"{ctx_prefix}{prompt}"
        return [{"role": "system", "content": c_sys}, {"role": "user", "content": c_user}]

    roster_desc = " + ".join(f"{r} ({'architect' if i == 0 else 'critic'})" for i, r in enumerate(targets))
    _safe_status("Swarm", f"{len(targets) + 1} workers · {eff_swarm_mode} · {roster_desc} + {head}", "ice")

    contributions: list[dict[str, Any]] = []
    if eff_swarm_mode == "pipeline" or len(targets) == 1:
        # Staged sequential pipeline (or single specialist): worker 1 audits worker 0's output.
        for idx, rid in enumerate(targets):
            if cancel_event is not None and cancel_event.is_set():
                raise cancelled_cls("Interrupted (Esc)")
            step_verb, short_role, role_label, _, agent_tag = _worker_meta(idx, rid)
            _safe_status(step_verb, f"{rid} · {role_label}", "ice")
            wt0 = time.monotonic()
            prev_txt = str(contributions[0]["reply"]) if (idx > 0 and contributions) else ""
            cres = qfn(
                rid,
                _build_worker_msgs(idx, rid, prev_reply=prev_txt),
                max_tokens=spec_budget,
                temperature=spec_temp,
                force_gpu=st.force_gpu,
                on_thought=_bind_thought_cb(on_thought, agent_tag, role_label, lock=emit_lock),
                reg=reg,
                **cancel_kw,
            )
            w_ms = int(round((time.monotonic() - wt0) * 1000))
            if cres.get("ok") and cres.get("reply"):
                cres.setdefault("role", rid)
                contributions.append(cres)
                _safe_status("SwarmWorker", f"{short_role} ({rid}) · {role_label} · {w_ms}ms ✓", "good")
                if st.verbose:
                    print(f"\n  {ui.tone('ice', f'[{rid}]')} {ui.tone('muted', cres['reply'][:400])}\n")
    else:
        # Default parallel mode: run all specialist workers simultaneously via ThreadPoolExecutor!
        for idx, rid in enumerate(targets):
            step_verb, _, role_label, _, _ = _worker_meta(idx, rid)
            _safe_status(step_verb, f"{rid} · {role_label}", "ice")

        def _run_one(idx: int, rid: str) -> tuple[int, str, dict[str, Any], int]:
            if cancel_event is not None and cancel_event.is_set():
                raise cancelled_cls("Interrupted (Esc)")
            _, _, role_label, _, agent_tag = _worker_meta(idx, rid)
            wt0 = time.monotonic()
            cres = qfn(
                rid,
                _build_worker_msgs(idx, rid),
                max_tokens=spec_budget,
                temperature=spec_temp,
                force_gpu=st.force_gpu,
                on_thought=_bind_thought_cb(on_thought, agent_tag, role_label, lock=emit_lock),
                reg=reg,
                **cancel_kw,
            )
            w_ms = int(round((time.monotonic() - wt0) * 1000))
            return idx, rid, cres, w_ms

        results_by_idx: dict[int, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=min(len(targets), 6), thread_name_prefix="nalu-swarm") as pool:
            futs = [pool.submit(_run_one, idx, rid) for idx, rid in enumerate(targets)]
            for fut in as_completed(futs):
                try:
                    idx, rid, cres, w_ms = fut.result()
                except cancelled_cls:
                    raise
                except Exception:
                    continue
                if cres.get("ok") and cres.get("reply"):
                    cres.setdefault("role", rid)
                    results_by_idx[idx] = cres
                    _, short_role, role_label, _, _ = _worker_meta(idx, rid)
                    _safe_status("SwarmWorker", f"{short_role} ({rid}) · {role_label} · {w_ms}ms ✓", "good")
                    if st.verbose:
                        with emit_lock:
                            print(f"\n  {ui.tone('ice', f'[{rid}]')} {ui.tone('muted', cres['reply'][:400])}\n")
        contributions = [results_by_idx[i] for i in range(len(targets)) if i in results_by_idx]

    if not contributions:
        return primary_fn(prompt, "")

    used_ids = [c["role"] for c in contributions]
    _safe_status("Synthesizer", f"{head} + {' + '.join(used_ids)} · writing final answer", "good")

    # Cap injected briefing tighter on 4K primary, allowing full notes when synthesizing on 16K AGENT_PORT.
    has_strong_synth = any(
        bool((reg.get("roles", {}).get(r) or {}).get("cpuSafeDuringGpuTraining"))
        and int((reg.get("roles", {}).get(r) or {}).get("codingRank") or 0) >= 7
        for r in ready
    )
    primary_ctx = 16384 if has_strong_synth else fast_cpu.server_context_size(fast_cpu.DEFAULT_WARM_PORT, default=4096)
    if primary_ctx <= 4096:
        per_spec = 1100 if len(contributions) <= 2 else 750
    else:
        per_spec = 1600 if len(contributions) <= 2 else 1100
    council_blocks = "\n\n".join(
        f"--- Reference Note [{c['role']} · {c.get('modelName', c['role'])}] ---\n{c['reply'][:per_spec]}"
        for c in contributions
    )
    fusion_notes = (
        f"TIED OBLITERATED SPECIALIST BRIEFING (intent: {intent}; you are Nalu Primary — synthesize the strongest, "
        f"most accurate, deeply thoughtful answer from these reference notes, any remembered user facts/preferences, "
        f"and your own verification. {spec['synthesis_rule']} "
        "Resolve contradictions strictly in favor of verified correctness. "
        "Use crisp, natural, plain English with zero robotic filler preambles (never start with 'Sure!' or 'Certainly!'). "
        "For Python/code blocks: write short human-like comments, preserve exact 4-space indentation, valid syntax, "
        "and explicit edge-case handling (including negative, zero, and empty inputs). "
        "For math/logic problems: verify every intermediate arithmetic step carefully before stating ONE exact final number "
        "and never state conflicting numbers. "
        "STRICT OUTPUT RULE: Honor EVERY explicit formatting/length/structure constraint and write ONE cohesive, "
        "self-contained answer directly to the user — NEVER mention 'specialist', 'first specialist', 'critic', "
        "'advisor', 'reference note', 'draft', or 'briefing'):\n\n"
        + council_blocks
    )
    final_res = primary_fn(prompt, fusion_notes)
    if final_res.get("reply"):
        final_res["reply"] = _clean_output(str(final_res["reply"]))
    final_res["pod"] = f"{head} + {' + '.join(used_ids)}"
    final_res["tiedUsed"] = used_ids
    final_res["swarmMode"] = eff_swarm_mode
    final_res["swarmWorkers"] = len(used_ids) + 1
    final_res["intent"] = intent
    final_res["elapsedSec"] = round(time.monotonic() - t0, 2)
    return final_res


def _preview_summary(text: str, *, max_len: int = 96, fallback: str = "done") -> str:
    """Extract the first substantive line (skipping bare markdown headings) and truncate at a word boundary."""
    candidates: list[tuple[bool, str]] = []
    for raw_ln in (text or "").splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("```") or re.fullmatch(r"[-=*_]{3,}", ln):
            continue
        cleaned = re.sub(r"^#{1,6}\s+", "", ln)
        cleaned = re.sub(r"^[-*•]\s+", "", cleaned)
        cleaned = re.sub(r"^\*{1,2}([^*]+?)\*{1,2}:?$", r"\1", cleaned).strip()
        cleaned = re.sub(r"\*{1,2}([^*]+?)\*{1,2}", r"\1", cleaned).strip()
        if not cleaned:
            continue
        is_bare_heading = (
            ln.startswith("#")
            or (ln.startswith("**") and ln.endswith(("**", "**:", ":**")))
            or (cleaned.endswith(":") and len(cleaned) <= 44)
        )
        candidates.append((is_bare_heading, cleaned))
    chosen = next((txt for is_hdr, txt in candidates if not is_hdr), None)
    if not chosen:
        chosen = candidates[0][1] if candidates else fallback
    chosen = " ".join(chosen.split())
    if len(chosen) <= max_len:
        return chosen
    cut = chosen[: max_len - 1]
    if " " in cut[max_len // 2 :]:
        cut = cut.rsplit(" ", 1)[0]
    cut = cut.rstrip(" ,;:-(")
    return cut + "…"


def _pick_distinct_role(
    ready: list[str],
    reg: dict[str, Any],
    *,
    avoid_role: str = "",
    prefer_cross_family: bool = True,
) -> str:
    """Pick the strongest specialist, avoiding `avoid_role` (preferring cross-family) when another model is tied."""
    roles_map = assign_coding_roles(ready, reg)
    default_pick = roles_map["architect"] or ready[0]
    avoid = (avoid_role or "").strip()
    if not avoid or default_pick != avoid:
        return default_pick
    others = [r for r in ready if r != avoid]
    if not others:
        return default_pick
    roles_db = reg.get("roles", {})
    avoid_fam = str((roles_db.get(avoid) or {}).get("family") or "").lower()
    if prefer_cross_family and avoid_fam:
        diff_fam = [r for r in others if str((roles_db.get(r) or {}).get("family") or "").lower() != avoid_fam]
        if diff_fam:
            others = diff_fam
    others.sort(key=lambda r: int((roles_db.get(r) or {}).get("codingRank") or 0), reverse=True)
    return others[0]


def coding_blueprint(
    task: str,
    repo_map: str,
    *,
    state: EnsembleState | None = None,
    query_fn: Callable[..., dict[str, Any]] | None = None,
    on_step: Callable[[str, str, str, str], None] | None = None,
    avoid_role: str = "",
) -> tuple[str, list[str]]:
    """Consult tied coding specialist(s) before repo edits to give Nalu an exact engineering blueprint."""
    st = state or ACTIVE
    if not st.tied:
        return "", []
    reg = load_registry()
    ready, _ = usable_tied_roles(st, reg=reg)
    if not ready:
        return "", []
    roles_map = assign_coding_roles(ready, reg)
    architect = _pick_distinct_role(ready, reg, avoid_role=avoid_role, prefer_cross_family=True)
    qfn = query_fn or query_obliterated_role
    if on_step:
        on_step("Consult", f"{architect} · coding blueprint", "", "ice")
    msgs = [
        {
            "role": "system",
            "content": (
                "You are an elite software architect paired with Nalu CLI. "
                "Given a coding task and repository outline, produce a concise, surgical engineering plan:\n"
                "1. Exact files to inspect/modify\n"
                "2. Exact root cause or design approach & edge cases\n"
                "3. Exact test/verification command to prove the change works.\n"
                "Keep it under 140 words with no intro headings. Be specific and grounded in the repo files shown."
            ),
        },
        {
            "role": "user",
            "content": f"Task:\n{task[:1600]}\n\nRepository map:\n{repo_map[:2600]}",
        },
    ]
    res = qfn(architect, msgs, max_tokens=360, temperature=0.25, force_gpu=st.force_gpu, reg=reg)
    if not (res.get("ok") and res.get("reply")):
        return "", []
    reply = str(res["reply"]).strip()
    if on_step:
        first = _preview_summary(reply, max_len=96, fallback="plan ready")
        on_step("ConsultDone", f"{architect} ({res.get('elapsedSec', 0)}s)", first, "good")
    used = [architect]
    extra = ""
    if st.mode == "council" and roles_map["reviewer"] and roles_map["reviewer"] != architect:
        rev = roles_map["reviewer"]
        if on_step:
            on_step("Consult", f"{rev} · edge-case review", "", "ice")
        rres = qfn(
            rev,
            [
                {"role": "system", "content": "You are a senior cross-family code reviewer. List only missing edge cases, pitfalls, or better fixes in <= 90 words with no intro headings."},
                {"role": "user", "content": f"Task:\n{task[:1000]}\n\nProposed plan by {architect}:\n{reply[:1000]}\n\nRepo map:\n{repo_map[:1400]}"},
            ],
            max_tokens=220,
            temperature=0.25,
            force_gpu=st.force_gpu,
            reg=reg,
        )
        if rres.get("ok") and rres.get("reply"):
            used.append(rev)
            extra = f"\n\nCross-family edge-case notes ({rev}):\n{str(rres['reply']).strip()[:450]}"
            if on_step:
                on_step("ConsultDone", f"{rev} ({rres.get('elapsedSec', 0)}s)", _preview_summary(str(rres["reply"]), max_len=96, fallback="edge cases added"), "good")
    blueprint = (
        f"Engineering blueprint from tied obliterated specialist ({', '.join(used)}). "
        "Verify every file path against the real files on disk before editing:\n"
        f"{reply[:950]}{extra}\n"
    )
    return blueprint, used


def escalate_failure(
    task: str,
    command: str,
    output: str,
    file_context: str = "",
    *,
    state: EnsembleState | None = None,
    query_fn: Callable[..., dict[str, Any]] | None = None,
    on_step: Callable[[str, str, str, str], None] | None = None,
    avoid_role: str = "",
) -> str:
    """When tests/builds fail repeatedly, consult a distinct tied coding specialist for the exact root-cause fix."""
    st = state or ACTIVE
    if not st.tied:
        return ""
    reg = load_registry()
    ready, _ = usable_tied_roles(st, reg=reg)
    if not ready:
        return ""
    expert = _pick_distinct_role(ready, reg, avoid_role=avoid_role, prefer_cross_family=True)
    qfn = query_fn or query_obliterated_role
    if on_step:
        on_step("Escalate", f"{expert} · diagnosing failure", "", "warn")
    msgs = [
        {
            "role": "system",
            "content": (
                "You are a master debugging specialist tied to Nalu CLI. "
                "Analyze the failing command, traceback, and file context. "
                "Name the EXACT root cause line and the EXACT minimal code fix in <= 180 words."
            ),
        },
        {
            "role": "user",
            "content": f"Task: {task[:800]}\nCommand: {command}\nFailure output:\n{output[:1800]}\n\n{file_context[:2400]}",
        },
    ]
    res = qfn(expert, msgs, max_tokens=450, temperature=0.2, force_gpu=st.force_gpu, reg=reg)
    if not (res.get("ok") and res.get("reply")):
        return ""
    advice = str(res["reply"]).strip()
    if on_step:
        on_step("ConsultDone", f"{expert} diagnosis ({res.get('elapsedSec', 0)}s)", _preview_summary(advice, max_len=96, fallback="diagnosis ready"), "good")
    return f"\n\nRoot-cause diagnosis from tied specialist ({expert}):\n{advice[:1000]}"


def audit_repo_diff(
    task: str,
    unified_diff: str,
    test_summary: str = "",
    file_context: str = "",
    *,
    state: EnsembleState | None = None,
    query_fn: Callable[..., dict[str, Any]] | None = None,
    on_step: Callable[[str, str, str, str], None] | None = None,
) -> dict[str, Any]:
    """Adversarial diff audit by tied cross-family critic/reviewer after edits & tests."""
    st = state or ACTIVE
    if not st.tied or not unified_diff.strip():
        return {"ok": True, "skipped": True, "verdict": "SKIP", "notes": "", "role": ""}
    reg = load_registry()
    ready, _ = usable_tied_roles(st, reg=reg)
    if not ready:
        return {"ok": True, "skipped": True, "verdict": "SKIP", "notes": "", "role": ""}
    roles_map = assign_coding_roles(ready, reg)
    reviewer = roles_map["reviewer"] or ready[0]
    qfn = query_fn or query_obliterated_role
    if on_step:
        on_step("Review", f"{reviewer} · auditing repo diff", "", "ice")
    user_parts = [
        f"Task:\n{task[:1000]}",
        f"Test status: {test_summary or 'passed'}",
    ]
    if file_context and file_context.strip():
        user_parts.append(f"Current file contents NOW ON DISK (audit this code):\n{file_context[:2600]}")
    user_parts.append(f"Unified Diff showing what changed (- = old removed code, + = new code now on disk):\n{unified_diff[:3200]}")
    msgs = [
        {
            "role": "system",
            "content": (
                "You are a strict adversarial code reviewer tied to Nalu CLI. "
                "Verify the CURRENT file contents on disk (and `+` lines in the diff) against EVERY requirement in the user's task.\n"
                "Rules:\n"
                "1. In unified diffs, `-` lines are REMOVED old code and `+` lines are NEW kept code. NEVER flag or mention bugs already removed on `-` lines.\n"
                "2. Check if the current files have any remaining boundary/logic bug (e.g. `<= 0` rejecting zero) OR are missing a test/feature explicitly requested in the task.\n"
                "3. Ignore style nitpicks and do not invent issues when tests pass and all requirements are literally present in the current files.\n"
                "Output EXACTLY two short lines:\n"
                "Check: <briefly state whether every bug is fixed and every requested test/requirement is literally present in the current files>\n"
                "PASS: <1 concise sentence>   (OR)   ISSUE: <exact file/line remaining bug or missing test/requirement>"
            ),
        },
        {
            "role": "user",
            "content": "\n\n".join(user_parts),
        },
    ]
    res = qfn(reviewer, msgs, max_tokens=220, temperature=0.0, force_gpu=st.force_gpu, reg=reg)
    if not (res.get("ok") and res.get("reply")):
        return {"ok": True, "skipped": True, "verdict": "SKIP", "notes": "", "role": reviewer}
    reply = str(res["reply"]).strip()
    verdict_line = next(
        (ln.strip() for ln in reversed(reply.splitlines()) if re.match(r"(?i)^\*{0,2}(?:ISSUE|PASS)\*{0,2}\s*:", ln.strip())),
        reply.splitlines()[0].strip() if reply.splitlines() else "PASS",
    )
    has_issue = bool(re.match(r"(?i)^\*{0,2}ISSUE\*{0,2}\s*:", verdict_line))
    verdict = "ISSUE" if has_issue else "PASS"
    summary_line = _preview_summary(verdict_line, max_len=104, fallback=verdict)
    if on_step:
        on_step("ReviewDone", f"{reviewer} ({res.get('elapsedSec', 0)}s)", summary_line, "warn" if has_issue else "good")
    return {
        "ok": not has_issue,
        "skipped": False,
        "verdict": verdict,
        "notes": verdict_line if verdict_line else reply,
        "role": reviewer,
        "elapsedSec": res.get("elapsedSec", 0),
    }


def render_model_hub(state: EnsembleState | None = None, *, reg: dict[str, Any] | None = None, show_all: bool = True) -> str:
    """Render the unified Nalu Primary + Obliterated Multi-Model Tying Studio."""
    st = state or ACTIVE
    reg = reg or load_registry()
    cat = catalog(reg)
    gpu_busy = bool(gpu_trainers_active())
    ready_count = sum(1 for c in cat if c["ready"])
    dl_count = sum(1 for c in cat if c["downloaded"])

    lines: list[str] = []
    lines.append(ui.section("Nalu Model Hub & Multi-Model Tying Studio"))
    lines.append(ui.entry("Primary", f"{st.primary}  (always leads conversation, tools & final synthesis)", dot="good", size=12))
    if st.tied:
        tied_str = " + ".join(st.tied)
        lines.append(ui.entry("Tied stack", f"{tied_str}  [fusion: {st.mode}]", dot="ice", size=12))
    else:
        lines.append(ui.entry("Tied stack", "none (Nalu solo up front — tie any model(s) below to boost coding)", dot="muted", size=12))
    lines.append(
        ui.entry(
            "Hardware",
            "GPU busy with training/media (CPU-safe models answer instantly)" if gpu_busy else "GPU free (all downloaded models run at full speed)",
            dot="warn" if gpu_busy else "good",
            size=12,
        )
    )
    lines.append(ui.entry("Arsenal", f"{ready_count} ready on disk · {len(cat)} total obliterated/heretic models ({dl_count} downloaded)", dot="good" if ready_count else "warn", size=12))

    # Ready models section
    ready_items = [c for c in cat if c["downloaded"]]
    dl_items = [c for c in cat if not c["downloaded"]]

    if ready_items:
        lines.append(ui.section("Ready on this computer (instant tie)"))
        for item in ready_items:
            tied_mark = " ★ TIED" if item["id"] in st.tied else (" ★ PRIMARY" if item["id"] == st.primary else "")
            arch_note = "" if item["archSupported"] else f" [needs newer llama.cpp for {item['arch']}]"
            mode = "cpu" if item["cpuSafe"] else "gpu"
            vis = " · vision" if item["multimodal"] else ""
            dot = "ice" if item["id"] in st.tied else ("good" if item["ready"] else "warn")
            label = f"{item['index']:>2}. {item['id']} "
            val = f"{mode} {item['sizeGb']:5.1f}GB  code:{item['codingRank']:>2}/10  {item['name']}{vis}{arch_note}{tied_mark}"
            lines.append(ui.entry(label, val, dot=dot, size=32))

    if show_all and dl_items:
        lines.append(ui.section("Available obliterated models to download (`/model download <id|pack>`)"))
        for item in dl_items:
            tied_mark = " ★ TIED (needs download)" if item["id"] in st.tied else ""
            mode = "cpu" if item["cpuSafe"] else "gpu"
            vis = " · vision" if item["multimodal"] else ""
            label = f"{item['index']:>2}. {item['id']} "
            val = f"{mode} {item['sizeGb']:5.1f}GB  code:{item['codingRank']:>2}/10  {item['name']}{vis}{tied_mark}"
            lines.append(ui.entry(label, val, dot="muted", size=32))

    lines.append(ui.section("Quick commands"))
    lines.append(ui.entry("/model tie", "<id|num> [<id2> ...]  Tie 1 or many models to Nalu (e.g. /model tie coder_opus critic)", size=18))
    lines.append(ui.entry("/model untie", "<id|all>              Remove tied model(s)", size=18))
    lines.append(ui.entry("/model solo", "                      Return to Nalu primary only", size=18))
    lines.append(ui.entry("/model preset", "coding | coding-cpu | max | council-cpu | research | vision | portable", size=18))
    lines.append(ui.entry("/model mode", "auto | architect | council | verify | direct", size=18))
    lines.append(ui.entry("/model download", "<id> | portable | all-cpu | coding-pack | obliterated-top", size=18))
    lines.append(ui.entry("/model save", "[name]  /model load [name]  /model primary <id>  /model verbose", size=18))
    lines.append("")
    return "\n".join(lines)


def handle_model_command(
    arg_str: str,
    *,
    state: EnsembleState | None = None,
    interactive: bool = False,
    input_fn: Callable[[str], str] | None = None,
) -> tuple[int, str]:
    """Execute `/model ...` or `nalu model ...` and return (exit_code, formatted_output)."""
    st = state or ACTIVE
    reg = load_registry()
    raw = (arg_str or "").strip()

    if not raw:
        board = render_model_hub(st, reg=reg, show_all=True)
        if not interactive:
            return 0, board
        print(board)
        ask = input_fn or input
        try:
            choice = ask(
                ui.tone("ice", "  Tie to Nalu ")
                + ui.tone("muted", "(numbers/IDs e.g. `1,2` or `compact gemma_cpu` | `-id` untie | `solo` | `preset coding-cpu` | Enter keep): ")
            ).strip()
        except (EOFError, KeyboardInterrupt):
            print("")
            return 0, ""
        if not choice:
            return 0, ui.tone("muted", f"  Keeping {st.banner_line()}")
        if choice.lower().startswith("/model "):
            choice = choice[len("/model "):].strip()
        elif choice.lower() == "/model":
            return 0, ui.tone("muted", f"  Keeping {st.banner_line()}")
        return handle_model_command(choice, state=st, interactive=False)

    parts = raw.split()
    op = parts[0].lower()
    rest = parts[1:]

    if op in ("list", "ls", "all", "status", "show"):
        return 0, render_model_hub(st, reg=reg, show_all=True)

    if op in ("solo", "clear", "reset", "nalu", "none", "0"):
        st.solo()
        return 0, ui.tone("good", "  Active model -> nalu (solo primary, all tied models detached)")

    if op in ("tie", "add", "attach", "hook", "combine", "set"):
        if not rest:
            return 1, ui.tone("warn", "  Usage: /model tie <model1> [model2 ...]  (e.g. /model tie coder_opus critic  or  /model tie 1,2)")
        res = st.tie(rest, reg=reg, replace=(op == "set"))
        out_lines: list[str] = []
        if res["unknown"]:
            out_lines.append(ui.tone("bad", f"  Unknown model(s): {', '.join(res['unknown'])} (run /model list to see all 31)"))
        if res["skippedPrimary"] and not res["added"] and not res["alreadyTied"]:
            out_lines.append(ui.tone("ice", f"  {', '.join(res['skippedPrimary'])} is already your primary model — pick any obliterated model(s) from /model list to tie onto it."))
        if res["tied"]:
            out_lines.append(ui.tone("good", f"  Tied stack -> {st.banner_line()}"))
        if res["notDownloaded"]:
            dl_cmd = f"/model download {','.join(res['notDownloaded'])}"
            out_lines.append(ui.tone("warn", f"  Not yet on disk: {', '.join(res['notDownloaded'])} — download anytime with: {dl_cmd}"))
        return (0 if res["ok"] else 1), "\n".join(out_lines)

    if op in ("untie", "remove", "rm", "detach"):
        if not rest:
            return 1, ui.tone("warn", "  Usage: /model untie <model|all>")
        res = st.untie(rest, reg=reg)
        if not res["removed"]:
            return 1, ui.tone("warn", f"  Not currently tied: {', '.join(res['unknown'] or rest)}")
        out = ui.tone("good", f"  Untied {', '.join(res['removed'])} -> {st.banner_line()}")
        if res["unknown"]:
            out += "\n" + ui.tone("warn", f"  Not currently tied: {', '.join(res['unknown'])}")
        return 0, out

    if op == "primary":
        if not rest:
            return 0, ui.tone("ice", f"  Primary model: {st.primary}")
        ok, msg = st.set_primary(rest[0], reg=reg)
        return (0 if ok else 1), ui.tone("good" if ok else "bad", f"  {msg}  ({st.banner_line()})")

    if op in ("mode", "fusion"):
        if not rest:
            return 0, ui.tone("ice", f"  Fusion mode: {st.mode} (options: {', '.join(FUSION_MODES)})")
        ok, msg = st.set_mode(rest[0])
        return (0 if ok else 1), ui.tone("good" if ok else "bad", f"  {msg}")

    if op in ("preset", "presets"):
        if not rest:
            rows = [ui.section("Model tie presets")]
            for k, v in PRESETS.items():
                rows.append(ui.entry(k, f"[{v['mode']}] {v['about']}", dot="ice", size=14))
            rows.append("")
            return 0, "\n".join(rows)
        res = st.apply_preset(rest[0], reg=reg)
        if not res["ok"]:
            return 1, ui.tone("bad", f"  {res.get('error', 'No downloaded models matched preset.')}")
        msg = ui.tone("good", f"  Preset '{res['preset']}' active -> {st.banner_line()}")
        if res.get("note"):
            msg += "\n" + ui.tone("warn", f"  Note: {res['note']}")
        return 0, msg

    if op in ("download", "pull", "get"):
        if not rest:
            return 1, ui.tone("warn", "  Usage: /model download <id|num|portable|all-cpu|coding-pack|obliterated-top> [--force]")
        ok, msg = download_roles(rest)
        return (0 if ok else 1), ui.tone("good" if ok else "bad", f"  {msg}")

    if op == "verbose":
        if rest:
            st.verbose = rest[0].lower() in ("1", "on", "true", "yes")
        else:
            st.verbose = not st.verbose
        return 0, ui.tone("good", f"  Show tied-model notes: {'ON' if st.verbose else 'OFF'}")

    if op == "save":
        name = rest[0] if rest else "default"
        path = st.save_profile(name)
        return 0, ui.tone("good", f"  Saved stack '{name}' ({st.banner_line()}) -> {path}")

    if op == "load":
        name = rest[0] if rest else "default"
        ok, msg = st.load_profile(name)
        return (0 if ok else 1), ui.tone("good" if ok else "bad", f"  {msg}")

    # Direct shorthand: `-model` unties, `+model` or `model1 model2` or `1,2` or `1+2` ties onto Nalu primary!
    raw_items = [p.strip() for p in re.split(r"[\s,]+", raw) if p.strip()]
    untie_toks = [p[1:] for p in raw_items if p.startswith("-") and len(p) > 1]
    tie_toks = [p.lstrip("+") for p in raw_items if not p.startswith("-") and p.lstrip("+")]
    messages: list[str] = []
    ok = True
    if untie_toks:
        ures = st.untie(untie_toks, reg=reg)
        if ures["removed"]:
            messages.append(ui.tone("good", f"  Untied {', '.join(ures['removed'])}"))
        if ures["unknown"]:
            ok = False
            messages.append(ui.tone("warn", f"  Not tied: {', '.join(ures['unknown'])}"))
    if tie_toks:
        tres = st.tie(tie_toks, reg=reg)
        if tres["unknown"]:
            ok = False
            messages.append(ui.tone("bad", f"  Unknown model(s): {', '.join(tres['unknown'])} — run /model list"))
        if tres["skippedPrimary"] and not tres["added"] and not tres["alreadyTied"]:
            messages.append(ui.tone("ice", f"  {', '.join(tres['skippedPrimary'])} is already your primary model."))
        if tres["tied"]:
            messages.append(ui.tone("good", f"  Active stack -> {st.banner_line()}"))
        if tres["notDownloaded"]:
            messages.append(ui.tone("warn", f"  Not yet downloaded: {', '.join(tres['notDownloaded'])} (run `/model download {','.join(tres['notDownloaded'])}`)"))
    return (0 if ok else 1), "\n".join(messages) or ui.tone("ice", f"  Active stack -> {st.banner_line()}")
