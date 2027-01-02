#!/usr/bin/env python3
"""Nalu Harness Picker, Workspace Controls & Output Cleaner.

Persists active execution harness, approval posture, reasoning effort, plan/fast/sandbox/vim
toggles, extra workspace folders, and user-owned lifecycle hooks in ~/.nalu/ (0600/0700).
Stdlib-only, cross-platform, zero network calls.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
import io
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import tokenize
from typing import Any

import nalu_session as session

HARNESSES: dict[str, dict[str, Any]] = {
    "nalu": {
        "id": "nalu",
        "name": "Nalu Native",
        "summary": "Balanced direct edits, auto-tests, clear diff review, and plain English.",
        "fusion": "auto",
        "prompt": (
            "Harness: Nalu Native. Explain simply in plain English, make direct minimal edits, "
            "run tests after changing code, and keep code comments short and human."
        ),
    },
    "codex": {
        "id": "codex",
        "name": "Codex Style",
        "summary": "Diff-first patch flow, suggest/auto-edit/full-auto approvals, tight workspace boundary.",
        "fusion": "auto",
        "prompt": (
            "Harness: Codex Style. Work diff-first with tight minimal patches, concise tool steps, "
            "and immediate test verification. Skip chatter."
        ),
    },
    "claude": {
        "id": "claude",
        "name": "Claude Code Style",
        "summary": "Plan-first option, default/acceptEdits/plan/bypassPermissions modes, scaled reasoning effort.",
        "fusion": "auto",
        "prompt": (
            "Harness: Claude Code Style. Read relevant code carefully before editing, follow a clear "
            "step-by-step trace, verify edge cases, and report exact files changed."
        ),
    },
    "grok": {
        "id": "grok",
        "name": "Grok Build Style",
        "summary": "Fast direct repo fixer with minimal chatter and immediate edit-and-test loops.",
        "fusion": "direct",
        "prompt": (
            "Harness: Grok Build Style. Go straight to the root cause, patch cleanly with minimal "
            "chatter, run the test suite right away, and answer in crisp plain English."
        ),
    },
    "council": {
        "id": "council",
        "name": "Obliterated Council",
        "summary": "Multi-model architect, coder, and cross-family adversarial critic on every edit.",
        "fusion": "council",
        "prompt": (
            "Harness: Obliterated Council. Plan carefully, make clean minimal patches, verify every "
            "edge case with tests, and fix every valid issue raised by cross-family review."
        ),
    },
}

HARNESS_ALIASES: dict[str, str] = {
    "nalu": "nalu",
    "native": "nalu",
    "nalu-native": "nalu",
    "default": "nalu",
    "codex": "codex",
    "codex-style": "codex",
    "openai": "codex",
    "claude": "claude",
    "claude-code": "claude",
    "claudecode": "claude",
    "grok": "grok",
    "grok-build": "grok",
    "grokbuild": "grok",
    "council": "council",
    "obliterated": "council",
    "obliterated-council": "council",
}

APPROVAL_MODES: tuple[str, ...] = ("ask", "auto-edit", "full-auto", "read-only")

APPROVAL_ALIASES: dict[str, str] = {
    "ask": "ask",
    "suggest": "ask",
    "default": "ask",
    "confirm": "ask",
    "manual": "ask",
    "auto-edit": "auto-edit",
    "auto_edit": "auto-edit",
    "autoedit": "auto-edit",
    "edits": "auto-edit",
    "acceptedits": "auto-edit",
    "accept-edits": "auto-edit",
    "accept_edits": "auto-edit",
    "full-auto": "full-auto",
    "full_auto": "full-auto",
    "fullauto": "full-auto",
    "full": "full-auto",
    "bypasspermissions": "full-auto",
    "bypass-permissions": "full-auto",
    "bypass_permissions": "full-auto",
    "bypass": "full-auto",
    "yolo": "full-auto",
    "read-only": "read-only",
    "read_only": "read-only",
    "readonly": "read-only",
    "plan": "read-only",
    "plan-only": "read-only",
    "plan_only": "read-only",
    "ro": "read-only",
}

APPROVAL_ABOUT: dict[str, str] = {
    "ask": "Ask before every file edit, delete, or shell command (Claude default / Codex suggest).",
    "auto-edit": "Auto-save safe edits inside your workspace; still ask before deletes and risky commands (Claude acceptEdits / Codex auto-edit).",
    "full-auto": "Auto-approve edits and safe commands; still ask before deletes, git push, deploys, and secrets (Claude bypassPermissions / Codex full-auto).",
    "read-only": "Read, search, and plan only — zero file edits, deletes, or write commands (Claude plan).",
}

EFFORT_LEVELS: tuple[str, ...] = ("low", "medium", "high", "max")

EFFORT_ALIASES: dict[str, str] = {
    "low": "low",
    "minimal": "low",
    "quick": "low",
    "medium": "medium",
    "med": "medium",
    "normal": "medium",
    "default": "medium",
    "high": "high",
    "deep": "high",
    "max": "max",
    "ultra": "max",
    "xhigh": "max",
}

EFFORT_ABOUT: dict[str, str] = {
    "low": "Fastest and briefest — skips extra specialist consults and keeps step budgets tight.",
    "medium": "Balanced default — clean direct edits with normal verification.",
    "high": "Thorough — larger step budget, deeper specialist consults, and careful edge-case checks.",
    "max": "Maximum depth — largest step budget and full cross-family verification.",
}

HOOK_EVENTS: tuple[str, ...] = ("pre_edit", "post_edit", "pre_run", "post_run")
_HOOK_ALIASES: dict[str, str] = {
    "pre_edit": "pre_edit",
    "pre-edit": "pre_edit",
    "before_edit": "pre_edit",
    "post_edit": "post_edit",
    "post-edit": "post_edit",
    "after_edit": "post_edit",
    "pre_run": "pre_run",
    "pre-run": "pre_run",
    "before_run": "pre_run",
    "post_run": "post_run",
    "post-run": "post_run",
    "after_run": "post_run",
}

_INSTRUCTION_FILES: tuple[tuple[str, str], ...] = (
    ("NALU.md", "nalu"),
    ("CLAUDE.md", "claude"),
    ("AGENTS.md", "codex"),
    ("GROK.md", "grok"),
    (".cursorrules", "codex"),
)

_TRUE_WORDS = frozenset({"1", "true", "on", "yes", "y", "enable", "enabled"})
_FALSE_WORDS = frozenset({"0", "false", "off", "no", "n", "disable", "disabled"})


def _home_dir() -> Path:
    return Path(os.environ.get("NALU_HOME") or Path.home() / ".nalu")


def harness_file() -> Path:
    override = os.environ.get("NALU_HARNESS_FILE", "").strip()
    return Path(override).expanduser() if override else _home_dir() / "harness.json"


def hooks_file() -> Path:
    override = os.environ.get("NALU_HOOKS_FILE", "").strip()
    return Path(override).expanduser() if override else _home_dir() / "hooks.json"


def _write_json_private(path: Path, data: dict[str, Any]) -> Path:
    """Atomically write JSON with 0700 parent dir and 0600 file permissions."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return path


def _parse_argv(argv: str | list[str] | tuple[str, ...] | None) -> list[str]:
    if argv is None:
        return []
    if isinstance(argv, str):
        text = argv.strip()
        if not text:
            return []
        try:
            return shlex.split(text)
        except ValueError:
            return text.split()
    return [str(x) for x in argv if str(x).strip()]


def _parse_bool(raw: str) -> bool | None:
    low = raw.strip().lower()
    if low in _TRUE_WORDS:
        return True
    if low in _FALSE_WORDS:
        return False
    return None


def normalize_harness(name: str) -> str | None:
    key = (name or "").strip().lower().replace("_", "-").replace(" ", "-")
    return HARNESS_ALIASES.get(key)


def normalize_approval_mode(mode: str) -> str | None:
    raw = (mode or "").strip().lower()
    if raw in APPROVAL_ALIASES:
        return APPROVAL_ALIASES[raw]
    compact = re.sub(r"[\s_-]+", "", raw)
    return APPROVAL_ALIASES.get(compact)


def normalize_effort(level: str) -> str | None:
    return EFFORT_ALIASES.get((level or "").strip().lower())


def _normalize_hook_event(name: str) -> str | None:
    return _HOOK_ALIASES.get((name or "").strip().lower().replace(" ", "_"))


@dataclass
class HarnessState:
    """Active harness and workspace control state persisted in ~/.nalu/harness.json."""

    harness: str = "nalu"
    approval_mode: str = "auto-edit"
    effort: str = "medium"
    plan_mode: bool = False
    fast_mode: bool = False
    sandbox_mode: bool = False
    vim_mode: bool = False
    extra_dirs: list[str] = field(default_factory=list)
    settings: dict[str, Any] = field(default_factory=dict)
    _modified: bool = field(default=False, repr=False, compare=False)

    def agent_mode(self) -> str:
        """Map harness approval posture to nalu_permissions mode ('ask'|'edits'|'plan'|'full')."""
        if self.plan_mode or self.approval_mode == "read-only":
            return "plan"
        if self.approval_mode == "full-auto":
            return "full"
        if self.approval_mode == "auto-edit":
            return "edits"
        return "ask"

    def is_read_only(self) -> bool:
        return bool(self.plan_mode or self.approval_mode == "read-only")

    def step_budget(self, base_steps: int = 24) -> int:
        """Scale max agent steps cleanly from effort level and fast mode."""
        scale = {"low": 0.6, "medium": 1.0, "high": 1.4, "max": 1.75}.get(self.effort, 1.0)
        steps = max(8, round(base_steps * scale))
        if self.fast_mode and self.effort in ("low", "medium"):
            steps = max(8, min(steps, round(base_steps * 0.7)))
        return steps

    def temperature(self, base: float = 0.2) -> float:
        """Scale sampling temperature cleanly from effort level and harness style."""
        mapped = {"low": 0.10, "medium": base, "high": 0.25, "max": 0.30}.get(self.effort, base)
        if self.fast_mode or self.harness == "grok":
            return min(mapped, 0.15)
        return mapped

    def to_dict(self) -> dict[str, Any]:
        return {
            "harness": self.harness,
            "approval_mode": self.approval_mode,
            "effort": self.effort,
            "plan_mode": bool(self.plan_mode),
            "fast_mode": bool(self.fast_mode),
            "sandbox_mode": bool(self.sandbox_mode),
            "vim_mode": bool(self.vim_mode),
            "extra_dirs": list(self.extra_dirs),
            "settings": dict(self.settings),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HarnessState":
        if not isinstance(data, dict):
            return cls()
        h = normalize_harness(str(data.get("harness") or "")) or "nalu"
        ap = normalize_approval_mode(str(data.get("approval_mode") or "")) or "auto-edit"
        ef = normalize_effort(str(data.get("effort") or "")) or "medium"
        plan = bool(data.get("plan_mode", False)) or ap == "read-only"
        dirs = [str(d) for d in (data.get("extra_dirs") or []) if isinstance(d, str) and d.strip()]
        extra_settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
        return cls(
            harness=h,
            approval_mode=ap,
            effort=ef,
            plan_mode=plan,
            fast_mode=bool(data.get("fast_mode", False)),
            sandbox_mode=bool(data.get("sandbox_mode", False)),
            vim_mode=bool(data.get("vim_mode", False)),
            extra_dirs=list(dict.fromkeys(dirs)),
            settings=dict(extra_settings),
        )

    @classmethod
    def load(cls, path: Path | None = None) -> "HarnessState":
        target = path or harness_file()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            return cls.from_dict(raw)
        except (OSError, ValueError):
            return cls()

    def save(self, path: Path | None = None) -> Path:
        target = path or harness_file()
        try:
            return _write_json_private(target, self.to_dict())
        except OSError:
            return target

    def reload(self, path: Path | None = None) -> "HarnessState":
        fresh = self.load(path)
        self.harness = fresh.harness
        self.approval_mode = fresh.approval_mode
        self.effort = fresh.effort
        self.plan_mode = fresh.plan_mode
        self.fast_mode = fresh.fast_mode
        self.sandbox_mode = fresh.sandbox_mode
        self.vim_mode = fresh.vim_mode
        self.extra_dirs = list(fresh.extra_dirs)
        self.settings = dict(fresh.settings)
        self._modified = False
        return self

    def reset(self, *, persist: bool = True, path: Path | None = None) -> "HarnessState":
        fresh = HarnessState()
        self.harness = fresh.harness
        self.approval_mode = fresh.approval_mode
        self.effort = fresh.effort
        self.plan_mode = fresh.plan_mode
        self.fast_mode = fresh.fast_mode
        self.sandbox_mode = fresh.sandbox_mode
        self.vim_mode = fresh.vim_mode
        self.extra_dirs = []
        self.settings = {}
        self._modified = True
        if persist:
            self.save(path)
        return self

    def status_dict(self) -> dict[str, Any]:
        info = HARNESSES.get(self.harness, HARNESSES["nalu"])
        return {
            **self.to_dict(),
            "harness_name": info["name"],
            "agent_mode": self.agent_mode(),
            "fusion_hint": info["fusion"],
            "path": str(harness_file()),
        }

    def summary_line(self) -> str:
        flags = [f"harness={self.harness}", f"approvals={self.approval_mode}", f"effort={self.effort}"]
        if self.plan_mode:
            flags.append("plan=on")
        if self.fast_mode:
            flags.append("fast=on")
        if self.sandbox_mode:
            flags.append("sandbox=on")
        if self.vim_mode:
            flags.append("vim=on")
        if self.extra_dirs:
            flags.append(f"dirs=+{len(self.extra_dirs)}")
        return " · ".join(flags)


ACTIVE = HarnessState.load()


def _state(state: HarnessState | None) -> HarnessState:
    return ACTIVE if state is None else state


# --- external harness detection ------------------------------------------------------------------


def detect_external_harnesses(cwd: Path | None = None) -> dict[str, Any]:
    """Detect installed external CLIs on PATH and local project guide files (zero cloud/API calls)."""
    root = (cwd or Path.cwd()).expanduser().resolve()
    top = session.git_root(root) or root
    clis: dict[str, str | None] = {name: shutil.which(name) for name in ("claude", "codex", "grok")}
    installed = [name for name, where in clis.items() if where]

    seen_paths: set[str] = set()
    instructions: list[dict[str, str]] = []
    search_dirs = [top] if top == root else [top, root]
    for folder in search_dirs:
        for fname, owner in _INSTRUCTION_FILES:
            cand = folder / fname
            if cand.is_file() and not cand.is_symlink():
                key = str(cand.resolve())
                if key not in seen_paths:
                    seen_paths.add(key)
                    instructions.append({"name": fname, "path": key, "harness": owner})

    folders: list[str] = []
    for folder in search_dirs:
        for dname in (".nalu", ".claude", ".agents"):
            cand = folder / dname
            if cand.is_dir() and not cand.is_symlink():
                rel = str(cand.resolve())
                if rel not in folders:
                    folders.append(rel)

    return {
        "clis": clis,
        "installed": installed,
        "instructions": instructions,
        "folders": folders,
        "cwd": str(root),
    }


# --- harness, approval, effort, and toggle controls ----------------------------------------------


def set_harness(name: str, *, state: HarnessState | None = None, persist: bool = True) -> str:
    st = _state(state)
    canonical = normalize_harness(name)
    if not canonical:
        names = ", ".join(HARNESSES)
        return f"Unknown harness {name!r}. Choose one of: {names}."
    st.harness = canonical
    st._modified = True
    if persist:
        st.save()
    info = HARNESSES[canonical]
    return f"Switched harness to {info['name']} ({canonical}): {info['summary']}"


def handle_harness_command(
    argv: str | list[str] | None = None,
    *,
    state: HarnessState | None = None,
    cwd: Path | None = None,
) -> str:
    st = _state(state)
    args = _parse_argv(argv)
    if not args or args[0].lower() in ("status", "show"):
        info = HARNESSES[st.harness]
        lines = [
            f"Active harness: {info['name']} ({st.harness})",
            f"  {info['summary']}",
            f"  Controls: {st.summary_line()}",
            "",
            "Built-in harnesses:",
        ]
        for key, item in HARNESSES.items():
            mark = "●" if key == st.harness else "○"
            lines.append(f"  {mark} {key:<8} {item['name']} — {item['summary']}")
        lines.append("")
        lines.append("Switch with `/harness <name>`, or inspect local tools with `/harness bridge`.")
        return "\n".join(lines)

    sub = args[0].lower()
    if sub == "list":
        lines = ["Available harnesses:"]
        for key, item in HARNESSES.items():
            mark = "*" if key == st.harness else " "
            lines.append(f"  {mark} {key:<8} {item['name']} — {item['summary']}")
        return "\n".join(lines)

    if sub == "bridge":
        det = detect_external_harnesses(cwd)
        lines = [f"Local harness bridge ({det['cwd']}):"]
        for cli_name in ("claude", "codex", "grok"):
            where = det["clis"].get(cli_name)
            lines.append(f"  {cli_name:<7} {'found at ' + where if where else 'not installed on PATH'}")
        if det["instructions"]:
            lines.append("Project guide files read automatically by Nalu:")
            for item in det["instructions"]:
                lines.append(f"  - {item['name']} ({item['path']})")
        else:
            lines.append("Project guide files: none found here (run /init to create NALU.md).")
        if det["folders"]:
            lines.append("Detected agent/skill folders: " + ", ".join(det["folders"]))
        lines.append("Nalu stays 100% local — no cloud API calls are made.")
        return "\n".join(lines)

    return set_harness(args[0], state=st)


def set_approval_mode(mode: str, *, state: HarnessState | None = None, persist: bool = True) -> str:
    st = _state(state)
    canonical = normalize_approval_mode(mode)
    if not canonical:
        return (
            f"Unknown approval mode {mode!r}. Use one of: ask (suggest/default), "
            "auto-edit (acceptEdits), full-auto (bypassPermissions/yolo), or read-only (plan)."
        )
    st.approval_mode = canonical
    st.plan_mode = canonical == "read-only"
    st._modified = True
    if persist:
        st.save()
    return f"Approval mode set to {canonical}. {APPROVAL_ABOUT[canonical]}"


def handle_approvals_command(
    argv: str | list[str] | None = None,
    *,
    state: HarnessState | None = None,
) -> str:
    st = _state(state)
    args = _parse_argv(argv)
    if not args or args[0].lower() in ("status", "show", "list"):
        lines = [
            f"Current approval mode: {st.approval_mode}" + (" (Plan Mode active)" if st.plan_mode else ""),
            f"  {APPROVAL_ABOUT[st.approval_mode]}",
            "",
            "Modes (Claude and Codex names both work):",
        ]
        for key in APPROVAL_MODES:
            mark = "●" if key == st.approval_mode else "○"
            lines.append(f"  {mark} {key:<10} {APPROVAL_ABOUT[key]}")
        return "\n".join(lines)
    return set_approval_mode(args[0], state=st)


def set_effort(level: str, *, state: HarnessState | None = None, persist: bool = True) -> str:
    st = _state(state)
    canonical = normalize_effort(level)
    if not canonical:
        return f"Unknown effort level {level!r}. Choose: low, medium, high, or max."
    st.effort = canonical
    st._modified = True
    if persist:
        st.save()
    return f"Reasoning effort set to {canonical}. {EFFORT_ABOUT[canonical]}"


def handle_effort_command(
    argv: str | list[str] | None = None,
    *,
    state: HarnessState | None = None,
) -> str:
    st = _state(state)
    args = _parse_argv(argv)
    if not args or args[0].lower() in ("status", "show", "list"):
        lines = [f"Current effort level: {st.effort}", f"  {EFFORT_ABOUT[st.effort]}", "", "Levels:"]
        for lvl in EFFORT_LEVELS:
            mark = "●" if lvl == st.effort else "○"
            lines.append(f"  {mark} {lvl:<7} {EFFORT_ABOUT[lvl]}")
        return "\n".join(lines)
    return set_effort(args[0], state=st)


def set_plan_mode(flag: bool, *, state: HarnessState | None = None, persist: bool = True) -> str:
    st = _state(state)
    st.plan_mode = bool(flag)
    if st.plan_mode:
        st.approval_mode = "read-only"
    elif st.approval_mode == "read-only":
        st.approval_mode = "auto-edit"
    st._modified = True
    if persist:
        st.save()
    if st.plan_mode:
        return "Plan Mode is ON. Nalu will read, search, and write a numbered plan without editing or deleting files."
    return f"Plan Mode is OFF. Nalu can edit again (approval mode: {st.approval_mode})."


def handle_plan_command(
    argv: str | list[str] | None = None,
    *,
    state: HarnessState | None = None,
) -> str:
    st = _state(state)
    args = _parse_argv(argv)
    if not args or args[0].lower() == "toggle":
        return set_plan_mode(not st.plan_mode, state=st)
    if args[0].lower() == "status":
        return "Plan Mode is ON (read-only)." if st.plan_mode else f"Plan Mode is OFF (approvals: {st.approval_mode})."
    parsed = _parse_bool(args[0])
    if parsed is None:
        return "Use `/plan` to toggle, or `/plan on` / `/plan off`."
    return set_plan_mode(parsed, state=st)


def set_fast_mode(flag: bool, *, state: HarnessState | None = None, persist: bool = True) -> str:
    st = _state(state)
    st.fast_mode = bool(flag)
    st._modified = True
    if persist:
        st.save()
    if st.fast_mode:
        return "Fast mode is ON. Nalu uses the quickest direct path and skips extra model consults."
    return "Fast mode is OFF. Nalu uses full verification and tied specialist help as needed."


def handle_fast_command(
    argv: str | list[str] | None = None,
    *,
    state: HarnessState | None = None,
) -> str:
    st = _state(state)
    args = _parse_argv(argv)
    if not args or args[0].lower() == "toggle":
        return set_fast_mode(not st.fast_mode, state=st)
    if args[0].lower() == "status":
        return "Fast mode is ON." if st.fast_mode else "Fast mode is OFF."
    parsed = _parse_bool(args[0])
    if parsed is None:
        return "Use `/fast` to toggle, or `/fast on` / `/fast off`."
    return set_fast_mode(parsed, state=st)


def set_sandbox_mode(flag: bool, *, state: HarnessState | None = None, persist: bool = True) -> str:
    st = _state(state)
    st.sandbox_mode = bool(flag)
    st._modified = True
    if persist:
        st.save()
    if st.sandbox_mode:
        return "Sandbox mode is ON. Nalu stays strictly inside the workspace folder and any `/add-dir` folders."
    return "Sandbox mode is OFF. Nalu can access other folders when allowed."


def handle_sandbox_command(
    argv: str | list[str] | None = None,
    *,
    state: HarnessState | None = None,
) -> str:
    st = _state(state)
    args = _parse_argv(argv)
    if not args or args[0].lower() == "toggle":
        return set_sandbox_mode(not st.sandbox_mode, state=st)
    if args[0].lower() == "status":
        return "Sandbox mode is ON." if st.sandbox_mode else "Sandbox mode is OFF."
    parsed = _parse_bool(args[0])
    if parsed is None:
        return "Use `/sandbox` to toggle, or `/sandbox on` / `/sandbox off`."
    return set_sandbox_mode(parsed, state=st)


def set_vim_mode(flag: bool, *, state: HarnessState | None = None, persist: bool = True) -> str:
    st = _state(state)
    st.vim_mode = bool(flag)
    st._modified = True
    if persist:
        st.save()
    if st.vim_mode:
        return "Vim mode is ON for the terminal prompt."
    return "Vim mode is OFF (standard prompt keys)."


def handle_vim_command(
    argv: str | list[str] | None = None,
    *,
    state: HarnessState | None = None,
) -> str:
    st = _state(state)
    args = _parse_argv(argv)
    if not args or args[0].lower() == "toggle":
        return set_vim_mode(not st.vim_mode, state=st)
    if args[0].lower() == "status":
        return "Vim mode is ON." if st.vim_mode else "Vim mode is OFF."
    parsed = _parse_bool(args[0])
    if parsed is None:
        return "Use `/vim` to toggle, or `/vim on` / `/vim off`."
    return set_vim_mode(parsed, state=st)


# --- /add-dir and /config ------------------------------------------------------------------------


def handle_add_dir_command(
    argv: str | list[str] | None = None,
    *,
    state: HarnessState | None = None,
    cwd: Path | None = None,
) -> str:
    st = _state(state)
    args = _parse_argv(argv)
    base = (cwd or Path.cwd()).expanduser().resolve()

    if not args or args[0].lower() == "list":
        if not st.extra_dirs:
            return "No extra folders added yet. Add one with `/add-dir <folder>`."
        return "Extra workspace folders:\n" + "\n".join(f"  - {d}" for d in st.extra_dirs)

    sub = args[0].lower()
    if sub == "clear":
        count = len(st.extra_dirs)
        st.extra_dirs = []
        st._modified = True
        st.save()
        return f"Cleared {count} extra workspace folder{'s' if count != 1 else ''}."

    if sub in ("remove", "rm", "del", "delete"):
        if len(args) < 2:
            return "Give the folder path to remove: `/add-dir remove <folder>`."
        raw = args[1]
        cand = Path(raw).expanduser()
        resolved = str((cand if cand.is_absolute() else base / cand).resolve())
        before = len(st.extra_dirs)
        st.extra_dirs = [d for d in st.extra_dirs if d != resolved and d != raw]
        if len(st.extra_dirs) == before:
            return f"{resolved} was not in your extra folders."
        st._modified = True
        st.save()
        return f"Removed extra workspace folder: {resolved}"

    raw = args[1] if sub == "add" and len(args) >= 2 else args[0]
    cand = Path(raw).expanduser()
    resolved_path = (cand if cand.is_absolute() else base / cand).resolve()
    if not resolved_path.is_dir():
        return f"No folder found at {resolved_path}."
    if resolved_path == Path(resolved_path.anchor):
        return "Refused: adding the filesystem root is too broad. Pick a project folder instead."
    entry = str(resolved_path)
    if entry not in st.extra_dirs:
        st.extra_dirs.append(entry)
        st._modified = True
        st.save()
    return f"Added workspace folder: {entry} ({len(st.extra_dirs)} extra folder{'s' if len(st.extra_dirs) != 1 else ''} active)."


_CONFIG_KEY_MAP: dict[str, str] = {
    "harness": "harness",
    "approval": "approval_mode",
    "approvals": "approval_mode",
    "approval_mode": "approval_mode",
    "mode": "approval_mode",
    "effort": "effort",
    "think": "effort",
    "plan": "plan_mode",
    "plan_mode": "plan_mode",
    "fast": "fast_mode",
    "fast_mode": "fast_mode",
    "sandbox": "sandbox_mode",
    "sandbox_mode": "sandbox_mode",
    "vim": "vim_mode",
    "vim_mode": "vim_mode",
    "extra_dirs": "extra_dirs",
}


def handle_config_command(
    argv: str | list[str] | None = None,
    *,
    state: HarnessState | None = None,
) -> str:
    st = _state(state)
    args = _parse_argv(argv)
    if not args or args[0].lower() in ("list", "show"):
        data = st.to_dict()
        lines = [f"Nalu settings ({harness_file()}):"]
        for key in ("harness", "approval_mode", "effort", "plan_mode", "fast_mode", "sandbox_mode", "vim_mode"):
            val = data[key]
            shown = "on" if val is True else ("off" if val is False else str(val))
            lines.append(f"  {key:<15} {shown}")
        lines.append(f"  {'extra_dirs':<15} {', '.join(st.extra_dirs) if st.extra_dirs else 'none'}")
        for k, v in sorted(st.settings.items()):
            lines.append(f"  {k:<15} {v}")
        lines.append("")
        lines.append("Change a setting with `/config set <key> <value>` or reset with `/config reset`.")
        return "\n".join(lines)

    sub = args[0].lower()
    if sub == "reset":
        st.reset(persist=True)
        return "Settings reset to clean defaults (Nalu Native, auto-edit, medium effort)."

    if sub == "get":
        if len(args) < 2:
            return "Use `/config get <key>`."
        key = _CONFIG_KEY_MAP.get(args[1].lower(), args[1])
        data = st.to_dict()
        if key in data:
            return f"{key} = {data[key]}"
        if key in st.settings:
            return f"{key} = {st.settings[key]}"
        return f"No setting named {args[1]!r}."

    if sub == "set":
        if len(args) < 3:
            return "Use `/config set <key> <value>`."
        raw_key, raw_val = args[1], " ".join(args[2:])
        key = _CONFIG_KEY_MAP.get(raw_key.lower(), raw_key)
        if key == "harness":
            return set_harness(raw_val, state=st)
        if key == "approval_mode":
            return set_approval_mode(raw_val, state=st)
        if key == "effort":
            return set_effort(raw_val, state=st)
        if key in ("plan_mode", "fast_mode", "sandbox_mode", "vim_mode"):
            parsed = _parse_bool(raw_val)
            if parsed is None:
                return f"{key} must be on or off."
            fn = {
                "plan_mode": set_plan_mode,
                "fast_mode": set_fast_mode,
                "sandbox_mode": set_sandbox_mode,
                "vim_mode": set_vim_mode,
            }[key]
            return fn(parsed, state=st)
        if key == "extra_dirs":
            return "Use `/add-dir <folder>` or `/add-dir remove <folder>` to manage extra_dirs."
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,40}", key):
            return f"Invalid setting name {raw_key!r}."
        st.settings[key] = raw_val
        st._modified = True
        st.save()
        return f"Saved setting: {key} = {raw_val}"

    return "Use `/config`, `/config get <key>`, `/config set <key> <value>`, or `/config reset`."


# --- /hooks (user-owned ~/.nalu/hooks.json only) -------------------------------------------------


def load_hooks() -> dict[str, str]:
    """Read user-owned hooks from ~/.nalu/hooks.json (project folders never add hooks)."""
    try:
        raw = json.loads(hooks_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v.strip() for k, v in raw.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}


def save_hooks(data: dict[str, str]) -> Path:
    clean_map = {k: v.strip() for k, v in data.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
    return _write_json_private(hooks_file(), clean_map)


def handle_hooks_command(
    argv: str | list[str] | None = None,
    *,
    cwd: Path | None = None,
) -> str:
    args = _parse_argv(argv)
    current = load_hooks()

    if not args or args[0].lower() in ("list", "show"):
        if not current:
            return (
                f"No hooks configured in {hooks_file()}.\n"
                "Events: pre_edit, post_edit, pre_run, post_run.\n"
                "Add one with `/hooks add post_edit \"python3 -m unittest\"`."
            )
        lines = [f"Active hooks ({hooks_file()}):"]
        for ev, cmd in sorted(current.items()):
            lines.append(f"  {ev:<11} {cmd}")
        lines.append("Commands: `/hooks add <event> <cmd>`, `/hooks remove <event>`, `/hooks test <event>`.")
        return "\n".join(lines)

    sub = args[0].lower()
    if sub in ("add", "set"):
        if len(args) < 3:
            return "Use `/hooks add <pre_edit|post_edit|pre_run|post_run> <command>`."
        ev = _normalize_hook_event(args[1])
        if not ev:
            return f"Unknown hook event {args[1]!r}. Choose: {', '.join(HOOK_EVENTS)}."
        cmd = " ".join(args[2:]).strip()
        if not cmd:
            return "Provide a command to run for this hook."
        current[ev] = cmd
        save_hooks(current)
        return f"Saved {ev} hook: {cmd}"

    if sub in ("remove", "rm", "del", "delete"):
        if len(args) < 2:
            return "Use `/hooks remove <event>`."
        ev = _normalize_hook_event(args[1])
        removed = False
        for key in filter(None, {args[1], ev, "after_edit" if ev == "post_edit" else None}):
            if key in current:
                current.pop(key, None)
                removed = True
        if not removed:
            return f"No hook set for {args[1]}."
        save_hooks(current)
        return f"Removed {ev or args[1]} hook."

    if sub == "test":
        if len(args) < 2:
            return "Use `/hooks test <event>`."
        ev = _normalize_hook_event(args[1])
        cmd = current.get(ev or "") or (current.get("after_edit") if ev == "post_edit" else "")
        if not cmd:
            return f"No hook configured for {args[1]}."
        root = (cwd or Path.cwd()).expanduser().resolve()
        try:
            import nalu_agent_tools as agent_tools
            shell_cmd = agent_tools.shell_argv(cmd)
        except Exception:
            shell_cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/c", cmd] if os.name == "nt" else ["/bin/sh", "-c", cmd]
        env = {**os.environ, "NALU_FOLDER": str(root), "NALU_HOOK_EVENT": ev or args[1], "FILE": ""}
        try:
            done = subprocess.run(
                shell_cmd,
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15.0,
            )
            out = ((done.stdout or "") + (done.stderr or "")).strip()
            status = "passed (exit 0)" if done.returncode == 0 else f"failed (exit {done.returncode})"
            return f"Hook {ev or args[1]} {status}." + (f"\n{out[:500]}" if out else "")
        except subprocess.TimeoutExpired:
            return f"Hook {ev or args[1]} timed out after 15 seconds."
        except OSError as exc:
            return f"Hook {ev or args[1]} could not run: {exc}"

    return "Use `/hooks list`, `/hooks add <event> <cmd>`, `/hooks remove <event>`, or `/hooks test <event>`."


# --- /skills and /agents discovery ---------------------------------------------------------------


def _parse_frontmatter(text: str, fallback_name: str) -> tuple[str, str]:
    name = fallback_name
    desc = ""
    body = text.strip()
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", body, re.S)
    if m:
        meta = m.group(1)
        nm = re.search(r"^name:\s*(.+)$", meta, re.M)
        dm = re.search(r"^description:\s*(.+)$", meta, re.M)
        if nm:
            name = nm.group(1).strip().strip("\"'")
        if dm:
            desc = dm.group(1).strip().strip("\"'")
        body = body[m.end() :].strip()
    if not desc:
        for ln in body.splitlines():
            clean_ln = ln.strip().lstrip("#").strip()
            if clean_ln:
                desc = clean_ln[:120]
                break
    return name, desc


def _discovery_roots(cwd: Path | None, *, include_home: bool = True) -> list[tuple[Path, str]]:
    root = (cwd or Path.cwd()).expanduser().resolve()
    top = session.git_root(root) or root
    home = Path.home().resolve()
    pairs: list[tuple[Path, str]] = [(home, "user")] if include_home else []
    if top != home or not include_home:
        pairs.append((top, "project"))
    if root != top and (root != home or not include_home):
        pairs.append((root, "project"))
    return pairs


def list_skills(cwd: Path | None = None, *, include_home: bool = True) -> list[dict[str, str]]:
    """Discover local skills across .nalu/, .claude/, and .agents/ (project overrides user)."""
    found: dict[str, dict[str, str]] = {}
    for base, scope in _discovery_roots(cwd, include_home=include_home):
        for vendor in (".nalu", ".claude", ".agents"):
            skills_dir = base / vendor / "skills"
            if not skills_dir.is_dir():
                continue
            try:
                entries = sorted(skills_dir.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for entry in entries:
                if entry.name.startswith(".") or entry.is_symlink():
                    continue
                md: Path | None = None
                fallback = entry.stem
                if entry.is_dir():
                    cand = entry / "SKILL.md"
                    if cand.is_file() and not cand.is_symlink():
                        md = cand
                        fallback = entry.name
                elif entry.is_file() and entry.suffix.lower() == ".md":
                    md = entry
                if md is None:
                    continue
                try:
                    raw = md.read_text(encoding="utf-8", errors="replace")[:8000]
                except OSError:
                    continue
                name, desc = _parse_frontmatter(raw, fallback)
                found[name.lower()] = {
                    "name": name,
                    "description": desc,
                    "path": str(md),
                    "source": vendor,
                    "scope": scope,
                }
    return sorted(found.values(), key=lambda item: item["name"].lower())


def list_agents(cwd: Path | None = None, *, include_home: bool = True) -> list[dict[str, str]]:
    """Discover local custom agents across .nalu/, .claude/, and .agents/."""
    found: dict[str, dict[str, str]] = {}
    for base, scope in _discovery_roots(cwd, include_home=include_home):
        for vendor in (".nalu", ".claude", ".agents"):
            for sub in ("agents", "subagents"):
                agents_dir = base / vendor / sub
                if not agents_dir.is_dir():
                    continue
                try:
                    entries = sorted(agents_dir.iterdir(), key=lambda p: p.name.lower())
                except OSError:
                    continue
                for entry in entries:
                    if entry.name.startswith(".") or entry.is_symlink():
                        continue
                    md: Path | None = None
                    fallback = entry.stem
                    if entry.is_file() and entry.suffix.lower() == ".md":
                        md = entry
                    elif entry.is_dir():
                        for cname in ("AGENT.md", "README.md"):
                            cand = entry / cname
                            if cand.is_file() and not cand.is_symlink():
                                md = cand
                                fallback = entry.name
                                break
                    if md is None:
                        continue
                    try:
                        raw = md.read_text(encoding="utf-8", errors="replace")[:8000]
                    except OSError:
                        continue
                    name, desc = _parse_frontmatter(raw, fallback)
                    found[name.lower()] = {
                        "name": name,
                        "description": desc,
                        "path": str(md),
                        "source": vendor,
                        "scope": scope,
                    }
    return sorted(found.values(), key=lambda item: item["name"].lower())


def handle_skills_command(
    argv: str | list[str] | None = None,
    *,
    cwd: Path | None = None,
) -> str:
    args = _parse_argv(argv)
    skills = list_skills(cwd)
    if args and args[0].lower() not in ("list", "show"):
        want = args[0].lower()
        hit = next((s for s in skills if s["name"].lower() == want), None)
        if not hit:
            return f"No skill named {args[0]!r} found in .nalu/, .claude/, or .agents/."
        return f"Skill: {hit['name']} ({hit['scope']} {hit['source']})\n  {hit['description']}\n  File: {hit['path']}"
    if not skills:
        return "No local skills found in .nalu/skills/, .claude/skills/, or .agents/skills/."
    lines = [f"Local skills ({len(skills)}):"]
    for s in skills:
        lines.append(f"  - {s['name']} [{s['scope']} {s['source']}] — {s['description']}")
    return "\n".join(lines)


def handle_agents_command(
    argv: str | list[str] | None = None,
    *,
    cwd: Path | None = None,
) -> str:
    args = _parse_argv(argv)
    agents = list_agents(cwd)
    if args and args[0].lower() not in ("list", "show"):
        want = args[0].lower()
        hit = next((a for a in agents if a["name"].lower() == want), None)
        if not hit:
            return f"No agent named {args[0]!r} found in .nalu/, .claude/, or .agents/."
        return f"Agent: {hit['name']} ({hit['scope']} {hit['source']})\n  {hit['description']}\n  File: {hit['path']}"
    if not agents:
        return "No local agents found in .nalu/agents/, .claude/agents/, or .agents/agents/."
    lines = [f"Local agents ({len(agents)}):"]
    for a in agents:
        lines.append(f"  - {a['name']} [{a['scope']} {a['source']}] — {a['description']}")
    return "\n".join(lines)


# --- prompt builder ------------------------------------------------------------------------------


def build_harness_prompt(state: HarnessState | None = None) -> str:
    """Concise, zero-slop system guidance matching the active harness, effort, and plan mode."""
    st = _state(state)
    parts: list[str] = [HARNESSES.get(st.harness, HARNESSES["nalu"])["prompt"]]
    if st.is_read_only():
        parts.append(
            "Plan Mode (read-only): inspect files and search only. Do not edit, write, or delete "
            "files. End with a crisp numbered plan of exact files and steps."
        )
    if st.effort == "low" or st.fast_mode:
        parts.append("Be extra concise and direct.")
    elif st.effort in ("high", "max"):
        parts.append("Check edge cases thoroughly before finalizing.")
    if st.sandbox_mode:
        parts.append("Stay strictly inside the workspace folder and approved /add-dir folders.")
    parts.append("Use 4-space indentation for Python code and skip filler openings.")
    return " ".join(parts)


# --- clean_code_output: AST-safe Python indent fixer + filler stripper ---------------------------

_FENCE_RE = re.compile(r"(^```([A-Za-z0-9_+-]*)[ \t]*\n)(.*?)(^```[ \t]*$)", re.M | re.S)
_FILLER_LEAD_RE = re.compile(
    r"^(?:"
    r"(?:Certainly|Sure|Of course|Absolutely|Great question|Happy to help|I(?:'d| would) be happy to help)"
    r"(?:[!.]\s+(?:(?:Here(?:'s| is)|Below is|Let me|I(?:'ve| have| can| will))[^:\n]{0,90}:\s*\n+)?"
    r"|,\s+(?:here(?:'s| is)|below is|I(?:'d| would) be happy to)[^:\n]{0,90}:?\s*\n+)"
    r"|(?:Here(?:'s| is)|Below is)\s+(?:the\s+)?(?:updated\s+|clean\s+|corrected\s+)?(?:code|solution|implementation|function|script)[^:\n]{0,40}:\s*\n+"
    r"|As an AI(?: language model)?,?[^\n]{0,90}\n+"
    r")",
    re.I,
)
_PY_LOOKS_RE = re.compile(r"^\s*(?:async\s+def|def|class|import|from\s+\w+\s+import)\b", re.M)


def _ast_equal(a: str, b: str) -> bool:
    try:
        return ast.dump(ast.parse(a)) == ast.dump(ast.parse(b))
    except SyntaxError:
        return False


def _normalize_valid_python_indent(code: str) -> str:
    """Scale valid 1-space or odd-indented Python blocks to 4 spaces, verified by identical AST."""
    if "\t" in code:
        return code
    try:
        ast.parse(code)
    except SyntaxError:
        return code

    # Inspect INDENT/DEDENT widths and multiline string spans via Python's own tokenizer.
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
    except (tokenize.TokenError, IndentationError):
        return code

    indent_stack: list[int] = [0]
    indent_steps: set[int] = set()
    line_scope: dict[int, tuple[int, int]] = {}  # line_no -> (orig_block_col, depth)
    multiline_str_lines: set[int] = set()
    col_to_level: dict[int, int] = {0: 0}

    for tok in tokens:
        ttype = tok.type
        if ttype == tokenize.STRING and tok.start[0] < tok.end[0]:
            for ln in range(tok.start[0] + 1, tok.end[0] + 1):
                multiline_str_lines.add(ln)
        elif ttype == tokenize.INDENT:
            width = len(tok.string)
            delta = width - indent_stack[-1]
            if delta > 0:
                indent_steps.add(delta)
            indent_stack.append(width)
            col_to_level.setdefault(width, len(indent_stack) - 1)
        elif ttype == tokenize.DEDENT:
            if len(indent_stack) > 1:
                indent_stack.pop()
        elif ttype not in (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT, tokenize.ENCODING, tokenize.ENDMARKER):
            ln = tok.start[0]
            if ln not in line_scope:
                line_scope[ln] = (indent_stack[-1], len(indent_stack) - 1)

    if not indent_steps:
        return code
    # Leave standard 2-space and 4-space Python untouched; only fix 1-space / odd-step indents.
    if all(step >= 2 and step % 2 == 0 for step in indent_steps):
        return code

    raw_lines = code.splitlines(keepends=True)
    out: list[str] = []
    for idx, line in enumerate(raw_lines, 1):
        if idx in multiline_str_lines or not line.strip():
            out.append(line)
            continue
        lead = len(line) - len(line.lstrip(" "))
        rest = line[lead:]
        if idx in line_scope:
            orig_col, depth = line_scope[idx]
            extra = max(0, lead - orig_col)
            if extra == 1 and min(indent_steps) == 1:
                extra = 4
            out.append(("    " * depth) + (" " * extra) + rest)
            continue
        # Comment-only line: align with matching neighbor code line or col_to_level map.
        depth = col_to_level.get(lead)
        if depth is None:
            for probe in range(idx + 1, len(raw_lines) + 1):
                if probe in line_scope:
                    p_col, p_depth = line_scope[probe]
                    if lead == p_col:
                        depth = p_depth
                    break
        if depth is None:
            for probe in range(idx - 1, 0, -1):
                if probe in line_scope:
                    p_col, p_depth = line_scope[probe]
                    if lead == p_col:
                        depth = p_depth
                    break
        if depth is None:
            unit = min(indent_steps) or 1
            depth = round(lead / unit)
        out.append(("    " * max(0, depth)) + rest)

    rebuilt = "".join(out)
    return rebuilt if _ast_equal(code, rebuilt) else code


def _reconstruct_flat_python(code: str) -> str:
    """Repair small-LLM flat 1-space Python blocks that fail to parse, only when valid AST results."""
    if "\t" in code:
        return code
    try:
        ast.parse(code)
        return code
    except SyntaxError:
        pass

    lines = code.splitlines(keepends=True)
    indented = [ln for ln in lines if ln.strip() and ln.startswith(" ")]
    one_space = sum(1 for ln in indented if (len(ln) - len(ln.lstrip(" "))) == 1)
    if len(indented) < 2 or one_space < len(indented) * 0.7:
        return code

    out: list[str] = []
    level = 0
    for ln in lines:
        bare = ln.strip()
        if not bare:
            out.append(ln)
            continue
        raw_lead = len(ln) - len(ln.lstrip(" "))
        nl = "\n" if ln.endswith("\n") else ""
        if raw_lead == 0:
            level = 0
        elif re.match(r"^(?:elif\b|else\s*:|except\b|finally\s*:)", bare):
            level = max(1, level - 1)
        elif re.match(r"^(?:async\s+def|def|class)\b", bare):
            level = max(1, min(level, 1))
        out.append(("    " * level) + bare + nl)
        code_part = bare.split("#", 1)[0].rstrip()
        if code_part.endswith(":"):
            level += 1
        elif re.match(r"^(?:return|raise|pass|break|continue)\b", bare) and level > 1:
            level -= 1

    rebuilt = "".join(out)
    try:
        ast.parse(rebuilt)
        return rebuilt
    except SyntaxError:
        return code


def _fix_python_block(code: str) -> str:
    try:
        ast.parse(code)
        return _normalize_valid_python_indent(code)
    except SyntaxError:
        return _reconstruct_flat_python(code)


def clean_code_output(text: str) -> str:
    """Fix 1-space/odd-indent Python code fences (AST-verified) and strip robotic AI filler preambles."""
    if not text:
        return text

    out = text
    # Strip robotic AI filler opening only when substantial real content follows.
    m = _FILLER_LEAD_RE.match(out)
    if m:
        trimmed = out[m.end() :].lstrip("\n")
        if trimmed.strip():
            out = trimmed

    def _replace_fence(match: re.Match[str]) -> str:
        open_fence, lang, body, close_fence = match.group(1), match.group(2).lower(), match.group(3), match.group(4)
        is_py = lang in ("python", "py", "python3") or (not lang and bool(_PY_LOOKS_RE.search(body)))
        if not is_py:
            return match.group(0)
        fixed = _fix_python_block(body)
        return f"{open_fence}{fixed}{close_fence}"

    return _FENCE_RE.sub(_replace_fence, out)
