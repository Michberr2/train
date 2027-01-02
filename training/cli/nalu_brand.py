#!/usr/bin/env python3
"""The Nalu look for the terminal: the n4lu.com logo, the thinking orb, and the colours.

The logo comes from nalu_logo_art.py, baked from the site's own drawing and rendered as crisp flat-ink
quarter blocks (zero background halos or grey edge smudges). Optional soft edge blending is opt-in via soft=True.
Nothing here needs a package.
"""
from __future__ import annotations

import math
import os
import random
import re
import select
import sys
import time

import nalu_logo_art as art

RGB = tuple[int, int, int]
Cell = tuple[str, "RGB | None", "RGB | None"]  # glyph, ink, ground
EMPTY: Cell = (" ", None, None)

_DARK: dict[str, RGB] = {
    "ink": (255, 255, 255), "text": (228, 232, 238), "muted": (140, 149, 164),
    "line": (68, 75, 88), "eye": (255, 184, 77), "ice": (156, 196, 240),
    "blue": (64, 156, 255),
    "good": (110, 208, 150), "bad": (244, 122, 116), "warn": (240, 200, 98),
}
_LIGHT: dict[str, RGB] = {
    "ink": (11, 11, 11), "text": (34, 37, 43), "muted": (104, 110, 121),
    "line": (205, 209, 216), "eye": (176, 98, 0), "ice": (32, 92, 158),
    "blue": (24, 108, 224),
    "good": (20, 122, 66), "bad": (190, 40, 40), "warn": (146, 96, 0),
}

_ground: "tuple[RGB | None, bool] | None" = None  # (exact background if known, is it light)


def _ask_background() -> "RGB | None":
    """Ask the terminal for its background colour. Gives up quietly after a moment, and never eats typed keys."""
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()) or os.environ.get("TERM", "") in ("", "dumb"):
            return None
        import termios
        import tty
        fd = sys.stdin.fileno()
        if os.getpgrp() != os.tcgetpgrp(fd) or select.select([fd], [], [], 0)[0]:
            return None
        saved = termios.tcgetattr(fd)
        reply = b""
        try:
            tty.setcbreak(fd)
            # Every terminal answers the second question, so its answer marks the end even if the first is ignored.
            os.write(sys.stdout.fileno(), b"\x1b]11;?\x1b\\\x1b[c")
            until = time.monotonic() + 0.25
            while not re.search(rb"\x1b\[\?[\d;]*c", reply):
                left = until - time.monotonic()
                if left <= 0 or not select.select([fd], [], [], left)[0]:
                    break
                reply += os.read(fd, 256)
        finally:
            termios.tcsetattr(fd, termios.TCSAFLUSH if not reply else termios.TCSADRAIN, saved)
        found = re.search(rb"\]11;rgba?:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)", reply)
        if not found:
            return None
        r, g, b = (round(int(v, 16) * 255 / (16 ** len(v) - 1)) for v in found.groups())
        return (r, g, b)
    except Exception:
        return None


def ground() -> "tuple[RGB | None, bool]":
    global _ground
    if _ground is None:
        chosen = os.environ.get("NALU_THEME", "").lower()
        exact = _ask_background()
        if chosen in ("light", "dark"):
            light = chosen == "light"
        elif exact:
            light = exact[0] * 0.299 + exact[1] * 0.587 + exact[2] * 0.114 > 140
        else:
            light = os.environ.get("COLORFGBG", "").rsplit(";", 1)[-1] in ("7", "15")
        _ground = (exact, light)
    return _ground


def colour(name: str) -> RGB:
    return (_LIGHT if ground()[1] else _DARK)[name]


def _true_colour() -> bool:
    return os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit")


def sgr(c: RGB, *, back: bool = False) -> str:
    """The colour code for this terminal: exact where it can show it, the nearest of 256 where it cannot."""
    lead = 48 if back else 38
    if _true_colour():
        return f"{lead};2;{c[0]};{c[1]};{c[2]}"
    if max(c) - min(c) < 14:
        level = round((sum(c) / 3 - 8) / 10)
        code = 16 if level < 0 else 231 if level > 23 else 232 + level
    else:
        r, g, b = (0 if v < 48 else 1 if v < 115 else (v - 35) // 40 for v in c)
        code = 16 + 36 * r + 6 * g + b
    return f"{lead};5;{code}"


def mix(a: RGB, b: RGB, k: float) -> RGB:
    k = min(1.0, max(0.0, k))
    return (round(a[0] + (b[0] - a[0]) * k), round(a[1] + (b[1] - a[1]) * k), round(a[2] + (b[2] - a[2]) * k))


# Quarter blocks by which corners are filled: 1 top left, 2 top right, 4 bottom left, 8 bottom right.
_BLOCKS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"


def _fit(quarters: "list[float]") -> "tuple[int, float, float]":
    """The split of four samples into two even groups that loses least: (corners in ink, ink level, ground level)."""
    best = (0, 0.0, 0.0)
    best_loss = 9.0
    for corners in range(16):
        on = [q for i, q in enumerate(quarters) if corners >> i & 1]
        off = [q for i, q in enumerate(quarters) if not corners >> i & 1]
        a = sum(on) / len(on) if on else 0.0
        b = sum(off) / len(off) if off else 0.0
        if on and off and a < b:
            continue
        loss = sum((q - a) ** 2 for q in on) + sum((q - b) ** 2 for q in off)
        if loss < best_loss - 1e-6:
            best_loss, best = loss, (corners, a, b)
    return best


def _fitted(grid: "tuple[str, ...]") -> "list[list[tuple[int, float, float, int]]]":
    rows = []
    for y in range(0, len(grid), 2):
        row = []
        for x in range(0, len(grid[0]), 2):
            q = [int(grid[y + dy][x + dx], 16) / 15 for dy in (0, 1) for dx in (0, 1)]
            corners, a, b = _fit(q)
            hard = sum(1 << i for i, v in enumerate(q) if v >= 0.5)
            row.append((corners, a, b, hard))
        rows.append(row)
    return rows


_cache: "dict[int, list[list[tuple[int, float, float, int]]]]" = {}


def cells(
    grid: "tuple[str, ...]",
    ink: "RGB | None" = None,
    shine: "float | None" = None,
    *,
    soft: bool = False,
) -> "list[list[Cell]]":
    """Turn a baked drawing into crisp quarter-block cells in pure flat ink (opt-in soft blending via soft=True)."""
    fitted = _cache.setdefault(id(grid), _fitted(grid))
    back = ground()[0] if (soft and _true_colour()) else None
    flat, glint = ink or colour("ink"), colour("ice")
    out: "list[list[Cell]]" = []
    for y, row in enumerate(fitted):
        line: "list[Cell]" = []
        for x, (corners, a, b, hard) in enumerate(row):
            tone = flat
            if shine is not None:
                near = 1 - abs((x + (len(fitted) - y) * 0.9) / len(row) - shine) * 9
                if near > 0:
                    tone = mix(tone, glint, near)
            if back is None:
                line.append((_BLOCKS[hard], tone, None) if hard else EMPTY)
            elif corners == 0 and b < 0.04 or corners and a < 0.04:
                line.append(EMPTY)
            elif corners == 0:
                line.append(("█", mix(back, tone, b), None))
            else:
                line.append((_BLOCKS[corners], mix(back, tone, a), None if b < 0.04 else mix(back, tone, b)))
        out.append(line)
    return out


def paint(row: "list[Cell]") -> str:
    """One row of cells as text, changing colour only where it has to."""
    out, now = [], (None, None)
    while row and row[-1] == EMPTY:
        row = row[:-1]
    for glyph, fg, bg in row:
        if glyph == " " and bg is None:
            want = (now[0], None)
        else:
            want = (fg, bg)
        if want != now:
            codes = ["0"] if want[1] is None and now[1] is not None else []
            if want[0] and (want[0] != now[0] or codes):
                codes.append(sgr(want[0]))
            if want[1] and want[1] != now[1]:
                codes.append(sgr(want[1], back=True))
            if codes:
                out.append(f"\033[{';'.join(codes)}m")
            now = want
        out.append(glyph)
    return "".join(out) + ("\033[0m" if now != (None, None) else "")


def plain(grid: "tuple[str, ...]") -> "list[str]":
    return ["".join(_BLOCKS[c[3]] for c in row).rstrip() for row in _fitted(grid)]


def width(grid: "tuple[str, ...]") -> int:
    return len(grid[0]) // 2


_DOTS = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))
Dot = tuple[float, float, float]  # across, down, and how lit it is


def scatter(points: "list[Dot]", cols: int, rows: int, under: "list[list[Cell]] | None" = None) -> "list[list[Cell]]":
    """Points as braille, 2x4 to a cell, each cell as bright as its points on average. Drawn over the cells given."""
    back = ground()[0] or ((255, 255, 255) if ground()[1] else (16, 17, 20))
    ink, ice = colour("ink"), colour("ice")
    bits: "dict[tuple[int, int], tuple[int, float]]" = {}
    for x, y, lit in points:
        px, py = int(x), int(y)
        if lit >= 0 and 0 <= px < cols * 2 and 0 <= py < rows * 4 and x >= 0 and y >= 0:
            at = (py >> 2, px >> 1)
            had = bits.get(at, (0, 0.0))
            n = bin(had[0]).count("1")
            bits[at] = (had[0] | _DOTS[py & 3][px & 1], (had[1] * n + lit) / (n + 1))
    out = [list(r) for r in under] if under else [[EMPTY] * cols for _ in range(rows)]
    for (r, c), (dots, lit) in bits.items():
        if out[r][c] == EMPTY:
            tone = mix(ice, ink, (lit - 0.5) * 2) if lit > 0.5 else mix(mix(back, ice, 0.25), ice, lit * 2)
            out[r][c] = (chr(0x2800 + dots), tone, None)
    return out


def orb(count: int, turn: float, cx: float, cy: float, radius: float, stir: float = 0.16) -> "list[Dot]":
    """A turning ball of points, lit from the upper left. The far side is hidden (negative light).

    A slow wave runs through it, so it looks alive and not just spun.
    """
    out = []
    for i in range(count):
        v = 1 - 2 * (i + 0.5) / count
        flat = math.sqrt(1 - v * v)
        a = i * 2.399963 + turn
        r = radius * (1 - stir / 2 + stir / 2 * math.sin(3 * v + 2 * a - turn * 3.1))
        x, y, z = flat * math.cos(a), v, flat * math.sin(a)
        y, z = y * 0.94 - z * 0.34, y * 0.34 + z * 0.94
        light = 0.12 + 0.88 * max(0.0, -0.48 * x - 0.62 * y + 0.62 * z)
        out.append((cx + x * r, cy + y * r, light if z > 0 else -1.0))
    return out


def _key_waiting() -> bool:
    try:
        return bool(select.select([sys.stdin], [], [], 0)[0])
    except Exception:
        return False


def arrive(grid: "tuple[str, ...]", indent: int = 2) -> None:
    """The opening, about a second and a half: an orb turns, comes apart, and its points settle into the logo.

    Any key skips to the end, and the key is kept for the prompt.
    """
    cols, rows = width(grid), len(grid) // 2
    final = cells(grid)
    solid = _fitted(grid)
    pad = " " * indent
    rng = random.Random(7)
    seats = [(c * 2 + dx, r * 4 + dy, r, c) for r in range(rows) for c in range(cols) if solid[r][c][3]
             for dy in range(4) for dx in range(2) if solid[r][c][3] >> (dx + 2 * (dy > 1)) & 1 and (dx + dy) % 2 == 0]
    rng.shuffle(seats)
    seats = seats[:1100]
    # Points land from left to right, so the logo is read as it is written.
    late = [0.34 * s[0] / (cols * 2) + 0.12 * rng.random() for s in seats]
    due: "dict[tuple[int, int], float]" = {}
    for (_, _, r, c), wait in zip(seats, late):
        due[(r, c)] = max(due.get((r, c), 0.0), wait + 0.5)
    out = sys.stdout
    saved = fd = None
    try:
        import termios
        import tty
        fd = sys.stdin.fileno()
        saved = termios.tcgetattr(fd)
        tty.setcbreak(fd, termios.TCSADRAIN)
        # Clear ECHO so a keypress skipping the intro does not print stray characters on the banner.
        cfg = termios.tcgetattr(fd)
        cfg[3] &= ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSADRAIN, cfg)
    except Exception:
        saved = None

    def show(frame: "list[list[Cell]]") -> None:
        # The 2026 marks ask the terminal to swap the whole frame in at once.
        out.write("\033[?2026h\033[0m" + "".join(f"\r\033[2K{pad}{paint(row)}\033[0m\n" for row in frame) + f"\033[{rows}A\033[?2026l")
        out.flush()

    try:
        out.write("\033[?25l" + "\n" * rows + f"\033[{rows}A")
        start = time.monotonic()
        spin, fly, gleam = 0.55, 0.8, 0.45
        while True:
            t = time.monotonic() - start
            if t > spin + fly + gleam or (saved is not None and _key_waiting()):
                break
            if t < spin + fly:
                k = max(0.0, (t - spin) / fly)
                grow = 1 - (1 - min(1.0, t / 0.4)) ** 3
                ball = orb(len(seats), 1.2 + t * 2.6, cols, rows * 2, (rows * 2 - 1) * grow)
                points = []
                for i, ((sx, sy, _, _), (bx, by, lit), wait) in enumerate(zip(seats, ball, late)):
                    p = min(1.0, max(0.0, (k - wait) / 0.5))
                    p = p * p * (3 - 2 * p)
                    swing = math.sin(p * math.pi) * rows * 1.1
                    side = (i % 11) / 10 - 0.5
                    points.append((bx + (sx - bx) * p + swing * side, by + (sy - by) * p - swing * (0.3 + side), lit + (1 - lit) * min(1.0, p * 1.6)))
                landed = [[final[r][c] if k >= due.get((r, c), 0.96) else EMPTY for c in range(cols)] for r in range(rows)] if k else None
                show(scatter(points, cols, rows, landed))
            else:
                show(cells(grid, shine=-0.15 + 1.6 * (t - spin - fly) / gleam))
            time.sleep(max(0.0, 1 / 30 - (time.monotonic() - start - t)))
    finally:
        # Snap cleanly to crisp solid-ink logo with full SGR reset and line-clear so zero orb dots remain.
        out.write(
            "\033[?2026h\033[0m"
            + "".join(f"\r\033[2K{pad}{paint(row)}\033[0m\n" for row in final)
            + "\033[J\r\033[?25h\033[?2026l"
        )
        out.flush()
        if saved is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def shimmer(text: str, t: float) -> str:
    """Words with a soft light passing through them."""
    low, high = colour("muted"), colour("ink")
    centre = (t * 14) % (len(text) + 14) - 5
    return paint([(ch, mix(low, high, 1 - abs(i - centre) / 4), None) for i, ch in enumerate(text)])


def meter(share: float, size: int = 18) -> "list[Cell]":
    """A thin progress line."""
    share = min(1.0, max(0.0, share))
    full = share * size
    done = int(full)
    row: "list[Cell]" = [("━", colour("eye"), None)] * done
    if done < size:
        row.append(("╸" if full - done >= 0.5 or share > 0 and not done else "━", colour("eye") if full - done >= 0.5 or share > 0 and not done else colour("line"), None))
        row += [("━", colour("line"), None)] * (size - done - 1)
    return row
