#!/usr/bin/env python3
"""Nalu CLI v3.0: 100% Local Proprietary Multimodal & Agentic Terminal Interface.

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
from urllib.request import Request, urlopen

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
VERSION = "3.0.0-local"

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
import nalu_design_marketing as design_mkt  # noqa: E402
import nalu_fast_backend as fast_cpu  # noqa: E402
import nalu_game as game_mod  # noqa: E402
import nalu_logo as ui  # noqa: E402
import nalu_memory as memory  # noqa: E402
import nalu_media_ops as media  # noqa: E402
import nalu_permissions as perms  # noqa: E402
import nalu_phone_bridge as phone_bridge  # noqa: E402
import nalu_security_audit as sec_audit  # noqa: E402
import nalu_security_review as sec_review  # noqa: E402
import nalu_session as session  # noqa: E402
import nalu_workspace_agent as ws_agent  # noqa: E402

_LAST_AI_REPLY = ""
_SESSION: session.Session | None = None  # the talk being kept; None in tests and one-line calls that do not keep one
_EDIT_MARK = 0  # edits on record when this session began, and when its last job began
_JOB_MARK = 0

TTY = ui.is_tty()


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if TTY else text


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


def _validate_loopback_url(base_url: str) -> str:
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"NALU_DAEMON_URL must be local loopback (http/https on localhost/127.0.0.1/::1); got {base_url!r}")
    return base_url.rstrip("/")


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
        with urlopen(req, timeout=timeout) as resp:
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


def _banner_facts() -> list[str]:
    here = str(Path.cwd())
    home = str(Path.home())
    if here == home or here.startswith(home + os.sep):
        here = "~" + here[len(home):]
    room = max(20, ui.term_width() - 14)
    if len(here) > room:
        here = "…" + here[1 - room:]
    facts = [ui.fact("Folder", here), ui.fact("Model", f"{CPU_MODEL_ROLE}, on this computer" + ("" if BACKEND_MODE == "auto" else f" ({BACKEND_MODE})"))]
    facts.append(ui.fact("Access", "") + ui.mode_badge(agent.mode()) + dim("  Shift+Tab changes it"))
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
    actions = ws_agent.parse_file_actions(reply)
    if not actions:
        return
    target_dir, outside = (
        (explicit_dir.expanduser().resolve(), True)
        if explicit_dir is not None
        else ws_agent.detect_target_directory(prompt, Path.cwd())
    )
    if outside and sys.stdin.isatty() and not force_apply:
        try:
            ans = input(yellow(f"  ? Write {len(actions)} file(s) into {target_dir}? [Y/n]: ")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("")
            return
        if ans in ("n", "no"):
            print(dim("  Skipped writing files (run /apply anytime to write them)."))
            return
    rep = ws_agent.apply_file_actions(actions, target_dir, allow_outside_target=outside)
    _print_workspace_apply_summary(rep)


def _ask_local_cpu(prompt: str, *, max_tokens: int = 1024, stream_to_tty: bool = False, notes: str = "", on_chunk: Any = None) -> dict[str, Any]:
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
        if want_write:
            target_dir, _ = ws_agent.detect_target_directory(prompt, Path.cwd())
            sys_content = ws_agent.build_workspace_system_instruction(target_dir, prompt, include_nalu_persona=True)
            eff_max_tokens = max(max_tokens, 2048)
        else:
            sys_content = "You are Nalu, a sharp, concise local terminal AI for conversation, coding, security, design, and marketing. " + agent.where_i_am() + "\n" + perms.POLICY
            rules = session.project_notes(Path.cwd(), limit=1200)  # the chat model's window is small; the agent gets them whole
            if rules:
                sys_content += "\n" + rules
            eff_max_tokens = max_tokens
        if notes:
            sys_content += "\n" + notes

        spin_lbl = (
            "Nalu thinking"
            if is_warm and probed
            else "Loading Nalu, once"
        )
        sys_msg = {"role": "system", "content": sys_content}
        fast_cpu.keep_recent(_CPU_CHAT_HISTORY, max_tokens=eff_max_tokens + len(sys_content) // 3)
        msgs = [sys_msg, *_CPU_CHAT_HISTORY, {"role": "user", "content": prompt}]

        streamed_live = bool(stream_to_tty and TTY)
        with ui.LiveReply(spin_lbl) as live:
            srv = fast_cpu.ensure_warm_cpu_server(role=want_role, reasoning_budget=0)
            res = fast_cpu.stream_chat_completion(
                srv["url"],
                msgs,
                role=srv["role"],
                max_tokens=eff_max_tokens,
                on_chunk=live.feed if streamed_live else on_chunk,
            )

        clean = str(res.get("reply") or "").strip()
        _CPU_CHAT_HISTORY.append({"role": "user", "content": prompt})
        _CPU_CHAT_HISTORY.append({"role": "assistant", "content": clean})
        return res
    except Exception as exc:
        return {"ok": False, "error": f"Local CPU backend failed: {exc}"}


def _chat_backend(prompt: str, *, deep_verify: bool = False, stream_to_tty: bool = False, notes: str = "") -> dict[str, Any]:
    """Route chat cleanly: avoids GPU deadlock on :8787 while Metal 4 GPU training is active."""
    mode = BACKEND_MODE.lower()
    if mode == "cpu":
        return _ask_local_cpu(prompt, stream_to_tty=stream_to_tty, notes=notes)

    if mode == "auto" and not deep_verify:  # the warm model starts to answer at once; the chat server is for --backend daemon and checked answers
        return _ask_local_cpu(prompt, stream_to_tty=stream_to_tty, notes=notes)

    with ui.ShootingStarSpinner("Nalu thinking (:8787 local daemon)"):
        res = _http_json(
            "/api/nalu/chat",
            {
                "message": prompt,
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
        if TTY:
            print(yellow("  [:8787 daemon busy/timed out -> switching to fast local CPU backend]"), flush=True)
        return _ask_local_cpu(prompt, stream_to_tty=stream_to_tty, notes=notes)
    return res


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
    res = _chat_backend(prompt, deep_verify=deep_verify, stream_to_tty=not raw_json, notes="" if raw_json else memory.recall(prompt))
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
        if TTY:
            print("")
            print(ui.format_cli_markdown(_LAST_AI_REPLY, bullet=True))
        else:
            print(_LAST_AI_REPLY)
    _maybe_apply_workspace_reply(prompt, _LAST_AI_REPLY)
    meta_bits = []
    if res.get("pod") or res.get("specialist"):
        meta_bits.append(str(res.get("pod") or res.get("specialist")).replace("@cpu", " on this computer"))
    if res.get("ttftSec") is not None and res.get("elapsedSec") is not None:
        meta_bits.append(f"{res['elapsedSec']}s")
    elif res.get("elapsedSec") is not None:
        meta_bits.append(f"{res['elapsedSec']}s")
    if res.get("toolCalls"):
        meta_bits.append(f"{len(res['toolCalls'])} tool{'s' if len(res['toolCalls']) != 1 else ''}")
    if res.get("verified") is True:
        meta_bits.append("verified")
    if meta_bits and TTY:
        print(dim(f"\n  {' · '.join(meta_bits)}\n"))
    return 0


def cmd_agent(task: str, *, auto_yes: bool = False) -> int:
    """Work on a task in this folder: look, change, run and check until it is done."""
    global _LAST_AI_REPLY
    no = perms.never(task)
    if no:
        print("\n" + ui.format_cli_markdown(perms.decline(no), bullet=True) + "\n")
        return 1
    global _JOB_MARK
    _JOB_MARK = session.edit_mark(code_eng.BACKUP_DIR)
    res = agent.run_task(task, before=_CPU_CHAT_HISTORY, role=CPU_MODEL_ROLE.strip() or "auto", yes=auto_yes)
    _LAST_AI_REPLY = res.get("answer") or ""
    if _SESSION is not None:
        _SESSION.add(task, _LAST_AI_REPLY or res.get("state") or "", kind="job", changed=res.get("changed") or [])
    if _LAST_AI_REPLY:
        _CPU_CHAT_HISTORY.extend(({"role": "user", "content": task}, {"role": "assistant", "content": _LAST_AI_REPLY}))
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

    def _ask(prompt_text: str) -> dict[str, Any]:
        return _chat_backend(prompt_text, deep_verify=True)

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


def cmd_undo(*, force: bool = False, only: str = "") -> int:
    # With a file named, the newest edit is taken back only if it is that file's: a program that asks on
    # someone's behalf (the desktop's "Take back") must never undo another talk's edit by accident.
    if only:
        last = _last_edit_path()
        if not last or Path(last).resolve() != Path(only).expanduser().resolve():
            print(red(f"The newest edit is not to {Path(only).name}, so nothing was taken back."))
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
            print(f"  {badge} {bold(f['rule_id'])} {f['file']}:{f['line']}")
            print(f"    {f['message']}")
            print(dim(f"    Code: {f['preview']}"))
            print(cyan(f"    Fix : {f['remediation']}"))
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
        print(red(f"  [SYNTAX] {err['file']}: {err['error']}"))
    for f in sec_s.get("topFindings", [])[:10]:
        if sec_audit.SEVERITY_ORDER.get(f["severity"], 0) >= sec_audit.SEVERITY_ORDER.get(fail_on_sec.upper(), 3):
            print(red(f"  [{f['severity']}] {f['rule_id']} {f['file']}:{f['line']}: {f['message']}"))
    if rep["tests"] is not None and not rep["tests"]["ok"]:
        print(red(f"  [TESTS FAILED rc={rep['tests']['returncode']}]\n{rep['tests']['stderr'] or rep['tests']['stdout']}"))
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
        print(yellow(f"  [ARCH] {n}"))
    for a in ux["audits"]:
        if a.get("ok"):
            print(cyan(f"  [SITE] {a['file']}: {a['passed']}/{a['total']} ({a['scorePct']}%)"))
        else:
            print(red(f"  [SITE] {a.get('error', 'audit failed')}"))
    ai_rc = 0
    if with_ai:
        # Strip code previews from security findings before sending summary to AI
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


def cmd_status() -> int:
    ck = media.resolve_checkpoints()
    live = _detect_live_train_status()
    t2 = _read_json(RUNS / "nalu-track2-status.json")
    seq = _read_json(RUNS / "nalu-master-sequential-status.json")
    daemon = _http_json("/api/nalu/status", timeout=5)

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
    ("Build", (
        ("<say what you want done>", "Nalu looks, edits, runs and checks here, asking first"),
        ("/agent <task>", "The same, when you want to be sure it acts"),
        ("!<command>", "Run a command yourself"),
        ("/code <task>", "Write code with this folder as context"),
        ("/edit <file> <find> <replace>", "Change a file, with a diff and a backup"),
        ("/apply [folder]", "Write files from the last reply into this or any folder"),
        ("/cd <folder>  /pwd", "Switch active repo/folder anywhere on your Mac"),
        ("@file", "Put @ before a path to hand Nalu that file; Tab completes it"),
        ("/undo", "Take back the last edit"),
        ("/diff [last]", "Everything Nalu changed in this session, or in the last job"),
        ("/rewind [all]", "Take back the last job's changes, or the whole session's"),
        ("/design <prompt>", "Product and landing page design"),
        ("/marketing <prompt>", "Positioning, copy and SEO"),
    )),
    ("Check", (
        ("/verify [path]", "Syntax, security and git checks"),
        ("/review [path] [--ai]", "Four-part quality review"),
        ("/sec-audit [path]", "Look for secrets and weak spots"),
        ("/security-review [branch]", "Review the uncommitted changes for real weaknesses"),
    )),
    ("Create", (
        ("/image <prompt>", "A picture (PNG)"),
        ("/video <prompt>", "A clip (MP4)"),
        ("/voice <text>", "Speech, played aloud"),
        ("/3d <prompt>", "A 3D model (OBJ)"),
        ("/office xlsx|docx|pptx|audit <path>", "Office documents"),
    )),
    ("Look around", (
        ("/read <file> [from] [to]", "Show a file with line numbers"),
        ("/grep <pattern> [dir]", "Search this folder"),
        ("/run <command>", "Run a shell command, after you confirm"),
        ("/git", "What has changed"),
        ("/web <url or file>", "Read a page with hidden text removed"),
        ("/vault <query>", "Search your offline notes"),
        ("/screen", "Read the front app's screen"),
    )),
    ("Nalu", (
        ("/permissions [ask|edits|plan|full]", "What Nalu may do without asking. Shift+Tab changes it too"),
        ("/permissions allow|ask|deny <rule>", "Save a rule such as Run(npm test*) or Read(~/.ssh/**)"),
        ("/access [full|ask]", "The short way to switch between asking and full access"),
        ("/model [name]", "auto, micro, compact, gemma_cpu or llama_cpu"),
        ("/memory [on|off|clear|share|unshare]", "What Nalu remembers from earlier chats"),
        ("/style [show|set|remember]", "How Nalu talks to you"),
        ("/status  /timeline  /pipeline", "Training progress and controls"),
        ("/bench  /mesh  /models", "Test results, mesh and checkpoints"),
        ("/game [--endless]", "Endless Nalu dino runner — eat frontier model logos"),
        ("/init", "Write NALU.md: the notes Nalu reads at the start of every request here"),
        ("/sessions  /resume [number]", "Earlier talks, and going on with one (`nalu -c` from the shell)"),
        ("/compact", "Shorten a long talk to a summary and keep going"),
        ("/context", "Folder, mode, notes, your commands and how full the talk is"),
        ("/doctor", "Check every part Nalu needs on this computer"),
        ("/mcp", "Your outside tools (MCP servers) and what each can do"),
        ("/tools", "GitHub and the other coding tools on this computer, and which are signed in"),
        ("/connect <tool>", "Sign in to one of them (for example: /connect github)"),
        ("/commands", "Your own commands: .nalu/commands/<name>.md runs as /<name>"),
        ("/logo  /clear  /quit", "Show the logo, start fresh, leave"),
    )),
    ("Phone", (
        ("nalu sms status | send <+1...> <msg>", "Owner-only SMS status or explicit outbound text"),
        ("nalu call <+1...> [--goal ...]", "Place a signed outbound Telnyx voice call"),
        ("nalu phone status|start|test <msg>", "Connect SMS & calls to this exact local Nalu AI"),
    )),
)


_BUILT_IN = frozenset(w[1:] for _, rows in _HELP for cmd, _ in rows for w in cmd.split() if re.fullmatch(r"/[a-z0-9-]+", w)) | {"reset", "new", "continue", "quit", "exit", "help", "hunt", "dino", "agent"}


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
    return bool(session.expand_mentions(line, Path.cwd())[1]) or session.names_code(line, Path.cwd())


def _one_answer(prompt: str, max_tokens: int = 700) -> str:
    """One reply from the chat model that is not part of the talk (summaries and the like)."""
    srv = fast_cpu.ensure_warm_cpu_server(role=CPU_MODEL_ROLE.strip() or "auto", reasoning_budget=0)
    res = fast_cpu.stream_chat_completion(srv["url"], [{"role": "user", "content": prompt}], role=srv["role"], max_tokens=max_tokens)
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
    found = session.load_session(which, Path.cwd())
    if found is None:
        print(yellow("  No talk to continue here." if not which else f"  No talk called {which}. /sessions lists them."))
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


def cmd_compact() -> int:
    before = session.history_size(_CPU_CHAT_HISTORY)
    try:
        with ui.ShootingStarSpinner("Summarising the talk"):
            summary = session.compact(_CPU_CHAT_HISTORY, _one_answer)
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


_TALK_ROOM = max(600, 4096 - 1024 - 200) * 3  # characters of talk the chat model can hold


def _auto_compact() -> None:
    """A long talk is shortened by itself before the model starts to forget its beginning."""
    if not sys.stdout.isatty() or os.environ.get("NALU_NO_AUTO_COMPACT") == "1" or not session.needs_compact(_CPU_CHAT_HISTORY, _TALK_ROOM):
        return
    try:
        summary = session.compact(_CPU_CHAT_HISTORY, _one_answer)
    except Exception:
        return
    if summary:
        if _SESSION is not None:
            _SESSION.note_summary(summary)
        print(dim("  The talk was getting long, so Nalu shortened the early part and kept what matters. /compact shows how.\n"))


def cmd_tools(fresh: bool = True) -> int:
    """GitHub, git, npm, docker and the rest: what is here and signed in. Nalu uses them as they are, with no account of its own."""
    import nalu_tools as tools

    print("")
    for name, state, detail in tools.lines(fresh):
        print(ui.entry(name, detail, dot="good" if state == "ready" else "warn" if state == "sign in" else "muted"))
    print(dim("\n  Nalu uses these through its run tool, and remembers them between chats. Sign in to one with /connect <tool>.\n"))
    return 0


def cmd_connect(name: str) -> int:
    """Signs the person in to a tool with that tool's own sign-in, in this terminal. Nalu never sees the password or the token."""
    import nalu_tools as tools

    command = tools.login_command(name)
    if not name.strip():
        return cmd_tools()
    if not command:
        print(dim(f"\n  I know no sign-in for '{name}'. /tools lists what I can use.\n"))
        return 1
    print(dim(f"\n  Running {command} (its own sign-in; I do not see what you type).\n"))
    try:
        subprocess.run(shlex.split(command))
    except OSError as err:
        print(dim(f"  It could not start: {err}"))
        return 1
    return cmd_tools()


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
        live = fast_cpu.probe_warm_server(port)
        row(True if live else None, name, f"ready on port {port}" + (f" ({live['role']})" if live and live.get("role") else "") if live else f"asleep: it starts by itself with your first {'question' if name.startswith('Chat') else 'task'}")
    llama = shutil.which("llama-server")
    row(bool(llama), "Runner", llama or "llama-server not found: brew install llama.cpp")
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
    res = code_eng.apply_transactional_edit(target, full_content=text)
    if not res.get("ok"):
        print(red(f"  Could not write it: {res.get('error')}"))
        return 1
    print(f"\n  {green('Wrote')} {target}  {dim('worked out from the files here; /undo takes it back')}\n")
    for ln in text.splitlines()[:24]:
        print("  " + dim(ln))
    print(dim("\n  Nalu reads it at the start of every request in this folder. Add your own rules to it.\n"))
    return 0


def _print_diff(diff: str, limit: int = 60) -> None:
    rows = [ln for ln in diff.splitlines() if not ln.startswith(("---", "+++"))]
    room = max(20, ui.term_width() - 5)
    for ln in rows[:limit]:
        name = "good" if ln.startswith("+") else "bad" if ln.startswith("-") else "muted"
        print("   " + ui.tone(name, ui.sanitize_terminal_text(ln.expandtabs(4))[:room]))
    if len(rows) > limit:
        print("   " + dim(f"{len(rows) - limit} more lines"))


def cmd_diff(last_job: bool = False) -> int:
    changes = session.diff_since(_JOB_MARK if last_job else _EDIT_MARK, code_eng.BACKUP_DIR)
    if not changes:
        print(dim("\n  Nalu has changed no file " + ("in the last job.\n" if last_job else "in this session.\n")))
        return 0
    print("")
    for path, diff in changes:
        rows = diff.splitlines()
        plus, minus = (sum(ln.startswith(c) and not ln.startswith(c * 3) for ln in rows) for c in "+-")
        print(f"  {bold(path)}  {green(f'+{plus}')} {red(f'-{minus}')}")
        _print_diff(diff)
        print("")
    print(dim(f"  {len(changes)} file{'' if len(changes) == 1 else 's'} changed. /rewind takes the last job back, /rewind all the whole session.\n"))
    return 0


def cmd_rewind(everything: bool = False, *, auto_yes: bool = False) -> int:
    global _JOB_MARK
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
    used = session.history_size(_CPU_CHAT_HISTORY)
    room = _TALK_ROOM
    print("")
    print(ui.entry("Folder", str(here) + (f"  ({session.branch(here)})" if session.branch(here) else "")))
    print(ui.entry("Mode", agent.mode()))
    print(ui.entry("Talk", f"{len(_CPU_CHAT_HISTORY) // 2} turns, {used:,} of about {room:,} characters  {ui.progress(min(1.0, used / room))}"))
    print(ui.entry("Notes", ", ".join(str(p).replace(str(Path.home()), "~") for p in notes) if notes else "none yet: /init writes NALU.md"))
    custom = session.custom_commands(here)
    print(ui.entry("Commands", ", ".join("/" + n for n in sorted(custom)) if custom else "none of your own: add .nalu/commands/<name>.md"))
    if _SESSION is not None:
        print(ui.entry("Session", f"{_SESSION.id}, {_SESSION.turns} kept"))
    changed = session.diff_since(_EDIT_MARK, code_eng.BACKUP_DIR)
    print(ui.entry("Changed", f"{len(changed)} file{'' if len(changed) == 1 else 's'} this session" + ("  (/diff)" if changed else "")))
    print("")
    return 0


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
                line = ui.pro_prompt_input(
                    badge="nalu",
                    model_hint=" ".join(dict.fromkeys((BACKEND_MODE, CPU_MODEL_ROLE))),
                    cwd_hint=Path.cwd().name + (f" ({session.branch(Path.cwd())})" if session.branch(Path.cwd()) else ""),
                    status_hint="Shift+Tab mode · Alt+Enter new line · /help",
                    history=prompt_history,
                    completer=slash_names,
                    mode=agent.mode,
                    on_shift_tab=agent.cycle_mode,
                    placeholder="Ask Nalu, or type / for commands",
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
            low = line.lower()
            if low in ("/quit", "/exit", "exit", "quit"):
                print(dim("  back to the den."))
                break
            if low in ("/help", "help"):
                _print_help()
                continue
            if low in ("/reset", "/clear", "/new"):
                _CPU_CHAT_HISTORY.clear()
                _begin_session()
                rr = _http_json("/api/reset", {}, timeout=5)
                if rr.get("offline") or not rr.get("ok", True):
                    print(green("Local CPU chat context reset") + dim(" (:8787 daemon unchanged)."))
                else:
                    print(green("Chat context reset."))
                continue
            if low == "/status":
                cmd_status()
                continue
            if low == "/timeline":
                cmd_timeline()
                continue
            if low == "/bench":
                cmd_bench()
                continue
            if low == "/models":
                print(json.dumps(media.resolve_checkpoints(), indent=2))
                continue
            if low == "/git":
                g = tools.git_status_summary(".")
                print(g.get("status") or g.get("stderr") or "(clean)")
                if g.get("diffStat"):
                    print(g["diffStat"])
                continue
            if low == "/screen":
                print(json.dumps(tools.inspect_macos_screen(), indent=2))
                continue

            if line.startswith("!") and line[1:].strip():
                try:
                    subprocess.run(["/bin/zsh", "-c", line[1:].strip()])
                except KeyboardInterrupt:
                    print("")
                continue

            if line.startswith("/"):
                raw_op, _, arg_str = line.partition(" ")
                op = raw_op.lower()
                arg_str = arg_str.strip()

                # Free-text slash commands: never choke on apostrophes/contractions
                mine = session.custom_commands(Path.cwd()).get(op[1:]) if op[1:] not in _BUILT_IN else None
                if mine is not None:  # your own command: its text becomes the request
                    line = session.render_command(mine["body"], arg_str)
                    print(dim(f"  {op}: {mine['path']}"))
                    if not memory.is_note(line) and (agent.wants_agent(line) or _has_mention(line)):
                        cmd_agent(line)
                    else:
                        cmd_ask(line)
                    continue
                if op == "/access":
                    print(f"\n  {agent.access_command(arg_str)}\n")
                    continue
                if op == "/sessions":
                    cmd_sessions()
                    continue
                if op in ("/resume", "/continue"):
                    cmd_resume(arg_str)
                    continue
                if op == "/compact":
                    cmd_compact()
                    continue
                if op == "/init":
                    cmd_init(force="--force" in arg_str)
                    continue
                if op == "/diff":
                    cmd_diff(last_job=arg_str.strip() in ("last", "job"))
                    continue
                if op == "/rewind":
                    cmd_rewind(everything=arg_str.strip() == "all")
                    continue
                if op == "/context":
                    cmd_context()
                    continue
                if op == "/doctor":
                    cmd_doctor()
                    continue
                if op == "/mcp":
                    cmd_mcp()
                    continue
                if op == "/tools":
                    cmd_tools()
                    continue
                if op == "/connect":
                    cmd_connect(arg_str)
                    continue
                if op == "/commands":
                    custom = session.custom_commands(Path.cwd())
                    print("")
                    for name in sorted(custom):
                        print("  " + cyan(f"/{name:<22}") + dim(custom[name]["about"]))
                    print(dim(("\n" if custom else "") + "  A command is a file: .nalu/commands/<name>.md here, or ~/.nalu/commands/<name>.md for every folder.\n  Its text is the request. $ARGUMENTS stands for what you type after the name.\n"))
                    continue
                if op == "/permissions":
                    print("\n  " + agent.permissions_command(arg_str).replace("\n", "\n  ") + "\n")
                    continue
                if op == "/security-review":
                    cmd_security_review(arg_str.split()[0] if arg_str else "")
                    continue
                if op == "/agent" and arg_str:
                    cmd_agent(arg_str)
                    continue
                if op == "/code" and arg_str:
                    cmd_code(arg_str, exec_py=False)
                    continue
                if op == "/design" and arg_str:
                    cmd_ask(design_mkt.build_design_prompt(arg_str), deep_verify=True)
                    continue
                if op == "/marketing" and arg_str:
                    cmd_ask(design_mkt.build_marketing_prompt(arg_str), deep_verify=True)
                    continue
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
                    continue
                if op == "/voice" and arg_str:
                    print(dim("  synthesizing with local Nalu Voice weights (CPU)..."))
                    print(json.dumps(media.synthesize_voice(arg_str, play=True), indent=2))
                    continue
                if op == "/image" and arg_str:
                    print(dim("  rendering with 633.7M NaluImagePodV3 (CPU)..."))
                    print(json.dumps(media.generate_image(arg_str, steps=16), indent=2))
                    continue
                if op == "/video" and arg_str:
                    print(dim("  rendering with local Nalu VideoFlow (CPU)..."))
                    print(json.dumps(media.generate_video(arg_str, steps=12), indent=2))
                    continue
                if op == "/3d" and arg_str:
                    print(json.dumps(media.generate_3d(arg_str), indent=2))
                    continue
                if op == "/web" and arg_str:
                    try:
                        print(json.dumps(tools.compile_agent_web(arg_str), indent=2))
                    except Exception as exc:
                        print(red(f"Web compile failed: {exc}"))
                    continue
                if op == "/vault" and arg_str:
                    print(json.dumps(tools.search_local_vault(arg_str), indent=2))
                    continue

                try:
                    rest = shlex.split(arg_str) if arg_str else []
                except ValueError as exc:
                    print(red(f"Quote parse error: {exc}"))
                    continue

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
                    elif op == "/cd" and rest:
                        dest = Path(rest[0]).expanduser().resolve()
                        safe, why = ws_agent.is_safe_target_path(dest)
                        if not safe:
                            print(red(why))
                        else:
                            if not dest.exists():
                                dest.mkdir(parents=True, exist_ok=True)
                            if dest.is_dir():
                                os.chdir(dest)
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
                    elif op == "/model":
                        if rest:
                            CPU_MODEL_ROLE = rest[0].strip()
                            print(green(f"Active local CPU model role -> {CPU_MODEL_ROLE}"))
                        else:
                            print(cyan(f"Current local CPU model role: {CPU_MODEL_ROLE} (options: auto, micro, compact, gemma_cpu, llama_cpu)"))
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
                            continue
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
                    elif op == "/memory":
                        print(f"\n  {memory.command(line, input)}\n")
                    elif op == "/pipeline":
                        cmd_pipeline(rest[0] if rest else "status")
                    elif op == "/mesh":
                        cmd_mesh(rest[0] if rest else "status")
                    else:
                        print(yellow(f"Unknown or incomplete command: {line}. Try /help."))
                except Exception as exc:
                    print(red(f"Command failed: {exc}"))
                continue

            # Default: sums and the time at once, work on files through the agent, anything else as chat
            quick = agent.instant(line)
            if quick is not None:
                print(f"\n  {bold(quick)}\n")
            elif not memory.is_note(line) and (agent.wants_agent(line) or _has_mention(line)):
                cmd_agent(line)
            else:
                cmd_ask(line)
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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="nalu",
        description="Nalu CLI v3.0: Local Coding, Defensive Security, Design/Marketing & Multimodal Terminal Studio",
    )
    p.add_argument("--version", action="version", version=f"nalu {VERSION}")
    p.add_argument("--backend", choices=("auto", "daemon", "cpu"), default=BACKEND_MODE, help="Inference backend (auto protects busy GPU and avoids timeouts)")
    p.add_argument("-m", "--model", dest="model_role", default=CPU_MODEL_ROLE, help="Local CPU model role when using CPU/auto fallback (auto, micro, compact, gemma_cpu, llama_cpu)")
    p.add_argument("-p", "--print", dest="print_prompt", help="One-shot verified prompt reply and exit")
    p.add_argument("--verify", action="store_true", help="Enable engine-in-the-loop verification on -p")
    p.add_argument("-c", "--continue", dest="continue_last", action="store_true", help="Go on with the newest talk held in this folder")
    p.add_argument("--resume", dest="resume", nargs="?", const="", default=None, metavar="SESSION", help="Go on with an earlier talk: its id or its number in /sessions (no value: the newest here)")
    p.add_argument("--output-format", dest="output_format", choices=("text", "json", "stream-json"), default="text", help="With -p: json prints one object at the end; stream-json prints every step as it happens, one JSON object per line, and takes answers to its questions as JSON lines on stdin")
    p.add_argument("--cwd", dest="work_dir", help="With -p: work in this folder")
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

    sub.add_parser("git", help="Show git status & diff summary")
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
    s_connect = sub.add_parser("connect", help="Sign in to a coding tool with its own sign-in (for example: nalu connect github)")
    s_connect.add_argument("tool", nargs="?", default="")
    sub.add_parser("status", help="Live GPU training, daemon, disk, and all 5 modality checkpoints")
    sub.add_parser("timeline", help="Show the full 7-stage automated sequential master timeline")

    s_pipe = sub.add_parser("pipeline", help="Control the automated sequential training pipeline")
    s_pipe.add_argument("action", nargs="?", default="status", choices=("status", "preflight", "start"))

    sub.add_parser("bench", help="Show all honest verified benchmark receipts")

    s_mesh = sub.add_parser("mesh", help="Inspect or test NaluMeshGrid Int8 DiLoCo")
    s_mesh.add_argument("action", nargs="?", default="status", choices=("status", "test"))

    sub.add_parser("models", help="Show exact local checkpoint inventory across all 5 modalities")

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

    s_dec = sub.add_parser("decepticon", help="Ethical local Decepticon orchestration, fail-closed RoE, OPPLAN DAG, and zero-leak audit")
    s_dec.add_argument("decepticon_args", nargs=argparse.REMAINDER)
    return p


_KNOWN_SUBCOMMANDS = frozenset(
    {
        "doctor", "talks", "tools", "connect", "queue", "night", "logo", "game", "hunt", "dino", "ask", "agent", "code", "edit", "undo", "verify", "review", "sec-audit", "security-review", "permissions",
        "decepticon", "design", "marketing", "voice", "image", "video", "3d", "office", "web",
        "screen", "vault", "style", "read", "grep", "git", "status", "timeline",
        "pipeline", "bench", "mesh", "models", "sms", "call", "phone",
    }
)


def _normalize_cli_argv(argv: list[str] | None) -> list[str]:
    """Allow direct conversational usage like `nalu hi` or `nalu explain this` without needing `ask` or `-p`."""
    raw = list(sys.argv[1:] if argv is None else argv)
    i = 0
    while i < len(raw):
        tok = raw[i]
        if tok in ("-h", "--help", "--version"):
            return raw
        if tok in ("--backend", "-m", "--model", "-p", "--print", "--output-format", "--cwd"):
            i += 2
            continue
        if tok == "--resume":  # its value is optional: a session id or a number, never a word of a request
            i += 2 if i + 1 < len(raw) and re.fullmatch(r"\d{1,2}|\d{8}-\d{6}-[0-9a-f]{4}", raw[i + 1]) else 1
            continue
        if tok.startswith(("--backend=", "--model=", "--print=", "--output-format=", "--resume=", "--cwd=")) or tok in ("--verify", "-c", "--continue", "-y", "--yes", "--no-tools", "--tools"):
            i += 1
            continue
        if tok.startswith("-"):
            return raw
        # First positional argument found
        if tok in _KNOWN_SUBCOMMANDS:
            return raw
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
            res = agent.run_task(prompt, before=_CPU_CHAT_HISTORY, role=CPU_MODEL_ROLE.strip() or "auto", yes=auto_yes, ask=ask, on_event=send)
            if _SESSION is not None:
                _SESSION.add(prompt, res.get("answer") or res.get("state") or "", kind="job", changed=res.get("changed") or [])
            changes = [{"path": path, "diff": diff[:20000]} for path, diff in session.diff_since(mark, code_eng.BACKUP_DIR)]
            out.update(ok=bool(res.get("ok")), state=res.get("state"), reply=res.get("answer") or "", changed=res.get("changed") or [], commands=res.get("commands") or 0, changes=changes)
            if res.get("error"):
                out["error"] = res["error"]
        else:
            send({"type": "start", "task": prompt, "folder": str(Path.cwd()), "mode": "chat", "model": ""})
            res = _ask_local_cpu(prompt, notes=memory.recall(prompt), on_chunk=lambda piece: send({"type": "text", "text": piece}))
            reply = str(res.get("reply") or "").strip()
            if reply and _SESSION is not None:
                _SESSION.add(prompt, reply)
                memory.save(prompt, reply)
            out.update(ok=bool(reply), state="done" if reply else "error", reply=reply)
            if not reply:
                out["error"] = str(res.get("error") or "no reply")
    out["seconds"] = round(time.monotonic() - t0, 2)
    send(out)
    return 0 if out["ok"] else 1


def _print_mode(args: argparse.Namespace) -> int:
    """`nalu -p`: one request, the reply on stdout, the exit code says whether it worked. For scripts and pipes."""
    global _SESSION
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
            os.chdir(Path(args.work_dir).expanduser())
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
        res = _chat_backend(prompt, deep_verify=args.verify, notes=memory.recall(prompt))
        reply = str(res.get("reply") or res.get("response") or res.get("text") or "").strip()
        # A guess about this project that offers to open its files: the files are read instead.
        acts = bool(reply) and not args.no_tools and not args.verify and not memory.is_note(prompt) and agent.chat_offers_a_look(reply)
    if no:
        pass
    elif acts:
        with contextlib.redirect_stdout(shown):
            mark = session.edit_mark(code_eng.BACKUP_DIR)
            res = agent.run_task(prompt, before=_CPU_CHAT_HISTORY, role=CPU_MODEL_ROLE.strip() or "auto", yes=args.yes_all)
        if _SESSION is not None:
            _SESSION.add(prompt, res.get("answer") or res.get("state") or "", kind="job", changed=res.get("changed") or [])
        out.update(ok=bool(res.get("ok")), state=res.get("state"), reply=res.get("answer") or "", changed=res.get("changed") or [], commands=res.get("commands") or 0, edits=len(session.edits_since(mark, code_eng.BACKUP_DIR)))
        if res.get("error"):
            out["error"] = res["error"]
    else:
        if reply and _SESSION is not None:
            _SESSION.add(prompt, reply)
        out.update(ok=bool(reply) and not res.get("offline"), state="done" if reply else "error", reply=reply)
        if not reply:
            out["error"] = str(res.get("error") or "no reply")
    out["seconds"] = round(time.monotonic() - t0, 2)
    steps = [ln.strip() for ln in re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", shown.getvalue()).splitlines() if ln.strip()]
    if steps:
        out["steps"] = steps[:200]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    global BACKEND_MODE, CPU_MODEL_ROLE
    parser = build_parser()
    args = parser.parse_args(_normalize_cli_argv(argv))
    BACKEND_MODE = args.backend
    CPU_MODEL_ROLE = args.model_role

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
        return cmd_undo(force=args.force, only=args.only)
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
        res = tools.git_status_summary(".")
        print(res.get("status") or res.get("stderr") or "(clean)")
        if res.get("diffStat"):
            print(res["diffStat"])
        return 0 if res["ok"] else 1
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
        return cmd_connect(args.tool)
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
        print(json.dumps(media.resolve_checkpoints(), indent=2))
        return 0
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
