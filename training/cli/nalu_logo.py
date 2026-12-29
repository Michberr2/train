#!/usr/bin/env python3
"""Nalu CLI interface pieces: the n4lu.com logo, the thinking orb, the prompt, replies and panels.

Zero external dependencies. Respects NO_COLOR, NALU_NO_ANIM, NALU_THEME (light or dark) and non-TTY piping.
"""
from __future__ import annotations

import copy
import os
import re
import select
import shutil
import sys
import threading
import time
from typing import Any, Callable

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


def is_tty() -> bool:
    return bool(sys.stdout.isatty() and not os.environ.get("NO_COLOR"))


def anim_enabled() -> bool:
    return bool(is_tty() and not os.environ.get("NALU_NO_ANIM"))


def term_width(default: int = 92) -> int:
    try:
        return max(40, shutil.get_terminal_size(fallback=(default, 24)).columns)
    except Exception:
        return default


def _ansi(code: str, text: str, *, force_color: bool | None = None) -> str:
    use_color = is_tty() if force_color is None else force_color
    return f"\033[{code}m{text}\033[0m" if use_color else text


def rgb(r: int, g: int, b: int, text: str, *, bold_on: bool = False, force_color: bool | None = None) -> str:
    prefix = f"1;38;2;{r};{g};{b}" if bold_on else f"38;2;{r};{g};{b}"
    return _ansi(prefix, text, force_color=force_color)


def tone(name: str, text: str, *, bold_on: bool = False, force_color: bool | None = None) -> str:
    """Text in one of the brand colours, which follow the terminal's light or dark background."""
    use_color = is_tty() if force_color is None else force_color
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


TAGLINE = "Your guard wolf. Not their cash cow."


BULLET = "⏺"  # starts a reply and each step of a job
ELBOW = "⎿"  # the outcome of the step above it
MODE_SIGN = {"ask": "?", "edits": "⏵⏵", "plan": "⏸", "full": "⏵⏵⏵"}
MODE_TONE = {"ask": "muted", "edits": "good", "plan": "eye", "full": "warn"}


def panel(title: str, rows: list[str], *, width: int | None = None, force_color: bool | None = None) -> str:
    """A rounded box around lines that may already be coloured. Lines that are too long are cut, never wrapped."""
    room = max(24, min((term_width() if width is None else width) - 3, 110))
    title = sanitize_terminal_text(title)[: room - 6]
    seen = [_ANSI_RE.sub("", r) for r in rows]
    inner = min(room - 2, max([len(title) + 3, *(len(r) + 2 for r in seen), 40]))
    line = lambda t: tone("line", t, force_color=force_color)  # noqa: E731
    out = [line("╭─ ") + tone("ink", title, bold_on=True, force_color=force_color) + line(" " + "─" * max(0, inner - len(title) - 3) + "╮")]
    for styled, text in zip(rows, seen):
        if len(text) > inner - 2:
            styled = text = text[: inner - 3] + "…"
        out.append(f"{line('│')} {styled}{' ' * (inner - 2 - len(text))} {line('│')}")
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
    version: str = "3.0.0-local",
    subtitle: str = TAGLINE,
    compact: bool = False,
    width: int | None = None,
    force_color: bool | None = None,
    info: list[str] | None = None,
) -> str:
    """The n4lu.com logo, flat and in one colour, with the version and any status lines under it."""
    w = term_width() if width is None else width
    grid = _pick_logo(w, compact)
    use_color = is_tty() if force_color is None else force_color
    rows = [brand.paint(r) for r in brand.cells(grid)] if use_color else brand.plain(grid)
    return "\n".join(["", *(f"  {r}" for r in rows), _below_logo(version, subtitle, info, w, force_color)])


def play_shooting_star_intro(
    *,
    version: str = "3.0.0-local",
    subtitle: str = TAGLINE,
    compact: bool = False,
    info: list[str] | None = None,
) -> None:
    """The opening: an orb of light comes apart and settles into the logo. Any key skips it."""
    grid = _pick_logo(term_width(), compact)
    if compact or not anim_enabled() or shutil.get_terminal_size().lines < len(grid) // 2 + 3:
        print(render_nalu_logo(version=version, subtitle=subtitle, compact=compact, info=info))
        return
    brand.ground()
    print("")
    brand.arrive(grid)
    print(_below_logo(version, subtitle, info, term_width(), None))


class ShootingStarSpinner:
    """The thinking orb: it turns beside what Nalu is doing and how long it has taken, then clears itself."""

    _ROWS = 4

    def __init__(self, label: str = "Nalu thinking") -> None:
        clean = sanitize_terminal_text(label)
        found = re.match(r"^(?:Nalu )?(.*?)\s*(?:\((.*)\))?$", clean)
        head, detail = (found.group(1), found.group(2)) if found else (clean, None)
        self.label = (head[:1].upper() + head[1:]) or "Thinking"
        self.detail = (detail or "").replace("@cpu", " on this computer")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0 = 0.0
        self._tall = False
        self._cursor_hidden = False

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
        clock = f"{el:.0f}s" if el < 60 else f"{int(el) // 60}m {int(el) % 60:02d}s"
        if not self._tall:
            return f"\r\033[2K  {brand.shimmer(self.label[: term_width() - 12], el)}  {slate(clock)}"
        n = self._ROWS
        grow = 1 - (1 - min(1.0, el / 0.35)) ** 3
        ball = brand.scatter(brand.orb(170, el * 1.5, n * 2, n * 2, (n * 2 - 0.6) * grow, 0.2), n * 2, n)
        note = " · ".join(x for x in (self.detail, clock) if x)[: max(8, term_width() - 16)]
        side = {1: brand.shimmer(self.label[: max(8, term_width() - 16)], el), 2: slate(note)}
        rows = (f"\r\033[2K  {brand.paint(r)}" + (f"\r\033[{n * 2 + 5}C{side[i]}" if i in side else "") for i, r in enumerate(ball))
        return "\033[?2026h" + "\n".join(rows) + f"\r\033[{n - 1}A\033[?2026l"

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
                sys.stdout.write((("\033[1A" if self._tall else "") + "\r\033[J" if had_thread else "") + "\033[?25h")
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
    """Read a single UTF-8 char or ANSI/CSI/bracketed-paste escape sequence from raw TTY fd."""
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
    seq = "\x1b" + nxt
    if nxt in ("[", "O"):
        for _ in range(16):
            if not select.select([fd], [], [], 0.02)[0]:
                break
            c = os.read(fd, 1).decode("latin-1")
            seq += c
            if ("@" <= c <= "~") and c not in ("[", ";"):
                break
    return seq


def _visual_layout(lines: list[str], cur_row: int, cur_col: int, width: int) -> tuple[int, int, int]:
    """Return (total_input_visual_rows, cursor_visual_row_from_input_top, cursor_visual_col)."""
    wrap_w = max(16, width)
    total = 0
    c_vrow = 0
    c_vcol = 3
    for i, ln in enumerate(lines):
        full_len = 3 + len(ln)
        rows_for_ln = max(1, (full_len // wrap_w) + 1) if (full_len > 0 and full_len % wrap_w == 0) else max(1, (full_len + wrap_w - 1) // wrap_w)
        if i == cur_row:
            pos = 3 + cur_col
            c_vrow = total + (pos // wrap_w)
            c_vcol = pos % wrap_w
        total += rows_for_ln
    return total, c_vrow, c_vcol


def _box_layout(lines: list[str], cur_row: int, cur_col: int, room: int) -> tuple[list[tuple[bool, str]], int, int]:
    """The rows of the input box: (starts a typed line, its text), and the row and column the cursor is on."""
    room = max(8, room)
    rows: list[tuple[bool, str]] = []
    c_vrow = c_vcol = 0
    for i, ln in enumerate(lines):
        shown = sanitize_terminal_text(ln)
        if i == cur_row:
            c_vrow, c_vcol = len(rows) + cur_col // room, cur_col % room
        rows += [(k == 0, shown[k * room:(k + 1) * room]) for k in range(len(shown) // room + 1)]
    return rows, c_vrow, c_vcol


def mode_badge(mode: str, *, force_color: bool | None = None) -> str:
    """The permission mode as the status line shows it."""
    words = {"ask": "ask first", "edits": "accept edits", "plan": "plan only", "full": "full access"}.get(mode, mode)
    return tone(MODE_TONE.get(mode, "muted"), f"{MODE_SIGN.get(mode, '')} {words}".strip(), force_color=force_color)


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
    """Interactive framed multi-line terminal prompt with Shift/Alt+Enter, Ctrl+J, `\\`, `\"\"\"`, and bracketed paste."""
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)  # type: ignore[union-attr]
    st = _MultilineEditorState(history=history, completer=completer)
    prev_cursor_row = 0

    def _render(*, final: bool = False) -> None:
        nonlocal prev_cursor_row
        tw = term_width()
        w = max(24, min(tw - 1, 112))
        room = w - 6  # "│ ❯ " before the text and " │" after it
        edge = lambda t: tone("line", t)  # noqa: E731
        buf: list[str] = ["\033[?2026h"]
        if prev_cursor_row > 0:
            buf.append(f"\033[{prev_cursor_row}A")
        buf.append("\r\033[J")
        if final:
            # What was sent stays in the scrollback as a plain line, the box goes.
            for idx, ln in enumerate(st.lines):
                buf.append((f"{tone('blue', '❯', bold_on=True)} " if idx == 0 else "  ") + tone("text", sanitize_terminal_text(ln)) + "\r\n")
            buf.append("\033[?2026l")
            sys.stdout.write("".join(buf))
            sys.stdout.flush()
            prev_cursor_row = 0
            return

        rows, c_vrow, c_vcol = _box_layout(st.lines, st.row, st.col, room)
        buf.append(edge("╭" + "─" * (w - 2) + "╮") + "\r\n")
        empty = not st.text() and bool(placeholder)
        for idx, (_, chunk) in enumerate(rows):
            lead = f"{tone('blue', '❯', bold_on=True)} " if idx == 0 else "  "
            body = tone("muted", placeholder[:room]) + " " * max(0, room - len(placeholder)) if empty else chunk + " " * (room - len(chunk))
            buf.append(f"{edge('│')} {lead}{body} {edge('│')}\r\n")
        buf.append(edge("╰" + "─" * (w - 2) + "╯"))

        now = (mode() if callable(mode) else mode) or ""
        meta_parts = [p for p in (badge, model_hint, cwd_hint) if p]
        meta_left = sanitize_terminal_text(" · ".join(meta_parts))
        right_hint = (
            f"{len(st.lines)} lines · Enter send · Ctrl+J/Alt+Enter newline"
            if len(st.lines) > 1
            else sanitize_terminal_text(status_hint)
        )
        sign = f"{MODE_SIGN.get(now, '')} {now}".strip() if now else ""
        words = {"ask": "ask first", "edits": "accept edits", "plan": "plan only", "full": "full access"}.get(now, now)
        used = (len(f"{MODE_SIGN.get(now, '')} {words}".strip()) + 3) if now else 0
        meta_left = meta_left[: max(10, w - 4 - used)]
        if used + len(meta_left) + len(right_hint) + 4 > w:
            right_hint = ""
        gap = max(2, w - used - len(meta_left) - len(right_hint) - 2) if right_hint else 0
        footer = (
            "  "
            + (mode_badge(now) + slate(" · ") if sign else "")
            + slate(meta_left)
            + ((" " * (gap - 1)) + slate(right_hint) if right_hint else "")
        )
        buf.append("\r\n" + footer)

        footer_row_idx = len(rows) + 2
        target_row_idx = 1 + c_vrow
        buf.append(f"\033[{footer_row_idx - target_row_idx}A\r\033[{4 + c_vcol}C\033[?2026l")
        sys.stdout.write("".join(buf))
        sys.stdout.flush()
        prev_cursor_row = target_row_idx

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
            key = _read_tty_key(fd)
            if not key:
                raise EOFError()

            if key == "\x1b[200~":
                st.in_paste = True
                continue
            if key == "\x1b[201~":
                st.in_paste = False
                _render(final=False)
                continue

            if st.in_paste:
                if key in ("\r", "\n"):
                    st.insert_newline()
                elif key == "\t":
                    st.insert_text("  ")
                elif ord(key[0]) >= 32 or len(key) > 1:
                    st.insert_text(key)
                continue

            if key == "\x03":
                if st.text():
                    st.clear_all()
                    _render(final=False)
                    continue
                _render(final=True)
                raise KeyboardInterrupt()
            if key == "\x04":
                if not st.text():
                    _render(final=True)
                    raise EOFError()
                st.delete_forward()
            elif key == "\r":
                submitted, final_text = st.handle_enter()
                if submitted:
                    _render(final=True)
                    return final_text
            elif key in ("\n", "\x1b\r", "\x1b[13;2u", "\x1b[27;2;13~"):
                st.insert_newline()
            elif key in ("\x7f", "\x08"):
                st.backspace()
            elif key == "\x1b[3~":
                st.delete_forward()
            elif key in ("\x1b[D", "\x1bOD"):
                st.move_left()
            elif key in ("\x1b[C", "\x1bOC"):
                st.move_right()
            elif key in ("\x1b[A", "\x1bOA"):
                st.move_up()
            elif key in ("\x1b[B", "\x1bOB"):
                st.move_down()
            elif key in ("\x01", "\x1b[H", "\x1bOH", "\x1b[1~"):
                st.move_home()
            elif key in ("\x05", "\x1b[F", "\x1bOF", "\x1b[4~"):
                st.move_end()
            elif key == "\x0b":
                st.kill_to_end()
            elif key == "\x15":
                st.kill_to_start()
            elif key == "\x17":
                st.kill_prev_word()
            elif key == "\t":
                st.handle_tab()
            elif key == "\x1b[Z":
                if on_shift_tab is not None:
                    on_shift_tab()
            elif not key.startswith("\x1b") and ord(key[0]) >= 32:
                st.insert_text(key)

            _render(final=False)
    finally:
        try:
            sys.stdout.write("\033[?2004l")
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


class LiveReply:
    """Shows a reply word by word. The orb turns until the first word, and each line gets its final look as it completes."""

    def __init__(self, label: str = "Thinking") -> None:
        self._spin = ShootingStarSpinner(label)
        self._fmt = ReplyFormatter(bullet=True)
        self._rows = 0  # rows of the unfinished line now on screen
        self.opened = False

    def __enter__(self) -> "LiveReply":
        self._spin.__enter__()
        return self

    def _unfinished(self) -> list[str]:
        raw = self._fmt._pending
        if not raw.strip() or raw.lstrip().startswith(("`", "|")):
            return []
        peek = copy.copy(self._fmt)
        peek._table = []
        if peek._lang is not None:
            raw = raw[: max(8, term_width() - 6)]  # one row, so it can be taken back
        return peek.line(raw)[-6:]

    def _draw(self, done: str) -> None:
        back = (f"\033[{self._rows - 1}A" if self._rows > 1 else "") + ("\r\033[J" if self._rows else "")
        tail = self._unfinished() if is_tty() else []
        if not (done or tail or back):
            return
        if not self.opened:
            self.opened = True
            self._spin.stop()
            done = "\n" + done
        self._rows = len(tail)
        body = back + done + "\n".join(tail)
        sys.stdout.write(f"\033[?2026h{body}\033[?2026l" if is_tty() else body)
        sys.stdout.flush()

    def feed(self, piece: str) -> None:
        self._draw(self._fmt.feed(piece))

    def __exit__(self, *_exc: Any) -> None:
        self._spin.stop()
        self._draw(self._fmt.finish())


def format_cli_markdown(text: str, *, force_color: bool | None = None, bullet: bool = False) -> str:
    """A whole reply, formatted for reading."""
    fmt = ReplyFormatter(force_color=force_color, bullet=bullet)
    return (fmt.feed(text) + fmt.finish()).rstrip("\n")


def entry(label: str, value: str, *, dot: str = "", size: int = 12) -> str:
    """A labelled line whose text wraps under itself. dot is the colour of a status dot, if it has one."""
    lead = (tone(dot, "●") + " ") if dot else "  "
    room = max(16, min(term_width() - 2, 110) - size - 4)
    rows = _wrap(tone("text", sanitize_terminal_text(value)), room)
    return "\n".join(f"  {lead if i == 0 else '  '}{tone('muted', f'{label if i == 0 else str():<{size}}')}{ln}" for i, ln in enumerate(rows))


def section(title: str) -> str:
    """A quiet heading for a screen of output."""
    return "\n  " + tone("ink", sanitize_terminal_text(title), bold_on=True)


def progress(share: float, size: int = 18) -> str:
    row = brand.meter(share, size)
    return brand.paint(row) if is_tty() else "".join(c[0] for c in row)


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
