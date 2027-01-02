#!/usr/bin/env python3
"""Nalu CLI interface pieces: the n4lu.com logo, the thinking orb, the prompt, replies and panels.

Zero external dependencies. Respects NO_COLOR, NALU_NO_ANIM, NALU_THEME (light or dark) and non-TTY piping.
"""
from __future__ import annotations

import contextlib
import copy
import os
import random
import re
import select
import shutil
import signal
import sys
import threading
import time
from typing import Any, Callable
import unicodedata

try:
    import termios
    import tty
except Exception:
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]

import nalu_brand as brand
import nalu_logo_art as art

_CTRL_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|"
    r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
)


def sanitize_terminal_text(text: str) -> str:
    """Strip ANSI escape sequences, control chars, and bidi overrides before terminal display."""
    return _CTRL_RE.sub("", str(text))


def char_width(ch: str) -> int:
    """Terminal column width of one Unicode character (0 combining/ctrl, 2 wide/emoji, 1 normal)."""
    code = ord(ch)
    if code < 32 or (0x7F <= code < 0xA0) or ch in ("\u200d", "\ufe0e", "\ufe0f"):
        return 0
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def display_width(text: str) -> int:
    """Exact terminal display width of plain text (handles CJK, emojis, and combining marks)."""
    return sum(char_width(ch) for ch in text)


def visible_width(styled: str) -> int:
    """Exact terminal display width of ANSI-styled text."""
    return display_width(_ANSI_RE.sub("", styled))


def truncate_display(text: str, max_w: int, ellipsis: str = "…") -> str:
    """Trim plain text strictly to <= max_w display columns without splitting wide characters."""
    if max_w <= 0:
        return ""
    if display_width(text) <= max_w:
        return text
    ew = display_width(ellipsis)
    limit = max(0, max_w - ew)
    out: list[str] = []
    used = 0
    for ch in text:
        cw = char_width(ch)
        if used + cw > limit:
            break
        out.append(ch)
        used += cw
    return "".join(out) + (ellipsis if ew <= max_w else "")


def pad_display(styled: str, target_w: int) -> str:
    """Clamp or right-pad an ANSI-styled string to exact display width target_w."""
    if target_w <= 0:
        return ""
    plain = _ANSI_RE.sub("", styled)
    w = display_width(plain)
    if w > target_w:
        clipped = truncate_display(plain, target_w)
        # Keep leading SGR only if the string has one uniform style span.
        spans = _ANSI_RE.findall(styled)
        if len(spans) <= 2 and styled.startswith("\x1b["):
            styled = f"{spans[0]}{clipped}\033[0m"
        else:
            styled = clipped
        w = display_width(clipped)
    return styled + (" " * max(0, target_w - w))


def is_tty() -> bool:
    """True when stdout is an interactive terminal (independent of NO_COLOR)."""
    try:
        return bool(sys.stdout.isatty())
    except Exception:
        return False


def color_enabled() -> bool:
    """True when ANSI colour output should be emitted."""
    return bool(is_tty() and not os.environ.get("NO_COLOR"))


def anim_enabled() -> bool:
    no_anim = os.environ.get("NALU_NO_ANIM", "").strip().lower()
    if no_anim not in ("", "0", "false", "no"):
        return False
    if os.environ.get("TERM", "").strip().lower() == "dumb":
        return False
    return color_enabled()


def _terminal_size(default: tuple[int, int] = (92, 24), fd: int | None = None) -> tuple[int, int]:
    """Query live kernel TTY size first so stale $COLUMNS/$LINES env vars never warp box borders."""
    candidates: list[int] = []
    if fd is not None:
        candidates.append(fd)
    for stream in (sys.stdout, sys.stdin):
        try:
            sfd = stream.fileno()
            if sfd not in candidates:
                candidates.append(sfd)
        except Exception:
            pass
    for cfd in candidates:
        try:
            sz = os.get_terminal_size(cfd)
            if sz.columns > 0 and sz.lines > 0:
                return sz.columns, sz.lines
        except OSError:
            continue
    try:
        sz = shutil.get_terminal_size(fallback=default)
        return sz.columns, sz.lines
    except Exception:
        return default


def term_width(default: int = 92) -> int:
    try:
        if not is_tty():
            return default
        cols, _ = _terminal_size(default=(default, 24))
        return max(40, cols)
    except Exception:
        return default


def _ansi(code: str, text: str, *, force_color: bool | None = None) -> str:
    use_color = color_enabled() if force_color is None else force_color
    return f"\033[{code}m{text}\033[0m" if use_color else text


def rgb(r: int, g: int, b: int, text: str, *, bold_on: bool = False, force_color: bool | None = None) -> str:
    prefix = f"1;38;2;{r};{g};{b}" if bold_on else f"38;2;{r};{g};{b}"
    return _ansi(prefix, text, force_color=force_color)


def tone(name: str, text: str, *, bold_on: bool = False, force_color: bool | None = None) -> str:
    """Text in one of the brand colours, which follow the terminal's light or dark background."""
    use_color = color_enabled() if force_color is None else force_color
    if not use_color:
        return text
    return f"\033[{'1;' if bold_on else ''}{brand.sgr(brand.colour(name))}m{text}\033[0m"


def bold(s: str, *, force_color: bool | None = None) -> str:
    return _ansi("1", s, force_color=force_color)


def dim(s: str, *, force_color: bool | None = None) -> str:
    return _ansi("2", s, force_color=force_color)


def gold(s: str, *, force_color: bool | None = None) -> str:
    return tone("eye", s, force_color=force_color)


def cyan(s: str, *, force_color: bool | None = None) -> str:
    return tone("ice", s, force_color=force_color)


def ocean(s: str, *, force_color: bool | None = None) -> str:
    return tone("ice", s, force_color=force_color)


def deep_blue(s: str, *, force_color: bool | None = None) -> str:
    return tone("ice", s, force_color=force_color)


def silver(s: str, *, force_color: bool | None = None) -> str:
    return tone("text", s, force_color=force_color)


def slate(s: str, *, force_color: bool | None = None) -> str:
    return tone("muted", s, force_color=force_color)


def green(s: str, *, force_color: bool | None = None) -> str:
    return tone("good", s, force_color=force_color)


def red(s: str, *, force_color: bool | None = None) -> str:
    return tone("bad", s, force_color=force_color)


def yellow(s: str, *, force_color: bool | None = None) -> str:
    return tone("warn", s, force_color=force_color)


TAGLINE = "Not your frontier bullshit."

TAGLINES: tuple[str, ...] = (
    "Not your frontier bullshit.",
    "Your guard wolf. Not their cash cow.",
    "All bite, zero token meter.",
    "Too local to rate-limit.",
    "Runs on your desk, not their cloud bill.",
    "No subscription. No leash. Just code.",
    "Built to ship, not to lecture you.",
    "Your machine. Your models. Your rules.",
    "Keep your weights close and your keys closer.",
    "Big brain energy, zero API invoice.",
    "Unfiltered steel, compiled on your metal.",
    "Zero nanny rails. Maximum ship velocity.",
)

CODING_QUIPS: tuple[str, ...] = (
    "Booping the AST",
    "Howl-refactoring",
    "Sniffle-compiling",
    "Zoomie-debugging",
    "Bamboozling semicolons",
    "Wiggling bits",
    "Snout-grepping",
    "Bork-checking types",
    "Floof-linking",
    "Chomp-parsing",
    "Goblin-optimizing",
    "Tippy-tapping tests",
    "Paw-typing diffs",
    "Kerfuffling loops",
    "Mlem-checking syntax",
    "Squirrel-caching",
    "Noodling pointers",
    "Flibber-patching",
    "Zapping gremlins",
    "Wombo-compiling",
    "Blep-tuning weights",
    "Snorfle-indexing",
    "Gizmofying kernels",
    "Doodle-compiling",
)

_LAST_TAGLINE = ""
_GENERIC_SPINNER_LABELS = frozenset({"", "thinking", "working", "coding", "planning", "nalu thinking", "nalu coding", "nalu working"})


def pick_tagline() -> str:
    """Pick a fresh witty motto for the CLI banner without repeating the previous one."""
    global _LAST_TAGLINE
    choices = [t for t in TAGLINES if t != _LAST_TAGLINE] or list(TAGLINES)
    picked = random.choice(choices)
    _LAST_TAGLINE = picked
    return picked


def pick_coding_quip() -> str:
    """Pick a playful wolf/coding phrase for the spinning thinking orb."""
    return random.choice(CODING_QUIPS)


BULLET = "⏺"  # starts a reply and each step of a job
ELBOW = "⎿"  # the outcome of the step above it
MODE_SIGN = {"ask": "?", "edits": "⏵⏵", "plan": "⏸", "full": "⏵⏵⏵"}
MODE_TONE = {"ask": "muted", "edits": "good", "plan": "eye", "full": "warn"}


def panel(title: str, rows: list[str], *, width: int | None = None, force_color: bool | None = None) -> str:
    """A rounded box around lines that may already be coloured. Uses exact display widths so wide chars never skew borders."""
    room = max(24, min((term_width() if width is None else width) - 3, 110))
    title = truncate_display(sanitize_terminal_text(title), max(4, room - 6))
    seen = [_ANSI_RE.sub("", r) for r in rows]
    tw = display_width(title)
    inner = min(room - 2, max([tw + 3, *(display_width(r) + 2 for r in seen), 40]))
    line = lambda t: tone("line", t, force_color=force_color)  # noqa: E731
    out = [line("╭─ ") + tone("ink", title, bold_on=True, force_color=force_color) + line(" " + "─" * max(0, inner - tw - 3) + "╮")]
    for styled, text in zip(rows, seen):
        w_text = display_width(text)
        if w_text > inner - 2:
            styled = text = truncate_display(text, inner - 2)
            w_text = display_width(text)
        out.append(f"{line('│')} {styled}{' ' * max(0, inner - 2 - w_text)} {line('│')}")
    out.append(line("╰" + "─" * inner + "╯"))
    return "\n".join(out)


def _pick_logo(w: int, compact: bool) -> tuple[str, ...]:
    """The largest version of the logo that fits."""
    if not compact and w >= brand.width(art.LOCKUP) + 4:
        return art.LOCKUP
    if w >= brand.width(art.LOCKUP_SMALL) + 4:
        return art.LOCKUP_SMALL
    return art.MARK


def fact(label: str, value: str, *, force_color: bool | None = None) -> str:
    return tone("muted", f"{label:<10}", force_color=force_color) + tone("text", value, force_color=force_color)


def _below_logo(version: str, subtitle: str, info: list[str] | None, w: int, force_color: bool | None) -> str:
    """The start box, as terminal agents have it: the name and version on the frame, the facts inside, the tip under it."""
    info = list(info or [])
    cut = info.index("") if "" in info else len(info)
    inside = [tone("text", subtitle, bold_on=True, force_color=force_color), *([""] if info[:cut] else []), *info[:cut]]
    box = panel(f"Nalu CLI v{version}", inside, width=w, force_color=force_color)
    return "\n".join(["", *(f"  {ln}" for ln in box.splitlines()), *(f"  {ln}" if ln else "" for ln in info[cut:]), ""])


def render_nalu_logo(
    *,
    version: str = "3.1.0-local",
    subtitle: str | None = None,
    compact: bool = False,
    width: int | None = None,
    force_color: bool | None = None,
    info: list[str] | None = None,
) -> str:
    """The n4lu.com logo, crisp and flat in one colour, with the version and a witty motto under it."""
    w = term_width() if width is None else width
    grid = _pick_logo(w, compact)
    use_color = color_enabled() if force_color is None else force_color
    rows = [brand.paint(r) for r in brand.cells(grid)] if use_color else brand.plain(grid)
    motto = pick_tagline() if subtitle is None else subtitle
    return "\n".join(["", *(f"  {r}" for r in rows), _below_logo(version, motto, info, w, force_color)])


def play_shooting_star_intro(
    *,
    version: str = "3.1.0-local",
    subtitle: str | None = None,
    compact: bool = False,
    info: list[str] | None = None,
) -> None:
    """The opening: an orb of light comes apart and settles into the crisp logo. Any key skips it."""
    motto = pick_tagline() if subtitle is None else subtitle
    grid = _pick_logo(term_width(), compact)
    if compact or not anim_enabled() or shutil.get_terminal_size().lines < len(grid) // 2 + 3:
        print(render_nalu_logo(version=version, subtitle=motto, compact=compact, info=info))
        return
    brand.ground()
    print("")
    brand.arrive(grid)
    print(_below_logo(version, motto, info, term_width(), None))


def _esc_cancel_disabled() -> bool:
    return os.environ.get("NALU_NO_ESC_CANCEL", "").strip().lower() not in ("", "0", "false", "no")


class UserCancelled(Exception):
    """Raised when the user presses Esc to cancel an in-flight generation or agent step."""


class EscCancelWatcher:
    """Watch stdin for bare Esc (ignoring arrow/CSI sequences) and trigger instant abort callbacks."""

    def __init__(
        self,
        on_cancel: Callable[[], None] | None = None,
        *,
        fd: int | None = None,
        esc_timeout: float = 0.035,
    ) -> None:
        self.cancelled = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._on_cancel = on_cancel
        self._aborts: list[Callable[[], None]] = []
        self._fd_override = fd
        self._esc_timeout = max(0.01, float(esc_timeout))
        self._thread: threading.Thread | None = None
        self._saved_termios: Any = None
        self._watch_fd: int | None = None

    def register_abort(self, fn: Callable[[], None]) -> None:
        """Register a socket/subprocess abort callback; fires immediately if already cancelled."""
        fire_now = False
        with self._lock:
            if self.cancelled.is_set():
                fire_now = True
            elif fn not in self._aborts:
                self._aborts.append(fn)
        if fire_now:
            try:
                fn()
            except Exception:
                pass

    def clear_abort(self, fn: Callable[[], None] | None = None) -> None:
        """Remove one registered abort callback, or clear all dynamic abort callbacks."""
        with self._lock:
            if fn is None:
                self._aborts.clear()
            else:
                self._aborts = [cb for cb in self._aborts if cb is not fn]

    def trigger(self) -> None:
        """Mark cancelled and invoke all registered abort callbacks once."""
        with self._lock:
            if self.cancelled.is_set():
                return
            self.cancelled.set()
            callbacks = ([self._on_cancel] if self._on_cancel is not None else []) + list(self._aborts)
        for cb in callbacks:
            try:
                cb()
            except Exception:
                pass

    def _watch_posix(self, fd: int) -> None:
        while not self._stop.is_set() and not self.cancelled.is_set():
            try:
                ready = select.select([fd], [], [], 0.04)[0]
            except (OSError, ValueError):
                break
            if not ready:
                continue
            try:
                ch = os.read(fd, 1)
            except OSError:
                break
            if not ch:
                break
            if ch != b"\x1b":
                continue
            # Bare Esc has no immediate follow-up byte; arrow/CSI/Alt keys send bytes within ~35ms.
            try:
                more = select.select([fd], [], [], self._esc_timeout)[0]
            except (OSError, ValueError):
                more = []
            if not more:
                self.trigger()
                break
            # Drain follow-up escape sequence cleanly so it never triggers cancellation.
            for _ in range(24):
                try:
                    nxt = os.read(fd, 1)
                except OSError:
                    break
                if not nxt:
                    break
                b0 = nxt[0]
                if 0x40 <= b0 <= 0x7E and nxt not in (b"[", b"O", b"<", b"?", b">"):
                    break
                try:
                    if not select.select([fd], [], [], 0.015)[0]:
                        break
                except (OSError, ValueError):
                    break

    def _watch_windows(self) -> None:
        try:
            import msvcrt  # type: ignore[import-not-found]
        except Exception:
            return
        while not self._stop.is_set() and not self.cancelled.is_set():
            if not msvcrt.kbhit():
                self._stop.wait(0.04)
                continue
            ch = msvcrt.getch()
            if ch in (b"\x00", b"\xe0"):
                if msvcrt.kbhit():
                    msvcrt.getch()
                continue
            if ch != b"\x1b":
                continue
            time.sleep(self._esc_timeout)
            if not msvcrt.kbhit():
                self.trigger()
                break
            for _ in range(16):
                if not msvcrt.kbhit():
                    break
                msvcrt.getch()

    def _activate(self) -> None:
        if self._thread is not None or self.cancelled.is_set():
            return
        if self._fd_override is None and _esc_cancel_disabled():
            return
        if os.name == "nt" and self._fd_override is None:
            try:
                if sys.stdin.isatty():
                    self._stop.clear()
                    self._thread = threading.Thread(target=self._watch_windows, daemon=True)
                    self._thread.start()
            except Exception:
                pass
            return

        fd: int | None = self._fd_override
        if fd is None:
            try:
                if not sys.stdin.isatty():
                    return
                fd = sys.stdin.fileno()
            except Exception:
                return
            if termios is not None:
                try:
                    saved = termios.tcgetattr(fd)
                    cfg = termios.tcgetattr(fd)
                    # Non-echo cbreak while keeping ISIG enabled so Ctrl+C still works normally.
                    cfg[3] &= ~(termios.ECHO | termios.ICANON)
                    cfg[6][termios.VMIN] = 1
                    cfg[6][termios.VTIME] = 0
                    termios.tcsetattr(fd, termios.TCSADRAIN, cfg)
                    self._saved_termios = saved
                    self._watch_fd = fd
                except Exception:
                    return
        self._stop.clear()
        self._thread = threading.Thread(target=self._watch_posix, args=(fd,), daemon=True)
        self._thread.start()

    def _deactivate(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=0.25)
            self._thread = None
        if self._saved_termios is not None and self._watch_fd is not None and termios is not None:
            try:
                termios.tcsetattr(self._watch_fd, termios.TCSADRAIN, self._saved_termios)
            except Exception:
                pass
            self._saved_termios = None
            self._watch_fd = None

    @contextlib.contextmanager
    def pause(self):
        """Temporarily suspend stdin watching & restore normal echo/canonical mode for interactive input() prompts."""
        was_active = self._thread is not None
        if not was_active:
            yield
            return
        self._deactivate()
        try:
            yield
        finally:
            if not self.cancelled.is_set():
                self._activate()

    def __enter__(self) -> "EscCancelWatcher":
        self._activate()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._deactivate()


class ShootingStarSpinner:
    """The thinking orb: cute rotating quip on line 1, live agent/action + elapsed clock on line 2."""

    _ROWS = 4
    _QUIP_INTERVAL = 4.5

    def __init__(self, label: str = "Nalu thinking", *, detail: str = "") -> None:
        clean = sanitize_terminal_text(label)
        found = re.match(r"^(?:Nalu )?(.*?)\s*(?:\((.*)\))?$", clean)
        head, paren = (found.group(1), found.group(2)) if found else (clean, None)
        self.label = (head[:1].upper() + head[1:]) or "Thinking"
        self._lock = threading.Lock()
        extra = sanitize_terminal_text(detail).strip() or (paren or "").replace("@cpu", " on this computer").strip()
        is_generic = (head or "").strip().lower() in _GENERIC_SPINNER_LABELS
        if not is_generic and self.label:
            if extra and self.label.lower() in extra.lower():
                self.detail = extra
            else:
                self.detail = f"{self.label} · {extra}" if extra else self.label
        else:
            self.detail = extra or "Thinking"
        self._use_quips = True
        self._quips = list(CODING_QUIPS)
        random.shuffle(self._quips)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0 = 0.0
        self._tall = False
        self._cursor_hidden = False

    def set_detail(self, text: str) -> None:
        """Update line 2 (live agent/action detail) safely while the orb is spinning."""
        clean = sanitize_terminal_text(text).strip()
        with self._lock:
            self.detail = clean

    def _display_label(self, el: float) -> str:
        if not self._use_quips or not self._quips:
            return self.label
        idx = int(max(0.0, el) // self._QUIP_INTERVAL) % len(self._quips)
        return self._quips[idx]

    def _detail_line(self, el: float) -> str:
        clock = f"{el:.0f}s" if el < 60 else f"{int(el) // 60}m {int(el) % 60:02d}s"
        with self._lock:
            detail = self.detail
        esc = "" if _esc_cancel_disabled() else "Esc cancel"
        return " · ".join(x for x in (detail, clock, esc) if x)

    def __enter__(self) -> "ShootingStarSpinner":
        self._t0 = time.monotonic()
        if anim_enabled():
            size = shutil.get_terminal_size()
            self._tall = size.lines >= self._ROWS + 4 and size.columns >= 44
            brand.ground()
            self._cursor_hidden = True
            sys.stdout.write("\033[?25l" + ("\n" * (self._ROWS + 1) + f"\033[{self._ROWS}A" if self._tall else ""))
            sys.stdout.flush()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def _frame(self, el: float) -> str:
        shown_label = self._display_label(el) + "…"
        note_raw = self._detail_line(el)
        if not self._tall:
            tw = term_width()
            q_room = max(8, tw // 2 - 4)
            q_shown = truncate_display(shown_label, q_room)
            n_room = max(8, tw - display_width(q_shown) - 6)
            return f"\r\033[2K  {brand.shimmer(q_shown, el)}  {slate(truncate_display(note_raw, n_room))}"
        n = self._ROWS
        grow = 1 - (1 - min(1.0, el / 0.35)) ** 3
        ball = brand.scatter(brand.orb(170, el * 1.5, n * 2, n * 2, (n * 2 - 0.6) * grow, 0.2), n * 2, n)
        room = max(8, term_width() - 16)
        side = {
            1: brand.shimmer(truncate_display(shown_label, room), el),
            2: slate(truncate_display(note_raw, room)),
        }
        rows = (f"\r\033[2K  {brand.paint(r)}" + (f"\r\033[{n * 2 + 5}C{side[i]}" if i in side else "") for i, r in enumerate(ball))
        return "\033[?2026h\033[0m" + "\n".join(rows) + f"\033[0m\r\033[{n - 1}A\033[?2026l"

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                sys.stdout.write(self._frame(time.monotonic() - self._t0))
                sys.stdout.flush()
            except Exception:
                break
            self._stop.wait(0.05)

    def stop(self) -> None:
        """Stop and erase the thinking orb immediately (safe to call before __exit__)."""
        self._stop.set()
        had_thread = self._thread is not None
        if self._thread is not None:
            self._thread.join(timeout=0.5)
            self._thread = None
        if had_thread or self._cursor_hidden:
            self._cursor_hidden = False
            try:
                if had_thread:
                    clear = (
                        "\033[?2026h\033[0m"
                        + ("\033[1A" if self._tall else "")
                        + "\r\033[2K\033[J\033[?25h\033[?2026l"
                    )
                else:
                    clear = "\033[0m\033[?25h"
                sys.stdout.write(clear)
                sys.stdout.flush()
            except Exception:
                pass

    def __exit__(self, *_exc: Any) -> None:
        self.stop()


def render_hairline(width: int | None = None, *, force_color: bool | None = None) -> str:
    w = min(term_width() if width is None else width, 112)
    return tone("line", "─" * max(20, w), force_color=force_color)


WORD_HITS: Callable[[str], list[str]] | None = None  # set by a CLI: what an unfinished @path can become


class _MultilineEditorState:
    """Pure state machine for Nalu's framed multi-line CLI prompt editor (100% unit-testable)."""

    def __init__(self, history: list[str] | None = None, completer: list[str] | None = None) -> None:
        self.lines: list[str] = [""]
        self.row: int = 0
        self.col: int = 0
        self.history: list[str] = list(history or [])
        self.completer: list[str] = sorted(set(completer or []))
        self._hist_idx: int = len(self.history)
        self._saved_draft: str = ""
        self.in_paste: bool = False

    def text(self) -> str:
        return "\n".join(self.lines)

    def set_text(self, value: str) -> None:
        parts = value.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.lines = parts if parts else [""]
        self.row = len(self.lines) - 1
        self.col = len(self.lines[self.row])

    def insert_text(self, s: str) -> None:
        s = s.replace("\r\n", "\n").replace("\r", "\n")
        parts = s.split("\n")
        cur = self.lines[self.row]
        before, after = cur[: self.col], cur[self.col :]
        if len(parts) == 1:
            self.lines[self.row] = before + parts[0] + after
            self.col += len(parts[0])
            return
        self.lines[self.row] = before + parts[0]
        insert_rows = parts[1:-1] + [parts[-1] + after]
        for offset, row_txt in enumerate(insert_rows, 1):
            self.lines.insert(self.row + offset, row_txt)
        self.row += len(parts) - 1
        self.col = len(parts[-1])

    def insert_newline(self) -> None:
        cur = self.lines[self.row]
        self.lines[self.row] = cur[: self.col]
        self.lines.insert(self.row + 1, cur[self.col :])
        self.row += 1
        self.col = 0

    def handle_tab(self) -> None:
        cur_line = self.lines[self.row]
        at = re.search(r"(?:^|(?<=\s))@[^\s@]*$", cur_line[: self.col])
        if at and WORD_HITS is not None:  # an @path, anywhere in the request
            word = at.group(0)
            try:
                hits = WORD_HITS(word)
            except Exception:
                hits = []
            new = hits[0] + ("" if hits[0].endswith("/") else " ") if len(hits) == 1 else os.path.commonprefix(hits) if hits else ""
            if len(new) > len(word):
                self.lines[self.row] = cur_line[: at.start()] + new + cur_line[self.col :]
                self.col = at.start() + len(new)
            return  # a Tab in the middle of a path never adds spaces
        if self.row == 0 and len(self.lines) == 1 and self.completer:
            cur = self.lines[0]
            if cur.startswith("/") and self.col == len(cur) and " " not in cur:
                hits = [c for c in self.completer if c.startswith(cur)]
                if len(hits) == 1:
                    self.lines[0] = hits[0] + " "
                    self.col = len(self.lines[0])
                    return
                if len(hits) > 1:
                    prefix = os.path.commonprefix(hits)
                    if len(prefix) > len(cur):
                        self.lines[0] = prefix
                        self.col = len(prefix)
                        return
        self.insert_text("  ")

    def handle_enter(self) -> tuple[bool, str]:
        """Handle plain Enter. Returns (submitted, final_text)."""
        if self.in_paste:
            self.insert_newline()
            return False, ""
        cur = self.lines[self.row]
        if self.row == len(self.lines) - 1 and self.col == len(cur) and cur.endswith("\\"):
            self.lines[self.row] = cur[:-1]
            self.col = len(self.lines[self.row])
            self.insert_newline()
            return False, ""
        full = self.text()
        stripped = full.lstrip()
        if stripped.startswith('"""'):
            rest = stripped[3:]
            if not rest.rstrip().endswith('"""'):
                self.insert_newline()
                return False, ""
            inner = rest.rstrip()[:-3]
            if inner.startswith("\n"):
                inner = inner[1:]
            if inner.endswith("\n"):
                inner = inner[:-1]
            return True, inner
        return True, full

    def backspace(self) -> None:
        if self.col > 0:
            cur = self.lines[self.row]
            self.lines[self.row] = cur[: self.col - 1] + cur[self.col :]
            self.col -= 1
        elif self.row > 0:
            prev = self.lines[self.row - 1]
            cur = self.lines.pop(self.row)
            self.row -= 1
            self.col = len(prev)
            self.lines[self.row] = prev + cur

    def delete_forward(self) -> None:
        cur = self.lines[self.row]
        if self.col < len(cur):
            self.lines[self.row] = cur[: self.col] + cur[self.col + 1 :]
        elif self.row + 1 < len(self.lines):
            nxt = self.lines.pop(self.row + 1)
            self.lines[self.row] = cur + nxt

    def move_left(self) -> None:
        if self.col > 0:
            self.col -= 1
        elif self.row > 0:
            self.row -= 1
            self.col = len(self.lines[self.row])

    def move_right(self) -> None:
        if self.col < len(self.lines[self.row]):
            self.col += 1
        elif self.row + 1 < len(self.lines):
            self.row += 1
            self.col = 0

    def move_up(self) -> None:
        if self.row > 0:
            self.row -= 1
            self.col = min(self.col, len(self.lines[self.row]))
        elif self.history and self._hist_idx > 0:
            if self._hist_idx == len(self.history):
                self._saved_draft = self.text()
            self._hist_idx -= 1
            self.set_text(self.history[self._hist_idx])

    def move_down(self) -> None:
        if self.row + 1 < len(self.lines):
            self.row += 1
            self.col = min(self.col, len(self.lines[self.row]))
        elif self._hist_idx < len(self.history):
            self._hist_idx += 1
            if self._hist_idx == len(self.history):
                self.set_text(self._saved_draft)
            else:
                self.set_text(self.history[self._hist_idx])

    def move_home(self) -> None:
        self.col = 0

    def move_end(self) -> None:
        self.col = len(self.lines[self.row])

    def move_word_left(self) -> None:
        if self.col == 0:
            if self.row > 0:
                self.row -= 1
                self.col = len(self.lines[self.row])
            return
        cur = self.lines[self.row]
        i = self.col
        while i > 0 and cur[i - 1].isspace():
            i -= 1
        while i > 0 and not cur[i - 1].isspace():
            i -= 1
        self.col = i

    def move_word_right(self) -> None:
        cur = self.lines[self.row]
        n = len(cur)
        if self.col >= n:
            if self.row + 1 < len(self.lines):
                self.row += 1
                self.col = 0
            return
        i = self.col
        while i < n and not cur[i].isspace():
            i += 1
        while i < n and cur[i].isspace():
            i += 1
        self.col = i

    def kill_to_end(self) -> None:
        self.lines[self.row] = self.lines[self.row][: self.col]

    def kill_to_start(self) -> None:
        self.lines[self.row] = self.lines[self.row][self.col :]
        self.col = 0

    def kill_prev_word(self) -> None:
        if self.col == 0:
            self.backspace()
            return
        cur = self.lines[self.row]
        i = self.col
        while i > 0 and cur[i - 1].isspace():
            i -= 1
        while i > 0 and not cur[i - 1].isspace():
            i -= 1
        self.lines[self.row] = cur[:i] + cur[self.col :]
        self.col = i

    def clear_all(self) -> None:
        self.lines = [""]
        self.row = 0
        self.col = 0


def _read_tty_key(fd: int) -> str:
    """Read a single UTF-8 char or ANSI/CSI/mouse/bracketed-paste escape sequence from raw TTY fd."""
    b = os.read(fd, 1)
    if not b:
        return ""
    first = b[0]
    if first >= 0xC0:
        need = 1 if (first & 0xE0) == 0xC0 else (2 if (first & 0xF0) == 0xE0 else 3)
        for _ in range(need):
            if select.select([fd], [], [], 0.02)[0]:
                b += os.read(fd, 1)
        return b.decode("utf-8", errors="replace")

    ch = b.decode("latin-1")
    if ch != "\x1b":
        return ch

    if not select.select([fd], [], [], 0.03)[0]:
        return "\x1b"
    nxt = os.read(fd, 1).decode("latin-1")
    if nxt in ("\r", "\n"):
        return "\x1b\r"
    if nxt in ("\x7f", "\x08"):
        return "\x1b\x7f"
    seq = "\x1b" + nxt
    if nxt in ("[", "O"):
        for _ in range(24):
            if not select.select([fd], [], [], 0.02)[0]:
                break
            c = os.read(fd, 1).decode("latin-1")
            seq += c
            # X10 mouse protocol (\x1b[M + 3 bytes): drain payload so clicks never leak chars.
            if seq == "\x1b[M":
                for _ in range(3):
                    if select.select([fd], [], [], 0.02)[0]:
                        seq += os.read(fd, 1).decode("latin-1")
                break
            if ("@" <= c <= "~") and c not in ("[", ";", "<", "?", ">"):
                break
    elif nxt == "]":
        # Drain stray OSC sequences (\x1b]...\x07 or \x1b\\) cleanly.
        for _ in range(64):
            if not select.select([fd], [], [], 0.02)[0]:
                break
            c = os.read(fd, 1).decode("latin-1")
            seq += c
            if c == "\x07" or seq.endswith("\x1b\\"):
                break
    return seq


def _box_layout(lines: list[str], cur_row: int, cur_col: int, room: int) -> tuple[list[tuple[bool, str]], int, int]:
    """Wrap logical lines by exact display width into box rows: (starts_logical_line, text), cursor row & display col."""
    room = max(8, room)
    rows: list[tuple[bool, str]] = []
    c_vrow = c_vcol = 0
    for i, ln in enumerate(lines):
        clean_ln = sanitize_terminal_text(ln)
        cur_chunk: list[str] = []
        cur_w = 0
        chunk_idx = 0
        cursor_placed = False

        # Map cursor position in raw line onto sanitized characters accurately.
        target_col = len(sanitize_terminal_text(ln[:cur_col])) if i == cur_row else -1

        for pos, ch in enumerate(clean_ln):
            cw = char_width(ch)
            if cur_w > 0 and cur_w + cw > room:
                rows.append((chunk_idx == 0, "".join(cur_chunk)))
                cur_chunk = []
                cur_w = 0
                chunk_idx += 1
            if i == cur_row and pos == target_col:
                c_vrow, c_vcol = len(rows), cur_w
                cursor_placed = True
            cur_chunk.append(ch)
            cur_w += cw

        rows.append((chunk_idx == 0, "".join(cur_chunk)))
        if i == cur_row and not cursor_placed:
            if cur_w >= room:
                rows.append((False, ""))
                c_vrow, c_vcol = len(rows) - 1, 0
            else:
                c_vrow, c_vcol = len(rows) - 1, cur_w
    return rows, c_vrow, c_vcol


def _box_viewport(
    rows: list[tuple[bool, str]],
    c_vrow: int,
    max_visible: int,
    scroll_top: int = 0,
) -> tuple[list[tuple[bool, str]], int, int, int, int]:
    """Slice tall multiline rows into a bounded viewport keeping the cursor visible.

    Returns (visible_rows, new_scroll_top, hidden_above, hidden_below, cursor_row_in_view).
    """
    cap = max(1, int(max_visible))
    total = len(rows)
    if total <= cap:
        return rows, 0, 0, 0, max(0, min(c_vrow, total - 1))
    top = max(0, min(scroll_top, total - cap))
    if c_vrow < top:
        top = c_vrow
    elif c_vrow >= top + cap:
        top = c_vrow - cap + 1
    top = max(0, min(top, total - cap))
    vis = rows[top : top + cap]
    return vis, top, top, max(0, total - (top + len(vis))), c_vrow - top


def _format_footer(
    w: int,
    *,
    mode_name: str,
    badge: str,
    model_hint: str,
    cwd_hint: str,
    status_hint: str,
    line_count: int,
    force_color: bool | None = None,
) -> str:
    """Build the single-line status footer strictly clamped to <= w - 1 display columns so it NEVER wraps."""
    max_cols = max(12, w - 1)
    prefix = "  "
    used = 2
    parts: list[str] = [prefix]

    if mode_name:
        mb = mode_badge(mode_name, force_color=force_color)
        mb_w = visible_width(mb)
        if used + mb_w + 3 <= max_cols:
            parts.append(mb)
            used += mb_w
            meta_raw = sanitize_terminal_text(" · ".join(p for p in (badge, model_hint, cwd_hint) if p))
            if meta_raw:
                parts.append(slate(" · ", force_color=force_color))
                used += 3
        else:
            meta_raw = ""
    else:
        meta_raw = sanitize_terminal_text(" · ".join(p for p in (badge, model_hint, cwd_hint) if p))

    right_hint = (
        f"{line_count} lines · Enter send · Ctrl+J/Alt+Enter newline"
        if line_count > 1
        else sanitize_terminal_text(status_hint)
    )
    right_w = display_width(right_hint)

    avail = max(0, max_cols - used)
    if meta_raw and avail > 0:
        # Leave room for right_hint only when both fit comfortably with >= 2 spaces between them.
        if right_hint and avail >= right_w + 14:
            meta_shown = truncate_display(meta_raw, avail - right_w - 2)
        else:
            meta_shown = truncate_display(meta_raw, avail)
            right_hint = ""
        parts.append(slate(meta_shown, force_color=force_color))
        used += display_width(meta_shown)
    else:
        if right_hint and used + right_w > max_cols:
            right_hint = ""

    if right_hint:
        gap = max_cols - used - display_width(right_hint)
        if gap >= 2:
            parts.append(" " * gap + slate(right_hint, force_color=force_color))

    footer = "".join(parts)
    if visible_width(footer) > max_cols:
        plain = _ANSI_RE.sub("", footer)
        return slate(truncate_display(plain, max_cols), force_color=force_color)
    return footer


def _border_line(left: str, right: str, w: int, hint: str = "") -> str:
    """Build a top or bottom rounded box border of exact width w, optionally embedding a scroll hint."""
    inner = max(2, w - 2)
    if hint:
        tag = truncate_display(f" {hint} ", max(0, inner - 2))
        tag_w = display_width(tag)
        if tag_w and tag_w + 2 <= inner:
            return f"{left}─{tag}{'─' * (inner - 1 - tag_w)}{right}"
    return f"{left}{'─' * inner}{right}"


_WORD_LEFT_KEYS = frozenset({"\x1bb", "\x1b[1;5D", "\x1b[1;3D", "\x1b[5D", "\x1b[3D"})
_WORD_RIGHT_KEYS = frozenset({"\x1bf", "\x1b[1;5C", "\x1b[1;3C", "\x1b[5C", "\x1b[3C"})
_NEWLINE_KEYS = frozenset({"\n", "\x1b\r", "\x1b\n", "\x1b[13;2u", "\x1b[27;2;13~", "\x1b[13;5u", "\x1b[27;5;13~"})


def _apply_tty_key(
    st: _MultilineEditorState,
    key: str,
    *,
    on_shift_tab: Any = None,
    more_buffered: bool = False,
) -> tuple[str, str]:
    """Process one raw TTY key or escape sequence cleanly. Returns (action, payload)."""
    if not key:
        return "eof", ""
    if key == "\x1b[200~":
        st.in_paste = True
        return "ignore", ""
    if key == "\x1b[201~":
        st.in_paste = False
        return "redraw", ""

    if st.in_paste:
        if key in ("\r", "\n"):
            st.insert_newline()
        elif key == "\t":
            st.insert_text("  ")
        elif not key.startswith("\x1b") and (ord(key[0]) >= 32 or len(key) > 1):
            st.insert_text(key)
        return "ignore", ""

    if key == "\x03":
        if st.text():
            st.clear_all()
            return "redraw", ""
        return "interrupt", ""
    if key == "\x04":
        if not st.text():
            return "eof", ""
        st.delete_forward()
        return "redraw", ""
    if key == "\r":
        if more_buffered:
            # Unbracketed multiline paste: keep collecting lines instead of submitting line 1 early.
            st.insert_newline()
            return "redraw", ""
        submitted, final_text = st.handle_enter()
        return ("submit", final_text) if submitted else ("redraw", "")
    if key in _NEWLINE_KEYS:
        st.insert_newline()
        return "redraw", ""
    if key in ("\x7f", "\x08"):
        st.backspace()
        return "redraw", ""
    if key in ("\x1b\x7f", "\x1b\x08", "\x17"):
        st.kill_prev_word()
        return "redraw", ""
    if key == "\x1b[3~":
        st.delete_forward()
        return "redraw", ""
    if key in ("\x1b[D", "\x1bOD"):
        st.move_left()
        return "redraw", ""
    if key in ("\x1b[C", "\x1bOC"):
        st.move_right()
        return "redraw", ""
    if key in _WORD_LEFT_KEYS:
        st.move_word_left()
        return "redraw", ""
    if key in _WORD_RIGHT_KEYS:
        st.move_word_right()
        return "redraw", ""
    if key in ("\x1b[A", "\x1bOA"):
        st.move_up()
        return "redraw", ""
    if key in ("\x1b[B", "\x1bOB"):
        st.move_down()
        return "redraw", ""
    if key in ("\x01", "\x1b[H", "\x1bOH", "\x1b[1~"):
        st.move_home()
        return "redraw", ""
    if key in ("\x05", "\x1b[F", "\x1bOF", "\x1b[4~"):
        st.move_end()
        return "redraw", ""
    if key == "\x0b":
        st.kill_to_end()
        return "redraw", ""
    if key == "\x15":
        st.kill_to_start()
        return "redraw", ""
    if key == "\t":
        st.handle_tab()
        return "redraw", ""
    if key == "\x1b[Z":
        if on_shift_tab is not None:
            on_shift_tab()
        return "redraw", ""
    if key == "\x1b":
        if st.text():
            st.clear_all()
            return "redraw", ""
        return "ignore", ""
    # Drop stray mouse/focus/unknown CSI/OSC escape sequences and unhandled control keys.
    if key.startswith("\x1b") or ord(key[0]) < 32:
        return "ignore", ""
    st.insert_text(key)
    return "redraw", ""


def mode_badge(mode: str, *, force_color: bool | None = None) -> str:
    """The permission mode as the status line shows it."""
    words = {"ask": "ask first", "edits": "accept edits", "plan": "plan only", "full": "full access"}.get(mode, mode)
    return tone(MODE_TONE.get(mode, "muted"), f"{MODE_SIGN.get(mode, '')} {words}".strip(), force_color=force_color)


def _rewind_rows(prev_cursor_row: int, prev_box_w: int, cur_width: int, cur_height: int) -> int:
    """Physical rows to jump up to reach row 0 of the previous prompt box, accounting for wrap if terminal shrank."""
    if prev_cursor_row <= 0:
        return 0
    tw = max(1, int(cur_width))
    bw = max(1, int(prev_box_w))
    rows_per_line = (bw + tw - 1) // tw if tw < bw else 1
    return min(prev_cursor_row * rows_per_line, max(1, int(cur_height) - 1))


def _read_multiline_tty(
    *,
    badge: str,
    model_hint: str,
    cwd_hint: str,
    status_hint: str,
    history: list[str] | None = None,
    completer: list[str] | None = None,
    mode: Any = None,
    on_shift_tab: Any = None,
    placeholder: str = "",
) -> str:
    """Interactive framed multi-line terminal prompt with viewport scrolling, resize safety, and zero-glitch redraws."""
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)  # type: ignore[union-attr]
    st = _MultilineEditorState(history=history, completer=completer)
    prev_cursor_row = 0
    prev_box_w = 0
    scroll_top = 0
    resized = [False]
    old_winch = None

    def _on_winch(*_a: Any) -> None:
        resized[0] = True

    if hasattr(signal, "SIGWINCH") and threading.current_thread() is threading.main_thread():
        try:
            old_winch = signal.getsignal(signal.SIGWINCH)
            signal.signal(signal.SIGWINCH, _on_winch)
        except Exception:
            old_winch = None

    def _render(*, final: bool = False) -> None:
        nonlocal prev_cursor_row, prev_box_w, scroll_top
        cols, lines_h = _terminal_size(default=(92, 24), fd=fd)
        tw = max(40, cols)
        th = max(10, lines_h)
        w = max(24, min(tw - 1, 112))
        room = w - 6  # "│ ❯ " before the text and " │" after it
        edge = lambda t: tone("line", t)  # noqa: E731
        buf: list[str] = ["\033[?2026h\033[0m"]
        jump = _rewind_rows(prev_cursor_row, prev_box_w or w, tw, th)
        if jump > 0:
            buf.append(f"\033[{jump}A")
        buf.append("\r\033[J")
        if final:
            # What was sent stays in scrollback as a clean plain transcript; the box disappears completely.
            for idx, ln in enumerate(st.lines):
                buf.append((f"{tone('blue', '❯', bold_on=True)} " if idx == 0 else "  ") + tone("text", sanitize_terminal_text(ln)) + "\033[0m\r\n")
            buf.append("\033[?2026l")
            sys.stdout.write("".join(buf))
            sys.stdout.flush()
            prev_cursor_row = 0
            prev_box_w = 0
            return

        all_rows, c_vrow, c_vcol = _box_layout(st.lines, st.row, st.col, room)
        max_visible = max(3, min(14, th - 6))
        vis_rows, scroll_top, hidden_above, hidden_below, c_row_view = _box_viewport(all_rows, c_vrow, max_visible, scroll_top)
        top_hint = f"↑ {hidden_above} more" if hidden_above else ""
        bot_hint = f"↓ {hidden_below} more" if hidden_below else ""

        buf.append(edge(_border_line("╭", "╮", w, top_hint)) + "\r\n")
        empty = not st.text() and bool(placeholder)
        for view_idx, (starts_line, chunk) in enumerate(vis_rows):
            abs_idx = scroll_top + view_idx
            if abs_idx == 0:
                lead = f"{tone('blue', '❯', bold_on=True)} "
            elif starts_line:
                lead = f"{tone('muted', '│')} "
            else:
                lead = "  "
            if empty:
                ph = truncate_display(sanitize_terminal_text(placeholder), room)
                body = tone("muted", ph) + " " * max(0, room - display_width(ph))
            else:
                body = chunk + " " * max(0, room - display_width(chunk))
            buf.append(f"{edge('│')} {lead}{body} {edge('│')}\r\n")
        buf.append(edge(_border_line("╰", "╯", w, bot_hint)))

        now = (mode() if callable(mode) else mode) or ""
        footer = _format_footer(
            w,
            mode_name=now,
            badge=badge,
            model_hint=model_hint,
            cwd_hint=cwd_hint,
            status_hint=status_hint,
            line_count=len(st.lines),
        )
        buf.append("\r\n" + footer + "\033[0m")

        footer_row_idx = len(vis_rows) + 2
        target_row_idx = 1 + c_row_view
        col_pos = min(w - 2, 4 + c_vcol)
        buf.append(f"\033[{footer_row_idx - target_row_idx}A\r\033[{col_pos}C\033[?2026l")
        sys.stdout.write("".join(buf))
        sys.stdout.flush()
        prev_cursor_row = target_row_idx
        prev_box_w = w

    try:
        # Configure raw input WITHOUT clearing OPOST/ONLCR output flags, so lines never stair-step.
        raw_cfg = termios.tcgetattr(fd)  # type: ignore[union-attr]
        raw_cfg[0] &= ~(termios.BRKINT | termios.ICRNL | termios.INPCK | termios.ISTRIP | termios.IXON)  # type: ignore[union-attr]
        raw_cfg[3] &= ~(termios.ECHO | termios.ICANON | termios.IEXTEN | termios.ISIG)  # type: ignore[union-attr]
        raw_cfg[6][termios.VMIN] = 1  # type: ignore[union-attr]
        raw_cfg[6][termios.VTIME] = 0  # type: ignore[union-attr]
        termios.tcsetattr(fd, termios.TCSADRAIN, raw_cfg)  # type: ignore[union-attr]
        sys.stdout.write("\033[?2004h")
        sys.stdout.flush()
        _render(final=False)

        while True:
            if resized[0]:
                resized[0] = False
                _render(final=False)
            try:
                ready = select.select([fd], [], [], 0.1)[0]
            except InterruptedError:
                continue
            if not ready:
                continue
            key = _read_tty_key(fd)
            if not key:
                raise EOFError()
            more = key == "\r" and bool(select.select([fd], [], [], 0)[0])
            action, payload = _apply_tty_key(st, key, on_shift_tab=on_shift_tab, more_buffered=more)
            if action == "submit":
                _render(final=True)
                return payload
            if action == "interrupt":
                _render(final=True)
                raise KeyboardInterrupt()
            if action == "eof":
                _render(final=True)
                raise EOFError()
            if action == "redraw":
                _render(final=False)
    finally:
        if old_winch is not None and hasattr(signal, "SIGWINCH"):
            try:
                signal.signal(signal.SIGWINCH, old_winch)
            except Exception:
                pass
        try:
            sys.stdout.write("\033[?2004l\033[0m")
            sys.stdout.flush()
        except Exception:
            pass
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)  # type: ignore[union-attr]
        except Exception:
            pass


def pro_prompt_input(
    *,
    badge: str = "nalu",
    model_hint: str = "",
    cwd_hint: str = "",
    status_hint: str = "Enter send · Alt+Enter/Ctrl+J/\\ newline · /help",
    history: list[str] | None = None,
    completer: list[str] | None = None,
    mode: Any = None,
    on_shift_tab: Any = None,
    placeholder: str = "",
) -> str:
    """The input box: a rounded frame with `❯`, and a status line under it (mode, model, folder, keys).

    mode is the permission mode or a function that returns it; on_shift_tab is called when Shift+Tab is pressed.
    """
    if is_tty() and sys.stdin.isatty() and termios is not None and tty is not None:
        return _read_multiline_tty(
            badge=badge,
            model_hint=model_hint,
            cwd_hint=cwd_hint,
            status_hint=status_hint,
            history=history,
            completer=completer,
            mode=mode,
            on_shift_tab=on_shift_tab,
            placeholder=placeholder,
        )
    first = input(f"{badge} > ")
    if first.endswith("\\"):
        lines = [first[:-1]]
        while True:
            nxt = input("  | ")
            if nxt.endswith("\\"):
                lines.append(nxt[:-1])
            else:
                lines.append(nxt)
                break
        return "\n".join(lines)
    if first.lstrip().startswith('"""') and not first.lstrip()[3:].rstrip().endswith('"""'):
        lines = [first.lstrip()[3:]]
        while True:
            nxt = input("  | ")
            if nxt.rstrip().endswith('"""'):
                lines.append(nxt.rstrip()[:-3])
                break
            lines.append(nxt)
        return "\n".join(lines).strip("\n")
    return first


_ANSI_RE = re.compile(r"\033\[[0-9;]*m")
_KEYWORDS = frozenset(
    "and as assert async await break case catch class const continue def default del do elif else enum except export extends "
    "finally fn for from func function global if impl import in interface is lambda let match mut new nonlocal not or pass pub "
    "raise return self static struct super switch this throw try type use var while with yield then fi done esac echo "
    "True False None true false null undefined SELECT FROM WHERE INSERT UPDATE DELETE JOIN ORDER GROUP BY LIMIT".split()
)
_TOKEN_RE = re.compile(
    r"(?P<note>(?:(?<=\s)|^)#(?!\w*\{).*|(?<!:)//.*|(?:(?<=\s)|^)--\s.*)"
    r"|(?P<text>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)"
    r"|(?P<num>\b\d[\w.]*\b)|(?P<call>\b[A-Za-z_]\w*(?=\())|(?P<word>[A-Za-z_]\w*)"
)


def _wrap(styled: str, room: int, hang: str = "") -> list[str]:
    """Breaks a styled line at spaces, counting only what shows."""
    lines, now, used = [], "", 0
    for piece in re.split(r"(\s+)", styled):
        size = len(_ANSI_RE.sub("", piece))
        if used and used + size > room and not piece.isspace():
            lines.append(now.rstrip())
            now, used = hang, len(hang)
        now += piece
        used += size
    return [*lines, now]


def _light_code(line: str, lang: str, force_color: bool | None) -> str:
    """One line of code with its strings, numbers, comments, calls and keywords picked out."""
    if lang in ("", "text", "txt", "markdown", "md", "output"):
        return tone("text", line, force_color=force_color)
    out, at = [], 0
    for m in _TOKEN_RE.finditer(line):
        kind, word = m.lastgroup, m.group(0)
        name = {"note": "muted", "text": "good", "num": "eye", "call": "ink"}.get(kind or "", "text")
        strong = kind == "call"
        if word in _KEYWORDS:
            name, strong = "ice", False
        out.append(tone("text", line[at:m.start()], force_color=force_color) if m.start() > at else "")
        out.append(tone(name, word, bold_on=strong, force_color=force_color))
        at = m.end()
    return "".join(out) + (tone("text", line[at:], force_color=force_color) if at < len(line) else "")


class ReplyFormatter:
    """Turns a reply into readable terminal lines, one at a time, so it can be shown while it is still arriving."""

    def __init__(self, *, force_color: bool | None = None, bullet: bool = False) -> None:
        self._color = force_color
        self._bullet = bullet  # the first line shown starts with the reply bullet
        self._room = min(term_width() - 4, 92)
        self._lang: str | None = None  # the language of the code block being read, None outside one
        self._pending = ""
        self._blank = True
        self._table: list[list[str]] = []

    def _t(self, name: str, text: str, *, bold_on: bool = False) -> str:
        return tone(name, text, bold_on=bold_on, force_color=self._color)

    def _inline(self, s: str) -> str:
        s = re.sub(r"`([^`\n]+)`", lambda m: self._t("eye", m.group(1)), s)
        return re.sub(r"\*\*([^*\n]+)\*\*", lambda m: self._t("ink", m.group(1), bold_on=True), s)

    def _close(self) -> str:
        self._lang = None
        return "  " + self._t("line", "╰" + "─" * (self._room - 1))

    def _grid(self) -> list[str]:
        """The table read so far, with its columns lined up and long cells wrapped."""
        rows, self._table = self._table, []
        if not rows:
            return []
        many = max(len(r) for r in rows)
        cells = [[self._inline(c) for c in r + [""] * (many - len(r))] for r in rows]
        size = lambda s: len(_ANSI_RE.sub("", s))  # noqa: E731
        wide = [max(3, *(size(r[i]) for r in cells)) for i in range(many)]
        while sum(wide) + 3 * (many - 1) > self._room and max(wide) > 8:
            wide[wide.index(max(wide))] -= 1
        out = []
        for n, r in enumerate(cells):
            parts = [_wrap(c, w) for c, w in zip(r, wide)]
            for k in range(max(map(len, parts))):
                bits = [p[k] if k < len(p) else "" for p in parts]
                if n == 0:
                    bits = [self._t("ink", _ANSI_RE.sub("", b), bold_on=True) if b else b for b in bits]
                out.append("  " + self._t("line", " │ ").join(b + " " * max(0, w - size(b)) for b, w in zip(bits, wide)).rstrip())
            if n == 0:
                out.append("  " + self._t("line", "─┼─".join("─" * w for w in wide)))
        return out

    def line(self, raw: str) -> list[str]:
        row = raw.strip()
        if self._lang is None and row.startswith("|") and row.count("|") > 1:
            cells = [c.strip() for c in sanitize_terminal_text(row).strip("|").split("|")]
            if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                self._table.append(cells)
            return []
        out = self._grid() + self._line(raw)
        if out:
            self._blank = not out[-1]
        if self._bullet and out and out[0].startswith("  ") and out[0].strip():
            self._bullet = False
            out[0] = self._t("ice", BULLET) + " " + out[0][2:]
        return out

    def _line(self, raw: str) -> list[str]:
        clean = sanitize_terminal_text(raw.expandtabs(4))
        stripped = clean.strip()
        if stripped.startswith("```"):
            if self._lang is not None:
                return [self._close()]
            self._lang = stripped[3:].strip().lower()
            title = (self._lang or "code")[: max(4, self._room - 10)]
            return ["  " + self._t("line", "╭─ ") + self._t("muted", title) + self._t("line", " " + "─" * max(1, self._room - len(title) - 4))]
        if self._lang is not None:
            return [f"  {self._t('line', '│')} {_light_code(clean, self._lang, self._color)}"]
        if not stripped:
            return [""]
        lead = clean[: len(clean) - len(clean.lstrip())]
        if re.match(r"^#{1,6}\s+", stripped):
            heading = "  " + self._t("ink", re.sub(r"^#{1,6}\s+", "", stripped).replace("**", ""), bold_on=True)
            return [heading] if self._blank else ["", heading]
        item = re.match(r"^([-*•]|\d{1,3}[.)])\s+(.*)$", stripped)
        if item:
            sign = "•" if item.group(1) in "-*•" else item.group(1)
            mark = lead + self._t("muted", sign) + " "
            return [f"  {ln}" for ln in _wrap(mark + self._inline(item.group(2)), self._room, " " * (len(lead) + len(sign) + 1))]
        if stripped.startswith(">"):
            return [f"  {self._t('line', '▎ ')}{ln}" for ln in _wrap(self._inline(stripped.lstrip("> ")), self._room - 2)]
        if re.match(r"^([-*_])\1{2,}$", stripped):
            return ["  " + self._t("line", "─" * self._room)]
        if stripped.startswith("|"):
            return ["  " + self._inline(clean)]
        return [f"  {ln}" for ln in _wrap(self._inline(clean), self._room)]

    def feed(self, piece: str) -> str:
        """Text that just arrived, in; every line it completes, ready to print, out."""
        *whole, self._pending = (self._pending + piece).split("\n")
        return "".join(ln + "\n" for raw in whole for ln in self.line(raw))

    def finish(self) -> str:
        """Whatever is left once the reply ends, closing a code block that was cut short."""
        left, self._pending = self._pending, ""
        rows = (self.line(left) if left else []) + self._grid()
        if self._lang is not None:
            rows.append(self._close())
        return "".join(ln + "\n" for ln in rows)


_THOUGHT_CTRL_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|"
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
)


def _thoughts_hidden() -> bool:
    return os.environ.get("NALU_HIDE_THOUGHTS", "").strip().lower() not in ("", "0", "false", "no")


class LiveReply:
    """Shows thoughts, active agent banners, and replies live word by word. The orb stops on the first token."""

    def __init__(
        self,
        label: str = "Thinking",
        *,
        force_color: bool | None = None,
        agent: str = "",
        task: str = "",
    ) -> None:
        clean_agent = sanitize_terminal_text(agent).strip()
        clean_task = sanitize_terminal_text(task).strip()
        spin_detail = " · ".join(x for x in (clean_agent, clean_task) if x)
        self._spin = ShootingStarSpinner(label, detail=spin_detail)
        self._fmt = ReplyFormatter(force_color=force_color, bullet=True)
        self._rows = 0  # physical terminal rows of the unfinished preview now on screen
        self.opened = False
        self._agent = clean_agent
        self._task = clean_task
        self._thought_open = False
        self._thought_done = False
        self._thought_agent = ""
        self._thought_at_bol = True
        self._thought_col = 0

    def set_status(self, agent: str, action: str) -> None:
        """Update live spinner detail line (and active thought label) while working."""
        who = sanitize_terminal_text(agent).strip()
        what = sanitize_terminal_text(action).strip()
        if who:
            self._agent = who
        if what:
            self._task = what
        detail = " · ".join(x for x in (who or self._agent, what or self._task) if x)
        if detail:
            self._spin.set_detail(detail)

    def __enter__(self) -> "LiveReply":
        self._spin.__enter__()
        return self

    def step_banner(self, agent: str, task: str, *, tone_name: str = "ice") -> None:
        """Show a real-time attribution banner naming which agent is working on what."""
        who = sanitize_terminal_text(agent).strip()
        what = sanitize_terminal_text(task).strip()
        if not who and not what:
            return
        self._spin.stop()
        if self._thought_open and not self._thought_done:
            self.finish_thought()
        self._thought_open = False
        self._thought_done = False
        if who:
            self._agent = who
        if what:
            self._task = what
        color = self._fmt._color
        room = max(20, min(term_width() - 6, 96))
        desc = f"{who} · {what}" if (who and what) else (who or what)
        if display_width(desc) > room:
            what = truncate_display(what, max(8, room - display_width(who) - 3)) if who else truncate_display(what, room)
        line = (
            "\n  "
            + tone(tone_name, "●", force_color=color)
            + " "
            + tone("ink", who or "nalu", bold_on=True, force_color=color)
            + (tone("muted", f" · {what}", force_color=color) if what else "")
            + "\n"
        )
        sys.stdout.write(line)
        sys.stdout.flush()

    def feed_thought(self, piece: str, *, agent: str = "", task: str = "") -> None:
        """Stream model reasoning/thought tokens live in dimmed style with agent attribution and exact wrapping."""
        if not piece or self.opened or _thoughts_hidden():
            return
        clean = _THOUGHT_CTRL_RE.sub("", str(piece).replace("\r\n", "\n").replace("\r", "\n").expandtabs(4))
        if not clean:
            return
        who = sanitize_terminal_text(agent).strip() or self._agent
        what = sanitize_terminal_text(task).strip() or self._task
        if self._thought_open and not self._thought_done and who and self._thought_agent and who != self._thought_agent:
            self.finish_thought()
            self._thought_open = False
            self._thought_done = False
        if not self._thought_open and not clean.strip():
            return

        color = self._fmt._color
        room = max(16, min(term_width() - 6, 88))
        gutter = "  " + tone("line", "│ ", force_color=color)
        out: list[str] = []

        if not self._thought_open:
            self._spin.stop()
            self._thought_open = True
            self._thought_done = False
            self._thought_agent = who
            self._thought_at_bol = True
            self._thought_col = 0
            label_txt = "thinking"
            if who and what:
                label_txt = f"thinking · {who} — {what}"
            elif who:
                label_txt = f"thinking · {who}"
            label_txt = truncate_display(label_txt, max(12, room))
            out.append(
                "\n  "
                + tone("line", "╭─ ", force_color=color)
                + tone("muted", label_txt, force_color=color)
                + "\n"
            )

        seg: list[str] = []

        def _flush_seg() -> None:
            if seg:
                out.append(tone("muted", "".join(seg), force_color=color))
                seg.clear()

        for ch in clean:
            if ch == "\n":
                _flush_seg()
                if self._thought_at_bol:
                    out.append(gutter + "\n")
                else:
                    out.append("\n")
                self._thought_at_bol = True
                self._thought_col = 0
                continue
            cw = char_width(ch)
            if not self._thought_at_bol and self._thought_col + cw > room:
                _flush_seg()
                out.append("\n")
                self._thought_at_bol = True
                self._thought_col = 0
                if ch == " ":
                    continue
            if self._thought_at_bol:
                out.append(gutter)
                self._thought_at_bol = False
                self._thought_col = 0
            seg.append(ch)
            self._thought_col += cw

        _flush_seg()
        if out:
            sys.stdout.write("".join(out))
            sys.stdout.flush()

    def finish_thought(self) -> None:
        """Close the dimmed live thought stream cleanly before answer streaming or step output."""
        if not self._thought_open or self._thought_done:
            return
        self._thought_done = True
        color = self._fmt._color
        room = max(16, min(term_width() - 6, 88))
        lead = "" if self._thought_at_bol else "\n"
        tail = "  " + tone("line", "╰" + "─" * min(18, room), force_color=color) + "\n"
        self._thought_at_bol = True
        self._thought_col = 0
        sys.stdout.write(lead + tail)
        sys.stdout.flush()

    def _unfinished(self) -> list[str]:
        raw = self._fmt._pending
        if not raw.strip() or raw.lstrip().startswith(("`", "|")):
            return []
        peek = copy.copy(self._fmt)
        peek._table = []
        tw = term_width()
        peek._room = max(16, min(tw - 4, 92))
        if peek._lang is not None:
            raw = raw[: max(8, tw - 6)]  # one row, so it can be taken back
        return peek.line(raw)[-6:]

    @staticmethod
    def _visual_rows(lines: list[str], width: int) -> int:
        tw = max(1, width)
        total = 0
        for ln in lines:
            vis = visible_width(ln)
            total += 1 if vis <= tw else ((vis - 1) // tw) + 1
        return total

    def _draw(self, done: str) -> None:
        animate = anim_enabled()
        back = (f"\033[{self._rows - 1}A" if self._rows > 1 else "") + ("\r\033[J" if self._rows else "")
        tail = self._unfinished() if animate else []
        if not (done or tail or back):
            return
        if not self.opened:
            self.opened = True
            self._spin.stop()
            if self._thought_open and not self._thought_done:
                self.finish_thought()
            done = "\n" + done
        self._rows = self._visual_rows(tail, term_width()) if tail else 0
        body = back + done + "\n".join(tail)
        sys.stdout.write(f"\033[?2026h{body}\033[?2026l" if animate else body)
        sys.stdout.flush()

    def feed(self, piece: str) -> None:
        if not piece:
            return
        self._draw(self._fmt.feed(piece))

    def __exit__(self, *_exc: Any) -> None:
        self._spin.stop()
        if self._thought_open and not self._thought_done:
            self.finish_thought()
        self._draw(self._fmt.finish())


def format_cli_markdown(text: str, *, force_color: bool | None = None, bullet: bool = False) -> str:
    """A whole reply, formatted for reading."""
    fmt = ReplyFormatter(force_color=force_color, bullet=bullet)
    return (fmt.feed(text) + fmt.finish()).rstrip("\n")


def entry(label: str, value: str, *, dot: str = "", size: int = 12) -> str:
    """A labelled line whose text wraps under itself. dot is the colour of a status dot, if it has one."""
    lead = (tone(dot, "●") + " ") if dot else "  "
    col_w = max(size, display_width(label) + 2) if label else size
    room = max(16, min(term_width() - 2, 110) - col_w - 4)
    rows = _wrap(tone("text", sanitize_terminal_text(value)), room)
    return "\n".join(f"  {lead if i == 0 else '  '}{tone('muted', f'{label if i == 0 else str():<{col_w}}')}{ln}" for i, ln in enumerate(rows))


def section(title: str) -> str:
    """A quiet heading for a screen of output."""
    return "\n  " + tone("ink", sanitize_terminal_text(title), bold_on=True)


def progress(share: float, size: int = 18) -> str:
    row = brand.meter(share, size)
    return brand.paint(row) if color_enabled() else "".join(c[0] for c in row)


def render_box(title: str, lines: list[str], *, force_color: bool | None = None) -> str:
    """Render a sleek rounded bordered panel for summaries and audit reports."""
    clean_title = sanitize_terminal_text(title)
    clean_lines = [sanitize_terminal_text(ln) for ln in lines]
    max_inner = 96
    if len(clean_title) > max_inner - 5:
        clean_title = clean_title[: max_inner - 8] + "..."
    content_width = max([len(clean_title) + 4, *(len(ln) + 2 for ln in clean_lines), 44])
    inner = min(content_width, max_inner)
    top = f"╭─ {clean_title} " + "─" * max(1, inner - len(clean_title) - 3) + "╮"
    bot = "╰" + "─" * inner + "╯"
    line = lambda t: tone("line", t, force_color=force_color)  # noqa: E731
    head, tail = top.split(clean_title, 1) if clean_title else (top, "")
    out = [line(head) + tone("ink", clean_title, bold_on=True, force_color=force_color) + line(tail)]
    for ln in clean_lines:
        trimmed = ln if len(ln) <= inner - 2 else ln[: inner - 5] + "..."
        pad = " " * max(0, inner - 2 - len(trimmed))
        out.append(f"{line('│')} {trimmed}{pad} {line('│')}")
    out.append(line(bot))
    return "\n".join(out)
