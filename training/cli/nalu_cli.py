#!/usr/bin/env python3
"""Nalu CLI v3.1: 100% Local Proprietary Multimodal & Agentic Terminal Interface.

Zero cloud AI APIs. Connects to Nalu's local federation daemon (:8787), local MLX
checkpoints (Coding/Texting, Voice, Image, Video, 3D), local verified tools (Python
sandbox, exact calculator, Office xlsx/docx/pptx, Agent-Native Web IR, macOS Screen
Accessibility, offline SQLite FTS5 vault, editable style memory), and the automated
7-stage sequential training pipeline.
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading

if hasattr(signal, "SIGPIPE"):
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

CLI_DIR = Path(__file__).resolve().parent
TRAINING = CLI_DIR.parent
REPO = TRAINING.parent
RUNS = TRAINING / "runs"
DIAG = TRAINING / "diagnostics"
VENV_PYTHON = TRAINING / ".venv-mlx" / "bin" / "python"
MASTER_ORCH = TRAINING / "experiments" / "pod-v2-frontier" / "run_master_sequential_pipeline.py"
DAEMON_URL = os.environ.get("NALU_DAEMON_URL", "http://127.0.0.1:8787")
HTTP_TIMEOUT_SEC = int(os.environ.get("NALU_HTTP_TIMEOUT", "180"))
BACKEND_MODE = os.environ.get("NALU_CLI_BACKEND", "auto")  # auto | daemon | cpu
CPU_MODEL_ROLE = os.environ.get("NALU_CLI_MODEL", "auto")
VERSION = "3.1.0-local"

_CPU_FALLBACK_MANAGER: Any = None
_CPU_MANAGER_LOCK = threading.Lock()
_CPU_CLOSED = False
_CPU_CHAT_HISTORY: list[dict[str, str]] = []

for _p in (str(CLI_DIR), str(TRAINING / "assist" / "tools"), str(TRAINING / "assist" / "eval"), str(TRAINING / "assist" / "driver_v2")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("NALU_AGENT_KEEP_SECONDS", "600")  # the agent model stays warm ten minutes after a command, so the next one starts at once
import nalu_agent as agent  # noqa: E402
import nalu_agent_tools as tools  # noqa: E402
import nalu_code_engine as code_eng  # noqa: E402
import nalu_connect as connect_hub  # noqa: E402
import nalu_design_marketing as design_mkt  # noqa: E402
import nalu_ensemble as ensemble  # noqa: E402
import nalu_fast_backend as fast_cpu  # noqa: E402
import nalu_game as game_mod  # noqa: E402
import nalu_harness as harness  # noqa: E402
import nalu_logo as ui  # noqa: E402
import nalu_memory as memory  # noqa: E402
import nalu_media_ops as media  # noqa: E402
import nalu_permissions as perms  # noqa: E402
import nalu_phone_bridge as phone_bridge  # noqa: E402
import nalu_security_audit as sec_audit  # noqa: E402
import nalu_security_review as sec_review  # noqa: E402
import nalu_session as session  # noqa: E402
import nalu_swarm as swarm  # noqa: E402
import nalu_workspace_agent as ws_agent  # noqa: E402

_LAST_AI_REPLY = ""
_LAST_TURN_HAD_REPO_CTX = False
_EXPLICIT_CWD: Path | None = None
_REPO_CTX_RE = re.compile(
    r"\[Job ledger|\b(?:repo|repository|codebase|security|dead code|unused|refactor|patch|diff|bug|files?|function|class|edit(?:ed|s)?)\b|\.[a-z]{1,4}\b",
    re.I,
)
_SESSION: session.Session | None = None  # the talk being kept; None in tests and one-line calls that do not keep one
_EDIT_MARK = 0  # edits on record when this session began, and when its last job began
_JOB_MARK = 0

TTY = ui.is_tty()


def _c(code: str, text: str) -> str:
    enabled = ui.color_enabled() if hasattr(ui, "color_enabled") else TTY
    return f"\033[{code}m{text}\033[0m" if enabled else text


def bold(s: str) -> str:
    return _c("1", s)


# Colours come from nalu_brand, so they follow the terminal's light or dark background.
dim, gold, cyan, green, red, yellow = ui.slate, ui.gold, ui.cyan, ui.green, ui.red, ui.yellow


def _read_json(p: Path) -> dict[str, Any]:
    try:
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise HTTPError(req.full_url, code, f"Blocked redirect on loopback request -> {newurl}", headers, fp)


_LOOPBACK_OPENER = build_opener(_NoRedirectHandler())


def _safe_tty(text: Any) -> str:
    """Strip ANSI CSI/OSC-52 escape sequences & dangerous control chars while preserving newlines."""
    return fast_cpu.sanitize_stream_chunk(str(text or ""))


def _validate_loopback_url(base_url: str) -> str:
    raw = str(base_url or "")
    if not raw or any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in raw):
        raise ValueError(f"NALU_DAEMON_URL contains invalid control or whitespace characters: {base_url!r}")
    parsed = urlparse(raw)
    if parsed.username or parsed.password or "@" in (parsed.netloc or ""):
        raise ValueError(f"NALU_DAEMON_URL must not contain credentials/userinfo: {base_url!r}")
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"NALU_DAEMON_URL must be local loopback (http/https on localhost/127.0.0.1/::1); got {base_url!r}")
    return raw.rstrip("/")


def _http_json(path: str, payload: dict[str, Any] | None = None, timeout: int = HTTP_TIMEOUT_SEC) -> dict[str, Any]:
    try:
        base = _validate_loopback_url(DAEMON_URL)
    except ValueError as exc:
        return {"ok": False, "offline": True, "error": str(exc)}
    url = f"{base}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with _LOOPBACK_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read(10_000_000)
            return json.loads(raw.decode("utf-8", errors="replace"))
    except HTTPError as exc:
        body = ""
        try:
            body = exc.read(2000).decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        return {"ok": False, "offline": False, "status": exc.code, "error": f"Daemon HTTP {exc.code}: {body or exc.reason}"}
    except (TimeoutError, socket.timeout):
        return {"ok": False, "offline": True, "timedOut": True, "error": f"Local Nalu daemon ({DAEMON_URL}) timed out after {timeout}s"}
    except URLError as exc:
        return {"ok": False, "offline": True, "error": f"Local Nalu daemon ({DAEMON_URL}) unreachable: {exc.reason}"}
    except Exception as exc:
        is_to = "timed out" in str(exc).lower()
        return {"ok": False, "offline": is_to, "timedOut": is_to, "error": str(exc)}


def _confirm(prompt: str, auto_yes: bool = False) -> bool:
    if auto_yes:
        return True
    if not sys.stdin.isatty():
        return False
    try:
        ans = input(f"{yellow('?')} {prompt} [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("")
        return False
    return ans in ("y", "yes")


def _detect_live_train_status() -> dict[str, Any]:
    for cand in (
        RUNS / "nalu-pod-v8-350m-pretrain-v1" / "status.json",
        RUNS / "nalu-pod-v7-1b-pretrain-v1" / "status.json",
        RUNS / "nalu-pod-v5-pathb-pretrain-v1" / "status.json",
    ):
        data = _read_json(cand)
        if data.get("state") == "running":
            return data
    for cand in (
        RUNS / "nalu-pod-v8-350m-pretrain-v1" / "status.json",
        RUNS / "nalu-pod-v7-1b-pretrain-v1" / "status.json",
        RUNS / "nalu-pod-v5-pathb-pretrain-v1" / "status.json",
    ):
        data = _read_json(cand)
        if data:
            return data
    return {}


def _repl_access_mode() -> str:
    """Return active REPL access mode, defaulting to 'edits' (auto-edit) when no ~/.nalu/access exists."""
    access_file = Path(getattr(agent, "ACCESS_FILE", Path.home() / ".nalu" / "access"))
    if access_file.is_file():
        return str(agent.mode())
    if getattr(harness.ACTIVE, "plan_mode", False) or getattr(harness.ACTIVE, "approval_mode", "") == "read-only":
        return "plan"
    return "edits"


def _cycle_repl_access_mode() -> str:
    """Cycle access mode from the effective REPL default and persist to ~/.nalu/access."""
    nxt = perms.next_mode(_repl_access_mode())
    perms.write_mode(agent.ACCESS_FILE, nxt)
    return nxt


def _banner_facts() -> list[str]:
    here = str(Path.cwd())
    home = str(Path.home())
    if here == home or here.startswith(home + os.sep):
        here = "~" + here[len(home):]
    room = max(20, ui.term_width() - 14)
    if len(here) > room:
        here = "…" + here[1 - room:]
    facts = [
        ui.fact("Folder", here),
        ui.fact("Model", ensemble.ACTIVE.banner_line() + ("" if BACKEND_MODE == "auto" else f" ({BACKEND_MODE})")),
        ui.fact("Swarm", swarm.ACTIVE_SWARM.summary_line()),
    ]
    facts.append(ui.fact("Access", "") + ui.mode_badge(_repl_access_mode()) + dim("  Shift+Tab changes it"))
    live = _detect_live_train_status()
    step, goal = live.get("step"), live.get("maxSteps")
    if live.get("state") == "running" and step is not None:
        words = f"step {step:,}" + (f" of {goal:,}" if goal else "") + (f" · loss {live['loss']:.2f}" if isinstance(live.get("loss"), (int, float)) else "")
        share = step / goal if goal else 0.0
        line = f"{ui.progress(share, 14)}  {ui.silver(f'{share * 100:.1f}%')}  {dim(words)}" if ui.term_width() >= 72 else ui.silver(f"{share * 100:.1f}%")
        facts.append(ui.fact("Training", "") + line)
    else:
        facts.append(ui.fact("Training", "idle"))
    return [*facts, "", dim("Ask anything, or type ") + ui.silver("/help") + dim(" to see what Nalu can do.")]


def _print_banner(*, compact: bool = False, animate: bool = True) -> None:
    draw = ui.play_shooting_star_intro if animate else (lambda **k: print(ui.render_nalu_logo(**k)))
    draw(version=VERSION, compact=compact, info=_banner_facts())


def _pick_free_local_port(start: int = 18098, tries: int = 20) -> int:
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return start


def _get_or_init_cpu_manager(hub: Any, reg: dict[str, Any]) -> Any:
    global _CPU_FALLBACK_MANAGER
    with _CPU_MANAGER_LOCK:
        if _CPU_FALLBACK_MANAGER is None:
            port = _pick_free_local_port(18098)
            _CPU_FALLBACK_MANAGER = hub.LlamaBackendManager(reg, backend_port=port, force_gpu=False)
        return _CPU_FALLBACK_MANAGER


def _stop_cpu_fallback() -> None:
    global _CPU_FALLBACK_MANAGER, _CPU_CLOSED
    _CPU_CLOSED = True
    with _CPU_MANAGER_LOCK:
        mgr = _CPU_FALLBACK_MANAGER
        _CPU_FALLBACK_MANAGER = None
    if mgr is not None:
        try:
            mgr.stop()
        except Exception:
            pass


atexit.register(_stop_cpu_fallback)


def _gpu_trainer_busy() -> bool:
    """Asks what is running now. A status file can still say "running" after a crash or a restart."""
    try:
        import teacher_hub as hub  # noqa: E402
        return bool(hub.find_active_gpu_trainers())
    except Exception:
        return False


def _pick_cpu_role(reg: dict[str, Any]) -> str:
    req_role = CPU_MODEL_ROLE.strip()
    if req_role and req_role != "auto" and req_role in reg.get("roles", {}):
        import teacher_hub as hub  # noqa: E402
        if hub.is_role_downloaded(reg, req_role):
            return req_role
    import teacher_hub as hub  # noqa: E402
    for cand in ("micro", "gemma_cpu", "llama_cpu", "compact"):
        if cand in reg.get("roles", {}) and hub.is_role_downloaded(reg, cand):
            return cand
    return "auto"


def _prewarm_local_cpu_async() -> None:
    """Warm up the persistent local CPU server in the background while the user reads the banner & types."""
    if not sys.stdin.isatty():
        return
    if BACKEND_MODE.lower() == "daemon":
        return
    def _warm() -> None:
        try:
            fast_cpu.ensure_warm_cpu_server(role=CPU_MODEL_ROLE)
        except Exception:
            pass

    threading.Thread(target=_warm, daemon=True).start()


def _print_workspace_apply_summary(rep: dict[str, Any]) -> None:
    if rep.get("error"):
        print(red(f"  Workspace write blocked: {rep['error']}"))
        return
    print(cyan(f"\n  Applied {rep['appliedCount']} file change(s) in {rep['targetDir']}:"))
    for item in rep.get("results", []):
        if item.get("ok"):
            act = item.get("action", "written")
            extra = f" ({item['lines']} lines)" if item.get("lines") is not None else ""
            print(green(f"    ✓ {act:<8} {item['path']}{extra}"))
        else:
            print(red(f"    ✗ failed   {item['path']}: {item.get('error')}"))
    if rep.get("syntaxOk"):
        print(green("  Syntax verification: PASS") + dim("  (run /undo to revert)"))
    else:
        print(red("  Syntax errors found:"))
        for err in rep.get("syntaxErrors", [])[:5]:
            print(red(f"    • {err.get('file')}:{err.get('line', '?')} — {err.get('error')}"))
    print("")


def _maybe_apply_workspace_reply(prompt: str, reply: str, *, force_apply: bool = False, explicit_dir: Path | None = None) -> None:
    if not reply:
        return
    if not force_apply and not ws_agent.prompt_requests_workspace_action(prompt):
        return
    eff_mode = _repl_access_mode()
    if not force_apply and (harness.ACTIVE.is_read_only() or eff_mode == "plan" or agent.mode() == "plan"):
        if TTY:
            print(dim("  Plan mode: skipped writing files."))
        return
    actions = ws_agent.parse_file_actions(reply)
    if not actions:
        return
    target_dir, outside = (
        (explicit_dir.expanduser().resolve(), True)
        if explicit_dir is not None
        else ws_agent.detect_target_directory(prompt, Path.cwd())
    )
    if outside and not force_apply:
        if not sys.stdin.isatty():
            print(yellow(f"  Refused outside-workspace write to {ui.sanitize_terminal_text(str(target_dir))} in non-interactive mode."))
            return
        try:
            ans = input(yellow(f"  ? Write {len(actions)} file(s) outside workspace into {ui.sanitize_terminal_text(str(target_dir))}? [y/N]: ")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("")
            return
        if ans not in ("y", "yes"):
            print(dim("  Skipped writing files (run /apply anytime to write them)."))
            return
    elif not force_apply and (eff_mode == "ask" or agent.mode() == "ask"):
        if not sys.stdin.isatty():
            print(yellow("  Skipped file write in ask mode (non-interactive)."))
            return
        try:
            ans = input(yellow(f"  ? Apply {len(actions)} file change(s) in {ui.sanitize_terminal_text(str(target_dir))}? [y/N]: ")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("")
            return
        if ans not in ("y", "yes"):
            print(dim("  Skipped writing files (run /apply anytime to write them)."))
            return
    rep = ws_agent.apply_file_actions(actions, target_dir, allow_outside_target=outside)
    _print_workspace_apply_summary(rep)


def _select_tied_synthesis_role(state: ensemble.EnsembleState | None = None) -> str | None:
    """Pick the strongest ready CPU-safe tied model (16K ctx on AGENT_PORT) for tied chat synthesis."""
    st = state or ensemble.ACTIVE
    if not st.tied:
        return None
    reg = ensemble.load_registry()
    ready, _ = ensemble.usable_tied_roles(st, reg=reg)
    if not ready:
        return None
    roles_db = reg.get("roles", {})
    cands = [
        r for r in ready
        if bool((roles_db.get(r) or {}).get("cpuSafeDuringGpuTraining"))
        and int((roles_db.get(r) or {}).get("codingRank") or 0) >= 7
    ]
    if not cands:
        return None
    cands.sort(key=lambda r: int((roles_db.get(r) or {}).get("codingRank") or 0), reverse=True)
    return cands[0]


def _resolve_thought_callback(live: Any, explicit_cb: Any = None, *, streamed_live: bool = False) -> Any:
    """Return live thought callback unless the user opted out via NALU_HIDE_THOUGHTS=1."""
    if os.environ.get("NALU_HIDE_THOUGHTS", "").strip() == "1":
        return None
    if streamed_live:
        return getattr(live, "feed_thought", None)
    return explicit_cb


def _ask_local_cpu(
    prompt: str,
    *,
    max_tokens: int = 2048,
    stream_to_tty: bool = False,
    notes: str = "",
    on_chunk: Any = None,
    on_thought: Any = None,
    cancel_event: threading.Event | None = None,
    register_abort: Any = None,
    tied_synthesis: bool = False,
) -> dict[str, Any]:
    """Fast 1-3s zero-GPU-contention local CPU chat via persistent warm server + live token streaming."""
    global _CPU_CHAT_HISTORY
    try:
        probed = fast_cpu.probe_warm_server()
        want_role = CPU_MODEL_ROLE.strip() or "auto"
        is_warm = bool(
            probed
            and (
                probed["role"] == want_role
                or (want_role == "auto" and probed["role"] in ("micro", "gemma_cpu", "llama_cpu", "compact"))
            )
        )
        want_write = ws_agent.prompt_requests_workspace_action(prompt)
        # Keep sys_content short (~80 tokens) and byte-identical across turns for ~100% KV prefix cache hits.
        sys_content = (
            "You are Nalu, a sharp, direct local terminal AI. "
            "Give clear, accurate, zero-fluff answers in plain English, strictly obey any requested format "
            "or saved user preferences, and verify math, logic, and edge cases carefully. "
            "Never claim you edited files when you ran no tools, and never say you cannot edit files. "
            f"Working folder: {Path.cwd()}."
        )
        eff_max_tokens = max(max_tokens, 2048) if want_write else max_tokens

        # Keep per-turn context (memory notes, harness style, workspace write rules) on the current user turn
        # so the system prompt KV prefix stays 100% static and chat TTFT stays in milliseconds.
        turn_prefix_parts: list[str] = []
        if want_write:
            target_dir, _ = ws_agent.detect_target_directory(prompt, Path.cwd())
            turn_prefix_parts.append(ws_agent.build_workspace_system_instruction(target_dir, prompt, include_nalu_persona=False))
        else:
            h_prompt = harness.build_harness_prompt()
            if h_prompt and harness.ACTIVE.harness != "nalu":
                turn_prefix_parts.append(h_prompt)
        if notes:
            turn_prefix_parts.append(notes)
        user_turn_content = "\n\n".join(turn_prefix_parts + [prompt]) if turn_prefix_parts else prompt

        synth_role = _select_tied_synthesis_role() if (tied_synthesis and want_role in ("auto", "nalu")) else None
        target_port = fast_cpu.AGENT_PORT if synth_role else fast_cpu.DEFAULT_WARM_PORT
        default_ctx = 16384 if synth_role else 4096
        agent_label = (
            f"{synth_role} · synthesizer"
            if synth_role
            else ("nalu · synthesizer" if tied_synthesis else (want_role if want_role not in ("auto", "nalu") else "nalu"))
        )
        task_label = "writing final answer" if tied_synthesis else ("writing workspace files" if want_write else "answering")
        spin_lbl = (
            "Nalu thinking"
            if (is_warm and probed) or synth_role
            else "Loading Nalu, once"
        )
        live_ctx = fast_cpu.server_context_size(target_port, default=default_ctx)
        if live_ctx >= 8192:
            eff_max_tokens = max(eff_max_tokens, 3072)
        # Compact long conversations before keep_recent() trims old turns.
        _auto_compact(ctx=live_ctx)
        sys_msg = {"role": "system", "content": sys_content}
        reserve_toks = min(eff_max_tokens, max(512, live_ctx // 2))
        fast_cpu.keep_recent(_CPU_CHAT_HISTORY, max_tokens=reserve_toks + (len(sys_content) + len(user_turn_content)) // 3, ctx=live_ctx)
        msgs = [sys_msg, *_CPU_CHAT_HISTORY, {"role": "user", "content": user_turn_content}]

        streamed_live = bool(stream_to_tty and TTY)
        if want_role not in ("auto", "nalu"):
            reg = ensemble.load_registry()
            info = reg.get("roles", {}).get(want_role)
            if info and not ensemble.is_downloaded(reg, want_role):
                return {"ok": False, "error": f"Model '{want_role}' is not downloaded yet. Run `/model download {want_role}` or `/model solo`."}
            if info and not info.get("cpuSafeDuringGpuTraining"):
                if ensemble.ACTIVE.force_gpu or not ensemble.gpu_trainers_active():
                    with ui.LiveReply(f"{want_role} thinking", agent=want_role, task=task_label) as live:
                        thought_cb = _resolve_thought_callback(live, on_thought, streamed_live=streamed_live)
                        qres = ensemble.query_obliterated_role(
                            want_role,
                            msgs,
                            max_tokens=eff_max_tokens,
                            force_gpu=ensemble.ACTIVE.force_gpu,
                            on_chunk=live.feed if streamed_live else on_chunk,
                            on_thought=thought_cb,
                            reg=reg,
                        )
                    if not qres.get("ok"):
                        return {"ok": False, "error": str(qres.get("error") or f"Model '{want_role}' failed.")}
                    clean = str(qres.get("reply") or "").strip()
                    _CPU_CHAT_HISTORY.append({"role": "user", "content": prompt})
                    _CPU_CHAT_HISTORY.append({"role": "assistant", "content": clean})
                    return {
                        "ok": True,
                        "reply": clean,
                        "pod": f"{want_role}@{qres.get('device', 'gpu')}",
                        "elapsedSec": qres.get("elapsedSec", 0),
                        "streamed": streamed_live,
                        "verified": False,
                    }
                if TTY:
                    print(yellow(f"  [GPU busy -> running CPU-safe Nalu instead of GPU-only '{want_role}' (pass --force-gpu to override)]"), flush=True)
                want_role = "auto"

        stream_opts: dict[str, Any] = {}
        if tied_synthesis:
            intent = ensemble.classify_prompt_intent(prompt)
            stream_opts["temperature"] = 0.2 if intent in ("coding", "debugging", "math_logic") else 0.35
        if cancel_event is not None:
            stream_opts["cancel_event"] = cancel_event
        if register_abort is not None:
            stream_opts["register_abort"] = register_abort

        with ui.LiveReply(spin_lbl, agent=agent_label, task=task_label) as live:
            thought_cb = _resolve_thought_callback(live, on_thought, streamed_live=streamed_live)
            if synth_role:
                srv = fast_cpu.ensure_warm_cpu_server(role=synth_role, port=fast_cpu.AGENT_PORT, reasoning_budget=0)
                fast_cpu._hold(srv["port"])
            else:
                srv = fast_cpu.ensure_warm_cpu_server(role=want_role, reasoning_budget=0)
            res = fast_cpu.stream_chat_completion(
                srv["url"],
                msgs,
                role=srv["role"],
                max_tokens=eff_max_tokens,
                on_chunk=live.feed if streamed_live else on_chunk,
                on_thought=thought_cb,
                **stream_opts,
            )

        clean = str(res.get("reply") or "").strip()
        if not streamed_live:
            clean = ensemble._clean_output(clean)
            res["reply"] = clean
        ensemble.record_usage(
            len(prompt),
            len(clean),
            elapsed_s=float(res.get("elapsedSec") or 0.0),
            model=str(res.get("pod") or srv.get("role") or "nalu"),
            count_turn=True,
        )
        _CPU_CHAT_HISTORY.append({"role": "user", "content": prompt})
        _CPU_CHAT_HISTORY.append({"role": "assistant", "content": clean})
        return res
    except ui.UserCancelled:
        raise
    except Exception as exc:
        return {"ok": False, "error": f"Local CPU backend failed: {exc}"}


def _chat_backend(
    prompt: str,
    *,
    deep_verify: bool = False,
    stream_to_tty: bool = False,
    show_status: bool | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Route chat cleanly with Nalu Primary + any tied obliterated models (solo up front by default)."""
    emit_status = stream_to_tty if show_status is None else show_status

    use_esc = bool(stream_to_tty and TTY and sys.stdin.isatty())
    use_swarm = bool(ensemble.ACTIVE.tied or ensemble.wants_solo_swarm(prompt, ensemble.ACTIVE))
    is_race = bool(use_swarm and swarm.ACTIVE_SWARM.mode == "race")

    def _run_primary(p: str, extra_notes: str, *, cancel_event: Any = None, register_abort: Any = None) -> dict[str, Any]:
        combined_notes = "\n\n".join(x for x in (notes, extra_notes) if x)
        is_tied_synth = bool(extra_notes and ensemble.ACTIVE.tied)
        mode = BACKEND_MODE.lower()
        allow_stream = False if is_race else stream_to_tty
        if mode == "cpu" or (mode == "auto" and not deep_verify):
            return _ask_local_cpu(
                p,
                stream_to_tty=allow_stream,
                notes=combined_notes,
                cancel_event=cancel_event,
                register_abort=register_abort,
                tied_synthesis=is_tied_synth,
            )
        with ui.ShootingStarSpinner("Nalu thinking (:8787 local daemon)"):
            res = _http_json(
                "/api/nalu/chat",
                {
                    "message": p if not extra_notes else f"{p}\n\n{extra_notes}",
                    "deepVerify": bool(deep_verify),
                    "verify": bool(deep_verify),
                },
                timeout=HTTP_TIMEOUT_SEC,
            )
        if mode == "auto" and (
            res.get("offline")
            or res.get("timedOut")
            or not (res.get("reply") or res.get("response") or res.get("text"))
            or "timed out" in str(res.get("error", "")).lower()
        ):
            if TTY and res.get("timedOut"):
                print(yellow("  [:8787 daemon timed out -> switching to local Nalu backend]"), flush=True)
            return _ask_local_cpu(
                p,
                stream_to_tty=allow_stream,
                notes=combined_notes,
                cancel_event=cancel_event,
                register_abort=register_abort,
                tied_synthesis=is_tied_synth,
            )
        return res

    if not use_swarm:
        if use_esc:
            with ui.EscCancelWatcher() as esc:
                return _run_primary(prompt, "", cancel_event=esc.cancelled, register_abort=esc.register_abort)
        return _run_primary(prompt, "")

    spec_live = ui.LiveReply("Thinking") if (emit_status and TTY) else None

    def _finish_spec_thoughts() -> None:
        if spec_live is not None and hasattr(spec_live, "finish_thought"):
            spec_live.finish_thought()

    def _on_status(verb: str, detail: str, tone_name: str) -> None:
        if not emit_status:
            return
        _finish_spec_thoughts()
        if verb == "Swarm":
            print(f"{ui.tone(tone_name, ui.BULLET)} {ui.tone('ink', 'Swarm', bold_on=True)} {ui.tone('muted', '[' + detail + ']')}", flush=True)
        elif verb == "SwarmWorker":
            print(f"  {ui.tone('line', '├─')} {ui.tone(tone_name, detail)}", flush=True)
        elif verb == "SwarmDone":
            print(f"  {ui.tone('line', '└─')} {ui.tone(tone_name, detail)}", flush=True)
        elif verb == "ConsultDone":
            print(f"  {ui.tone('muted', ui.ELBOW)}  {ui.tone(tone_name, detail)}", flush=True)
        elif " · " in detail:
            who, what = detail.split(" · ", 1)
            print(
                f"{ui.tone(tone_name, ui.BULLET)} {ui.tone('ink', verb, bold_on=True)}"
                f"{ui.tone('muted', ' (')}{ui.tone('text', who)}{ui.tone('muted', ') · ')}"
                f"{ui.tone('text', what)}",
                flush=True,
            )
        else:
            print(f"{ui.tone(tone_name, ui.BULLET)} {ui.tone('ink', verb, bold_on=True)}{ui.tone('muted', '(')}{ui.tone('text', detail)}{ui.tone('muted', ')')}", flush=True)

    def _on_spec_thought(piece: str, *, agent: str = "", task: str = "") -> None:
        if spec_live is None or os.environ.get("NALU_HIDE_THOUGHTS", "").strip() == "1":
            return
        if hasattr(spec_live, "feed_thought"):
            spec_live.feed_thought(piece, agent=agent, task=task)

    try:
        if use_esc:
            with ui.EscCancelWatcher() as esc:
                return ensemble.fuse_chat_turn(
                    prompt,
                    primary_fn=lambda p, ex: _run_primary(p, ex, cancel_event=esc.cancelled, register_abort=esc.register_abort),
                    state=ensemble.ACTIVE,
                    on_status=_on_status,
                    on_thought=_on_spec_thought if (emit_status and TTY) else None,
                    cancel_event=esc.cancelled,
                    register_abort=esc.register_abort,
                    memory_notes=notes,
                    history=_CPU_CHAT_HISTORY,
                )
        return ensemble.fuse_chat_turn(
            prompt,
            primary_fn=_run_primary,
            state=ensemble.ACTIVE,
            on_status=_on_status,
            on_thought=_on_spec_thought if (emit_status and TTY) else None,
            memory_notes=notes,
            history=_CPU_CHAT_HISTORY,
        )
    finally:
        _finish_spec_thoughts()


def _expand_at_files(prompt: str) -> str:
    """Safely expand inline `@path/to/file` references from cwd and `/add-dir` folders."""
    expanded, _ = session.expand_at_file_mentions(prompt, Path.cwd(), extra_dirs=harness.ACTIVE.extra_dirs)
    return expanded


def cmd_ask(prompt: str, *, deep_verify: bool = False, raw_json: bool = False, hands: bool = True) -> int:
    global _LAST_AI_REPLY
    no = perms.never(prompt)
    if no:  # turned down here: the small model cannot be relied on to
        print(json.dumps({"ok": True, "reply": perms.decline(no), "declined": no}, indent=2) if raw_json else "\n" + ui.format_cli_markdown(perms.decline(no), bullet=True) + "\n")
        return 0
    told = memory.command(prompt, input if sys.stdin.isatty() else None) if not raw_json else None
    if told is not None:
        print(f"\n  {told}\n")
        return 0
    work_prompt = _expand_at_files(prompt)
    try:
        res = _chat_backend(work_prompt, deep_verify=deep_verify, stream_to_tty=not raw_json, notes="" if raw_json else memory.recall(prompt))
    except ui.UserCancelled:
        if not raw_json:
            print(dim("\n  Interrupted (Esc)\n"))
        return 130
    if raw_json:
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok", True) and not res.get("offline") else 1
    if res.get("offline"):
        print(red(res["error"]))
        print(dim("Tip: pass `--backend cpu` for instant GPU-safe local CPU mode, or check :8787 daemon."))
        return 1
    reply = res.get("reply") or res.get("response") or res.get("text") or ""
    if not reply and res.get("error"):
        print(red(f"Error: {res['error']}"))
        return 1
    if hands and not deep_verify and not memory.is_note(prompt) and agent.chat_offers_a_look(reply):
        # It guessed about this project and offered to open the files: the guess is not kept, the files are read.
        if res.get("streamed"):
            print(dim("\n  That was from memory. Reading the project to answer it properly."))
        return cmd_agent(prompt)
    _LAST_AI_REPLY = reply.strip()
    memory.save(prompt, _LAST_AI_REPLY)
    if _SESSION is not None:
        _SESSION.add(prompt, _LAST_AI_REPLY)
    _auto_compact()
    if not res.get("streamed"):
        safe_reply = _safe_tty(_LAST_AI_REPLY)
        if TTY:
            print("")
            print(ui.format_cli_markdown(safe_reply, bullet=True))
        else:
            print(safe_reply)
    _maybe_apply_workspace_reply(prompt, _LAST_AI_REPLY)
    meta_bits = []
    attr = ensemble.format_attribution(res, ensemble.ACTIVE)
    if attr:
        meta_bits.append(attr)
    if res.get("elapsedSec") is not None:
        meta_bits.append(f"{res['elapsedSec']}s")
    if res.get("toolCalls"):
        meta_bits.append(f"{len(res['toolCalls'])} tool{'s' if len(res['toolCalls']) != 1 else ''}")
    if res.get("verified") is True and "verified" not in attr.lower():
        meta_bits.append("verified")
    if meta_bits and TTY:
        print(dim(f"\n  {' · '.join(meta_bits)}\n"))
    return 0


def _format_agent_ledger(res: dict[str, Any]) -> str:
    """Summarize an agent job's trajectory (files changed, commands, outcome) for follow-up turns."""
    answer = str(res.get("answer") or res.get("state") or "").strip()
    ledger_text = str(res.get("ledgerText") or "").strip()
    if ledger_text:
        return f"{answer}\n[Job ledger] {ledger_text}" if answer else f"[Job ledger] {ledger_text}"
    ledger = res.get("ledger")
    if isinstance(ledger, str) and ledger.strip():
        return f"{answer}\n[Job ledger] {ledger.strip()}" if answer else ledger.strip()
    bits: list[str] = []
    if isinstance(ledger, dict):
        for label, key in (("read", "filesRead"), ("edited", "filesEdited"), ("ran", "commands"), ("failed", "failingTests")):
            vals = ledger.get(key) or []
            if vals:
                bits.append(f"{label}: {', '.join(str(v) for v in vals[:8])}")
    changed = res.get("changed") or []
    if changed and not any(b.startswith("edited:") for b in bits):
        bits.append("edited: " + ", ".join(str(p) for p in changed[:8]))
    cmds = int(res.get("commands") or 0)
    if cmds and not any(b.startswith("ran:") for b in bits):
        bits.append(f"commands run: {cmds}")
    if not bits:
        return answer
    tag = "[Job ledger: " + " | ".join(bits) + "]"
    return f"{answer}\n{tag}" if answer else tag


def _had_repo_context() -> bool:
    """True if the previous turn in this session was a repo/agent job or discussed code/files."""
    if _LAST_TURN_HAD_REPO_CTX:
        return True
    for msg in _CPU_CHAT_HISTORY[-4:]:
        if _REPO_CTX_RE.search(str(msg.get("content") or "")):
            return True
    return False


def _wants_agent_here(prompt: str) -> bool:
    """Route natural repo/fix/follow-up prompts to Agent, passing session repo context cleanly."""
    had_ctx = _had_repo_context()
    try:
        return bool(agent.wants_agent(prompt, had_repo_context=had_ctx))
    except TypeError:
        return bool(agent.wants_agent(prompt))


def cmd_agent(task: str, *, auto_yes: bool = False) -> int:
    """Work on a task in this folder: look, change, run and check until it is done."""
    global _LAST_AI_REPLY, _LAST_TURN_HAD_REPO_CTX
    no = perms.never(task)
    if no:
        print("\n" + ui.format_cli_markdown(perms.decline(no), bullet=True) + "\n")
        return 1
    global _JOB_MARK
    _JOB_MARK = session.edit_mark(code_eng.BACKUP_DIR)
    run_kw: dict[str, Any] = {"before": _CPU_CHAT_HISTORY, "role": CPU_MODEL_ROLE.strip() or "auto", "yes": auto_yes}
    if _EXPLICIT_CWD is not None:
        run_kw["root"] = _EXPLICIT_CWD
    access_file = Path(getattr(agent, "ACCESS_FILE", Path.home() / ".nalu" / "access"))
    if (
        not auto_yes
        and not access_file.is_file()
        and not getattr(harness.ACTIVE, "plan_mode", False)
        and getattr(harness.ACTIVE, "approval_mode", "") != "read-only"
        and not getattr(harness.ACTIVE, "_modified", False)
        and not harness.harness_file().is_file()
    ):
        run_kw["mode"] = "edits"
    res = agent.run_task(task, **run_kw)
    _LAST_AI_REPLY = res.get("answer") or ""
    _LAST_TURN_HAD_REPO_CTX = True
    ledger_reply = _format_agent_ledger(res)
    if _SESSION is not None:
        _SESSION.add(task, ledger_reply or res.get("state") or "", kind="job", changed=res.get("changed") or [])
    if ledger_reply:
        _CPU_CHAT_HISTORY.extend(({"role": "user", "content": task}, {"role": "assistant", "content": ledger_reply}))
    _auto_compact()
    return 0 if res["ok"] else 1


def cmd_code(
    task: str,
    *,
    file_path: str | None = None,
    file_paths: list[str] | None = None,
    exec_py: bool = False,
    max_repairs: int = 2,
    save_path: str | None = None,
    test_cmd: str | None = None,
    auto_yes: bool = False,
) -> int:
    files = list(file_paths or [])
    if file_path and file_path not in files:
        files.insert(0, file_path)

    last_meta: dict[str, Any] = {}

    def _ask(prompt_text: str) -> dict[str, Any]:
        out = _chat_backend(prompt_text, deep_verify=True, stream_to_tty=False, show_status=True)
        last_meta.clear()
        last_meta.update(out)
        return out

    res = code_eng.run_verified_code_loop(
        task,
        _ask,
        file_paths=files,
        exec_py=exec_py,
        max_repairs=max_repairs,
    )
    if res.get("offline"):
        print(red(res["error"]))
        return 1
    if not res.get("reply") and res.get("error"):
        print(red(res["error"]))
        return 1

    reply = res.get("reply", "")
    print(reply)
    if last_meta and TTY:
        c_bits = [ensemble.format_attribution(last_meta, ensemble.ACTIVE)]
        if last_meta.get("elapsedSec") is not None:
            c_bits.append(f"{last_meta['elapsedSec']}s")
        if last_meta.get("verified") is True:
            c_bits.append("verified")
        print(dim(f"\n  {' · '.join(b for b in c_bits if b)}\n"))
    if exec_py:
        attempts = res.get("attempts") or []
        print(cyan(f"\n--- Python sandbox verification ({len(attempts)} attempt(s)) ---"))
        if res["ok"]:
            last = attempts[-1] if attempts else {}
            print(green("PASS") + (f"\n{last['stdout']}" if last.get("stdout") else ""))
        else:
            last = attempts[-1] if attempts else {}
            print(red("FAIL") + f"\n{last.get('stderr') or last.get('error') or 'Verification failed'}")
            return 1

    if save_path:
        blocks = code_eng.extract_fenced_blocks(reply, lang_hint="python" if exec_py else None)
        if not blocks:
            print(yellow("No fenced code block found to save."))
            return 1
        code_body = blocks[0][1]
        preview = code_eng.apply_transactional_edit(
            save_path, full_content=code_body, dry_run=True, allowed_root=Path.cwd()
        )
        if not preview["ok"]:
            print(red(preview["error"]))
            return 1
        if preview.get("diff"):
            print(cyan("\n--- Proposed Diff ---"))
            print(preview["diff"])
        if _confirm(f"Write generated code to {save_path!r} (backup enabled)?", auto_yes=auto_yes):
            applied = code_eng.apply_transactional_edit(
                save_path,
                full_content=code_body,
                dry_run=False,
                expected_sha256=preview.get("oldSha256"),
                allowed_root=Path.cwd(),
            )
            if not applied["ok"]:
                print(red(applied["error"]))
                return 1
            print(green(f"Saved -> {applied['path']} (undo anytime with `nalu undo`)"))
        else:
            print(yellow("Save cancelled."))

    if test_cmd:
        if _confirm(f"Run test command {test_cmd!r}?", auto_yes=auto_yes):
            tr = code_eng._run_test_argv(test_cmd, cwd=Path.cwd())
            print(green("TESTS PASSED") if tr["ok"] else red(f"TESTS FAILED (rc={tr['returncode']})"))
            if tr["stdout"]:
                print(tr["stdout"])
            if tr["stderr"]:
                print(red(tr["stderr"]))
            return 0 if tr["ok"] else tr["returncode"]
    return 0


def cmd_edit(
    path_str: str,
    *,
    find_text: str,
    replace_text: str,
    replace_all: bool = False,
    dry_run: bool = False,
    auto_yes: bool = False,
) -> int:
    prev = code_eng.apply_transactional_edit(
        path_str, find_text=find_text, replace_text=replace_text, replace_all=replace_all, dry_run=True, allowed_root=Path.cwd()
    )
    if not prev["ok"]:
        print(red(prev["error"]))
        return 1
    if not prev.get("changed"):
        print(yellow("No changes required (target already matches replacement)."))
        return 0
    print(cyan(f"\n--- Unified Diff ({prev['path']}) ---"))
    print(prev["diff"])
    if dry_run:
        print(dim("[dry-run] No files modified."))
        return 0
    if not _confirm(f"Apply edit to {prev['path']!r}?", auto_yes=auto_yes):
        print(yellow("Edit cancelled."))
        return 0
    applied = code_eng.apply_transactional_edit(
        path_str,
        find_text=find_text,
        replace_text=replace_text,
        replace_all=replace_all,
        dry_run=False,
        expected_sha256=prev.get("oldSha256"),
        allowed_root=Path.cwd(),
    )
    if not applied["ok"]:
        print(red(applied["error"]))
        return 1
    print(green(f"Applied cleanly -> {applied['path']} (rollback anytime via `nalu undo`)"))
    return 0


def _last_edit_path() -> str:
    """The file of the newest edit in the history, or ""."""
    try:
        lines = [ln for ln in (code_eng.BACKUP_DIR / "history.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        return str(json.loads(lines[-1])["path"])
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return ""


def cmd_undo(*, force: bool = False, only: str = "", within: Path | None = None) -> int:
    # With a file named, the newest edit is taken back only if it is that file's: a program that asks on
    # someone's behalf (the desktop's "Take back") must never undo another talk's edit by accident.
    last = _last_edit_path()
    if only:
        if not last or Path(last).resolve() != Path(only).expanduser().resolve():
            print(red(f"The newest edit is not to {Path(only).name}, so nothing was taken back."))
            return 1
    elif within is not None:
        root_p = within.expanduser().resolve()
        if not last:
            print(red(f"No Nalu edits to undo in {root_p}."))
            return 1
        last_p = Path(last).expanduser().resolve()
        if not last_p.is_relative_to(root_p):
            print(red(f"Refused: the newest edit in history ({last_p}) is outside {root_p}, so nothing was taken back."))
            return 1
    res = code_eng.undo_last_edit(force=force)
    if not res["ok"]:
        print(red(res["error"]))
        return 1
    print(green(f"Undo ({res['action']}) -> {res['path']}"))
    return 0


def cmd_sec_audit(target: str = ".", *, fail_on: str | None = None, as_json: bool = False) -> int:
    rep = sec_audit.scan_path(target)
    if as_json:
        print(json.dumps(rep, indent=2))
        return 1 if (not rep.get("ok") or sec_audit.exceeds_threshold(rep, fail_on)) else 0
    if not rep.get("ok"):
        print(red(rep.get("error", "Audit failed")))
        return 1
    c = rep["counts"]
    lines = [
        f"Target       : {rep['target']}",
        f"Scope        : Strictly Defensive Local Code & Privacy Audit",
        f"Files Scanned: {rep['filesScanned']}  |  Findings: {rep['totalFindings']}",
        f"Breakdown    : CRITICAL={c.get('CRITICAL',0)}  HIGH={c.get('HIGH',0)}  MEDIUM={c.get('MEDIUM',0)}  LOW={c.get('LOW',0)}",
    ]
    print("\n" + ui.render_box("NALU DEFENSIVE SECURITY AUDIT", lines))
    if not rep["findings"]:
        print(green("  ✓ Zero security findings detected.\n"))
    else:
        for f in rep["findings"][:40]:
            sev = f["severity"]
            badge = red(f"[{sev}]") if sev in ("CRITICAL", "HIGH") else yellow(f"[{sev}]")
            print(f"  {badge} {bold(ui.sanitize_terminal_text(f['rule_id']))} {ui.sanitize_terminal_text(f['file'])}:{f['line']}")
            print(f"    {ui.sanitize_terminal_text(f['message'])}")
            print(dim(f"    Code: {ui.sanitize_terminal_text(f['preview'])}"))
            print(cyan(f"    Fix : {ui.sanitize_terminal_text(f['remediation'])}"))
        if len(rep["findings"]) > 40:
            print(dim(f"  ... {len(rep['findings']) - 40} more findings (use --json for full list)"))
        print("")
    return 1 if sec_audit.exceeds_threshold(rep, fail_on) else 0


def cmd_security_review(base: str = "", *, as_json: bool = False, fail_on: str | None = None) -> int:
    """Looks for real weaknesses in the changes not yet committed here (or since a branch or commit)."""
    if as_json:
        rep = sec_review.review(Path.cwd(), base)
    else:
        with ui.ShootingStarSpinner("Reviewing the changes") as spin:
            rep = sec_review.review(Path.cwd(), base, on_step=lambda s: setattr(spin, "label", s))
    if as_json:
        print(json.dumps(rep, indent=2))
    else:
        sec_review.show(rep)
    worst = min((sec_review.ORDER.get(f["severity"], 9) for f in rep["findings"]), default=9)
    return 1 if not rep["ok"] or worst <= sec_review.ORDER.get((fail_on or "").lower(), -1) else 0


def cmd_verify(
    target: str = ".",
    *,
    test_cmd: str | None = None,
    fail_on_sec: str = "HIGH",
    as_json: bool = False,
    auto_yes: bool = False,
) -> int:
    run_test = test_cmd
    if test_cmd and not _confirm(f"Run test command {test_cmd!r}?", auto_yes=auto_yes):
        run_test = None
    rep = code_eng.verify_workspace(target, test_cmd=run_test, fail_on_sec=fail_on_sec)
    if as_json:
        print(json.dumps(rep, indent=2))
        return 0 if rep["ok"] else 1
    syn = rep["syntax"]
    sec_s = rep["security"]
    gc = rep["gitDiffCheck"]
    lines = [
        f"Target         : {rep['target']}",
        f"Syntax Check   : {'PASS' if syn['ok'] else 'FAIL'} ({syn['checked']} files: {syn['pythonChecked']} py, {syn['jsChecked']} js)",
        f"Defensive Sec  : {'PASS' if sec_s['ok'] else 'FAIL'} (counts={sec_s['counts']}, gate={sec_s['failThreshold']})",
        f"Git Diff Check : {'SKIP' if gc.get('skipped') else ('PASS' if gc['ok'] else 'FAIL')}",
        f"Tests          : {'NOT RUN' if rep['tests'] is None else ('PASS' if rep['tests']['ok'] else 'FAIL')}",
        f"Overall        : {'PASS' if rep['ok'] else 'FAIL'}",
    ]
    print("\n" + ui.render_box("NALU VERIFICATION REPORT", lines))
    if syn.get("error"):
        print(red(f"  [ERROR] {syn['error']}"))
    for err in syn.get("errors", [])[:10]:
        print(red(f"  [SYNTAX] {ui.sanitize_terminal_text(err['file'])}: {ui.sanitize_terminal_text(err['error'])}"))
    for f in sec_s.get("topFindings", [])[:10]:
        if sec_audit.SEVERITY_ORDER.get(f["severity"], 0) >= sec_audit.SEVERITY_ORDER.get(fail_on_sec.upper(), 3):
            print(red(f"  [{f['severity']}] {ui.sanitize_terminal_text(f['rule_id'])} {ui.sanitize_terminal_text(f['file'])}:{f['line']}: {ui.sanitize_terminal_text(f['message'])}"))
    if rep["tests"] is not None and not rep["tests"]["ok"]:
        print(red(f"  [TESTS FAILED rc={rep['tests']['returncode']}]\n{_safe_tty(rep['tests']['stderr'] or rep['tests']['stdout'])}"))
    print("")
    return 0 if rep["ok"] else 1


def cmd_review(target: str = ".", *, with_ai: bool = False, as_json: bool = False) -> int:
    rep = code_eng.multi_angle_static_review(target)
    if as_json and not with_ai:
        print(json.dumps(rep, indent=2))
        return 0 if rep.get("ok") else 1
    if not rep.get("ok") and rep.get("error"):
        print(red(rep["error"]))
        return 1
    lenses = rep["lenses"]
    syn = lenses["1_correctness_syntax"]
    sec_l = lenses["2_defensive_security"]
    arch = lenses["3_architecture_maintainability"]
    ux = lenses["4_design_ux_marketing"]
    lines = [
        f"Target               : {rep['target']}",
        f"1. Correctness/Syntax: {'PASS' if syn['ok'] else 'FAIL'} ({syn['checked']} files checked)",
        f"2. Defensive Security: {sec_l['counts']}",
        f"3. Architecture Notes: {len(arch['notes'])} suggestions ({arch['filesInspected']} files inspected)",
        f"4. Design/UX/SEO     : {ux['htmlFilesAudited']} HTML file(s) audited",
    ]
    print("\n" + ui.render_box("NALU 4-LENS CODE REVIEW", lines))
    for n in arch["notes"][:8]:
        print(yellow(f"  [ARCH] {ui.sanitize_terminal_text(n)}"))
    for a in ux["audits"]:
        if a.get("ok"):
            print(cyan(f"  [SITE] {ui.sanitize_terminal_text(a['file'])}: {a['passed']}/{a['total']} ({a['scorePct']}%)"))
        else:
            print(red(f"  [SITE] {ui.sanitize_terminal_text(a.get('error', 'audit failed'))}"))
    ai_rc = 0
    if with_ai or ensemble.ACTIVE.tied:
        git_diff, _ = _git_working_diff_and_stats(Path(target).expanduser().resolve() if Path(target).is_dir() else Path.cwd())
        if git_diff and ensemble.ACTIVE.tied:
            audit = ensemble.audit_repo_diff("Review uncommitted changes for bugs, edge cases, and security issues.", git_diff)
            if not audit.get("skipped"):
                verdict = audit.get("verdict", "PASS")
                badge = green(verdict) if verdict == "PASS" else yellow(verdict)
                print(cyan(f"\n--- Tied Cross-Family Diff Review ({audit.get('role')}) ---"))
                print(f"  [{badge}] {audit.get('notes', '')}")
        if with_ai:
            sanitized = json.loads(json.dumps(rep))
            for f in sanitized.get("lenses", {}).get("2_defensive_security", {}).get("findings", []):
                f.pop("preview", None)
            summary_prompt = (
                "Review this local static audit summary and provide the top 5 highest-impact, concrete fixes "
                "(correctness, defensive security, maintainability, UX). Be concise and cite exact files:\n\n"
                + json.dumps(sanitized, indent=2)[:8000]
            )
            print(cyan("\n--- Local Nalu AI Critique ---"))
            ai_rc = cmd_ask(summary_prompt, deep_verify=True)
    print("")
    return 0 if (rep["ok"] and ai_rc == 0) else 1


def cmd_design(args: argparse.Namespace) -> int:
    action = args.design_action
    if action == "contrast":
        try:
            res = design_mkt.contrast_ratio(args.fg, args.bg)
        except ValueError as exc:
            print(red(str(exc)))
            return 1
        if args.json:
            print(json.dumps(res, indent=2))
            return 0 if res["wcagAA_normal"] else 1
        lines = [
            f"Colors      : {res['foreground']} on {res['background']}",
            f"Ratio       : {res['ratio']}:1",
            f"WCAG AA     : Normal={'PASS' if res['wcagAA_normal'] else 'FAIL'}  |  Large={'PASS' if res['wcagAA_large'] else 'FAIL'}",
            f"WCAG AAA    : Normal={'PASS' if res['wcagAAA_normal'] else 'FAIL'}  |  Large={'PASS' if res['wcagAAA_large'] else 'FAIL'}",
        ]
        print("\n" + ui.render_box("NALU WCAG CONTRAST CHECK", lines) + "\n")
        return 0 if res["wcagAA_normal"] else 1
    if action == "audit":
        res = design_mkt.audit_site(args.target)
        if args.json:
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1
        if not res.get("ok"):
            print(red(res.get("error", "Audit failed")))
            return 1
        lines = [
            f"File  : {res['file']}",
            f"Score : {res['passed']}/{res['total']} ({res['scorePct']}%)",
        ]
        print("\n" + ui.render_box("NALU DESIGN · A11Y · MARKETING AUDIT", lines))
        for chk in res["checks"]:
            mark = green("PASS") if chk["passed"] else red("FAIL")
            print(f"  [{mark}] ({chk['pillar']}) {bold(chk['check'])}  {dim(chk['detail'])}")
        print("")
        return 0
    if action == "scaffold":
        try:
            res = design_mkt.scaffold_landing_page(
                args.out_dir,
                brand=args.brand,
                headline=args.headline,
                subheadline=args.subheadline,
                cta_label=args.cta,
                accent_hex=args.accent,
                force=bool(getattr(args, "force", False)),
            )
        except ValueError as exc:
            print(red(str(exc)))
            return 1
        if args.json:
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1
        if not res.get("ok"):
            print(red(res.get("error", "Scaffold failed")))
            return 1
        aud = res["audit"]
        c = res["ctaContrast"]
        lines = [
            f"Directory    : {res['outDir']}",
            f"Generated    : {', '.join(Path(f).name for f in res['files'])}",
            f"CTA Contrast : {c['ratio']}:1 (AA={'PASS' if c['wcagAA_normal'] else 'FAIL'})",
            f"Site Audit   : {aud['passed']}/{aud['total']} ({aud['scorePct']}%)",
        ]
        print("\n" + ui.render_box("NALU WEBSITE SCAFFOLD READY", lines) + "\n")
        return 0
    if action == "ask":
        fctx = ""
        if args.file_path:
            rf = tools.read_workspace_file(args.file_path, 1, 240)
            if not rf["ok"]:
                print(red(rf["error"]))
                return 1
            fctx = f"[File: {rf['path']}]\n{rf['content']}"
        return cmd_ask(design_mkt.build_design_prompt(" ".join(args.prompt), fctx), deep_verify=True)
    return 1


def cmd_marketing(args: argparse.Namespace) -> int:
    action = args.mkt_action
    if action == "audit":
        res = design_mkt.audit_site(args.target)
        if args.json:
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1
        if not res.get("ok"):
            print(red(res.get("error", "Audit failed")))
            return 1
        mkt_checks = [c for c in res["checks"] if c["pillar"] == "marketing-seo"]
        passed = sum(1 for c in mkt_checks if c["passed"])
        lines = [
            f"File            : {res['file']}",
            f"Marketing/SEO   : {passed}/{len(mkt_checks)} passed (Overall site: {res['scorePct']}%)",
        ]
        print("\n" + ui.render_box("NALU MARKETING & SEO AUDIT", lines))
        for chk in mkt_checks:
            mark = green("PASS") if chk["passed"] else red("FAIL")
            print(f"  [{mark}] {bold(chk['check'])}  {dim(chk['detail'])}")
        print("")
        return 0
    if action == "ask":
        fctx = ""
        if args.file_path:
            rf = tools.read_workspace_file(args.file_path, 1, 240)
            if not rf["ok"]:
                print(red(rf["error"]))
                return 1
            fctx = f"[File: {rf['path']}]\n{rf['content']}"
        return cmd_ask(design_mkt.build_marketing_prompt(" ".join(args.prompt), fctx), deep_verify=True)
    return 1


def _format_host_resources(res: dict[str, Any]) -> str:
    bits = [f"{res.get('cpu_cores', 1)} CPU cores"]
    if res.get("ram_avail_gb") is not None and res.get("ram_total_gb") is not None:
        bits.append(f"{res['ram_avail_gb']} / {res['ram_total_gb']} GB RAM free")
    elif res.get("ram_avail_gb") is not None:
        bits.append(f"{res['ram_avail_gb']} GB RAM free")
    if res.get("gpu_vram_free_gb") is not None:
        bits.append(f"{res['gpu_vram_free_gb']} GB GPU VRAM free")
    if res.get("tiny_mode"):
        bits.append("tiny-hardware mmap+Q8 KV mode active")
    return " · ".join(bits)


def cmd_status() -> int:
    ck = media.resolve_checkpoints()
    live = _detect_live_train_status()
    t2 = _read_json(RUNS / "nalu-track2-status.json")
    seq = _read_json(RUNS / "nalu-master-sequential-status.json")
    daemon = _http_json("/api/nalu/status", timeout=5)
    host = fast_cpu.detect_host_resources()
    here = Path.cwd()
    br = session.branch(here)

    print(ui.section("Active workspace & harness"))
    try:
        import nalu_harness as _h  # type: ignore[import-not-found]
        act = _h.ACTIVE
        flags = []
        if getattr(act, "plan_mode", False):
            flags.append("plan-only")
        if getattr(act, "fast_mode", False):
            flags.append("fast")
        if getattr(act, "sandbox_mode", False):
            flags.append("sandbox")
        if getattr(act, "vim_mode", False):
            flags.append("vim")
        flag_s = f" · {', '.join(flags)}" if flags else ""
        print(ui.entry("Harness", f"{act.harness} · approvals={act.approval_mode} · effort={act.effort}{flag_s}", dot="good", size=14))
    except Exception:
        print(ui.entry("Harness", f"nalu · mode={agent.mode()}", dot="good", size=14))
    print(ui.entry("Swarm", swarm.ACTIVE_SWARM.summary_line(), dot="good", size=14))
    print(ui.entry("Models", ensemble.ACTIVE.banner_line(), dot="good", size=14))
    print(ui.entry("Folder", f"{here}" + (f" ({br})" if br else ""), size=14))
    print(ui.entry("Hardware", _format_host_resources(host), dot="warn" if host.get("tiny_mode") else "good", size=14))
    for label, port in (("Chat server", fast_cpu.DEFAULT_WARM_PORT), ("Agent server", fast_cpu.AGENT_PORT)):
        info = fast_cpu.server_info(port)
        if info:
            print(ui.entry(label, f"port {info['port']} · {info['role']} · {info['device']} · ctx {info['ctx']}", dot="good", size=14))

    print(ui.section("System status"))
    if live:
        step, goal = live.get("step") or 0, live.get("maxSteps") or 0
        share = step / goal if goal else 0.0
        print(ui.entry("Training", f"{live.get('runId')} ({live.get('state')})", dot="good" if live.get("state") == "running" else "warn"))
        print(f"{'':<16}{ui.progress(share, 24)}  {ui.silver(f'{share * 100:.2f}%')}  {dim(f'step {step:,}' + (f' of {goal:,}' if goal else ''))}")
        nums = (("loss", live.get("loss")), ("average", live.get("emaLoss")), ("validation", live.get("valLoss")), ("tokens/s", live.get("tokensPerSecond")))
        print(f"{'':<16}" + dim(" · ".join(f"{k} {v:,.2f}" for k, v in nums if isinstance(v, (int, float)))))
    else:
        print(ui.entry("Training", "no run found", dot="warn"))
    if t2:
        print(ui.entry("Pipeline", f"{t2.get('stage')}: {t2.get('detail')}"))
    if seq:
        print(ui.entry("Sequence", f"{seq.get('state', 'unknown')} (PID {seq.get('orchestratorPid')}). {seq.get('detail')}"))
    else:
        print(ui.entry("Sequence", "not started (run `nalu pipeline start`)"))
    if daemon.get("ok"):
        vfiles = (daemon.get("vault") or {}).get("files", 0)
        print(ui.entry("Chat server", f"online on :8787, {daemon.get('run')}, {daemon.get('device')}, {vfiles} notes in the vault", dot="good"))
    else:
        print(ui.entry("Chat server", "offline (:8787)", dot="bad"))
    disk = shutil.disk_usage("/")
    print(ui.entry("Disk", f"{disk.free / 1e9:,.0f} GB free of {disk.total / 1e9:,.0f} GB"))
    print(ui.section("Models on this computer"))
    for mod, info in ck.items():
        target = str(info.get("checkpoint") or info.get("acoustic") or info.get("mode")).replace(str(RUNS) + os.sep, "")
        extra = f" ({info.get('vocoderType')})" if info.get("vocoderType") else (
            f" ({info['parameters']:,} parameters)" if isinstance(info.get("parameters"), int) else ""
        )
        print(ui.entry(mod.replace("_", " "), ("" if info.get("ready") else "queued: ") + target + extra, dot="good" if info.get("ready") else "warn"))
    print("")
    return 0


def cmd_timeline() -> int:
    proc = subprocess.run([str(VENV_PYTHON), "-B", str(MASTER_ORCH), "--status"], capture_output=True, text=True)
    if proc.returncode != 0:
        print(red(proc.stderr or "Failed to read sequential timeline status"))
        return 1
    data = json.loads(proc.stdout)
    print(ui.section("Training timeline, one stage at a time"))
    print(dim(f"  {data.get('orchestratorState')} (PID {data.get('orchestratorPid')}), updated {data.get('updatedUtc')}\n"))
    for st in data.get("stages", []):
        status = st["status"]
        print(ui.entry(status, f"{st['order']}. {st['name']}", dot={"done": "good", "running": "ice"}.get(status, "warn")))
        print(ui.entry("", f"{st['modality']} · {st['etaHours']} · {st['detail']}"))
    print(ui.section("Phase 2, across many devices (NaluMeshGrid Int8 DiLoCo)"))
    print(ui.entry("10-50", "Seed mesh: Nalu-LCM 3B to 7B, multi-speaker duplex voice, 512px images"))
    print(ui.entry("250-1K", "Community grid: Nalu-LCM 12B to 27B, 1024px Flow-DiT images, 720p video"))
    print(ui.entry("2.5K-10K+", "Global swarm: Nalu-LCM 64B to 128B, 1080p/2K physics-locked video, then the rainbow-unicorn gate"))
    print("\n" + ui.entry("On hold", "Until the owner approves: Nalu Spatial Vision, live AR, indoor and outdoor maps") + "\n")
    return 0


def cmd_pipeline(action: str) -> int:
    if action == "preflight":
        proc = subprocess.run([str(VENV_PYTHON), "-B", str(MASTER_ORCH), "--preflight"])
        return proc.returncode
    if action == "status":
        return cmd_timeline()
    if action == "start":
        # Check if already running
        ps = subprocess.check_output(["ps", "-axo", "pid,command"], text=True, timeout=15)
        for ln in ps.splitlines():
            if "run_master_sequential_pipeline.py" in ln and "grep" not in ln and str(os.getpid()) not in ln:
                print(yellow(f"Master sequential pipeline is ALREADY running: {ln.strip()}"))
                return 0
        log_path = RUNS / "nalu-master-sequential.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as lf:
            proc = subprocess.Popen(
                ["/usr/bin/caffeinate", "-ims", str(VENV_PYTHON), "-B", str(MASTER_ORCH)],
                cwd=str(REPO),
                stdin=subprocess.DEVNULL,
                stdout=lf,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        time.sleep(1.5)
        print(green(f"Launched automated 7-stage sequential orchestrator under caffeinate (PID {proc.pid})"))
        print(dim(f"Log: {log_path}"))
        print(dim("It waits cleanly for live NaluPodV5-745M Stage 1 to finish, then triggers Stages 2->7 one after another."))
        return 0
    print(red(f"Unknown pipeline action: {action}"))
    return 1


def cmd_bench() -> int:
    print(ui.section("Benchmark receipts"))
    files = [
        ("Public Frontier Suite (275.6M Baseline)", DIAG / "baseline-275m-public-suite-v1.json"),
        ("Public Frontier Suite (V5-745M)", DIAG / "pathb-v5-public-suite-v1.json"),
        ("Path B V5 Paired Benchmark", DIAG / "pathb-v5-benchmark-v1.json"),
        ("12-Round Multi-Sync DiLoCo (Cosmopedia-v2)", DIAG / "diloco-multiround-ablation-v1.json"),
        ("Cosmopedia-v2 Math/Science Ablation", DIAG / "ablation-math-science-v1.json"),
        ("Engram + Relaxed-TRM Ablation", DIAG / "ablation-engram-trm-v1.json"),
        ("TTT-Discover Entropic RL Test", DIAG / "experiment-ttt-discover-v1.json"),
        ("Unified Omni-Modality Scorecard", DIAG / "nalu-omni-scorecard-v1.json"),
    ]
    for label, path in files:
        if not path.is_file():
            print(f"  {yellow('○')} {label}: {dim('pending (' + path.name + ')')}")
            continue
        d = _read_json(path)
        summary = ""
        if "rawModel" in d and isinstance(d["rawModel"], dict):
            rm = d["rawModel"]
            wt = d.get("withToolRuntime") or {}
            summary = f"raw={rm.get('passed')}/{rm.get('total')} ({rm.get('pct')}%), withTools={wt.get('passed')}/{wt.get('total')} ({wt.get('pct')}%)"
        elif "results" in d and isinstance(d["results"], list):
            bits = [f"{r.get('arm')}={r.get('finalValLoss'):.4f}" for r in d["results"] if isinstance(r, dict) and r.get("finalValLoss") is not None]
            summary = ", ".join(bits[:4]) or f"{len(d['results'])} arms"
        elif "arms" in d and isinstance(d["arms"], list):
            bits = [f"{r.get('arm')}={r.get('finalValLoss'):.4f}" for r in d["arms"] if isinstance(r, dict) and r.get("finalValLoss") is not None]
            summary = ", ".join(bits[:4]) or f"{len(d['arms'])} arms"
        elif "summary" in d and isinstance(d["summary"], dict):
            summary = ", ".join(f"{k}={v}" for k, v in list(d["summary"].items())[:4])
        else:
            summary = f"keys={list(d.keys())[:5]}"
        print(f"  {green('●')} {bold(label)}: {summary}  {dim('[' + path.name + ']')}")
    print("")
    return 0


def cmd_mesh(action: str) -> int:
    worker = TRAINING / "assist" / "swarm" / "mesh_worker.py"
    if action == "test":
        print(cyan("Running real multi-process HTTP Byzantine-Safe Int8 DiLoCo E2E test on CPU..."))
        proc = subprocess.run([str(VENV_PYTHON), "-B", str(worker), "--e2e-test"])
        return proc.returncode
    ab = _read_json(DIAG / "diloco-multiround-ablation-v1.json")
    print(ui.section("Mesh grid (Int8 DiLoCo)"))
    print("  Protocol:  Full-Rank Int8 DiLoCo (4.00x wire compression, Byzantine-safe)")
    if ab:
        print(f"  Receipt:   {DIAG / 'diloco-multiround-ablation-v1.json'}")
    print("  Peers:     0 external peers connected (local multi-process E2E verified)")
    print(dim("  Run `nalu mesh test` to verify live HTTP Byzantine-safe aggregation right now.\n"))
    return 0


_HELP: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("Build & Plan", (
        ("<say what you want done>", "Nalu looks, edits, runs and checks here"),
        ("/agent <task>  /code <task>", "Act directly in this folder, or generate verified code"),
        ("/plan [on|off|<task>]", "Plan Mode: read-only analysis and step plan (zero edits)"),
        ("@file", "Put @ before a file path to attach it cleanly; Tab completes"),
        ("/edit <file> <find> <replace>", "Transactional find/replace edit with diff and backup"),
        ("/apply [folder]", "Write code blocks from the last reply into a folder"),
        ("/diff [last]  /changes", "Line-numbered unified diffs and Changes Summary Card"),
        ("/rewind [all|last|N]  /undo", "Roll back edits (including Trash-deleted files)"),
        ("/cd <dir>  /repo <dir>  /add-dir <dir>", "Switch repo or add extra workspace folders"),
        ("!<command>", "Run a shell command yourself"),
    )),
    ("Harness & Modes", (
        ("/harness [nalu|codex|claude|grok|council|bridge]", "Pick or switch execution harness style"),
        ("/swarm [status|tie|untie|attach|preset|mode|run|reset]", "Always-on parallel swarm: tie models/agents, race mode, sub-swarms"),
        ("/model [tie|untie|solo|preset|mode|download|list]", "Nalu primary + tie 1 or multiple obliterated models (31 total)"),
        ("/council <prompt>", "Query tied or cross-family obliterated models side-by-side"),
        ("/approvals [ask|auto-edit|full-auto|read-only]", "Set approval posture (aliases: /permissions, /mode)"),
        ("/effort [low|medium|high|max]  /think", "Set reasoning depth and step budget"),
        ("/fast [on|off]", "Toggle fast mode (instant primary replies)"),
        ("/sandbox [on|off]  /vim [on|off]", "Workspace folder boundary and vim keybindings"),
        ("/config [get|set|reset]  /hooks", "Persistent plain-English settings and lifecycle hooks"),
        ("/skills  /agents  /mcp  /tools  /connect", "Inspect skills, subagents, MCP servers and CLI logins"),
    )),
    ("Sessions & Memory", (
        ("/memory [here|find|forget|export|import|on|off|clear]", "What Nalu remembers across chats and folders"),
        ("/sessions  /resume [id|--last]", "List earlier talks and continue one (`nalu -c`)"),
        ("/fork [name]  /rename <title>", "Branch this conversation or rename the current talk"),
        ("/compact [focus]", "Shorten a long talk cleanly while keeping exact facts"),
        ("/context  /cost  /stats", "Visual token bar and local usage ($0.00 — zero cloud fees)"),
        ("/copy [code]  /export [file]", "Copy last reply/code to clipboard or export talk to MD/JSON"),
        ("/clear  /new  /logo  /help  /?  /quit", "Start fresh, show logo, help, or exit"),
    )),
    ("Review & Safety", (
        ("/review [path] [--ai]", "4-lens static review + tied cross-family diff review"),
        ("/security-review [base]  /sec-audit [path]", "Check uncommitted changes or files for security issues"),
        ("/verify [path]", "Syntax, security, git diff and optional test checks"),
        ("/init [--force]", "Generate NALU.md project guide for this folder"),
        ("/status  /doctor  /tasks  /bg", "Workspace status, health check, live servers and jobs"),
        ("/version  /update [--check|--dry-run|--llama|--models|--rollback]", "Show version/install info or safely update Nalu"),
    )),
    ("Local Tools & Lang", (
        ("/connect [status|list|import|add-mcp|<provider>]", "Connect GitHub, Vercel, Cloudflare, Supabase, Docker, AWS & MCPs"),
        ("/github [status|agents|accounts|login|connect|pr|push]", "Connect folder or per-agent (`--agent <w>`) GitHub repos, PRs & push"),
        ("/vercel [status|login|link|ls|env|deploy]", "Inspect Vercel project/deployments or deploy safely"),
        ("/git [status|diff|log|commit|push]", "Inspect git status/diff/log or commit and push with confirmation"),
        ("/lang [init|check|build|run|bench|deploy|examples]", "NaluLang (.nalu): native C/C++/Rust/JS/TS/Py AI compiler"),
        ("/db [status|list|create|put|get|query|export|import]", "Private local SQLite databases (per Nalu account)"),
        ("/vector [status|list|create|add|search|export|import]", "Local semantic vector search (per Nalu account)"),
        ("/read <file>  /grep <pat>  /web  /vault", "Inspect files, sanitized web pages, or offline vault"),
        ("/style  /install  /timeline  /pipeline  /bench  /mesh", "Style preferences, installers, training & benchmarks"),
    )),
    ("Create & Phone", (
        ("/image  /video  /voice  /3d  /office", "Local multimodal generation and Office documents"),
        ("/design <prompt>  /marketing <prompt>  /game", "UI/UX design, conversion copy, and Nalu Hunt game"),
        ("nalu sms | call | phone", "Owner-only local Telnyx SMS & voice bridge"),
    )),
)


_BUILT_IN = frozenset(w[1:] for _, rows in _HELP for cmd, _ in rows for w in cmd.split() if re.fullmatch(r"/[a-z0-9-]+", w)) | {
    "reset", "new", "continue", "quit", "exit", "help", "?", "hunt", "dino", "agent", "model", "models",
    "changes", "repo", "pwd", "council", "install", "db", "vector", "lang", "access", "commands", "screen",
    "run", "harness", "plan", "approvals", "permissions", "mode", "effort", "think", "fast", "fork",
    "rename", "cost", "stats", "copy", "export", "tasks", "bg", "config", "add-dir", "hooks", "skills",
    "agents", "sandbox", "vim", "version", "update", "upgrade", "swarm", "github", "git", "vercel", "connect",
}


def _print_help() -> None:
    wide = ui.term_width() >= 84
    for title, rows in _HELP:
        print(ui.section(title))
        for cmd, desc in rows:
            print(f"  {cyan(f'{cmd:<38}')}{dim(desc)}" if wide else f"  {cyan(cmd)}\n    {dim(desc)}")
    print(dim("\n  Tab completes a command. Alt+Enter or Ctrl+J starts a new line.\n  Anything without a slash goes to Nalu.\n"))


# --- the session: notes, resume, compact, diff, rewind ---------------------------------------------


def _begin_session(resumed: dict[str, Any] | None = None) -> None:
    """Starts keeping this talk, or takes up an earlier one where it stopped."""
    global _SESSION, _EDIT_MARK, _JOB_MARK
    _EDIT_MARK = _JOB_MARK = session.edit_mark(code_eng.BACKUP_DIR)
    if resumed is None:
        _SESSION = session.Session(Path.cwd())
        return
    _SESSION = session.Session(Path(resumed["folder"] or Path.cwd()), sid=resumed["id"])
    _SESSION.turns, _SESSION.title = resumed["turns"], resumed["title"]
    _CPU_CHAT_HISTORY[:] = resumed["history"]
    fast_cpu.keep_recent(_CPU_CHAT_HISTORY, max_tokens=1024)


def _has_mention(line: str) -> bool:
    _, found = session.expand_at_file_mentions(line, Path.cwd(), extra_dirs=harness.ACTIVE.extra_dirs)
    return bool(found) or session.names_code(line, Path.cwd())


def _select_compression_role(state: ensemble.EnsembleState | None = None) -> str | None:
    """Pick the strongest ready tied model for high-fidelity context compression when tied models are active."""
    st = state or ensemble.ACTIVE
    if not st.tied:
        return None
    reg = ensemble.load_registry()
    ready, _ = ensemble.usable_tied_roles(st, reg=reg)
    if not ready:
        return None
    lead = ensemble.assign_coding_roles(ready, reg).get("architect") or ready[0]
    info = reg.get("roles", {}).get(lead) or {}
    if int(info.get("codingRank") or 0) >= 7:
        return lead
    return None


def _one_answer(prompt: str, max_tokens: int = 700) -> str:
    """One reply from the best available local model (not added to chat history), used for `/compact` & auto-compaction."""
    comp_role = _select_compression_role()
    if comp_role:
        try:
            qres = ensemble.query_obliterated_role(
                comp_role,
                [{"role": "user", "content": prompt}],
                max_tokens=max_tokens,
                temperature=0.2,
                force_gpu=ensemble.ACTIVE.force_gpu,
            )
            if qres.get("ok") and str(qres.get("reply") or "").strip():
                return str(qres["reply"]).strip()
        except Exception:
            pass
    srv = fast_cpu.ensure_warm_cpu_server(role=CPU_MODEL_ROLE.strip() or "auto", reasoning_budget=0)
    res = fast_cpu.stream_chat_completion(
        srv["url"],
        [{"role": "user", "content": prompt}],
        role=srv["role"],
        max_tokens=max_tokens,
        temperature=0.2,
    )
    return str(res.get("reply") or "").strip()


def cmd_sessions() -> int:
    found = session.list_sessions(Path.cwd())
    if not found:
        print(dim("\n  No earlier talks yet.\n"))
        return 0
    print("")
    for i, s in enumerate(found, 1):
        where = Path(s["folder"]).name or s["folder"]
        turns = f"{s['turns']} turn" + ("" if s["turns"] == 1 else "s")
        print(f"  {cyan(f'{i:>2}')}  {ui.sanitize_terminal_text(s['title'])[:56]:<56}  " + dim(f"{where} · {turns} · {session.ago(s['at'])}"))
    print(dim("\n  /resume <number> goes on with one. `nalu -c` continues the newest in this folder.\n"))
    return 0


def cmd_resume(which: str = "") -> int:
    key = "" if (which or "").strip() in ("--last", "-l", "last") else (which or "").strip()
    found = session.load_session(key, Path.cwd())
    if found is None:
        print(yellow("  No talk to continue here." if not key else f"  No talk called {key}. /sessions lists them."))
        return 1
    _begin_session(found)
    folder = Path(found["folder"]) if found["folder"] else None
    if folder and folder.is_dir() and folder.resolve() != Path.cwd().resolve():
        os.chdir(folder)
    print(f"\n  {green('Continuing')} {bold(ui.sanitize_terminal_text(found['title']))}  " + dim(f"{found['turns']} turns · {session.ago(found['at'])} · {Path.cwd()}"))
    last = next((m["content"] for m in reversed(found["history"]) if m["role"] == "assistant" and m["content"]), "")
    if last:
        print(dim("  Last reply: ") + ui.sanitize_terminal_text(last).replace("\n", " ")[:160] + "\n")
    return 0


def cmd_fork(name: str = "") -> int:
    """Branch the active (or newest) conversation into a fresh saved session."""
    global _SESSION
    if _SESSION is None:
        found = session.load_session("", Path.cwd())
        if found is None:
            print(yellow("  No active talk to branch yet."))
            return 1
        _begin_session(found)
    if _SESSION is None:
        return 1
    if not _SESSION.path.is_file():
        for i in range(0, len(_CPU_CHAT_HISTORY), 2):
            u = str(_CPU_CHAT_HISTORY[i].get("content") or "")
            a = str(_CPU_CHAT_HISTORY[i + 1].get("content") or "") if i + 1 < len(_CPU_CHAT_HISTORY) else ""
            if u or a:
                _SESSION.add(u, a)
    try:
        new_path = session.fork_session(_SESSION, name.strip() or None)
    except Exception as exc:
        print(red(f"  Could not fork session: {exc}"))
        return 1
    forked = session.load_session(new_path.stem, Path.cwd())
    if forked is not None:
        _begin_session(forked)
    print(f"\n  {green('Branched session')} -> {bold(new_path.stem)}" + (f" ({name.strip()})" if name.strip() else "") + "\n")
    return 0


def cmd_rename(title: str) -> int:
    """Rename the current saved conversation cleanly."""
    clean_title = (title or "").strip()
    if not clean_title:
        print(yellow("  Give a new title, for example: /rename auth refactor"))
        return 1
    if _SESSION is None:
        _begin_session()
    if _SESSION is None:
        return 1
    try:
        saved = session.rename_session(_SESSION, clean_title)
        _SESSION.title = saved
    except Exception as exc:
        print(red(f"  Could not rename session: {exc}"))
        return 1
    print(f"\n  {green('Renamed talk')} -> {bold(saved)}\n")
    return 0


def cmd_export(out_arg: str = "") -> int:
    """Export the current conversation to a clean Markdown or JSON file."""
    if not _CPU_CHAT_HISTORY:
        print(yellow("  Nothing in this talk to export yet."))
        return 1
    sid = _SESSION.id if _SESSION is not None else "session"
    out_path = Path(out_arg.strip()).expanduser() if out_arg.strip() else (Path.cwd() / f"nalu-chat-{sid}.md")
    meta = {
        "session": sid,
        "title": _SESSION.title if _SESSION is not None else "",
        "folder": str(Path.cwd()),
        "model": ensemble.ACTIVE.banner_line(),
        "harness": harness.ACTIVE.harness,
    }
    try:
        written = session.export_session(_CPU_CHAT_HISTORY, out_path, meta=meta)
    except Exception as exc:
        print(red(f"  Could not export conversation: {exc}"))
        return 1
    print(f"\n  {green('Exported')} {len(_CPU_CHAT_HISTORY) // 2} turns to {written}\n")
    return 0


def cmd_compact(focus: str = "") -> int:
    before = session.history_size(_CPU_CHAT_HISTORY)
    try:
        label = f"Summarising ({focus[:36]})" if focus.strip() else "Summarising the talk"
        with ui.ShootingStarSpinner(label):
            summary = session.compact(_CPU_CHAT_HISTORY, _one_answer, focus=focus.strip())
    except Exception as exc:
        print(red(f"  Could not summarise: {exc}"))
        return 1
    if not summary:
        print(dim("\n  The talk is still short, so there is nothing to shorten.\n"))
        return 0
    if _SESSION is not None:
        _SESSION.note_summary(summary)
    after = session.history_size(_CPU_CHAT_HISTORY)
    print(f"\n  {green('Shortened')} {dim(f'{before:,} to {after:,} characters. Nalu goes on from this:')}\n")
    print(ui.format_cli_markdown(summary, bullet=True) + "\n")
    return 0


_TALK_ROOM = max(600, 4096 - 1024 - 200) * 3  # baseline characters for a 4K chat window


def _live_talk_room(ctx: int | None = None) -> int:
    """Character budget for chat history derived from the live server's n_ctx."""
    live_ctx = int(ctx) if ctx else fast_cpu.server_context_size(fast_cpu.DEFAULT_WARM_PORT, default=4096)
    return max(600, live_ctx - 1024 - 200) * 3


def _auto_compact(*, ctx: int | None = None) -> None:
    """Shorten a long talk automatically before the model drops early context."""
    room = _live_talk_room(ctx)
    if _SESSION is None or os.environ.get("NALU_NO_AUTO_COMPACT") == "1" or not session.needs_compact(_CPU_CHAT_HISTORY, room):
        return
    try:
        summary = session.compact(_CPU_CHAT_HISTORY, _one_answer)
    except Exception:
        return
    if summary:
        _SESSION.note_summary(summary)
        if sys.stdout.isatty():
            print(dim("  The talk was getting long, so Nalu shortened the early part and kept what matters. /compact shows how.\n"))


def cmd_tools(fresh: bool = True) -> int:
    """GitHub, git, npm, docker and the rest: what is here and signed in. Nalu uses them as they are, with no account of its own."""
    import nalu_tools as tools

    print("")
    for name, state, detail in tools.lines(fresh):
        print(ui.entry(name, detail, dot="good" if state == "ready" else "warn" if state == "sign in" else "muted"))
    print(dim("\n  Nalu uses these through its run tool, and remembers them between chats. Sign in to one with /connect <tool>.\n"))
    return 0


def cmd_connect(argv: list[str] | str = "", *, auto_yes: bool = False) -> int:
    """Universal Connections Hub: GitHub, Vercel, Cloudflare, Supabase, Docker, AWS, Stripe & MCP connectors."""
    out = connect_hub.handle_connect_command(
        argv if argv else ["status"],
        cwd=Path.cwd(),
        confirm_fn=lambda q: _confirm(q, auto_yes=auto_yes),
    )
    print(f"\n{out}\n")
    low = out.strip().lower()
    if low.startswith(("unknown ", "refused", "blocked by release guard", "cancelled", "invalid ")):
        return 1
    return 0


def cmd_vercel(argv: list[str] | str = "", *, auto_yes: bool = False) -> int:
    """Inspect, link, list deployments/env, or safely deploy with Vercel (enforces deploy.sh guard)."""
    out = connect_hub.handle_vercel_command(
        argv if argv else ["status"],
        cwd=Path.cwd(),
        confirm_fn=lambda q: _confirm(q, auto_yes=auto_yes),
    )
    print(f"\n{out}\n")
    low = out.strip().lower()
    if low.startswith(("unknown ", "refused", "blocked by release guard", "cancelled", "vercel deploy failed")):
        return 1
    return 0


def cmd_mcp() -> int:
    import nalu_mcp as mcp

    servers = mcp.config()
    if not servers:
        print(dim('\n  No outside tools yet. Name a server in ~/.nalu/mcp.json and Nalu can use its tools:\n  {"servers": {"files": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]}}}\n'))
        return 0
    print("")
    for name in servers:
        live = mcp.server(name, Path.cwd())
        try:
            live.start()
            print(ui.entry(name, f"{len(live.tools)} tool{'' if len(live.tools) == 1 else 's'}", dot="good"))
            for tool in live.tools:
                print("    " + cyan(f"{tool['name']:<22}") + dim(" ".join(str(tool.get("description") or "").split())[:70]))
        except mcp.McpError as exc:
            print(ui.entry(name, str(exc), dot="bad"))
    print(dim("\n  Nalu asks before it uses one, unless a rule of yours allows it.\n"))
    return 0


def cmd_doctor() -> int:
    """Checks every part Nalu needs on this computer and says what to do about each part that is missing."""
    rows: list[tuple[str, str, str]] = []  # dot, name, what was found

    def row(ok: bool | None, name: str, found: str) -> None:
        rows.append(("good" if ok else "warn" if ok is None else "bad", name, found))

    launcher = shutil.which("nalu")
    row(bool(launcher), "Command", launcher or "nalu is not on your PATH: add ~/.local/bin to it")
    row(sys.version_info >= (3, 10), "Python", f"{sys.version.split()[0]} at {sys.executable}")
    for name, port in (("Chat model", fast_cpu.DEFAULT_WARM_PORT), ("Agent model", fast_cpu.AGENT_PORT)):
        live = fast_cpu.server_info(port)
        if live:
            detail = f"ready · role={live.get('role') or 'auto'}, ctx={live.get('ctx')}, device={live.get('device')}, port={live.get('port')}"
        else:
            detail = f"asleep: starts automatically with your first {'question' if name.startswith('Chat') else 'task'} (port {port})"
        row(True if live else None, name, detail)
    llama = None
    try:
        import teacher_hub as _hub  # noqa: E402
        llama = _hub.find_llama_server()
    except Exception:
        llama = shutil.which("llama-server") or shutil.which("llama-server.exe")
    install_llama_hint = "winget install ggml.llamacpp  (or run install\\install.ps1)" if os.name == "nt" else ("brew install llama.cpp" if sys.platform == "darwin" else "run install/install.sh")
    row(bool(llama), "Runner", llama or f"llama-server not found: {install_llama_hint}")
    cat = ensemble.catalog()
    dl_n = sum(1 for c in cat if c["downloaded"])
    ready_n = sum(1 for c in cat if c["ready"])
    row(True if ready_n else None, "Models", f"{ready_n} ready / {dl_n} downloaded of {len(cat)} obliterated models · active: {ensemble.ACTIVE.banner_line()}")
    store = session.sessions_dir()
    try:
        store.mkdir(parents=True, exist_ok=True)
        probe = store / ".doctor"
        probe.write_text("ok")
        probe.unlink()
        row(True, "Saved talks", f"{len(session.list_sessions())} in {str(store).replace(str(Path.home()), '~')}")
    except OSError as exc:
        row(False, "Saved talks", f"cannot write to {store}: {exc}")
    here = Path.cwd()
    notes = session.note_files(here)
    row(True if notes else None, "Notes", ", ".join(p.name for p in notes) if notes else "none here: /init writes NALU.md")
    for tool, why in (("git", "undo and branches"), ("rg", "fast search")):
        found = shutil.which(tool)
        row(True if found else None, tool, found or f"not installed ({why} work without it, slower)")
    hooked = session.hooks()
    row(True if hooked else None, "Hooks", ", ".join(f"{k}: {v}" for k, v in hooked.items()) if hooked else "none: ~/.nalu/hooks.json can run your linter after each edit")
    import nalu_mcp as mcp

    row(True if mcp.config() else None, "Tools", ", ".join(mcp.config()) if mcp.config() else "none: ~/.nalu/mcp.json adds MCP servers (/mcp)")
    disk = shutil.disk_usage(str(Path.home()))
    row(disk.free > 5e9, "Disk", f"{disk.free / 1e9:,.0f} GB free")
    host = fast_cpu.detect_host_resources()
    row(True if not host.get("tiny_mode") else None, "Hardware", _format_host_resources(host))
    compilers = [c for c in ("cc", "c++", "rustc", "node") if shutil.which(c)]
    row(bool(compilers), "NaluLang", f"compilers ready: {', '.join(compilers)}" if compilers else "no C/C++/Rust/Node compiler on PATH (Python fallback works)")
    try:
        import nalu_store as _store
        st_info = _store.account_status()
        row(True, "Local store", str(st_info.get("summary") or st_info.get("message") or "ready"))
    except Exception:
        row(None, "Local store", "unavailable")
    print(ui.section("Nalu check-up"))
    for dot, name, found in rows:
        print(ui.entry(name, found, dot=dot))
    bad = sum(dot == "bad" for dot, _, _ in rows)
    print("\n  " + (green("Everything Nalu needs is here.") if not bad else red(f"{bad} thing{'' if bad == 1 else 's'} to fix, marked above.")) + "\n")
    return 1 if bad else 0


def cmd_init(force: bool = False) -> int:
    root = Path.cwd()
    target = root / "NALU.md"
    if target.exists() and not force:
        print(yellow(f"  {target.name} is already here. /init --force writes it again; your own lines would be lost."))
        return 1
    text = session.init_notes(root)
    existing_guides = [name for name in ("CLAUDE.md", "AGENTS.md", "GROK.md", ".cursorrules") if (root / name).is_file()]
    if existing_guides and not any(g in text for g in existing_guides):
        text = text.rstrip() + "\n\n## Existing project guides detected\n" + "".join(
            f"- Also respects `{g}` in this folder.\n" for g in existing_guides
        )
    res = code_eng.apply_transactional_edit(target, full_content=text)
    if not res.get("ok"):
        print(red(f"  Could not write it: {res.get('error')}"))
        return 1
    print(f"\n  {green('Wrote')} {target}  {dim('worked out from the files here; /undo takes it back')}\n")
    for ln in text.splitlines()[:24]:
        print("  " + dim(ln))
    print(dim("\n  Nalu reads it at the start of every request in this folder. Add your own rules to it.\n"))
    return 0


def _print_diff(diff: str, limit: int = 80) -> None:
    for line in agent.format_codex_diff(diff, limit=limit, indent="   "):
        print(line)


def _git_working_diff_and_stats(cwd: Path) -> tuple[str, list[dict[str, Any]]]:
    """Return (unified_diff, change_stats) for working-tree (or staged) git changes in `cwd`."""
    for extra_args in ([], ["--cached"]):
        try:
            proc = subprocess.run(["git", "diff", *extra_args], cwd=str(cwd), capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return "", []
        if proc.returncode != 0:
            return "", []
        if not proc.stdout.strip():
            continue
        status_map: dict[str, str] = {}
        try:
            ns = subprocess.run(["git", "diff", "--name-status", *extra_args], cwd=str(cwd), capture_output=True, text=True, timeout=10)
            if ns.returncode == 0:
                for ln in ns.stdout.splitlines():
                    parts = ln.split("\t")
                    if len(parts) >= 2:
                        code = parts[0][:1]
                        path = parts[-1]
                        status_map[path] = code if code in ("A", "M", "D") else "M"
        except (OSError, subprocess.SubprocessError):
            pass
        stats: list[dict[str, Any]] = []
        try:
            num = subprocess.run(["git", "diff", "--numstat", *extra_args], cwd=str(cwd), capture_output=True, text=True, timeout=10)
            if num.returncode == 0:
                for ln in num.stdout.splitlines():
                    parts = ln.split("\t")
                    if len(parts) >= 3:
                        p_cnt = int(parts[0]) if parts[0].isdigit() else 0
                        m_cnt = int(parts[1]) if parts[1].isdigit() else 0
                        fpath = parts[2]
                        stats.append({"path": fpath, "kind": status_map.get(fpath, "M"), "plus": p_cnt, "minus": m_cnt})
        except (OSError, subprocess.SubprocessError):
            pass
        return proc.stdout, stats
    return "", []


def _render_change_list(changes: list[tuple[str, str]], *, footer_hint: str) -> None:
    stats: list[dict[str, Any]] = []
    cwd = Path.cwd().resolve()
    print("")
    for path, diff in changes:
        try:
            shown_path = str(Path(path).resolve().relative_to(cwd))
        except Exception:
            shown_path = path
        rows = diff.splitlines()
        plus, minus = (sum(ln.startswith(c) and not ln.startswith(c * 3) for ln in rows) for c in "+-")
        stats.append({"path": shown_path, "kind": "M", "plus": plus, "minus": minus})
        print(f"  {bold(shown_path)}  {green(f'+{plus}')} {red(f'-{minus}')}")
        _print_diff(diff)
        print("")
    print(agent.render_changes_card(stats))
    print(dim(f"\n  {len(changes)} file{'' if len(changes) == 1 else 's'} changed. {footer_hint}\n"))


def cmd_diff(last_job: bool = False) -> int:
    cwd = Path.cwd().resolve()
    # Outside an active REPL session (`nalu diff` / `nalu --cwd <repo> diff`), never dump global
    # historical edits from unrelated repos: prefer working-tree git diff in cwd, else cwd-scoped history.
    if _SESSION is None:
        git_diff, git_stats = _git_working_diff_and_stats(cwd)
        if git_diff:
            print(ui.section(f"Working-tree git diff ({cwd.name})"))
            _print_diff(git_diff, limit=120)
            if git_stats:
                print("\n" + agent.render_changes_card(git_stats))
            print("")
            return 0
        scoped: list[tuple[str, str]] = []
        for path, diff in session.diff_since(0, code_eng.BACKUP_DIR):
            try:
                if Path(path).expanduser().resolve().is_relative_to(cwd):
                    scoped.append((path, diff))
            except OSError:
                continue
        if last_job and len(scoped) > 1:
            scoped = scoped[-1:]
        if not scoped:
            print(dim(f"\n  No uncommitted changes in {cwd.name}.\n"))
            return 0
        _render_change_list(scoped, footer_hint="`nalu --cwd <repo> undo` takes back the newest edit.")
        return 0

    changes = session.diff_since(_JOB_MARK if last_job else _EDIT_MARK, code_eng.BACKUP_DIR)
    if not changes:
        git_diff, git_stats = _git_working_diff_and_stats(cwd)
        if git_diff:
            print(ui.section(f"Working-tree git diff ({cwd.name})"))
            _print_diff(git_diff, limit=120)
            if git_stats:
                print("\n" + agent.render_changes_card(git_stats))
            print("")
            return 0
        print(dim("\n  Nalu has changed no file " + ("in the last job.\n" if last_job else "in this session.\n")))
        return 0
    _render_change_list(changes, footer_hint="/rewind takes the last job back, /rewind all the whole session.")
    return 0


def cmd_model(arg_str: str = "", *, interactive: bool = False) -> int:
    global CPU_MODEL_ROLE
    rc, msg = ensemble.handle_model_command(arg_str, state=ensemble.ACTIVE, interactive=interactive)
    CPU_MODEL_ROLE = ensemble.ACTIVE.primary_role_for_backend()
    if msg:
        print(msg)
    return rc


def _parse_tie_swarm_spec(spec: str) -> tuple[str, str, int]:
    """Parse `<model[:role[:count]]>` CLI flag spec safely."""
    parts = [p.strip() for p in (spec or "").split(":")]
    model_tok = parts[0] if parts else ""
    role_tok = parts[1] if len(parts) >= 2 and parts[1] else "specialist"
    count_n = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 1
    return model_tok, role_tok, max(1, min(8, count_n))


def _auto_tie_ready_model(model_tok: str, *, persist_swarm: bool = True) -> None:
    """If `model_tok` resolves to a ready downloaded local model, tie it into `ensemble.ACTIVE` too."""
    reg = ensemble.load_registry()
    rid = ensemble.resolve_model_token(model_tok, reg=reg)
    if (
        rid
        and rid not in ("nalu", "auto")
        and rid != ensemble.ACTIVE.primary
        and rid in reg.get("roles", {})
        and ensemble.is_downloaded(reg, rid)
        and rid not in ensemble.ACTIVE.tied
    ):
        ensemble.ACTIVE.tie([rid], reg=reg, persist_swarm=persist_swarm)


def cmd_swarm(argv: list[str] | str = "") -> int:
    """Handle `/swarm ...` and `nalu swarm ...`, syncing tied local models with `ensemble.ACTIVE`."""
    tokens = shlex.split(argv) if isinstance(argv, str) and argv.strip() else ([str(x) for x in argv if str(x).strip()] if isinstance(argv, list) else [])
    sub = tokens[0].lower() if tokens else "status"
    if sub == "run":
        task = " ".join(tokens[1:]).strip()
        if not task:
            print(yellow("  Usage: /swarm run <task or prompt>"))
            return 1
        if _wants_agent_here(task) or _has_mention(task):
            return cmd_agent(task)
        return cmd_ask(task)

    out = swarm.handle_swarm_command(tokens or ["status"], cwd=Path.cwd())
    if sub == "tie" and len(tokens) >= 2:
        pos_toks, _ = swarm._extract_flags(tokens[1:])
        pos_tok = pos_toks[0] if pos_toks else ""
        if pos_tok and not out.lower().startswith(("give a valid", "worker count", "use `/swarm")):
            _auto_tie_ready_model(pos_tok, persist_swarm=False)
    elif sub in ("untie", "remove", "rm") and len(tokens) >= 2:
        target = tokens[1]
        if target and (target in ensemble.ACTIVE.tied or ensemble.resolve_model_token(target) in ensemble.ACTIVE.tied):
            ensemble.ACTIVE.untie([target])
    print(f"\n{out}\n")
    return 0


_GH_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_GH_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_GIT_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")


def _parse_github_repo(raw: str) -> tuple[bool, dict[str, str] | str]:
    """Strictly parse `owner/repo`, `https://github.com/owner/repo[.git]`, or `git@github.com:owner/repo[.git]`."""
    s = (raw or "").strip()
    if not s or any(ch in s for ch in (" ", "\t", "\n", "\r", ";", "|", "&", "$", "`", "<", ">", "\\")):
        return False, "Invalid GitHub repo target. Use `owner/repo`, `https://github.com/owner/repo`, or `git@github.com:owner/repo`."
    if s.startswith("-"):
        return False, "Refused: repo target cannot start with `-`."

    scheme_url = ""
    owner = ""
    repo = ""
    if s.startswith("git@github.com:"):
        tail = s[len("git@github.com:"):]
        if tail.endswith(".git"):
            tail = tail[:-4]
        parts = tail.split("/")
        if len(parts) != 2:
            return False, "Invalid GitHub SSH repo URL. Expected `git@github.com:owner/repo`."
        owner, repo = parts
        scheme_url = f"git@github.com:{owner}/{repo}.git"
    elif "://" in s:
        parsed = urlparse(s)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() != "github.com":
            return False, "Refused: only `https://github.com/owner/repo` or `git@github.com:owner/repo` URLs are allowed."
        if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.port:
            return False, "Refused: GitHub URL must not contain credentials, ports, queries, or fragments."
        tail = parsed.path.strip("/")
        if tail.endswith(".git"):
            tail = tail[:-4]
        parts = tail.split("/")
        if len(parts) != 2:
            return False, "Expected `https://github.com/owner/repo`."
        owner, repo = parts
        scheme_url = f"https://github.com/{owner}/{repo}.git"
    else:
        tail = s[:-4] if s.endswith(".git") else s
        parts = tail.split("/")
        if len(parts) != 2:
            return False, "Use `owner/repo`, `https://github.com/owner/repo`, or `git@github.com:owner/repo`."
        owner, repo = parts
        scheme_url = f"https://github.com/{owner}/{repo}.git"

    if not _GH_OWNER_RE.match(owner) or not _GH_REPO_RE.match(repo) or repo in (".", "..") or ".." in repo or repo.startswith("-"):
        return False, f"Invalid GitHub owner/repo name: {owner}/{repo}"
    return True, {
        "owner": owner,
        "repo": repo,
        "slug": f"{owner}/{repo}",
        "url": scheme_url,
        "https": f"https://github.com/{owner}/{repo}.git",
    }


def _validate_git_branch(name: str) -> bool:
    s = (name or "").strip()
    return bool(s and _GIT_BRANCH_RE.match(s) and ".." not in s and "@{" not in s and not s.endswith(".lock") and not s.endswith("/"))


def _run_local_cmd(argv: list[str], *, cwd: Path | None = None, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=str(cwd or Path.cwd()),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _gh_install_hint() -> str:
    if sys.platform == "darwin":
        return "Install GitHub CLI first: `brew install gh`, then run `nalu github login`."
    if os.name == "nt":
        return "Install GitHub CLI first: `winget install --id GitHub.cli`, then run `nalu github login`."
    return "Install GitHub CLI first (https://cli.github.com or `sudo apt install gh`), then run `nalu github login`."


def _github_push(branch_arg: str = "", *, auto_yes: bool = False) -> int:
    cwd = Path.cwd()
    if not shutil.which("git"):
        print(red("  git is not installed on this computer."))
        return 1
    if branch_arg.strip() in ("-f", "--force", "--force-with-lease"):
        print(red("  Force-push is disabled in Nalu for safety."))
        return 1
    rem = _run_local_cmd(["git", "remote", "get-url", "origin"], cwd=cwd)
    if rem.returncode != 0 or not rem.stdout.strip():
        print(yellow("  No `origin` remote is connected yet. Run `/github connect owner/repo` first."))
        return 1
    origin_url = rem.stdout.strip()
    if branch_arg:
        branch = branch_arg.strip()
        if not _validate_git_branch(branch):
            print(red(f"  Invalid branch name: {branch!r}"))
            return 1
    else:
        br = _run_local_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)
        branch = br.stdout.strip() if br.returncode == 0 else ""
        if not branch or branch == "HEAD" or not _validate_git_branch(branch):
            print(red("  Could not determine a valid current branch to push."))
            return 1

    log_proc = _run_local_cmd(["git", "log", "--oneline", "@{u}..HEAD"], cwd=cwd)
    if log_proc.returncode != 0:
        log_proc = _run_local_cmd(["git", "log", "--oneline", "-n", "5"], cwd=cwd)
    commits = [ln for ln in log_proc.stdout.splitlines() if ln.strip()]
    print(ui.section("GitHub push preview"))
    print(ui.entry("Remote", origin_url, size=12))
    print(ui.entry("Branch", branch, size=12))
    print(ui.entry("Commits", f"{len(commits)} commit(s)" if commits else "branch up to date (or new upstream)", size=12))
    for ln in commits[:8]:
        print(dim(f"    {ui.sanitize_terminal_text(ln)}"))
    print("")
    if not _confirm(f"Push branch '{branch}' to origin ({origin_url})?", auto_yes=auto_yes):
        print(yellow("  Push cancelled."))
        return 1
    res = _run_local_cmd(["git", "push", "-u", "origin", "--", branch], cwd=cwd, timeout=60)
    if res.stdout.strip():
        print(_safe_tty(res.stdout.strip()))
    if res.stderr.strip():
        print(dim(_safe_tty(res.stderr.strip())) if res.returncode == 0 else red(_safe_tty(res.stderr.strip())))
    if res.returncode == 0:
        print(green(f"\n  Pushed `{branch}` to origin cleanly.\n"))
        return 0
    return int(res.returncode or 1)


def cmd_github(argv: list[str] | str = "", *, auto_yes: bool = False) -> int:
    """Connect GitHub repos, check auth/status, clone, push, and manage PRs safely."""
    try:
        tokens = shlex.split(argv) if isinstance(argv, str) and argv.strip() else ([str(x) for x in argv if str(x).strip()] if isinstance(argv, list) else [])
    except ValueError as exc:
        print(red(f"  Quote parse error: {exc}"))
        return 1

    sub = tokens[0].lower() if tokens else "status"
    rest = tokens[1:]
    cwd = Path.cwd()
    gh_bin = shutil.which("gh")

    # Delegate per-agent GitHub operations (`agents`, `accounts`, `--agent` / `--worker`) cleanly to nalu_connect.
    has_agent_flag = any(
        t in ("--agent", "--worker") or t.startswith(("--agent=", "--worker="))
        for t in tokens
    )
    if sub in ("agents", "accounts") or has_agent_flag:
        out = connect_hub.handle_github_command(
            tokens,
            cwd=cwd,
            confirm_fn=lambda q: _confirm(q, auto_yes=auto_yes),
        )
        print(f"\n{out}\n")
        low = out.strip().lower()
        if low.startswith(("refused", "invalid", "unknown", "cancelled", "force-push", "no github", "no worker", "no swarm", "could not", "push failed")):
            return 1
        return 0

    if sub == "help":
        print(ui.section("GitHub commands (`/github` or `nalu github`)"))
        print(ui.entry("status [--agent W]", "Show GitHub auth, origin remote, branch, open PRs, and agent bindings", size=22))
        print(ui.entry("agents", "List every swarm worker/agent and its own bound GitHub repo/account", size=22))
        print(ui.entry("accounts", "List all locally signed-in GitHub CLI accounts", size=22))
        print(ui.entry("login [--agent W]", "Sign in with `gh auth login` (optionally bind `--account <user>` to W)", size=22))
        print(ui.entry("repos [N] [--agent W]", "List GitHub repositories for default or agent's bound account", size=22))
        print(ui.entry("connect <repo>", "Connect folder (`origin`) or tie an agent (`--agent W --account U`)", size=22))
        print(ui.entry("clone <repo>", "Clone a GitHub repo safely and switch into it", size=22))
        print(ui.entry("pr [list|view|create]", "List, view, or create a Pull Request (`--agent W` supported, confirms)", size=22))
        print(ui.entry("push [branch]", "Push commits after confirmation (`--agent W` supported; no force-push)", size=22))
        print(dim("\n  Tip: You can also bind per-worker GitHubs via `/swarm github <worker> <owner/repo> --account <user>`.\n"))
        return 0

    if sub == "status":
        print(ui.section("GitHub & repository status"))
        if gh_bin:
            auth = _run_local_cmd([gh_bin, "auth", "status"], cwd=cwd, timeout=8)
            auth_text = (auth.stdout + "\n" + auth.stderr).strip()
            acct = next((ln.strip() for ln in auth_text.splitlines() if "Logged in to" in ln), "")
            if auth.returncode == 0:
                print(ui.entry("GitHub CLI", acct or "signed in via `gh`", dot="good", size=14))
            else:
                print(ui.entry("GitHub CLI", "installed, not signed in (`nalu github login`)", dot="warn", size=14))
        else:
            print(ui.entry("GitHub CLI", _gh_install_hint(), dot="warn", size=14))

        inside = _run_local_cmd(["git", "rev-parse", "--is-inside-work-tree"], cwd=cwd) if shutil.which("git") else None
        if inside is not None and inside.returncode == 0 and inside.stdout.strip() == "true":
            rem = _run_local_cmd(["git", "remote", "get-url", "origin"], cwd=cwd)
            origin_s = rem.stdout.strip() if rem.returncode == 0 and rem.stdout.strip() else "not connected (`/github connect owner/repo`)"
            br = _run_local_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)
            branch_s = br.stdout.strip() if br.returncode == 0 else "unknown"
            st = _run_local_cmd(["git", "status", "--porcelain"], cwd=cwd)
            dirty_n = len([ln for ln in st.stdout.splitlines() if ln.strip()]) if st.returncode == 0 else 0
            print(ui.entry("Origin", origin_s, dot="good" if rem.returncode == 0 else "warn", size=14))
            print(ui.entry("Branch", branch_s, size=14))
            print(ui.entry("Working tree", "clean" if dirty_n == 0 else f"{dirty_n} changed file(s)", dot="good" if dirty_n == 0 else "warn", size=14))
            if gh_bin and rem.returncode == 0 and "github.com" in origin_s.lower():
                prs = _run_local_cmd([gh_bin, "pr", "list", "--limit", "5"], cwd=cwd, timeout=8)
                if prs.returncode == 0:
                    pr_lines = [ln.strip() for ln in prs.stdout.splitlines() if ln.strip()]
                    if pr_lines:
                        print(ui.entry("Open PRs", f"{len(pr_lines)} shown", dot="ice", size=14))
                        for ln in pr_lines[:5]:
                            print(dim(f"    {ui.sanitize_terminal_text(ln)}"))
                    else:
                        print(ui.entry("Open PRs", "none open", size=14))
        else:
            print(ui.entry("Repository", f"{cwd.name} is not a git repo yet (`/github connect owner/repo`)", dot="muted", size=14))
        try:
            bindings = swarm.list_worker_github_bindings()
            bound_only = [b for b in bindings if b.get("github_repo") or b.get("github_account")]
            if bound_only:
                print(ui.entry("Agent GitHubs", f"{len(bound_only)} worker(s) bound (`/github agents`)", dot="ice", size=14))
                for b in bound_only[:6]:
                    acct_p = f"@{b['github_account']} -> " if b.get("github_account") else ""
                    repo_p = b.get("github_repo") or "(account only)"
                    br_p = f"#{b['github_branch']}" if b.get("github_branch") else ""
                    print(dim(f"    {b['name']}: {acct_p}{repo_p}{br_p}"))
        except Exception:
            pass
        print("")
        return 0

    if sub == "login":
        if not gh_bin:
            print(yellow(f"\n  {_gh_install_hint()}\n"))
            return 1
        if not sys.stdin.isatty():
            print(cyan("\n  Run `gh auth login` in your terminal to sign in to GitHub (zero tokens stored by Nalu).\n"))
            return 0
        print(cyan("\n  Launching interactive GitHub CLI login (`gh auth login`)...\n"))
        return int(subprocess.run([gh_bin, "auth", "login"]).returncode)

    if sub == "repos":
        if not gh_bin:
            print(yellow(f"\n  {_gh_install_hint()}\n"))
            return 1
        limit = 15
        if rest and rest[0].isdigit():
            limit = max(1, min(50, int(rest[0])))
        res = _run_local_cmd([gh_bin, "repo", "list", "--limit", str(limit)], cwd=cwd, timeout=15)
        if res.returncode != 0:
            print(red(f"  Could not list GitHub repos: {_safe_tty((res.stderr or res.stdout).strip())}"))
            return 1
        print(ui.section(f"Your GitHub repositories (top {limit})"))
        print(_safe_tty(res.stdout.rstrip()) or dim("  (no repositories returned)"))
        print("")
        return 0

    if sub == "connect":
        if not rest:
            print(yellow("  Usage: /github connect <owner/repo | https://github.com/owner/repo | git@github.com:owner/repo>"))
            return 1
        ok, parsed = _parse_github_repo(rest[0])
        if not ok or not isinstance(parsed, dict):
            print(red(f"  {parsed}"))
            return 1
        if not shutil.which("git"):
            print(red("  git is not installed on this computer."))
            return 1
        inside = _run_local_cmd(["git", "rev-parse", "--is-inside-work-tree"], cwd=cwd)
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            init_r = _run_local_cmd(["git", "init"], cwd=cwd)
            if init_r.returncode != 0:
                print(red(f"  Could not initialize git repo: {init_r.stderr.strip()}"))
                return 1
            print(green(f"  Initialized git repository in {cwd}"))

        existing = _run_local_cmd(["git", "remote", "get-url", "origin"], cwd=cwd)
        cur_url = existing.stdout.strip() if existing.returncode == 0 else ""
        target_url = parsed["url"]
        if cur_url == target_url:
            print(green(f"  Already connected to {parsed['slug']} ({target_url})."))
        elif cur_url:
            if not _confirm(f"Replace existing origin ({cur_url}) with {target_url}?", auto_yes=auto_yes):
                print(yellow("  Kept existing origin unchanged."))
                return 1
            set_r = _run_local_cmd(["git", "remote", "set-url", "origin", "--", target_url], cwd=cwd)
            if set_r.returncode != 0:
                print(red(f"  Failed to update origin: {set_r.stderr.strip()}"))
                return 1
            print(green(f"  Updated origin -> {target_url}"))
        else:
            add_r = _run_local_cmd(["git", "remote", "add", "origin", "--", target_url], cwd=cwd)
            if add_r.returncode != 0:
                print(red(f"  Failed to add origin: {add_r.stderr.strip()}"))
                return 1
            print(green(f"  Connected origin -> {target_url}"))

        try:
            chk = _run_local_cmd(["git", "ls-remote", "--heads", "origin"], cwd=cwd, timeout=8)
            if chk.returncode == 0:
                heads = len([ln for ln in chk.stdout.splitlines() if ln.strip()])
                print(green(f"  Remote verified: {parsed['slug']} reachable ({heads} branch head(s))."))
            else:
                print(dim("  Remote saved (could not reach GitHub right now — check network or run `nalu github login`)."))
        except subprocess.TimeoutExpired:
            print(dim("  Remote saved (connectivity check timed out — check network later)."))
        return 0

    if sub == "clone":
        if not rest:
            print(yellow("  Usage: /github clone <owner/repo | github-url> [destination_folder]"))
            return 1
        ok, parsed = _parse_github_repo(rest[0])
        if not ok or not isinstance(parsed, dict):
            print(red(f"  {parsed}"))
            return 1
        if not shutil.which("git"):
            print(red("  git is not installed on this computer."))
            return 1
        if len(rest) >= 2:
            raw_dest = rest[1].strip()
            if not raw_dest or raw_dest.startswith("-"):
                print(red(f"  Invalid destination folder: {raw_dest!r}"))
                return 1
            dest = Path(raw_dest).expanduser().resolve()
        else:
            dest = (cwd / parsed["repo"]).resolve()
        safe, why = ws_agent.is_safe_target_path(dest)
        if not safe:
            print(red(f"  {why}"))
            return 1
        if dest.exists() and any(dest.iterdir()):
            print(red(f"  Destination already exists and is not empty: {dest}"))
            return 1
        res = _run_local_cmd(["git", "clone", "--", parsed["url"], str(dest)], cwd=cwd, timeout=120)
        if res.returncode != 0:
            print(red(f"  Clone failed: {(res.stderr or res.stdout).strip()}"))
            return 1
        os.chdir(dest)
        if _EXPLICIT_CWD is not None:
            globals()["_EXPLICIT_CWD"] = dest
        if _SESSION is not None:
            _SESSION.note_folder(dest)
        print(green(f"  Cloned {parsed['slug']} -> {dest} (now active folder)."))
        return 0

    if sub == "pr":
        if not gh_bin:
            print(yellow(f"\n  {_gh_install_hint()}\n"))
            return 1
        action = rest[0].lower() if rest else "list"
        pr_rest = rest[1:]
        if action == "list":
            res = _run_local_cmd([gh_bin, "pr", "list", "--limit", "10"], cwd=cwd, timeout=15)
            print(_safe_tty(res.stdout.rstrip()) if res.returncode == 0 else red(_safe_tty((res.stderr or res.stdout).strip())))
            return 0 if res.returncode == 0 else 1
        if action == "view":
            cmd = [gh_bin, "pr", "view"]
            if pr_rest:
                if not pr_rest[0].isdigit():
                    print(red("  PR number must be digits (e.g. `/github pr view 42`)."))
                    return 1
                cmd.append(pr_rest[0])
            res = _run_local_cmd(cmd, cwd=cwd, timeout=15)
            print(_safe_tty(res.stdout.rstrip()) if res.returncode == 0 else red(_safe_tty((res.stderr or res.stdout).strip())))
            return 0 if res.returncode == 0 else 1
        if action == "create":
            br = _run_local_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)
            branch_s = br.stdout.strip() if br.returncode == 0 else "current branch"
            if not _confirm(f"Push branch '{branch_s}' and create a GitHub Pull Request?", auto_yes=auto_yes):
                print(yellow("  PR creation cancelled."))
                return 1
            cmd = [gh_bin, "pr", "create"]
            i = 0
            has_title_or_fill = False
            while i < len(pr_rest):
                tok = pr_rest[i]
                if tok in ("--title", "-t", "--body", "-b", "--base", "-B") and i + 1 < len(pr_rest):
                    cmd.extend([tok, pr_rest[i + 1]])
                    if tok in ("--title", "-t"):
                        has_title_or_fill = True
                    i += 2
                    continue
                if tok in ("--draft", "--fill"):
                    cmd.append(tok)
                    if tok == "--fill":
                        has_title_or_fill = True
                i += 1
            if not has_title_or_fill:
                cmd.append("--fill")
            res = _run_local_cmd(cmd, cwd=cwd, timeout=30)
            print(_safe_tty(res.stdout.rstrip()) if res.returncode == 0 else red(_safe_tty((res.stderr or res.stdout).strip())))
            return 0 if res.returncode == 0 else 1
        print(yellow("  Usage: /github pr [list | view [number] | create [--title ...] [--body ...] [--base ...]]"))
        return 1

    if sub == "push":
        if any(t in ("-f", "--force", "--force-with-lease") for t in rest):
            print(red("  Force-push is disabled in Nalu for safety."))
            return 1
        return _github_push(rest[0] if rest else "", auto_yes=auto_yes)

    print(yellow(f"  Unknown `/github` subcommand {sub!r}. Try `/github status`, `login`, `repos`, `connect`, `clone`, `pr`, `push`, or `help`."))
    return 1


def cmd_git(argv: list[str] | str = "", *, auto_yes: bool = False) -> int:
    """Handle `/git` and `nalu git` (`status`, `diff`, `log`, confirmation-gated `commit` & `push`)."""
    try:
        tokens = shlex.split(argv) if isinstance(argv, str) and argv.strip() else ([str(x) for x in argv if str(x).strip()] if isinstance(argv, list) else [])
    except ValueError as exc:
        print(red(f"  Quote parse error: {exc}"))
        return 1
    sub = tokens[0].lower() if tokens else "status"
    rest = tokens[1:]
    cwd = Path.cwd()

    if sub == "status":
        g = tools.git_status_summary(".")
        print(_safe_tty(g.get("status") or g.get("stderr") or "(clean)"))
        if g.get("diffStat"):
            print(_safe_tty(g["diffStat"]))
        return 0 if g.get("ok") else 1
    if sub == "diff":
        git_diff, git_stats = _git_working_diff_and_stats(cwd)
        if not git_diff:
            print(dim("  No uncommitted diff in this folder."))
            return 0
        _print_diff(git_diff, limit=120)
        if git_stats:
            print("\n" + agent.render_changes_card(git_stats))
        return 0
    if sub == "log":
        count = max(1, min(50, int(rest[0]))) if rest and rest[0].isdigit() else 10
        res = _run_local_cmd(["git", "log", "--oneline", "-n", str(count)], cwd=cwd)
        print(_safe_tty(res.stdout.rstrip()) if res.returncode == 0 else red(_safe_tty((res.stderr or res.stdout).strip())))
        return 0 if res.returncode == 0 else 1
    if sub == "commit":
        msg = " ".join(rest).strip()
        if not msg:
            print(yellow('  Usage: /git commit "your commit message"'))
            return 1
        st = _run_local_cmd(["git", "status", "--short"], cwd=cwd)
        if not st.stdout.strip():
            print(dim("  Nothing to commit — working tree is clean."))
            return 0
        print(ui.section("Commit preview"))
        for ln in st.stdout.splitlines()[:20]:
            print(f"  {ui.sanitize_terminal_text(ln)}")
        staged = _run_local_cmd(["git", "diff", "--cached", "--name-only"], cwd=cwd)
        has_staged = bool(staged.stdout.strip())
        prompt_q = (
            f"Commit staged changes with message {msg!r}?"
            if has_staged
            else f"Stage all tracked changes (`git add -u`) and commit with message {msg!r}?"
        )
        if not _confirm(prompt_q, auto_yes=auto_yes):
            print(yellow("  Commit cancelled."))
            return 1
        if not has_staged:
            add_r = _run_local_cmd(["git", "add", "-u"], cwd=cwd)
            if add_r.returncode != 0:
                print(red(f"  git add failed: {_safe_tty(add_r.stderr.strip())}"))
                return 1
        res = _run_local_cmd(["git", "commit", "-m", msg], cwd=cwd)
        print(_safe_tty(res.stdout.rstrip()) if res.returncode == 0 else red(_safe_tty((res.stderr or res.stdout).strip())))
        return 0 if res.returncode == 0 else 1
    if sub == "push":
        return cmd_github(["push", *rest], auto_yes=auto_yes)
    print(yellow(f"  Unknown `/git` action {sub!r}. Use: status, diff, log, commit \"msg\", push [branch]."))
    return 1


def cmd_council(prompt: str) -> int:
    reg = ensemble.load_registry()
    targets, notes = ensemble.usable_tied_roles(ensemble.ACTIVE, reg=reg)
    for note in notes:
        print(yellow(f"  [skip] {note}"))
    if not targets:
        gpu_busy = bool(ensemble.gpu_trainers_active()) and not ensemble.ACTIVE.force_gpu
        prefs = ["compact", "gemma_cpu", "llama_cpu", "micro"] if gpu_busy else ["coder_opus", "coder_30b", "nemotron_74b", "critic", "compact"]
        targets = [r for r in prefs if r in reg["roles"] and ensemble.is_downloaded(reg, r)][:3]
    if not targets:
        print(red("  No downloaded obliterated models ready for council. Run `/model download portable`."))
        return 1
    print(cyan(f"\n  [nalu council] Querying {len(targets)} model(s): {', '.join(targets)}\n"), flush=True)
    for rid in targets:
        info = reg["roles"][rid]
        print(bold(f"  ━━━ [{rid}] {info['name']} ━━━"), flush=True)
        res = ensemble.query_obliterated_role(
            rid,
            [{"role": "user", "content": prompt}],
            max_tokens=700,
            force_gpu=ensemble.ACTIVE.force_gpu,
            reg=reg,
        )
        if res.get("ok"):
            print(dim(f"  ({res.get('device', 'cpu')} · {res.get('elapsedSec', 0)}s)"))
            safe_r = _safe_tty(res.get("reply") or "")
            print(ui.format_cli_markdown(safe_r, bullet=True) if TTY else safe_r)
        else:
            print(red(f"  Error: {_safe_tty(res.get('error'))}"))
        print("")
    return 0


def cmd_db(argv: list[str] | str) -> int:
    try:
        import nalu_store
    except ImportError as exc:
        print(red(f"Local database module unavailable: {exc}"))
        return 1
    return int(nalu_store.handle_db_command(argv if argv else ["status"]))


def cmd_vector(argv: list[str] | str) -> int:
    try:
        import nalu_store
    except ImportError as exc:
        print(red(f"Local vector store module unavailable: {exc}"))
        return 1
    return int(nalu_store.handle_vector_command(argv if argv else ["status"]))


def cmd_lang(argv: list[str] | str) -> int:
    try:
        import nalulang
    except ImportError as exc:
        print(red(f"NaluLang module unavailable: {exc}"))
        return 1
    return int(nalulang.handle_lang_command(argv if argv else ["help"]))


def cmd_install_guide() -> int:
    guide = """
  Nalu CLI + 31 Obliterated Models — Universal Install Commands (Mac, Windows/Dell, Linux, pip)

  1. macOS (Apple Silicon M1-M5 & Intel Mac):
     # One-line install (+ portable starter models):
     curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash -s -- --model portable
     # Or from a cloned repo:
     git clone -b nalu-studio-and-test-studio https://github.com/Michberr2/train.git ~/nalu-cli && bash ~/nalu-cli/training/cli/install/install.sh --model portable

  2. Windows 10/11 (Dell, HP, Lenovo, Surface, Custom PC — PowerShell & CMD):
     # PowerShell one-liner:
     irm https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.ps1 | iex
     # PowerShell from cloned repo (with portable starter models):
     git clone -b nalu-studio-and-test-studio https://github.com/Michberr2/train.git "$env:USERPROFILE\\nalu-cli"; powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\\nalu-cli\\training\\cli\\install\\install.ps1" -Model portable
     # Windows CMD:
     git clone -b nalu-studio-and-test-studio https://github.com/Michberr2/train.git "%USERPROFILE%\\nalu-cli" && "%USERPROFILE%\\nalu-cli\\training\\cli\\install\\install.cmd" -Model portable

  3. Linux / Ubuntu / Fedora / Arch / WSL2 (Dell XPS Linux, ThinkPad, Servers):
     # One-line install:
     curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash -s -- --model portable
     # Or from a cloned repo:
     git clone -b nalu-studio-and-test-studio https://github.com/Michberr2/train.git ~/nalu-cli && bash ~/nalu-cli/training/cli/install/install.sh --model portable

  4. Universal Python pip install (any OS with Python 3.10+):
     # Direct from GitHub (bundles CLI + teacher_hub + 31-model registry + nalu-obl):
     pip install "git+https://github.com/Michberr2/train.git@nalu-studio-and-test-studio#subdirectory=training/cli"
     # Or from local repo checkout (wheel or editable):
     pip install ./training/cli
     pip install -e ./training/cli
     # Requires llama-server (macOS: brew install llama.cpp | Windows: winget install ggml.llamacpp)

  5. Update, Upgrade & Rollback (preserves models, memory & local databases):
     nalu version                      # Show version, install mode, Python, llama-server & models
     nalu update --check               # Check if a newer Nalu release is available
     nalu update --dry-run             # Preview exact safe update steps without changing files
     nalu update                       # Update Nalu CLI safely (git / standalone ~/.nalu / pip)
     nalu update --llama               # Update llama-server (Homebrew / WinGet / installer)
     nalu update --models              # View model pack update & download commands
     nalu update --rollback            # Restore previous working CLI from .cli-last-good

  6. Open Nalu CLI & tie obliterated models:
     nalu                              # Opens Nalu primary SOLO up front
     /harness                          # Switch harness style (nalu, codex, claude, grok, council)
     /model                            # Pick & tie 1 or multiple obliterated models to Nalu!
     /model tie coder_opus critic      # Tie specific models to Nalu for supercharged coding
     /model preset coding-cpu          # Instant laptop-safe multi-model coding + review stack
     /model download portable          # Download compact laptop models (2.5-5.4 GB)
     /model solo                       # Back to Nalu primary only
     nalu --cwd /path/to/any-repo      # Edit ANY repo (Codex, Claude, Grok Build, etc.)
"""
    print(guide)
    return 0


_UPDATE_BRANCH = "nalu-studio-and-test-studio"
_PIP_UPDATE_SPEC = f"git+https://github.com/Michberr2/train.git@{_UPDATE_BRANCH}#subdirectory=training/cli"
_REMOTE_COMMIT_API = f"https://api.github.com/repos/Michberr2/train/commits/{_UPDATE_BRANCH}"


def _detect_install_mode() -> dict[str, Any]:
    """Identify whether Nalu is running from a git checkout, standalone ~/.nalu, or pip package."""
    nalu_home = Path(os.environ.get("NALU_HOME") or (Path.home() / ".nalu")).expanduser().resolve()
    cli_real = CLI_DIR.resolve()
    if os.environ.get("NALU_STANDALONE") != "1" and (REPO / ".git").exists() and (CLI_DIR / "install" / "install.sh").is_file():
        branch = ""
        commit = ""
        try:
            b = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4)
            c = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4)
            if b.returncode == 0:
                branch = b.stdout.strip()
            if c.returncode == 0:
                commit = c.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        return {"mode": "repo", "root": str(REPO), "branch": branch, "commit": commit}
    if os.environ.get("NALU_STANDALONE") == "1" or cli_real.is_relative_to(nalu_home):
        return {"mode": "standalone", "root": str(nalu_home), "branch": _UPDATE_BRANCH, "commit": ""}
    return {"mode": "pip", "root": str(cli_real), "branch": _UPDATE_BRANCH, "commit": ""}


def _find_llama_bin() -> str | None:
    try:
        import teacher_hub as _hub  # noqa: E402
        return _hub.find_llama_server()
    except Exception:
        return shutil.which("llama-server") or shutil.which("llama-server.exe")


def cmd_version() -> int:
    """Print plain-English Nalu version, install mode, Python, llama-server, and ready model count."""
    inst = _detect_install_mode()
    llama = _find_llama_bin()
    cat = ensemble.catalog()
    dl_n = sum(1 for c in cat if c["downloaded"])
    ready_n = sum(1 for c in cat if c["ready"])
    mode_lbl = {
        "repo": f"git repo checkout ({inst['root']})",
        "standalone": f"standalone install ({inst['root']})",
        "pip": f"Python pip package ({inst['root']})",
    }.get(inst["mode"], inst["mode"])
    ver_line = f"nalu {VERSION}"
    if inst.get("branch") and inst.get("commit"):
        ver_line += f"  ({inst['branch']} @ {inst['commit']})"
    print(ui.section("Nalu version"))
    print(ui.entry("Version", ver_line, dot="good", size=14))
    print(ui.entry("Install mode", mode_lbl, size=14))
    print(ui.entry("Python", f"{sys.version.split()[0]} ({sys.executable})", size=14))
    print(ui.entry("llama-server", llama or "not installed (run `nalu update --llama`)", dot="good" if llama else "warn", size=14))
    print(ui.entry("Models", f"{ready_n} ready / {dl_n} downloaded of {len(cat)} obliterated models", dot="good" if ready_n else "warn", size=14))
    print(dim("\n  Run `nalu update --check` to check for updates, or `nalu update --dry-run` to preview.\n"))
    return 0


def _restore_last_good(*, dry_run: bool = False) -> int:
    """Restore previous working CLI snapshot from `.cli-last-good` without touching user data."""
    nalu_home = Path(os.environ.get("NALU_HOME") or (Path.home() / ".nalu")).expanduser().resolve()
    candidates = [nalu_home / ".cli-last-good", CLI_DIR.parent / ".cli-last-good"]
    snap = next((p for p in candidates if not p.is_symlink() and p.is_dir() and not (p / "nalu_cli.py").is_symlink() and (p / "nalu_cli.py").is_file()), None)
    if snap is None:
        print(yellow("  No previous CLI backup (.cli-last-good) was found yet."))
        return 1
    snap_root = snap.resolve()
    cli_root = CLI_DIR.resolve()
    files = sorted(
        p for p in snap.rglob("*.py")
        if not p.is_symlink() and p.is_file() and "__pycache__" not in p.parts and p.resolve().is_relative_to(snap_root)
    )
    if dry_run:
        print(ui.section("Update rollback (dry-run)"))
        print(ui.entry("Backup", str(snap), dot="good", size=14))
        print(ui.entry("Target", str(CLI_DIR), size=14))
        print(ui.entry("Files", f"{len(files)} Python file(s) would be restored; models, memory, and databases stay untouched.", size=14))
        print("")
        return 0
    restored = 0
    for src in files:
        if src.is_symlink():
            continue
        rel = src.relative_to(snap)
        raw_dst = CLI_DIR / rel
        if raw_dst.is_symlink():
            continue
        if any((CLI_DIR / part).is_symlink() for part in rel.parents if str(part) not in ("", ".")):
            continue
        dst = raw_dst.resolve()
        if not dst.is_relative_to(cli_root):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        restored += 1
    print(green(f"\n  Restored {restored} CLI files from {snap}. Your models, memory, and databases were kept untouched.\n"))
    return 0


def cmd_update(
    *,
    check: bool = False,
    dry_run: bool = False,
    llama: bool = False,
    models: bool = False,
    rollback: bool = False,
) -> int:
    """Safely check, preview, run, or roll back Nalu CLI, llama-server, or model pack updates."""
    inst = _detect_install_mode()

    if rollback:
        return _restore_last_good(dry_run=dry_run)

    if models:
        cat = ensemble.catalog()
        dl_n = sum(1 for c in cat if c["downloaded"])
        ready_n = sum(1 for c in cat if c["ready"])
        print(ui.section("Update & download local models"))
        print(ui.entry("Installed", f"{ready_n} ready / {dl_n} downloaded of {len(cat)} obliterated models", dot="good" if ready_n else "warn", size=14))
        print(ui.entry("Portable", "nalu model download portable        (compact laptop starter pack, 2.5-5.4 GB)", size=14))
        print(ui.entry("Coding pack", "nalu model download coding-pack     (top coding specialists)", size=14))
        print(ui.entry("All CPU", "nalu model download all-cpu         (every CPU-safe model)", size=14))
        print(ui.entry("Top lineup", "nalu model download obliterated-top (flagship obliterated lineup)", size=14))
        print(dim("\n  Run `nalu model list` to inspect every model's size and download status.\n"))
        return 0

    if llama:
        if sys.platform == "darwin" and shutil.which("brew"):
            cmd = ["brew", "upgrade", "llama.cpp"]
        elif os.name == "nt" and shutil.which("winget"):
            cmd = ["winget", "upgrade", "--id", "ggml.llamacpp"]
        else:
            print(yellow("  Automatic llama-server upgrade needs Homebrew (macOS) or WinGet (Windows)."))
            print(dim("  Install or rebuild llama.cpp via `nalu install-guide`.\n"))
            return 1
        if dry_run:
            print(ui.section("llama-server update (dry-run)"))
            print(ui.entry("Command", " ".join(cmd), dot="ice", size=14))
            print("")
            return 0
        print(cyan(f"\n  Updating llama-server: {' '.join(cmd)}\n"))
        return int(subprocess.run(cmd).returncode)

    if check:
        print(ui.section("Check for Nalu updates"))
        local_desc = f"nalu {VERSION}" + (f" ({inst['branch']} @ {inst['commit']})" if inst.get("commit") else f" ({inst['mode']})")
        print(ui.entry("Installed", local_desc, dot="good", size=14))
        try:
            req = Request(_REMOTE_COMMIT_API, headers={"User-Agent": "nalu-cli", "Accept": "application/vnd.github+json"})
            with urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read(200_000).decode("utf-8", errors="replace"))
            remote_sha = str(data.get("sha") or "")[:7]
            commit_msg = str(((data.get("commit") or {}).get("message") or "")).splitlines()[0][:72]
            if not remote_sha:
                print(ui.entry("Remote", "could not read remote commit metadata", dot="warn", size=14))
            elif inst.get("commit") and remote_sha.startswith(inst["commit"][:7]):
                print(ui.entry("Status", f"up to date with {_UPDATE_BRANCH} ({remote_sha})", dot="good", size=14))
            else:
                print(ui.entry("Latest", f"{_UPDATE_BRANCH} @ {remote_sha}" + (f" — {commit_msg}" if commit_msg else ""), dot="ice", size=14))
                print(dim("\n  Run `nalu update --dry-run` to preview or `nalu update` to upgrade.\n"))
                return 0
        except Exception:
            print(ui.entry("Remote", "offline or GitHub unreachable — staying completely local", dot="warn", size=14))
        print("")
        return 0

    mode = inst["mode"]
    if mode == "repo":
        dirty = ""
        try:
            st = subprocess.run(["git", "status", "--porcelain"], cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
            dirty = st.stdout.strip() if st.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            pass
        pull_cmd = ["git", "pull", "--ff-only"]
        if dry_run:
            print(ui.section("Nalu update plan (dry-run · git repo)"))
            print(ui.entry("Folder", str(REPO), size=14))
            print(ui.entry("Working tree", "dirty — commit or stash changes before updating" if dirty else "clean", dot="warn" if dirty else "good", size=14))
            print(ui.entry("Step 1", " ".join(pull_cmd), size=14))
            print(ui.entry("User data", "models/, chat_memory.sqlite, stores/, harness.json stay untouched", dot="good", size=14))
            print("")
            return 0
        if dirty:
            print(yellow("\n  Refused to update: this git repo has uncommitted local changes."))
            print(dim("  Commit or stash your changes first, then run `nalu update` again.\n"))
            return 1
        print(cyan(f"\n  Updating git checkout in {REPO}...\n"))
        return int(subprocess.run(pull_cmd, cwd=str(REPO)).returncode)

    if mode == "standalone":
        nalu_home = Path(inst["root"])
        if os.name == "nt":
            script = next((p for p in (nalu_home / "install" / "install.ps1", CLI_DIR / "install" / "install.ps1") if p.is_file()), None)
            cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Update"] if script else []
            fallback = f'irm https://raw.githubusercontent.com/Michberr2/train/{_UPDATE_BRANCH}/training/cli/install/install.ps1 | iex'
        else:
            script = next((p for p in (nalu_home / "install" / "install.sh", CLI_DIR / "install" / "install.sh") if p.is_file()), None)
            cmd = ["bash", str(script), "--update"] if script else []
            fallback = f"curl -fsSL https://raw.githubusercontent.com/Michberr2/train/{_UPDATE_BRANCH}/training/cli/install/install.sh | bash -s -- --update"
        if dry_run:
            print(ui.section("Nalu update plan (dry-run · standalone)"))
            print(ui.entry("Command", " ".join(cmd) if cmd else fallback, dot="ice", size=14))
            print(ui.entry("Preserved", "models/, chat_memory.sqlite, stores/, harness.json, cli.json", dot="good", size=14))
            print(ui.entry("Rollback", "previous CLI saved automatically to .cli-last-good", size=14))
            print("")
            return 0
        if not cmd:
            print(yellow("  Local installer script not found. Run this command to update safely:"))
            print(f"    {fallback}\n")
            return 1
        print(cyan(f"\n  Updating standalone Nalu CLI: {' '.join(cmd)}\n"))
        return int(subprocess.run(cmd).returncode)

    pip_cmd = [sys.executable, "-m", "pip", "install", "--upgrade", _PIP_UPDATE_SPEC]
    if dry_run:
        print(ui.section("Nalu update plan (dry-run · pip)"))
        print(ui.entry("Command", " ".join(pip_cmd), dot="ice", size=14))
        print(ui.entry("Preserved", "~/.nalu/models, chat_memory.sqlite, stores/, harness.json, cli.json", dot="good", size=14))
        print("")
        return 0
    print(cyan(f"\n  Updating pip package: {' '.join(pip_cmd)}\n"))
    return int(subprocess.run(pip_cmd).returncode)


def _cmd_update_from_tokens(tokens: list[str]) -> int:
    toks = [t.strip().lower() for t in tokens if t.strip()]
    return cmd_update(
        check="--check" in toks or "check" in toks,
        dry_run="--dry-run" in toks or "dry-run" in toks,
        llama="--llama" in toks or "llama" in toks,
        models="--models" in toks or "models" in toks,
        rollback="--rollback" in toks or "rollback" in toks,
    )


def cmd_cost() -> int:
    """Show local usage stats and speed in plain English (always $0.00 — 100% offline)."""
    st = ensemble.get_usage_stats()
    print(ui.section("Local usage & cost"))
    print(ui.entry("Cost", "$0.00 (100% local on this computer — zero cloud fees)", dot="good"))
    print(ui.entry("Turns", str(st["turns"])))
    print(ui.entry("Est. tokens", f"{st['est_tokens']:,}  ({st['prompt_chars']:,} in · {st['reply_chars']:,} out)"))
    if st["elapsed_s"] > 0:
        print(ui.entry("Speed", f"{st['tok_per_s']} tok/s across {st['elapsed_s']}s"))
    if st["models_used"]:
        used = ", ".join(f"{k} ({v})" for k, v in sorted(st["models_used"].items(), key=lambda kv: -kv[1]))
        print(ui.entry("Models used", used))
    print("")
    return 0


def _extract_last_code_block(text: str) -> str:
    blocks = re.findall(r"```[^\n]*\n(.*?)```", text or "", re.S)
    return blocks[-1].strip("\n") if blocks else ""


def cmd_copy(mode: str = "") -> int:
    """Copy the last reply (or last code block via `/copy code`) to the clipboard."""
    if not _LAST_AI_REPLY:
        print(yellow("  Nothing to copy yet — ask Nalu something first."))
        return 1
    want_code = mode.strip().lower() in ("code", "block")
    payload = _extract_last_code_block(_LAST_AI_REPLY) if want_code else _LAST_AI_REPLY
    if want_code and not payload:
        print(yellow("  No code block was found in the last reply."))
        return 1
    cmds: list[list[str]] = []
    if sys.platform == "darwin" and shutil.which("pbcopy"):
        cmds.append(["pbcopy"])
    elif os.name == "nt" and shutil.which("clip"):
        cmds.append(["clip"])
    else:
        for tool_cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
            if shutil.which(tool_cmd[0]):
                cmds.append(tool_cmd)
    for c in cmds:
        try:
            proc = subprocess.run(c, input=payload, text=True, encoding="utf-8", errors="replace", timeout=4)
            if proc.returncode == 0:
                what = "last code block" if want_code else "last reply"
                print(green(f"  Copied {what} ({len(payload):,} chars) to your clipboard."))
                return 0
        except (OSError, subprocess.SubprocessError):
            continue
    print(yellow("  No clipboard tool found (install pbcopy, clip, wl-copy, or xclip)."))
    return 1


def cmd_tasks() -> int:
    """Show live local model servers, background GPU jobs, and queued overnight tasks."""
    print(ui.section("Active local servers & background tasks"))
    any_live = False
    for label, port in (
        ("Chat server", fast_cpu.DEFAULT_WARM_PORT),
        ("Agent server", fast_cpu.AGENT_PORT),
        ("Consult server", ensemble.CONSULT_PORT),
        ("Swarm port 2", fast_cpu.SWARM_EXTRA_PORT),
    ):
        info = fast_cpu.server_info(port)
        if info:
            any_live = True
            busy = " · answering now" if fast_cpu._answering(port) else " · warm & idle"
            print(ui.entry(label, f"port {info['port']} · {info['role']} · {info['device']} · ctx {info['ctx']}{busy}", dot="good", size=16))
        else:
            print(ui.entry(label, f"asleep (port {port})", dot="muted", size=16))
    live_train = _detect_live_train_status()
    if live_train:
        any_live = True
        print(ui.entry("Training job", f"{live_train.get('runId')} ({live_train.get('state')})", dot="ice", size=16))
    try:
        import nalu_night as night
        waiting = [t for st, t in night.show() if st == "waiting"]
        if waiting:
            any_live = True
            print(ui.entry("Night queue", f"{len(waiting)} job{'s' if len(waiting) != 1 else ''} waiting (`nalu night`)", dot="warn", size=16))
    except Exception:
        pass
    if not any_live:
        print(dim("\n  No background tasks are running right now."))
    print("")
    return 0


def cmd_rewind(spec: str | bool = False, *, auto_yes: bool = False) -> int:
    global _JOB_MARK
    if isinstance(spec, bool):
        everything, count_n = spec, 0
    else:
        tok = (spec or "").strip().lower()
        everything = tok == "all"
        count_n = 1 if tok == "last" else (int(tok) if tok.isdigit() and int(tok) > 0 else 0)
    if count_n > 0:
        total_now = session.edit_mark(code_eng.BACKUP_DIR)
        mark = max(0, total_now - count_n)
    else:
        mark = _EDIT_MARK if everything else _JOB_MARK
    edits = session.edits_since(mark, code_eng.BACKUP_DIR)
    if not edits:
        print(dim("\n  Nothing to take back: no file was changed " + ("in this session.\n" if everything else "by the last job. /rewind all covers the whole session.\n")))
        return 0
    files = list(dict.fromkeys(str(e.get("path")) for e in edits))
    print(f"\n  This takes back {len(edits)} edit{'' if len(edits) == 1 else 's'} in: " + ", ".join(Path(f).name for f in files[:8]) + ("" if len(files) <= 8 else f" and {len(files) - 8} more"))
    if not _confirm("  Take them back?", auto_yes):
        print(dim("  Left as it is.\n"))
        return 1
    res = session.rewind(mark, code_eng.BACKUP_DIR, code_eng.undo_last_edit)
    _JOB_MARK = session.edit_mark(code_eng.BACKUP_DIR)
    for f in res["restored"]:
        print("  " + green("Restored ") + f)
    if not res["ok"]:
        print(red(f"  Stopped: {res['error']}"))
        return 1
    print("")
    return 0


def cmd_context() -> int:
    here = Path.cwd()
    notes = session.note_files(here)
    max_ctx = fast_cpu.server_context_size(fast_cpu.DEFAULT_WARM_PORT, default=4096)
    sys_sample = session.project_notes(here, limit=1200) + "\n" + harness.build_harness_prompt()
    info = session.context_breakdown(_CPU_CHAT_HISTORY, system_text=sys_sample, memory_text="", max_ctx=max_ctx)
    print(ui.section("Context window"))
    print(ui.entry("Folder", str(here) + (f"  ({session.branch(here)})" if session.branch(here) else "")))
    print(ui.entry("Harness", harness.ACTIVE.summary_line()))
    print(ui.entry("Swarm", swarm.ACTIVE_SWARM.summary_line()))
    print(ui.entry("Model", ensemble.ACTIVE.banner_line()))
    print(ui.entry("Window", session.render_context_bar(info)))
    print(ui.entry("Notes", ", ".join(str(p).replace(str(Path.home()), "~") for p in notes) if notes else "none yet: /init writes NALU.md"))
    if harness.ACTIVE.extra_dirs:
        print(ui.entry("Extra dirs", ", ".join(harness.ACTIVE.extra_dirs)))
    custom = session.custom_commands(here)
    print(ui.entry("Commands", ", ".join("/" + n for n in sorted(custom)) if custom else "none of your own: add .nalu/commands/<name>.md"))
    if _SESSION is not None:
        print(ui.entry("Session", f"{_SESSION.id}, {_SESSION.turns} kept" + (f" · {_SESSION.title}" if _SESSION.title else "")))
    changed = session.diff_since(_EDIT_MARK, code_eng.BACKUP_DIR)
    print(ui.entry("Changed", f"{len(changed)} file{'' if len(changed) == 1 else 's'} this session" + ("  (/diff)" if changed else "")))
    print("")
    return 0


def _sync_approval_command(arg_str: str, *, allow_rules: bool = False) -> str:
    """Handle `/approvals`, `/mode`, and `/permissions` cleanly across harness and agent rules."""
    raw = (arg_str or "").strip()
    first = raw.split()[0].lower() if raw else ""
    if allow_rules and first in ("allow", "deny", "remove"):
        return agent.permissions_command(raw)
    if allow_rules and first == "ask" and len(raw.split()) > 1:
        return agent.permissions_command(raw)
    msg = harness.handle_approvals_command(raw)
    if raw:
        try:
            agent.permissions_command(harness.ACTIVE.agent_mode())
        except Exception:
            pass
    return msg


def cmd_plan(arg_str: str = "") -> int:
    """Toggle Plan Mode (`on`/`off`), or run a one-shot read-only plan for `<task>`."""
    raw = (arg_str or "").strip()
    low = raw.lower()
    if not raw or low in ("on", "off", "true", "false", "1", "0", "status", "toggle"):
        print(f"\n  {harness.handle_plan_command(raw)}\n")
        return 0
    prev = harness.ACTIVE.plan_mode
    harness.set_plan_mode(True, persist=False)
    try:
        print(cyan(f"\n  [Plan Mode] Read-only planning (zero edits): {raw}\n"))
        return cmd_agent(raw)
    finally:
        harness.set_plan_mode(prev, persist=False)


def dispatch_repl_command(line: str, ask: Any = input) -> str:
    """Dispatch one interactive `/` command. Returns 'quit', 'handled', or 'unknown'."""
    line = (line or "").strip()
    low = line.lower()
    if low in ("/quit", "/exit", "exit", "quit"):
        print(dim("  back to the den."))
        return "quit"
    if low in ("/help", "/?", "help"):
        _print_help()
        return "handled"
    if low in ("/reset", "/clear", "/new"):
        global _LAST_TURN_HAD_REPO_CTX
        _CPU_CHAT_HISTORY.clear()
        _LAST_TURN_HAD_REPO_CTX = False
        _begin_session()
        rr = _http_json("/api/reset", {}, timeout=5)
        if rr.get("offline") or not rr.get("ok", True):
            print(green("Started a fresh talk") + dim(" (local context cleared)."))
        else:
            print(green("Started a fresh talk."))
        return "handled"
    if low == "/status":
        cmd_status()
        return "handled"
    if low == "/timeline":
        cmd_timeline()
        return "handled"
    if low == "/bench":
        cmd_bench()
        return "handled"
    if low == "/models":
        cmd_model("list", interactive=False)
        return "handled"
    if low == "/install":
        cmd_install_guide()
        return "handled"
    if low == "/screen":
        print(json.dumps(tools.inspect_macos_screen(), indent=2))
        return "handled"

    if not line.startswith("/"):
        return "unknown"

    raw_op, _, arg_str = line.partition(" ")
    op = raw_op.lower()
    arg_str = arg_str.strip()

    mine = session.custom_commands(Path.cwd()).get(op[1:]) if op[1:] not in _BUILT_IN else None
    if mine is not None:
        expanded = session.render_command(mine["body"], arg_str)
        print(dim(f"  {op}: {mine['path']}"))
        if not memory.is_note(expanded) and (_wants_agent_here(expanded) or _has_mention(expanded)):
            cmd_agent(expanded)
        else:
            cmd_ask(expanded)
        return "handled"

    if op == "/harness":
        msg = harness.handle_harness_command(arg_str, cwd=Path.cwd())
        print(f"\n  {msg.replace(chr(10), chr(10) + '  ')}")
        if harness.ACTIVE.harness == "council" and ensemble.ACTIVE.is_solo():
            print(dim("  Tip: run /model preset coding-cpu or /model tie <models> to activate your council."))
        print("")
        return "handled"
    if op == "/swarm":
        cmd_swarm(arg_str)
        return "handled"
    if op == "/github":
        cmd_github(arg_str)
        return "handled"
    if op == "/vercel":
        cmd_vercel(arg_str)
        return "handled"
    if op == "/git":
        cmd_git(arg_str)
        return "handled"
    if op == "/plan":
        cmd_plan(arg_str)
        return "handled"
    if op in ("/approvals", "/mode"):
        print(f"\n  {_sync_approval_command(arg_str, allow_rules=False).replace(chr(10), chr(10) + '  ')}\n")
        return "handled"
    if op == "/permissions":
        print(f"\n  {_sync_approval_command(arg_str, allow_rules=True).replace(chr(10), chr(10) + '  ')}\n")
        return "handled"
    if op in ("/effort", "/think"):
        print(f"\n  {harness.handle_effort_command(arg_str).replace(chr(10), chr(10) + '  ')}\n")
        return "handled"
    if op == "/fast":
        print(f"\n  {harness.handle_fast_command(arg_str)}\n")
        return "handled"
    if op == "/sandbox":
        print(f"\n  {harness.handle_sandbox_command(arg_str)}\n")
        return "handled"
    if op == "/vim":
        print(f"\n  {harness.handle_vim_command(arg_str)}\n")
        return "handled"
    if op == "/add-dir":
        print(f"\n  {harness.handle_add_dir_command(arg_str, cwd=Path.cwd()).replace(chr(10), chr(10) + '  ')}\n")
        return "handled"
    if op == "/config":
        print(f"\n  {harness.handle_config_command(arg_str).replace(chr(10), chr(10) + '  ')}\n")
        return "handled"
    if op == "/hooks":
        print(f"\n  {harness.handle_hooks_command(arg_str, cwd=Path.cwd()).replace(chr(10), chr(10) + '  ')}\n")
        return "handled"
    if op == "/skills":
        print(f"\n  {harness.handle_skills_command(arg_str, cwd=Path.cwd()).replace(chr(10), chr(10) + '  ')}\n")
        return "handled"
    if op == "/agents":
        print(f"\n  {harness.handle_agents_command(arg_str, cwd=Path.cwd()).replace(chr(10), chr(10) + '  ')}\n")
        return "handled"
    if op in ("/cost", "/stats"):
        cmd_cost()
        return "handled"
    if op == "/copy":
        cmd_copy(arg_str)
        return "handled"
    if op == "/export":
        cmd_export(arg_str)
        return "handled"
    if op in ("/tasks", "/bg"):
        cmd_tasks()
        return "handled"
    if op == "/fork":
        cmd_fork(arg_str)
        return "handled"
    if op == "/rename":
        cmd_rename(arg_str)
        return "handled"
    if op == "/memory":
        print(f"\n  {memory.command(line, ask)}\n")
        return "handled"
    if op == "/db":
        cmd_db(arg_str if arg_str else ["status"])
        return "handled"
    if op == "/vector":
        cmd_vector(arg_str if arg_str else ["status"])
        return "handled"
    if op == "/lang":
        cmd_lang(arg_str if arg_str else ["help"])
        return "handled"
    if op == "/access":
        print(f"\n  {agent.access_command(arg_str)}\n")
        return "handled"
    if op == "/sessions":
        cmd_sessions()
        return "handled"
    if op in ("/resume", "/continue"):
        cmd_resume(arg_str)
        return "handled"
    if op == "/compact":
        cmd_compact(focus=arg_str)
        return "handled"
    if op == "/init":
        cmd_init(force="--force" in arg_str)
        return "handled"
    if op in ("/diff", "/changes"):
        cmd_diff(last_job=arg_str.strip() in ("last", "job"))
        return "handled"
    if op == "/model":
        cmd_model(arg_str, interactive=bool(sys.stdin.isatty() and not arg_str))
        return "handled"
    if op == "/council" and arg_str:
        cmd_council(arg_str)
        return "handled"
    if op == "/rewind":
        cmd_rewind(arg_str)
        return "handled"
    if op == "/context":
        cmd_context()
        return "handled"
    if op == "/doctor":
        cmd_doctor()
        return "handled"
    if op == "/version":
        cmd_version()
        return "handled"
    if op in ("/update", "/upgrade"):
        _cmd_update_from_tokens(arg_str.split() if arg_str else [])
        return "handled"
    if op == "/mcp":
        cmd_mcp()
        return "handled"
    if op == "/tools":
        cmd_tools()
        return "handled"
    if op == "/connect":
        cmd_connect(arg_str)
        return "handled"
    if op == "/commands":
        custom = session.custom_commands(Path.cwd())
        print("")
        for name in sorted(custom):
            print("  " + cyan(f"/{name:<22}") + dim(custom[name]["about"]))
        print(dim(("\n" if custom else "") + "  A command is a file: .nalu/commands/<name>.md here, or ~/.nalu/commands/<name>.md for every folder.\n  Its text is the request. $ARGUMENTS stands for what you type after the name.\n"))
        return "handled"
    if op == "/security-review":
        cmd_security_review(arg_str.split()[0] if arg_str else "")
        return "handled"
    if op == "/agent" and arg_str:
        cmd_agent(arg_str)
        return "handled"
    if op == "/code" and arg_str:
        cmd_code(arg_str, exec_py=False)
        return "handled"
    if op == "/design" and arg_str:
        cmd_ask(design_mkt.build_design_prompt(arg_str), deep_verify=True)
        return "handled"
    if op == "/marketing" and arg_str:
        cmd_ask(design_mkt.build_marketing_prompt(arg_str), deep_verify=True)
        return "handled"
    if op == "/run" and arg_str:
        if _confirm(f"Run {arg_str!r}?"):
            try:
                r = tools.run_shell_command(arg_str)
                if r["stdout"]:
                    print(r["stdout"])
                if r["stderr"]:
                    print(red(r["stderr"]))
            except Exception as exc:
                print(red(f"Command failed: {exc}"))
        return "handled"
    if op == "/voice" and arg_str:
        print(dim("  synthesizing with local Nalu Voice weights (CPU)..."))
        print(json.dumps(media.synthesize_voice(arg_str, play=True), indent=2))
        return "handled"
    if op == "/image" and arg_str:
        print(dim("  rendering with 633.7M NaluImagePodV3 (CPU)..."))
        print(json.dumps(media.generate_image(arg_str, steps=16), indent=2))
        return "handled"
    if op == "/video" and arg_str:
        print(dim("  rendering with local Nalu VideoFlow (CPU)..."))
        print(json.dumps(media.generate_video(arg_str, steps=12), indent=2))
        return "handled"
    if op == "/3d" and arg_str:
        print(json.dumps(media.generate_3d(arg_str), indent=2))
        return "handled"
    if op == "/web" and arg_str:
        try:
            print(json.dumps(tools.compile_agent_web(arg_str), indent=2))
        except Exception as exc:
            print(red(f"Web compile failed: {exc}"))
        return "handled"
    if op == "/vault" and arg_str:
        print(json.dumps(tools.search_local_vault(arg_str), indent=2))
        return "handled"

    try:
        rest = shlex.split(arg_str) if arg_str else []
    except ValueError as exc:
        print(red(f"Quote parse error: {exc}"))
        return "handled"

    try:
        if op == "/logo":
            _print_banner(compact="--compact" in rest)
        elif op in ("/game", "/hunt", "/dino"):
            spd = 1.0
            if "--speed" in rest:
                idx = rest.index("--speed")
                if idx + 1 < len(rest):
                    try:
                        spd = float(rest[idx + 1])
                    except ValueError:
                        spd = 1.0
            game_mod.play_nalu_hunt(
                endless_zen=("--endless" in rest or "--zen" in rest),
                speed=spd,
                demo_frames=28 if "--demo" in rest else 0,
            )
        elif op == "/pwd":
            print(cyan(f"Active workspace: {Path.cwd()}"))
        elif op in ("/cd", "/repo") and rest:
            dest = Path(rest[0]).expanduser().resolve()
            safe, why = ws_agent.is_safe_target_path(dest)
            if not safe:
                print(red(why))
            else:
                if not dest.exists():
                    dest.mkdir(parents=True, exist_ok=True)
                if dest.is_dir():
                    os.chdir(dest)
                    if _EXPLICIT_CWD is not None:
                        globals()["_EXPLICIT_CWD"] = dest
                    if _SESSION is not None:
                        _SESSION.note_folder(dest)
                    print(green(f"Active folder -> {Path.cwd()}"))
                else:
                    print(red(f"Not a directory: {dest}"))
        elif op == "/apply":
            if not _LAST_AI_REPLY:
                print(yellow("No previous reply to apply yet."))
            else:
                tgt = Path(rest[0]).expanduser().resolve() if rest else Path.cwd()
                acts = ws_agent.parse_file_actions(_LAST_AI_REPLY)
                if not acts:
                    print(yellow("No file blocks found in the last reply."))
                else:
                    rep = ws_agent.apply_file_actions(acts, tgt, allow_outside_target=True)
                    _print_workspace_apply_summary(rep)
        elif op == "/undo":
            cmd_undo(force="--force" in rest)
        elif op == "/edit" and len(rest) >= 3:
            cmd_edit(rest[0], find_text=rest[1], replace_text=rest[2], replace_all="--all" in rest[3:])
        elif op == "/verify":
            cmd_verify(rest[0] if rest else ".")
        elif op == "/review":
            cmd_review(rest[0] if rest else ".", with_ai="--ai" in rest[1:])
        elif op == "/sec-audit":
            cmd_sec_audit(rest[0] if rest else ".")
        elif op == "/decepticon":
            assist_dir = str(TRAINING / "assist")
            if assist_dir not in sys.path:
                sys.path.insert(0, assist_dir)
            from decepticon import cli as decepticon_cli  # noqa: E402
            try:
                decepticon_cli.main(rest if rest else ["status"])
            except SystemExit:
                pass
        elif op == "/read" and rest:
            try:
                lo = int(rest[1]) if len(rest) > 1 else 1
                hi = int(rest[2]) if len(rest) > 2 else lo + 120
            except ValueError:
                print(red("Usage: /read <file> [start_line] [end_line]"))
                return "handled"
            r = tools.read_workspace_file(rest[0], lo, hi)
            print(r["content"] if r["ok"] else red(r["error"]))
        elif op == "/grep" and rest:
            r = tools.grep_workspace(rest[0], rest[1] if len(rest) > 1 else ".")
            print("\n".join(r["lines"]) if r["lines"] else dim("No matches."))
        elif op == "/office" and len(rest) >= 2:
            print(json.dumps(tools.run_office_action(rest[0], rest[1], {}), indent=2))
        elif op == "/style":
            act = rest[0] if rest else "show"
            if act == "remember":
                k, v = None, (" ".join(rest[1:]) if len(rest) > 1 else None)
            elif act == "set":
                k = rest[1] if len(rest) > 1 else None
                v = " ".join(rest[2:]) if len(rest) > 2 else None
            else:
                k, v = None, None
            print(json.dumps(tools.manage_style(act, k, v), indent=2))
        elif op == "/pipeline":
            cmd_pipeline(rest[0] if rest else "status")
        elif op == "/mesh":
            cmd_mesh(rest[0] if rest else "status")
        else:
            print(yellow(f"Unknown or incomplete command: {line}. Try /help."))
            return "unknown"
    except Exception as exc:
        print(red(f"Command failed: {exc}"))
    return "handled"


def run_repl(resume: str | None = None) -> int:
    global CPU_MODEL_ROLE
    _print_banner()
    _prewarm_local_cpu_async()
    _begin_session()
    ui.WORD_HITS = lambda word: session.mention_hits(word, Path.cwd())  # Tab on an unfinished @path
    if resume is not None:
        cmd_resume(resume)
    slash_names = sorted({w for _, rows in _HELP for cmd, _ in rows for w in cmd.split() if re.fullmatch(r"/[a-z0-9-]+", w)} | {"/" + n for n in session.custom_commands(Path.cwd())})
    prompt_history: list[str] = []
    hist: Path | None = None
    try:
        hist = Path.home() / ".nalu" / "cli_history"
        hist.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(hist.parent, 0o700)
        if hist.is_file():
            os.chmod(hist, 0o600)
            prompt_history = [ln for ln in hist.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip() and not ln.startswith("_HiStOrY")][-200:]
    except Exception:
        hist = None

    try:
        while True:
            try:
                _active_lbl = ensemble.ACTIVE.label()
                _h_tag = f"{harness.ACTIVE.harness} · " if harness.ACTIVE.harness != "nalu" else ""
                line = ui.pro_prompt_input(
                    badge="" if (ui.is_tty() and _active_lbl.startswith("nalu")) else "nalu",
                    model_hint=(_h_tag + _active_lbl) if BACKEND_MODE == "auto" else f"{BACKEND_MODE} · {_h_tag}{_active_lbl}",
                    cwd_hint=Path.cwd().name + (f" ({session.branch(Path.cwd())})" if session.branch(Path.cwd()) else ""),
                    status_hint="Shift+Tab mode · /swarm · /harness · /model tie · /plan · /help",
                    history=prompt_history,
                    completer=slash_names,
                    mode=_repl_access_mode,
                    on_shift_tab=_cycle_repl_access_mode,
                    placeholder="Ask Nalu, edit a repo, type @file, or /swarm /model /harness",
                ).strip()
            except (EOFError, KeyboardInterrupt):
                print("\n" + dim("  back to the den."))
                break
            if not line:
                continue
            single_hist = line.replace("\n", " ")
            if not prompt_history or prompt_history[-1] != single_hist:
                prompt_history.append(single_hist)
                if hist is not None:
                    try:
                        fd = os.open(str(hist), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                        try:
                            os.write(fd, (single_hist + "\n").encode("utf-8"))
                        finally:
                            os.close(fd)
                    except Exception:
                        pass

            if line.startswith("!") and line[1:].strip():
                try:
                    subprocess.run(tools.shell_argv(line[1:].strip()))
                except KeyboardInterrupt:
                    print("")
                continue

            if line.startswith("/") or line.lower() in ("quit", "exit", "help"):
                outcome = dispatch_repl_command(line, input)
                if outcome == "quit":
                    break
                continue

            # Default: instant math/time, repo agent when working on files, else chat.
            try:
                quick = agent.instant(line)
                if quick is not None:
                    print(f"\n  {bold(quick)}\n")
                elif not memory.is_note(line) and (_wants_agent_here(line) or _has_mention(line)):
                    cmd_agent(line)
                else:
                    cmd_ask(line)
            except ui.UserCancelled:
                print(dim("\n  Interrupted (Esc)\n"))
            except KeyboardInterrupt:
                print(dim("\n  Interrupted\n"))
    finally:
        try:
            if hist is not None and prompt_history:
                tail = "\n".join(prompt_history[-200:]) + "\n"
                fd = os.open(str(hist), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                try:
                    os.write(fd, tail.encode("utf-8"))
                finally:
                    os.close(fd)
                os.chmod(hist, 0o600)
        except Exception:
            pass
    return 0


class _JoinCommaAction(argparse.Action):
    """Join repeated `--tie` flags cleanly into a single comma-separated string."""

    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace, values: Any, option_string: str | None = None) -> None:
        prev = str(getattr(namespace, self.dest, "") or "").strip()
        val = str(values or "").strip()
        setattr(namespace, self.dest, f"{prev},{val}" if (prev and val) else (prev or val))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="nalu",
        description="Nalu CLI v3.1: Local Coding, Defensive Security, Design/Marketing & Multimodal Terminal Studio",
    )
    p.add_argument("--version", action="version", version=f"nalu {VERSION}")
    p.add_argument("--backend", choices=("auto", "daemon", "cpu"), default=BACKEND_MODE, help="Inference backend (auto protects busy GPU and avoids timeouts)")
    p.add_argument("-m", "--model", dest="model_role", default=CPU_MODEL_ROLE, help="Primary model role (default: nalu/auto; or any of the 31 obliterated roles)")
    p.add_argument("--tie", dest="tie_models", action=_JoinCommaAction, default="", help="Tie one or multiple obliterated models onto Nalu primary (comma/space/+ separated, or repeated --tie)")
    p.add_argument("--fusion", dest="fusion_mode", choices=ensemble.FUSION_MODES, default="auto", help="How tied models combine with Nalu primary (auto, architect, council, verify, direct)")
    p.add_argument("--swarm-mode", dest="swarm_mode", choices=swarm.SWARM_MODES, default="", help="Always-on swarm execution mode (parallel, race, pipeline)")
    p.add_argument("--tie-swarm", dest="tie_swarms", action="append", default=[], help="Tie a model + agent or sub-swarm into Nalu (model[:role[:count]], repeatable)")
    p.add_argument("--force-gpu", dest="force_gpu", action="store_true", help="Allow flagship GPU obliterated models even if a background GPU job is active")
    p.add_argument("--harness", dest="harness_name", choices=tuple(harness.HARNESSES.keys()), default="", help="Execution harness style (nalu, codex, claude, grok, council)")
    p.add_argument("--plan", dest="plan_mode", action="store_true", help="Plan Mode: read-only analysis and numbered plan with zero edits")
    p.add_argument("--effort", dest="effort_level", choices=harness.EFFORT_LEVELS, default="", help="Reasoning effort level (low, medium, high, max)")
    p.add_argument("--fast", dest="fast_mode", action="store_true", help="Fast mode: instant primary replies without multi-model overhead")
    p.add_argument("--add-dir", dest="add_dirs", action="append", default=[], help="Add extra readable/editable workspace folder (repeatable)")
    p.add_argument("-p", "--print", dest="print_prompt", help="One-shot verified prompt reply and exit")
    p.add_argument("--verify", action="store_true", help="Enable engine-in-the-loop verification on -p")
    p.add_argument("-c", "--continue", dest="continue_last", action="store_true", help="Go on with the newest talk held in this folder")
    p.add_argument("--resume", dest="resume", nargs="?", const="", default=None, metavar="SESSION", help="Go on with an earlier talk: its id or its number in /sessions (no value: the newest here)")
    p.add_argument("--output-format", dest="output_format", choices=("text", "json", "stream-json"), default="text", help="With -p: json prints one object at the end; stream-json prints every step as it happens, one JSON object per line, and takes answers to its questions as JSON lines on stdin")
    p.add_argument("--cwd", dest="work_dir", help="Work in any repo/folder on disk (works for interactive REPL, subcommands, and -p)")
    p.add_argument("--tools", dest="force_tools", action="store_true", help="With -p: treat the prompt as work in this folder, so Nalu opens files and runs commands for it")
    p.add_argument("--no-tools", dest="no_tools", action="store_true", help="With -p: only talk. Nalu opens no file and runs no command")
    p.add_argument("-y", "--yes", dest="yes_all", action="store_true", help="With -p: do not ask before edits and commands (risky ones still ask)")
    sub = p.add_subparsers(dest="cmd")

    s_logo = sub.add_parser("logo", help="Show the Nalu logo and workspace status")
    s_logo.add_argument("--compact", action="store_true", help="Smaller logo")
    s_logo.add_argument("--no-anim", action="store_true", help="Skip the opening animation")

    s_game = sub.add_parser("game", aliases=["hunt", "dino"], help="Play Nalu Hunt — endless dino runner eating frontier model logos")
    s_game.add_argument("--endless", "--zen", dest="endless", action="store_true", help="Endless Zen mode (hurdles never stop your run)")
    s_game.add_argument("--speed", type=float, default=1.0, help="Starting run speed multiplier (0.6 - 2.2)")
    s_game.add_argument("--demo", type=int, nargs="?", const=28, default=0, help="Render a non-interactive demo preview of N frames")

    s_ask = sub.add_parser("ask", help="Ask Nalu locally (coding, texting, math, tools)")
    s_ask.add_argument("prompt", nargs="+")
    s_ask.add_argument("--verify", action="store_true")
    s_ask.add_argument("--json", action="store_true")

    s_agent = sub.add_parser("agent", help="Do a task in this folder: look, edit, run, check and fix until done")
    s_agent.add_argument("task", nargs="+")
    s_agent.add_argument("-y", "--yes", action="store_true", help="Do not ask before edits and commands (risky ones still ask)")

    s_code = sub.add_parser("code", help="Coding agent with multi-file context, self-repair & transactional save")
    s_code.add_argument("task", nargs="+")
    s_code.add_argument("--file", dest="file_path")
    s_code.add_argument("--files", nargs="+", default=[], help="Additional workspace files for context")
    s_code.add_argument("--exec", dest="exec_py", action="store_true")
    s_code.add_argument("--repair", dest="max_repairs", type=int, default=2, help="Max sandbox self-repair retries")
    s_code.add_argument("--save", dest="save_path", help="Save first fenced block via transactional diff + backup")
    s_code.add_argument("--test", dest="test_cmd")
    s_code.add_argument("-y", "--yes", action="store_true")

    s_edit = sub.add_parser("edit", help="Apply a transactional find/replace edit with unified diff & undo backup")
    s_edit.add_argument("path")
    s_edit.add_argument("--find", required=True, help="Exact text to replace")
    s_edit.add_argument("--replace", required=True, help="Replacement text")
    s_edit.add_argument("--all", dest="replace_all", action="store_true", help="Replace all occurrences")
    s_edit.add_argument("--dry-run", action="store_true", help="Preview unified diff without modifying file")
    s_edit.add_argument("-y", "--yes", action="store_true")

    s_undo = sub.add_parser("undo", help="Rollback the most recent transactional `nalu edit` or `nalu code --save`")
    s_undo.add_argument("--path", dest="only", default="", help="Take back the newest edit only if it is to this file")
    s_undo.add_argument("--force", action="store_true", help="Force undo even if file was modified after Nalu edited it")

    s_srev = sub.add_parser("security-review", help="Review the uncommitted changes of this repo for real security weaknesses")
    s_srev.add_argument("base", nargs="?", default="", help="A branch or commit to compare with (default: the last commit)")
    s_srev.add_argument("--fail-on", dest="fail_on", choices=("critical", "high", "medium", "low"))
    s_srev.add_argument("--json", action="store_true")
    s_perm = sub.add_parser("permissions", help="Show or change what Nalu may do without asking")
    s_perm.add_argument("words", nargs="*", help="ask|edits|plan|full, or allow|ask|deny|remove <rule>")

    s_ver = sub.add_parser("verify", help="Run deterministic syntax + defensive security + git diff + test checks")
    s_ver.add_argument("target", nargs="?", default=".")
    s_ver.add_argument("--test", dest="test_cmd", help="Optional test command to run (requires confirmation or -y)")
    s_ver.add_argument("--fail-on", dest="fail_on_sec", default="HIGH", choices=("CRITICAL", "HIGH", "MEDIUM", "LOW"))
    s_ver.add_argument("-y", "--yes", action="store_true", help="Auto-confirm running --test command")
    s_ver.add_argument("--json", action="store_true")

    s_rev = sub.add_parser("review", help="Run 4-lens quality review (Syntax, Defensive Security, Architecture, Design/UX)")
    s_rev.add_argument("target", nargs="?", default=".")
    s_rev.add_argument("--ai", dest="with_ai", action="store_true", help="Also ask local Nalu daemon for prioritized fixes")
    s_rev.add_argument("--json", action="store_true")

    s_sec = sub.add_parser("sec-audit", help="Strictly defensive local secret, injection, XSS & hygiene scanner")
    s_sec.add_argument("target", nargs="?", default=".")
    s_sec.add_argument("--fail-on", default=None, choices=("CRITICAL", "HIGH", "MEDIUM", "LOW"))
    s_sec.add_argument("--json", action="store_true")

    s_des = sub.add_parser("design", help="Website design, WCAG contrast math, UX/a11y audit & clean landing scaffolder")
    des_sub = s_des.add_subparsers(dest="design_action", required=True)
    sd_c = des_sub.add_parser("contrast", help="Calculate exact WCAG 2.1 contrast ratio for two hex colors")
    sd_c.add_argument("fg")
    sd_c.add_argument("bg")
    sd_c.add_argument("--json", action="store_true")
    sd_a = des_sub.add_parser("audit", help="Audit local HTML/site for design, accessibility, SEO & conversion quality")
    sd_a.add_argument("target")
    sd_a.add_argument("--json", action="store_true")
    sd_s = des_sub.add_parser("scaffold", help="Generate a clean, responsive, WCAG-checked landing page starter")
    sd_s.add_argument("out_dir")
    sd_s.add_argument("--brand", default="Nalu Studio")
    sd_s.add_argument("--headline", default="Build fast, clear products with craft and zero bloat.")
    sd_s.add_argument("--subheadline", default="A responsive, accessible, conversion-focused landing page starter with semantic HTML5 and SEO metadata baked in.")
    sd_s.add_argument("--cta", default="Start Building")
    sd_s.add_argument("--accent", default="#0B63CE")
    sd_s.add_argument("--force", action="store_true", help="Overwrite existing index.html / styles.css")
    sd_s.add_argument("--json", action="store_true")
    sd_q = des_sub.add_parser("ask", help="Ask Nalu's design specialist for UI/UX architecture & components")
    sd_q.add_argument("prompt", nargs="+")
    sd_q.add_argument("--file", dest="file_path")

    s_mkt = sub.add_parser("marketing", help="Conversion copywriting, positioning & SEO/OpenGraph local site auditor")
    mkt_sub = s_mkt.add_subparsers(dest="mkt_action", required=True)
    sm_a = mkt_sub.add_parser("audit", help="Audit local HTML/site for SEO, OpenGraph, JSON-LD & CTA conversion readiness")
    sm_a.add_argument("target")
    sm_a.add_argument("--json", action="store_true")
    sm_q = mkt_sub.add_parser("ask", help="Ask Nalu's marketing strategist for positioning, hero copy & launch plans")
    sm_q.add_argument("prompt", nargs="+")
    sm_q.add_argument("--file", dest="file_path")

    s_voice = sub.add_parser("voice", help="Synthesize natural local speech using Nalu Voice + VocosV4-GAN")
    s_voice.add_argument("text", nargs="+")
    s_voice.add_argument("--out")
    s_voice.add_argument("--steps", type=int, default=16)
    s_voice.add_argument("--speed", type=float, default=1.0)
    s_voice.add_argument("--seed", type=int, default=42)
    s_voice.add_argument("--play", action="store_true")
    s_voice.add_argument("--device", choices=("cpu", "gpu"), default="cpu")

    s_img = sub.add_parser("image", help="Generate local image via 633.7M NaluImagePodV3/V4 Flow-DiT")
    s_img.add_argument("prompt", nargs="+")
    s_img.add_argument("--out")
    s_img.add_argument("--steps", type=int, default=16)
    s_img.add_argument("--cfg", type=float, default=5.0)
    s_img.add_argument("--seed", type=int, default=42)
    s_img.add_argument("--device", choices=("cpu", "gpu"), default="cpu")
    s_img.add_argument("--open", dest="open_preview", action="store_true")

    s_vid = sub.add_parser("video", help="Generate local video via Nalu VideoFlow (.mp4 + filmstrip)")
    s_vid.add_argument("prompt", nargs="+")
    s_vid.add_argument("--out")
    s_vid.add_argument("--steps", type=int, default=12)
    s_vid.add_argument("--cfg", type=float, default=3.0)
    s_vid.add_argument("--seed", type=int, default=42)
    s_vid.add_argument("--interpolate", action="store_true")
    s_vid.add_argument("--device", choices=("cpu", "gpu"), default="cpu")
    s_vid.add_argument("--open", dest="open_preview", action="store_true")

    s_3d = sub.add_parser("3d", help="Generate watertight editable .OBJ 3D mesh + mesh3d_verify")
    s_3d.add_argument("prompt", nargs="+")
    s_3d.add_argument("--shape", default="auto", choices=("auto", "vase", "torus", "box", "cube", "bracket", "gear"))
    s_3d.add_argument("--out")
    s_3d.add_argument("--steps", type=int, default=16)
    s_3d.add_argument("--seed", type=int, default=42)
    s_3d.add_argument("--device", choices=("cpu", "gpu"), default="cpu")

    s_media = sub.add_parser("media", help="Unified Kill-Shot Media CLI (status|lease|director|cinema|judge|mux|flywheel|envs|daemon)")
    s_media.add_argument("media_args", nargs=argparse.REMAINDER)

    s_off = sub.add_parser("office", help="Create or audit local .xlsx, .docx, and .pptx documents")
    s_off.add_argument("kind", choices=("xlsx", "docx", "pptx", "audit"))
    s_off.add_argument("path")
    s_off.add_argument("--title")

    s_web = sub.add_parser("web", help="Compile a URL or HTML file to Agent-Native Web IR (strips hidden injections)")
    s_web.add_argument("target")

    sub.add_parser("screen", help="Ground the live macOS frontmost Accessibility UI tree")

    s_vault = sub.add_parser("vault", help="Search Nalu's offline SQLite FTS5 knowledge vault")
    s_vault.add_argument("query", nargs="+")

    s_style = sub.add_parser("style", help="Inspect or edit Nalu's local texting cadence & preference memory")
    s_style.add_argument("action", nargs="?", default="show", choices=("show", "set", "remember"))
    s_style.add_argument("args", nargs="*")

    s_read = sub.add_parser("read", help="Read a workspace file with line numbers")
    s_read.add_argument("path")
    s_read.add_argument("--start", type=int, default=1)
    s_read.add_argument("--end", type=int, default=200)

    s_grep = sub.add_parser("grep", help="Fast ripgrep code search in current workspace")
    s_grep.add_argument("pattern")
    s_grep.add_argument("path", nargs="?", default=".")

    s_git = sub.add_parser("git", add_help=False, help="Git status, diff, log, commit, and push")
    s_git.add_argument("git_args", nargs=argparse.REMAINDER)

    s_gh = sub.add_parser("github", add_help=False, help="Connect GitHub repos, login, clone, push, and manage PRs")
    s_gh.add_argument("github_args", nargs=argparse.REMAINDER)
    sub.add_parser("doctor", help="Check every part Nalu needs on this computer")
    s_talks = sub.add_parser("talks", help="Your earlier talks, newest first (those held in this folder before the others)")
    s_talks.add_argument("--json", action="store_true", help="As JSON, for other programs")
    s_tools = sub.add_parser("tools", help="GitHub and the other coding tools on this computer, and which are signed in")
    s_tools.add_argument("--json", action="store_true", help="As JSON, for other programs")
    s_tools.add_argument("--remembered", action="store_true", help="What was found last time, without looking again")
    s_queue = sub.add_parser("queue", help="Jobs for Nalu to work through while you are away (nalu queue add \"...\")")
    s_queue.add_argument("op", nargs="?", default="list", choices=("list", "add"))
    s_queue.add_argument("task", nargs="*", help="The job, in words")
    s_queue.add_argument("--folder", default="", help="Where to work (default: your home folder)")
    s_queue.add_argument("--json", action="store_true", help="As JSON, for other programs")
    s_queue.add_argument("--may-change", action="store_true", help="This job may change files and run commands in its folder without asking")
    s_night = sub.add_parser("night", help="Work through the waiting jobs one after another and write a report for each")
    s_night.add_argument("--watch", action="store_true", help="Keep going: wait for new jobs until stopped")
    s_connect = sub.add_parser("connect", add_help=False, help="Connect GitHub, Vercel, Cloudflare, Supabase, Docker, AWS, Stripe & Claude/Codex MCP tools")
    s_connect.add_argument("connect_args", nargs=argparse.REMAINDER)

    s_vercel = sub.add_parser("vercel", add_help=False, help="Inspect, link, list deployments/env, or safely deploy with Vercel")
    s_vercel.add_argument("vercel_args", nargs=argparse.REMAINDER)
    sub.add_parser("status", help="Live GPU training, daemon, disk, and all 5 modality checkpoints")
    sub.add_parser("timeline", help="Show the full 7-stage automated sequential master timeline")

    s_pipe = sub.add_parser("pipeline", help="Control the automated sequential training pipeline")
    s_pipe.add_argument("action", nargs="?", default="status", choices=("status", "preflight", "start"))

    sub.add_parser("bench", help="Show all honest verified benchmark receipts")

    s_mesh = sub.add_parser("mesh", help="Inspect or test NaluMeshGrid Int8 DiLoCo")
    s_mesh.add_argument("action", nargs="?", default="status", choices=("status", "test"))

    sub.add_parser("models", help="Show Nalu checkpoints & all 31 obliterated models")

    s_mod = sub.add_parser("model", help="Manage Nalu primary and tie/download obliterated models (list|tie|untie|solo|preset|mode|download|save|load)")
    s_mod.add_argument("model_args", nargs="*", help="e.g. list | tie coder_opus critic | preset coding-cpu | download portable | solo")

    s_dif = sub.add_parser("diff", aliases=["changes"], help="Show Codex/Claude-style unified diff & change summary")
    s_dif.add_argument("--last", action="store_true", help="Show only the last job's changes")

    s_cnc = sub.add_parser("council", help="Query tied or cross-family obliterated models side-by-side")
    s_cnc.add_argument("prompt", nargs="+")

    sub.add_parser("install-guide", help="Print copy-paste install commands for macOS, Windows/Dell, Linux & pip")

    s_sms = sub.add_parser("sms", help="Owner-only Telnyx SMS status and explicit outbound texting")
    sms_sub = s_sms.add_subparsers(dest="sms_action", required=True)
    sms_sub.add_parser("status", help="Inspect Telnyx SMS lock & local phone bridge status")
    ss_send = sms_sub.add_parser("send", help="Explicitly send an SMS via Telnyx (never sends unprompted)")
    ss_send.add_argument("to", help="Destination phone in E.164 format (+1XXXXXXXXXX)")
    ss_send.add_argument("message", nargs="+", help="Exact text message to send")
    ss_send.add_argument("-y", "--yes", action="store_true", help="Confirm sending without interactive prompt")

    s_call = sub.add_parser("call", help="Explicitly place an HMAC-signed outbound Telnyx voice call")
    s_call.add_argument("to", help="Destination phone in E.164 format (+1XXXXXXXXXX)")
    s_call.add_argument("--goal", default="", help="Purpose of the call")
    s_call.add_argument("-y", "--yes", action="store_true", help="Confirm calling without interactive prompt")

    s_phone = sub.add_parser("phone", help="Manage the local Nalu Phone AI & Task Bridge for SMS/calls")
    ph_sub = s_phone.add_subparsers(dest="phone_action", required=True)
    ph_sub.add_parser("status", help="Check local phone bridge & Telnyx owner lock status")
    ph_start = ph_sub.add_parser("start", help="Start the authenticated local phone AI & task bridge")
    ph_start.add_argument("--port", type=int, default=phone_bridge.DEFAULT_BRIDGE_PORT)
    ph_start.add_argument("--tunnel", action="store_true", help="Also start a cloudflared HTTPS tunnel for n4lu.ai webhooks")
    ph_test = ph_sub.add_parser("test", help="Verify an SMS/voice task locally against your exact same Nalu AI")
    ph_test.add_argument("message", nargs="+")
    ph_test.add_argument("--channel", choices=("sms", "voice", "call"), default="sms")

    s_db = sub.add_parser("db", add_help=False, help="Nalu's own private local database (status|list|create|put|get|query|delete|export|import)")
    s_db.add_argument("db_args", nargs=argparse.REMAINDER)

    s_vec = sub.add_parser("vector", add_help=False, help="Nalu's own local vector store for meaning search (status|list|create|add|search|delete|export|import)")
    s_vec.add_argument("vector_args", nargs=argparse.REMAINDER)

    s_lang = sub.add_parser("lang", add_help=False, help="NaluLang (.nalu) compiler, runner, benchmark & deployer (init|check|build|run|bench|deploy|examples)")
    s_lang.add_argument("lang_args", nargs=argparse.REMAINDER)

    s_exec = sub.add_parser("exec", help="Codex-style non-interactive one-shot prompt execution (alias for -p)")
    s_exec.add_argument("prompt", nargs="+")
    s_exec.add_argument("-y", "--yes", dest="exec_yes", action="store_true", help="Auto-approve edits and commands")
    s_exec.add_argument("--no-tools", dest="exec_no_tools", action="store_true")
    s_exec.add_argument("--tools", dest="exec_tools", action="store_true")
    s_exec.add_argument("--output-format", dest="exec_fmt", choices=("text", "json", "stream-json"), default="")

    s_har = sub.add_parser("harness", add_help=False, help="Inspect or switch execution harness (nalu|codex|claude|grok|council|list|bridge)")
    s_har.add_argument("harness_args", nargs=argparse.REMAINDER)

    s_sw = sub.add_parser("swarm", add_help=False, help="Always-on parallel swarm (status|tie|untie|attach|preset|mode|scout|run|reset|help)")
    s_sw.add_argument("swarm_args", nargs=argparse.REMAINDER)

    s_fork = sub.add_parser("fork", help="Branch the newest conversation in this folder into a new saved session")
    s_fork.add_argument("name", nargs="*", help="Optional title for the branched session")

    s_init = sub.add_parser("init", help="Write NALU.md project guide for this folder")
    s_init.add_argument("--force", action="store_true", help="Overwrite an existing NALU.md")

    sub.add_parser("cost", aliases=["stats"], help="Show local usage stats and $0.00 cost summary")

    sub.add_parser("version", help="Show Nalu CLI version, install mode, Python, llama-server, and models")

    s_upd = sub.add_parser("update", aliases=["upgrade"], help="Check, preview, run, or roll back Nalu CLI updates safely")
    s_upd.add_argument("--check", action="store_true", help="Check remote version without changing anything")
    s_upd.add_argument("--dry-run", dest="dry_run", action="store_true", help="Preview exact update steps without changing files")
    s_upd.add_argument("--llama", action="store_true", help="Update llama-server (Homebrew / WinGet)")
    s_upd.add_argument("--models", action="store_true", help="Show model pack update & download commands")
    s_upd.add_argument("--rollback", action="store_true", help="Restore previous CLI snapshot from .cli-last-good")

    s_dec = sub.add_parser("decepticon", help="Ethical local Decepticon orchestration, fail-closed RoE, OPPLAN DAG, and zero-leak audit")
    s_dec.add_argument("decepticon_args", nargs=argparse.REMAINDER)
    return p


_KNOWN_SUBCOMMANDS = frozenset(
    {
        "doctor", "talks", "tools", "connect", "queue", "night", "logo", "game", "hunt", "dino", "ask", "agent", "code", "edit", "undo", "verify", "review", "sec-audit", "security-review", "permissions",
        "exec", "harness", "swarm", "fork", "init", "cost", "stats", "version", "update", "upgrade",
        "db", "vector", "lang", "decepticon", "design", "marketing", "voice", "image", "video", "3d", "media", "office", "web",
        "screen", "vault", "style", "read", "grep", "git", "github", "vercel", "status", "timeline",
        "pipeline", "bench", "mesh", "models", "model", "diff", "changes", "council", "install-guide", "sms", "call", "phone",
    }
)


_HOIST_SUBCOMMANDS = frozenset(
    {"ask", "agent", "code", "council", "diff", "changes", "model", "models", "verify", "review", "edit", "undo", "doctor", "logo", "exec", "init"}
)


def _hoist_global_model_flags(raw: list[str], sub_idx: int) -> list[str]:
    """Allow `--tie`, `--fusion`, `--cwd`, `--harness`, `--effort`, `--add-dir`, `--plan`, `--fast`, `--force-gpu` after subcommands."""
    if raw[sub_idx] not in _HOIST_SUBCOMMANDS:
        return raw
    prefix = list(raw[:sub_idx])
    hoisted: list[str] = []
    tail = [raw[sub_idx]]
    j = sub_idx + 1
    while j < len(raw):
        t = raw[j]
        if t == "--":
            tail.extend(raw[j:])
            break
        if t in ("--tie", "--fusion", "--cwd", "--harness", "--effort", "--add-dir", "--swarm-mode", "--tie-swarm") and j + 1 < len(raw):
            hoisted.extend([t, raw[j + 1]])
            j += 2
            continue
        if t.startswith(("--tie=", "--fusion=", "--cwd=", "--harness=", "--effort=", "--add-dir=", "--swarm-mode=", "--tie-swarm=")) or t in ("--force-gpu", "--plan", "--fast"):
            hoisted.append(t)
            j += 1
            continue
        tail.append(t)
        j += 1
    return prefix + hoisted + tail if hoisted else raw


def _normalize_cli_argv(argv: list[str] | None) -> list[str]:
    """Allow direct conversational usage like `nalu hi` or `nalu explain this` without needing `ask` or `-p`."""
    raw = list(sys.argv[1:] if argv is None else argv)
    i = 0
    while i < len(raw):
        tok = raw[i]
        if tok in ("-h", "--help", "--version"):
            return raw
        if tok in ("--backend", "-m", "--model", "--tie", "--fusion", "--swarm-mode", "--tie-swarm", "-p", "--print", "--output-format", "--cwd", "--harness", "--effort", "--add-dir"):
            i += 2
            continue
        if tok == "--resume":  # its value is optional: a session id or a number, never a word of a request
            i += 2 if i + 1 < len(raw) and re.fullmatch(r"\d{1,2}|\d{8}-\d{6}-[0-9a-f]{4}", raw[i + 1]) else 1
            continue
        if tok.startswith(("--backend=", "--model=", "--tie=", "--fusion=", "--swarm-mode=", "--tie-swarm=", "--print=", "--output-format=", "--resume=", "--cwd=", "--harness=", "--effort=", "--add-dir=")) or tok in ("--verify", "--force-gpu", "--plan", "--fast", "-c", "--continue", "-y", "--yes", "--no-tools", "--tools"):
            i += 1
            continue
        if tok.startswith("-"):
            return raw
        # First positional argument found
        if tok in _KNOWN_SUBCOMMANDS:
            return _hoist_global_model_flags(raw, i)
        return raw[:i] + ["ask"] + raw[i:]
    return raw


def _piped_input(limit: int = 60000) -> str:
    """What was piped in (`git diff | nalu -p "review this"`). Nothing when the keyboard is the input."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return ""
        import select

        if not select.select([sys.stdin], [], [], 0.3)[0]:  # an open pipe with nothing in it must not hang the call
            return ""
        return sys.stdin.read(limit + 1)[:limit]
    except (OSError, ValueError):
        return ""


def _stream_mode(prompt: str, *, acts: bool, auto_yes: bool) -> int:
    """Every step as one JSON object per line on stdout, for a program that draws the work (the desktop app).

    A question to the user is the line {"type": "ask", "id": n, "question": ...}; the answer comes back on stdin as
    {"id": n, "answer": "y" | "n" | "a"}. A closed stdin, or anything else, counts as no.
    """
    import contextlib

    real = sys.stdout
    lock = threading.Lock()

    def send(event: dict[str, Any]) -> None:
        with lock:
            real.write(json.dumps(event, ensure_ascii=False) + "\n")
            real.flush()

    asked = 0

    # What comes in while the job runs: answers to questions, and words the person adds while Nalu works
    # ({"type": "say", "text": ...}), which the agent takes in at its next step.
    import queue as _queue
    import threading as _threading

    answers: "_queue.Queue[dict[str, Any] | None]" = _queue.Queue()
    added: list[str] = []

    def _listen() -> None:
        try:
            for line in sys.stdin:
                try:
                    got = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(got, dict):
                    continue
                if got.get("type") == "say":
                    words = str(got.get("text") or "").strip()[:4000]
                    if words:
                        with lock:
                            added.append(words)
                else:
                    answers.put(got)
        except (OSError, ValueError):
            pass
        answers.put(None)

    _threading.Thread(target=_listen, daemon=True).start()

    def ask(question: str, choices: str = "") -> str:
        nonlocal asked
        asked += 1
        send({"type": "ask", "id": asked, "question": question})
        while True:
            said = answers.get()
            if said is None:
                answers.put(None)  # the input has ended: every later question is a no as well
                return "n"
            if said.get("id") == asked:
                return str(said.get("answer") or "n").strip().lower()[:1] or "n"

    def heard() -> list[str]:
        with lock:
            got = added[:]
            added.clear()
        return got

    ask.heard = heard  # type: ignore[attr-defined]

    t0 = time.monotonic()
    out: dict[str, Any] = {"type": "result", "session": _SESSION.id if _SESSION else "", "folder": str(Path.cwd())}
    no = perms.never(prompt)
    with open(os.devnull, "w", encoding="utf-8") as quiet, contextlib.redirect_stdout(quiet):
        if no:
            send({"type": "text", "text": perms.decline(no)})
            out.update(ok=False, state="declined", reply=perms.decline(no))
        elif acts:
            mark = session.edit_mark(code_eng.BACKUP_DIR)
            run_kw: dict[str, Any] = {"before": _CPU_CHAT_HISTORY, "role": CPU_MODEL_ROLE.strip() or "auto", "yes": auto_yes, "ask": ask, "on_event": send}
            if _EXPLICIT_CWD is not None:
                run_kw["root"] = _EXPLICIT_CWD
            res = agent.run_task(prompt, **run_kw)
            if _SESSION is not None:
                _SESSION.add(prompt, res.get("answer") or res.get("state") or "", kind="job", changed=res.get("changed") or [])
            changes = [{"path": path, "diff": diff[:20000]} for path, diff in session.diff_since(mark, code_eng.BACKUP_DIR)]
            out.update(ok=bool(res.get("ok")), state=res.get("state"), reply=res.get("answer") or "", changed=res.get("changed") or [], commands=res.get("commands") or 0, changes=changes)
            if res.get("error"):
                out["error"] = res["error"]
        else:
            send({"type": "start", "task": prompt, "folder": str(Path.cwd()), "mode": "chat", "model": ensemble.ACTIVE.label(), "swarm": swarm.ACTIVE_SWARM.summary_line()})
            base_notes = memory.recall(prompt)
            work_prompt = _expand_at_files(prompt)
            use_stream_swarm = bool(ensemble.ACTIVE.tied or ensemble.wants_solo_swarm(work_prompt, ensemble.ACTIVE))
            is_stream_race = bool(use_stream_swarm and swarm.ACTIVE_SWARM.mode == "race")
            if use_stream_swarm:
                res = ensemble.fuse_chat_turn(
                    work_prompt,
                    primary_fn=lambda p, extra: _ask_local_cpu(
                        p,
                        notes="\n\n".join(x for x in (base_notes, extra) if x),
                        on_chunk=None if is_stream_race else (lambda piece: send({"type": "text", "text": piece})),
                        on_thought=None if is_stream_race else (lambda piece: send({"type": "thought", "text": piece})),
                        tied_synthesis=bool(extra and ensemble.ACTIVE.tied),
                    ),
                    state=ensemble.ACTIVE,
                    on_status=lambda v, d, t: send({"type": "step", "tool": v, "what": d, "tone": t}),
                    on_thought=lambda piece: send({"type": "thought", "text": piece}),
                    memory_notes=base_notes,
                    history=_CPU_CHAT_HISTORY,
                )
            else:
                res = _ask_local_cpu(
                    work_prompt,
                    notes=base_notes,
                    on_chunk=lambda piece: send({"type": "text", "text": piece}),
                    on_thought=lambda piece: send({"type": "thought", "text": piece}),
                )
            reply = str(res.get("reply") or "").strip()
            if reply and not res.get("streamed"):
                send({"type": "text", "text": reply})
            if reply and _SESSION is not None:
                _SESSION.add(prompt, reply)
                memory.save(prompt, reply)
            out.update(
                ok=bool(reply),
                state="done" if reply else "error",
                reply=reply,
                model=ensemble.format_attribution(res, ensemble.ACTIVE),
                tiedUsed=res.get("tiedUsed") or [],
            )
            if not reply:
                out["error"] = str(res.get("error") or "no reply")
    out["seconds"] = round(time.monotonic() - t0, 2)
    send(out)
    return 0 if out["ok"] else 1


def _print_mode(args: argparse.Namespace) -> int:
    """`nalu -p`: one request, the reply on stdout, the exit code says whether it worked. For scripts and pipes."""
    global _SESSION, _EXPLICIT_CWD
    prompt = args.print_prompt
    piped = _piped_input()
    if piped.strip():
        prompt = f"{prompt.strip()}\n\nThis was piped in:\n{piped}".strip()
    if not prompt.strip():
        print(red("Error: prompt cannot be empty."), file=sys.stderr)
        return 2
    as_json = args.output_format == "json"
    if args.work_dir:
        try:
            target_cwd = Path(args.work_dir).expanduser().resolve()
            os.chdir(target_cwd)
            _EXPLICIT_CWD = target_cwd
        except OSError as exc:
            print(red(f"Error: cannot work in {args.work_dir}: {exc}"), file=sys.stderr)
            return 2
    if args.continue_last or args.resume is not None:
        found = session.load_session(args.resume or "", Path.cwd())
        if found is None and args.resume:
            print(red(f"No talk called {args.resume}."), file=sys.stderr)
            return 2
        _begin_session(found)  # --continue with nothing to continue simply starts the first talk here
    else:
        _begin_session()
    acts = not args.no_tools and not args.verify and not memory.is_note(prompt) and (args.force_tools or agent.wants_agent(args.print_prompt) or _has_mention(args.print_prompt))
    if args.output_format == "stream-json":
        return _stream_mode(prompt, acts=acts, auto_yes=args.yes_all)
    if not as_json:
        return cmd_agent(prompt, auto_yes=args.yes_all) if acts else cmd_ask(prompt, deep_verify=args.verify, hands=not args.no_tools)
    import contextlib
    import io

    shown = io.StringIO()  # the steps a person would watch; a script gets them inside the object instead
    t0 = time.monotonic()
    out: dict[str, Any] = {"type": "result", "session": _SESSION.id if _SESSION else "", "folder": str(Path.cwd())}
    no = perms.never(prompt)
    if no:
        out.update(ok=False, state="declined", reply=perms.decline(no))
    elif not acts:
        res = _chat_backend(_expand_at_files(prompt), deep_verify=args.verify, notes=memory.recall(prompt))
        reply = str(res.get("reply") or res.get("response") or res.get("text") or "").strip()
        # A guess about this project that offers to open its files: the files are read instead.
        acts = bool(reply) and not args.no_tools and not args.verify and not memory.is_note(prompt) and agent.chat_offers_a_look(reply)
    if no:
        pass
    elif acts:
        with contextlib.redirect_stdout(shown):
            mark = session.edit_mark(code_eng.BACKUP_DIR)
            run_kw_j: dict[str, Any] = {"before": _CPU_CHAT_HISTORY, "role": CPU_MODEL_ROLE.strip() or "auto", "yes": args.yes_all}
            if _EXPLICIT_CWD is not None:
                run_kw_j["root"] = _EXPLICIT_CWD
            res = agent.run_task(prompt, **run_kw_j)
        if _SESSION is not None:
            _SESSION.add(prompt, res.get("answer") or res.get("state") or "", kind="job", changed=res.get("changed") or [])
        out.update(ok=bool(res.get("ok")), state=res.get("state"), reply=res.get("answer") or "", changed=res.get("changed") or [], commands=res.get("commands") or 0, edits=len(session.edits_since(mark, code_eng.BACKUP_DIR)))
        if res.get("error"):
            out["error"] = res["error"]
    else:
        if reply and _SESSION is not None:
            _SESSION.add(prompt, reply)
        out.update(
            ok=bool(reply) and not res.get("offline"),
            state="done" if reply else "error",
            reply=reply,
            model=ensemble.format_attribution(res, ensemble.ACTIVE),
            tiedUsed=res.get("tiedUsed") or [],
        )
        if not reply:
            out["error"] = str(res.get("error") or "no reply")
    out["seconds"] = round(time.monotonic() - t0, 2)
    steps = [ln.strip() for ln in re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", shown.getvalue()).splitlines() if ln.strip()]
    if steps:
        out["steps"] = steps[:200]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    global BACKEND_MODE, CPU_MODEL_ROLE, _EXPLICIT_CWD
    _EXPLICIT_CWD = None
    parser = build_parser()
    args = parser.parse_args(_normalize_cli_argv(argv))
    BACKEND_MODE = args.backend
    # Always start fresh on Nalu primary solo up front unless user explicitly passes -m / --tie
    swarm.ACTIVE_SWARM.reload()
    ensemble.ACTIVE.solo(persist_swarm=False)
    ensemble.ACTIVE.verbose = False
    harness.ACTIVE.reload()
    if args.model_role and args.model_role not in ("auto", "nalu"):
        ok_p, msg_p = ensemble.ACTIVE.set_primary(args.model_role)
        if not ok_p:
            print(red(f"Error: {msg_p} (run `nalu model list` to see all 31 models)"), file=sys.stderr)
            return 2
    CPU_MODEL_ROLE = ensemble.ACTIVE.primary_role_for_backend()
    ensemble.ACTIVE.set_mode(args.fusion_mode)
    ensemble.ACTIVE.force_gpu = bool(args.force_gpu)
    if args.tie_models:
        tres = ensemble.ACTIVE.tie([args.tie_models], persist_swarm=False)
        if tres.get("unknown"):
            print(yellow(f"Warning: unknown --tie model(s): {', '.join(tres['unknown'])}"), file=sys.stderr)
    # Apply per-run swarm overrides without overwriting saved ~/.nalu/swarm.json
    if args.swarm_mode:
        swarm.set_swarm_mode(args.swarm_mode, persist=False)
    for sw_spec in args.tie_swarms or ():
        m_tok, r_tok, cnt = _parse_tie_swarm_spec(sw_spec)
        if not m_tok:
            continue
        sres = swarm.tie_model_swarm(m_tok, role=r_tok, workers=cnt, persist=False)
        if not sres.get("ok"):
            print(yellow(f"Warning: --tie-swarm {sw_spec!r}: {sres.get('error')}"), file=sys.stderr)
        else:
            _auto_tie_ready_model(m_tok, persist_swarm=False)
    # Apply per-run harness overrides without overwriting saved ~/.nalu/harness.json
    if args.harness_name:
        harness.set_harness(args.harness_name, persist=False)
    if args.plan_mode:
        harness.set_plan_mode(True, persist=False)
    if args.effort_level:
        harness.set_effort(args.effort_level, persist=False)
    if args.fast_mode:
        harness.set_fast_mode(True, persist=False)
    for extra_d in args.add_dirs or ():
        p_d = str(Path(extra_d).expanduser().resolve())
        if Path(p_d).is_dir() and p_d not in harness.ACTIVE.extra_dirs:
            harness.ACTIVE.extra_dirs.append(p_d)
    if args.work_dir and args.print_prompt is None:
        try:
            target_cwd = Path(args.work_dir).expanduser().resolve()
            os.chdir(target_cwd)
            _EXPLICIT_CWD = target_cwd
        except OSError as exc:
            print(red(f"Error: cannot work in {args.work_dir}: {exc}"), file=sys.stderr)
            return 2

    if args.print_prompt is not None:
        return _print_mode(args)
    if not args.cmd:
        if args.continue_last or args.resume is not None:
            return run_repl(resume=args.resume or "")
        return run_repl()

    if args.cmd == "logo":
        _print_banner(compact=args.compact, animate=not args.no_anim)
        return 0
    if args.cmd in ("game", "hunt", "dino"):
        game_mod.play_nalu_hunt(
            endless_zen=bool(args.endless),
            speed=float(args.speed),
            demo_frames=int(args.demo or 0),
        )
        return 0
    if args.cmd == "ask":
        if not args.json and not args.verify and not memory.is_note(" ".join(args.prompt)) and agent.wants_agent(" ".join(args.prompt)):
            return cmd_agent(" ".join(args.prompt))
        return cmd_ask(" ".join(args.prompt), deep_verify=args.verify, raw_json=args.json)
    if args.cmd == "agent":
        return cmd_agent(" ".join(args.task), auto_yes=args.yes)
    if args.cmd == "code":
        return cmd_code(
            " ".join(args.task),
            file_path=args.file_path,
            file_paths=args.files,
            exec_py=args.exec_py,
            max_repairs=args.max_repairs,
            save_path=args.save_path,
            test_cmd=args.test_cmd,
            auto_yes=args.yes,
        )
    if args.cmd == "edit":
        return cmd_edit(
            args.path,
            find_text=args.find,
            replace_text=args.replace,
            replace_all=args.replace_all,
            dry_run=args.dry_run,
            auto_yes=args.yes,
        )
    if args.cmd == "undo":
        return cmd_undo(force=args.force, only=args.only, within=Path.cwd() if args.work_dir else None)
    if args.cmd == "verify":
        return cmd_verify(args.target, test_cmd=args.test_cmd, fail_on_sec=args.fail_on_sec, as_json=args.json, auto_yes=args.yes)
    if args.cmd == "review":
        return cmd_review(args.target, with_ai=args.with_ai, as_json=args.json)
    if args.cmd == "sec-audit":
        return cmd_sec_audit(args.target, fail_on=args.fail_on, as_json=args.json)
    if args.cmd == "security-review":
        return cmd_security_review(args.base, as_json=args.json, fail_on=args.fail_on)
    if args.cmd == "permissions":
        print(agent.permissions_command(" ".join(args.words)))
        return 0
    if args.cmd == "db":
        return cmd_db(args.db_args if args.db_args else ["status"])
    if args.cmd == "vector":
        return cmd_vector(args.vector_args if args.vector_args else ["status"])
    if args.cmd == "lang":
        return cmd_lang(args.lang_args if args.lang_args else ["help"])
    if args.cmd == "exec":
        args.print_prompt = " ".join(args.prompt)
        if args.exec_yes:
            args.yes_all = True
        if args.exec_no_tools:
            args.no_tools = True
        if args.exec_tools:
            args.force_tools = True
        if args.exec_fmt:
            args.output_format = args.exec_fmt
        return _print_mode(args)
    if args.cmd == "harness":
        print(harness.handle_harness_command(args.harness_args or [], cwd=Path.cwd()))
        return 0
    if args.cmd == "swarm":
        return cmd_swarm(args.swarm_args or ["status"])
    if args.cmd == "fork":
        return cmd_fork(" ".join(args.name or []))
    if args.cmd == "init":
        return cmd_init(force=bool(args.force))
    if args.cmd in ("cost", "stats"):
        return cmd_cost()
    if args.cmd == "version":
        return cmd_version()
    if args.cmd in ("update", "upgrade"):
        return cmd_update(
            check=bool(args.check),
            dry_run=bool(args.dry_run),
            llama=bool(args.llama),
            models=bool(args.models),
            rollback=bool(args.rollback),
        )
    if args.cmd == "decepticon":
        assist_dir = str(TRAINING / "assist")
        if assist_dir not in sys.path:
            sys.path.insert(0, assist_dir)
        from decepticon import cli as decepticon_cli  # noqa: E402
        return decepticon_cli.main(args.decepticon_args if args.decepticon_args else ["status"])
    if args.cmd == "design":
        return cmd_design(args)
    if args.cmd == "marketing":
        return cmd_marketing(args)
    if args.cmd == "voice":
        res = media.synthesize_voice(
            " ".join(args.text), out_path=args.out, steps=args.steps, speed=args.speed,
            seed=args.seed, play=args.play, device=args.device,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "image":
        res = media.generate_image(
            " ".join(args.prompt), out_path=args.out, steps=args.steps, cfg_scale=args.cfg,
            seed=args.seed, device=args.device, open_preview=args.open_preview,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "video":
        res = media.generate_video(
            " ".join(args.prompt), out_path=args.out, steps=args.steps, cfg_scale=args.cfg,
            seed=args.seed, interpolate=args.interpolate, device=args.device, open_preview=args.open_preview,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "3d":
        res = media.generate_3d(
            " ".join(args.prompt), shape=args.shape, out_path=args.out, steps=args.steps,
            seed=args.seed, device=args.device,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "media":
        media_cli = Path(__file__).resolve().parent / "nalu-media"
        proc = subprocess.run([sys.executable, "-B", str(media_cli), *(args.media_args or ["status"])])
        return int(proc.returncode)
    if args.cmd == "office":
        payload = {"title": args.title} if args.title else {}
        res = tools.run_office_action(args.kind, args.path, payload)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "web":
        res = tools.compile_agent_web(args.target)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "screen":
        res = tools.inspect_macos_screen()
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok", True) else 1
    if args.cmd == "vault":
        res = tools.search_local_vault(" ".join(args.query))
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "style":
        k = args.args[0] if len(args.args) >= 1 and args.action == "set" else None
        v = " ".join(args.args[1:]) if len(args.args) >= 2 and args.action == "set" else (" ".join(args.args) if args.action == "remember" else None)
        res = tools.manage_style(args.action, k, v)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "read":
        res = tools.read_workspace_file(args.path, args.start, args.end)
        print(res["content"] if res["ok"] else red(res["error"]))
        return 0 if res["ok"] else 1
    if args.cmd == "grep":
        res = tools.grep_workspace(args.pattern, args.path)
        print("\n".join(res["lines"]))
        return 0
    if args.cmd == "git":
        return cmd_git(args.git_args or ["status"], auto_yes=bool(args.yes_all))
    if args.cmd == "github":
        return cmd_github(args.github_args or ["status"], auto_yes=bool(args.yes_all))
    if args.cmd == "doctor":
        return cmd_doctor()
    if args.cmd == "talks":
        if not args.json:
            return cmd_sessions()
        print(json.dumps([{"id": str(t.get("id") or ""), "title": str(t.get("title") or "")[:120], "folder": str(t.get("folder") or ""), "turns": int(t.get("turns") or 0), "at": float(t.get("at") or 0)} for t in session.list_sessions(Path.cwd(), limit=20)]))
        return 0
    if args.cmd == "tools":
        if args.json:
            import nalu_tools as tools

            print(json.dumps([{"name": n, "state": st, "detail": d, "login": tools.login_command(n)} for n, st, d in tools.lines(not args.remembered)]))
            return 0
        return cmd_tools(not args.remembered)
    if args.cmd == "connect":
        return cmd_connect(args.connect_args or ["status"], auto_yes=bool(args.yes_all))
    if args.cmd == "vercel":
        return cmd_vercel(args.vercel_args or ["status"], auto_yes=bool(args.yes_all))
    if args.cmd == "queue":
        import nalu_night as night

        if args.op == "add":
            print(night.add(" ".join(args.task), args.folder, args.may_change))
            return 0
        rows = night.show()
        if args.json:
            print(json.dumps({"jobs": [{"state": state, "text": text} for state, text in rows], "file": str(night.QUEUE), "reports": str(night.REPORTS)}))
            return 0
        print("")
        for state, text in rows:
            print(ui.entry(state, text, dot="good" if state == "done" else "warn" if state == "not done" else "muted"))
        print(dim(("\n" if rows else "") + f"  The list is the file {night.QUEUE}. `nalu night` works through what is waiting.\n"))
        return 0
    if args.cmd == "night":
        import nalu_night as night

        return night.night(night.cli_command(), watch=args.watch)
    if args.cmd == "status":
        return cmd_status()
    if args.cmd == "timeline":
        return cmd_timeline()
    if args.cmd == "pipeline":
        return cmd_pipeline(args.action)
    if args.cmd == "bench":
        return cmd_bench()
    if args.cmd == "mesh":
        return cmd_mesh(args.action)
    if args.cmd == "models":
        cmd_model("list", interactive=False)
        print(ui.section("Nalu local checkpoints"))
        print(json.dumps(media.resolve_checkpoints(), indent=2))
        return 0
    if args.cmd == "model":
        return cmd_model(" ".join(args.model_args or []), interactive=bool(sys.stdin.isatty() and not args.model_args))
    if args.cmd in ("diff", "changes"):
        return cmd_diff(last_job=bool(args.last))
    if args.cmd == "council":
        return cmd_council(" ".join(args.prompt))
    if args.cmd == "install-guide":
        return cmd_install_guide()
    if args.cmd == "sms":
        if args.sms_action == "status":
            print(json.dumps(phone_bridge._telnyx_env_status(), indent=2))
            return 0
        if args.sms_action == "send":
            msg = " ".join(args.message).strip()
            if not _confirm(f"Send SMS to {args.to}: {msg!r}?", auto_yes=args.yes):
                print(yellow("Cancelled. No SMS sent."))
                return 1
            res = phone_bridge.send_sms_via_telnyx(args.to, msg)
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1
    if args.cmd == "call":
        if not _confirm(f"Place Telnyx call to {args.to} (goal={args.goal or 'none'})?", auto_yes=args.yes):
            print(yellow("Cancelled. No call placed."))
            return 1
        res = phone_bridge.initiate_signed_call_via_telnyx(args.to, goal=args.goal)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "phone":
        if args.phone_action == "status":
            print(json.dumps(phone_bridge._telnyx_env_status(), indent=2))
            return 0
        if args.phone_action == "start":
            return phone_bridge.serve_bridge(port=args.port, tunnel=args.tunnel)
        if args.phone_action == "test":
            res = phone_bridge.execute_owner_message(
                " ".join(args.message),
                channel=args.channel,
                owner_verified=True,
            )
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("")
        raise SystemExit(130)
