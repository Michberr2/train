#!/usr/bin/env python3
"""Nalu Hunt — Endless Dinosaur-Style Frontier-Logo-Eating Runner for Nalu CLI.

Nalu runs left-to-right across the terminal forever, jumping and dashing to chomp
rival frontier model logos (OpenAI, Claude, Gemini, Grok, Meta, DeepSeek, Mistral)
while vaulting over Paywall / Rate-Limit hurdles. Eating logos builds combos and
regenerates hearts/shields so skilled runs can keep going forever.

Zero external dependencies. Supports truecolor, 256-color, NO_COLOR, light/dark
terminals (via nalu_brand), and deterministic headless simulation for tests.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import random
import select
import shutil
import sys
import time
from typing import Any

try:
    import termios
    import tty
except Exception:
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]

import nalu_brand as brand

RGB = tuple[int, int, int]

SCORE_FILE = Path.home() / ".nalu" / "hunt_scores.json"

# Rival frontier model logos to hunt and eat
FRONTIER_LOGOS: tuple[dict[str, Any], ...] = (
    {"id": "openai", "tag": "OAI", "glyph": "✺", "badge": "✺OAI", "points": 100, "rgb": (62, 206, 152)},
    {"id": "claude", "tag": "CLD", "glyph": "✳", "badge": "✳CLD", "points": 120, "rgb": (236, 146, 98)},
    {"id": "gemini", "tag": "GEM", "glyph": "✦", "badge": "✦GEM", "points": 120, "rgb": (118, 162, 255)},
    {"id": "grok", "tag": "GRK", "glyph": "⊘", "badge": "⊘GRK", "points": 110, "rgb": (222, 228, 236)},
    {"id": "meta", "tag": "MTA", "glyph": "∞", "badge": "∞MTA", "points": 100, "rgb": (82, 168, 248)},
    {"id": "deepseek", "tag": "DSK", "glyph": "◈", "badge": "◈DSK", "points": 130, "rgb": (86, 214, 232)},
    {"id": "mistral", "tag": "MST", "glyph": "▤", "badge": "▤MST", "points": 110, "rgb": (248, 198, 78)},
)

# Dino-style hurdles (paywalls & caps to leap over or smash through with a shield)
OBSTACLE_KINDS: tuple[dict[str, Any], ...] = (
    {"id": "paywall", "label": "PAYWALL", "art": ("▓▓", "▓▓"), "w": 2, "h": 2},
    {"id": "limit", "label": "LIMIT", "art": ("▲▲", "██"), "w": 2, "h": 2},
    {"id": "cap", "label": "CAP", "art": ("▄▄▄",), "w": 3, "h": 1},
)

# Nalu wolf sprites facing RIGHT (3 rows tall, width 9)
_WOLF_RUN_A: tuple[str, str, str] = (
    "    /\\_/\\",
    "~==( o.o>",
    "   /|  |\\",
)
_WOLF_RUN_B: tuple[str, str, str] = (
    "    /\\_/\\",
    "≈==( o.o>",
    "   \\|  |/",
)
_WOLF_CHOMP: tuple[str, str, str] = (
    "    /\\_/\\",
    "~==( ^.o»",
    "   /|  |\\",
)
_WOLF_JUMP: tuple[str, str, str] = (
    "    /\\_/\\",
    "~==( ^.^>",
    "  _/    \\_",
)
_WOLF_DUCK: tuple[str, str, str] = (
    "         ",
    "~==/\\_/\\>",
    "  /____\\ ",
)
WOLF_WIDTH = 9
WOLF_HEIGHT = 3


def _paint(text: str, color: RGB | None, *, bold: bool = False, use_color: bool = True) -> str:
    if not use_color or color is None:
        return text
    prefix = "1;" if bold else ""
    return f"\033[{prefix}{brand.sgr(color)}m{text}\033[0m"


def _adapt_color(c: RGB, is_light: bool) -> RGB:
    """Darken bright pastel accents on light terminals so every logo stays razor-readable."""
    if not is_light:
        return c
    return (max(18, int(c[0] * 0.62)), max(18, int(c[1] * 0.62)), max(18, int(c[2] * 0.62)))


def load_saved_scores(path: Path = SCORE_FILE) -> dict[str, Any]:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "bestScore": int(data.get("bestScore", 0)),
                    "bestEaten": int(data.get("bestEaten", 0)),
                    "lifetimeEaten": int(data.get("lifetimeEaten", 0)),
                    "byModel": dict(data.get("byModel") or {}),
                }
    except Exception:
        pass
    return {"bestScore": 0, "bestEaten": 0, "lifetimeEaten": 0, "byModel": {}}


def save_scores(stats: dict[str, Any], path: Path = SCORE_FILE) -> None:
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (json.dumps(stats, indent=2) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except Exception:
        pass


@dataclass
class LogoTarget:
    x: float
    y: float  # elevation above ground (0.0 = ground, up to ~6.0 = high jump arc)
    spec: dict[str, Any]
    bob_phase: float = 0.0
    eaten: bool = False

    @property
    def width(self) -> int:
        return len(self.spec["badge"])


@dataclass
class Obstacle:
    x: float
    spec: dict[str, Any]
    smashed: bool = False

    @property
    def width(self) -> int:
        return int(self.spec["w"])

    @property
    def height(self) -> int:
        return int(self.spec["h"])


@dataclass
class Popup:
    x: float
    y: float
    text: str
    color: RGB
    ttl: int = 16


@dataclass
class Cloud:
    x: float
    y: int
    art: str


@dataclass
class NaluHuntGame:
    """Deterministic, zero-IO game state engine for Nalu Hunt."""

    width: int = 84
    height: int = 16
    endless_zen: bool = False
    base_speed: float = 1.0
    seed: int | None = None
    best_score: int = 0

    # Runtime state
    rng: random.Random = field(init=False)
    nalu_x: int = 8
    nalu_y: float = 0.0  # elevation above ground (0 = standing on ground)
    nalu_vy: float = 0.0
    jumps_left: int = 2
    duck_ticks: int = 0
    chomp_ticks: int = 0
    invuln_ticks: int = 0
    hearts: int = 3
    max_hearts: int = 5
    shield: bool = True
    shield_progress: int = 0  # every 8 logos eaten grants shield or +1 heart!

    tick: int = 0
    distance: float = 0.0
    score: int = 0
    combo: int = 0
    max_combo: int = 0
    eaten_total: int = 0
    eaten_by_id: dict[str, int] = field(default_factory=dict)
    paused: bool = False
    game_over: bool = False

    logos: list[LogoTarget] = field(default_factory=list)
    obstacles: list[Obstacle] = field(default_factory=list)
    popups: list[Popup] = field(default_factory=list)
    clouds: list[Cloud] = field(default_factory=list)
    next_logo_in: float = 10.0
    next_obstacle_in: float = 34.0
    ground_scroll: float = 0.0

    def __post_init__(self) -> None:
        self.width = max(56, min(124, int(self.width)))
        self.height = max(13, min(24, int(self.height)))
        self.base_speed = max(0.6, min(2.2, float(self.base_speed)))
        self.rng = random.Random(self.seed)
        self.reset(keep_best=True)

    def reset(self, *, keep_best: bool = True) -> None:
        if keep_best:
            self.best_score = max(self.best_score, self.score)
        self.nalu_y = 0.0
        self.nalu_vy = 0.0
        self.jumps_left = 2
        self.duck_ticks = 0
        self.chomp_ticks = 0
        self.invuln_ticks = 0
        self.hearts = 3
        self.shield = True
        self.shield_progress = 0
        self.tick = 0
        self.distance = 0.0
        self.score = 0
        self.combo = 0
        self.max_combo = 0
        self.eaten_total = 0
        self.eaten_by_id = {m["id"]: 0 for m in FRONTIER_LOGOS}
        self.paused = False
        self.game_over = False
        self.logos = []
        self.obstacles = []
        self.popups = []
        self.ground_scroll = 0.0
        self.next_logo_in = 8.0
        self.next_obstacle_in = 36.0
        self.clouds = [
            Cloud(x=float(self.width * 0.25), y=1, art="· ☁ ·"),
            Cloud(x=float(self.width * 0.62), y=2, art="☁"),
            Cloud(x=float(self.width * 0.88), y=1, art="· ✦ ·"),
        ]
        # Seed an immediate appetizing trail of frontier logos right ahead of Nalu!
        for i in range(3):
            spec = FRONTIER_LOGOS[i % len(FRONTIER_LOGOS)]
            self.logos.append(LogoTarget(x=float(self.nalu_x + 22 + i * 14), y=0.0 if i != 1 else 2.2, spec=spec, bob_phase=i * 0.9))

    @property
    def speed(self) -> float:
        """Smoothly ramps speed over time, capped so endless runs stay playable forever."""
        ramp = 1.0 + min(1.35, math.log1p(self.distance / 260.0) * 0.55)
        return self.base_speed * ramp

    @property
    def play_rows(self) -> int:
        # Reserve 3 rows for HUD + border, 1 row for ground, 2 rows for footer
        return max(7, self.height - 6)

    def jump(self) -> bool:
        if self.game_over or self.paused:
            return False
        if self.jumps_left > 0:
            # First jump crisp high arc; second (air) jump gives recovery boost
            self.nalu_vy = 1.38 if self.jumps_left == 2 else 1.12
            self.jumps_left -= 1
            self.duck_ticks = 0
            return True
        return False

    def duck_or_drop(self) -> None:
        if self.game_over or self.paused:
            return
        if self.nalu_y > 0.15:
            # Fast-drop straight onto ground logos!
            self.nalu_vy = min(self.nalu_vy, -1.65)
        else:
            self.duck_ticks = 11

    def toggle_pause(self) -> None:
        if not self.game_over:
            self.paused = not self.paused

    def toggle_endless(self) -> None:
        self.endless_zen = not self.endless_zen
        if self.endless_zen and self.game_over:
            self.game_over = False
            self.hearts = max(1, self.hearts)
            self.invuln_ticks = 24

    def _spawn_logo_pattern(self) -> None:
        roll = self.rng.random()
        base_x = float(self.width + 2)
        max_arc_y = max(2.5, float(self.play_rows - 4))
        if roll < 0.32:
            # Graceful jump-arc trail of 3 frontier logos!
            picks = self.rng.sample(list(FRONTIER_LOGOS), k=3)
            arc = (0.5, min(3.4, max_arc_y), 0.5)
            for idx, (spec, elev) in enumerate(zip(picks, arc)):
                self.logos.append(LogoTarget(x=base_x + idx * 8.5, y=elev, spec=spec, bob_phase=idx * 0.7))
            self.next_logo_in = self.rng.uniform(24.0, 34.0)
        elif roll < 0.62:
            # Double ground/low-hop feast
            for idx in range(2):
                spec = self.rng.choice(FRONTIER_LOGOS)
                elev = 0.0 if idx == 0 else self.rng.choice([0.0, 2.0])
                self.logos.append(LogoTarget(x=base_x + idx * 10.0, y=elev, spec=spec, bob_phase=idx))
            self.next_logo_in = self.rng.uniform(16.0, 25.0)
        else:
            # Single logo at ground, mid-jump, or high-double-jump altitude
            spec = self.rng.choice(FRONTIER_LOGOS)
            elev = self.rng.choice([0.0, 0.0, 2.0, min(4.2, max_arc_y)])
            self.logos.append(LogoTarget(x=base_x, y=elev, spec=spec, bob_phase=self.rng.uniform(0.0, 6.28)))
            self.next_logo_in = self.rng.uniform(11.0, 20.0)

    def _spawn_obstacle(self) -> None:
        spec = self.rng.choice(OBSTACLE_KINDS)
        ox = float(self.width + 4)
        self.obstacles.append(Obstacle(x=ox, spec=spec))
        # Place a juicy bonus logo hovering right above the obstacle to reward clean Dino jumps!
        if self.rng.random() < 0.72:
            bonus = self.rng.choice(FRONTIER_LOGOS)
            self.logos.append(
                LogoTarget(
                    x=ox - 0.5,
                    y=min(float(self.play_rows - 3), float(spec["h"]) + 1.8),
                    spec=bonus,
                    bob_phase=0.0,
                )
            )
        min_gap = max(24.0, 36.0 - self.speed * 4.0)
        self.next_obstacle_in = self.rng.uniform(min_gap, min_gap + 22.0)

    def _on_eat_logo(self, target: LogoTarget) -> None:
        target.eaten = True
        self.chomp_ticks = 7
        self.eaten_total += 1
        self.eaten_by_id[target.spec["id"]] = self.eaten_by_id.get(target.spec["id"], 0) + 1
        self.combo = min(10, self.combo + 1)
        self.max_combo = max(self.max_combo, self.combo)
        gained = int(target.spec["points"]) * max(1, min(5, 1 + (self.combo - 1) // 2))
        self.score += gained
        self.best_score = max(self.best_score, self.score)

        # Every 8 logos eaten refills Shield or +1 Heart so good runs go on FOREVER!
        self.shield_progress += 1
        bonus_note = ""
        if self.shield_progress >= 8:
            self.shield_progress = 0
            if not self.shield:
                self.shield = True
                bonus_note = " +SHIELD!"
            elif self.hearts < self.max_hearts:
                self.hearts += 1
                bonus_note = " +♥!"
            else:
                self.score += 250
                bonus_note = " +250!"

        self.popups.append(
            Popup(
                x=float(self.nalu_x + WOLF_WIDTH - 1),
                y=self.nalu_y + 2.4,
                text=f"CHOMP +{gained}{bonus_note}",
                color=target.spec["rgb"],
                ttl=15,
            )
        )

    def _on_hit_obstacle(self, obs: Obstacle) -> None:
        obs.smashed = True
        if self.invuln_ticks > 0:
            return
        if self.shield:
            self.shield = False
            self.invuln_ticks = 22
            self.popups.append(
                Popup(
                    x=float(self.nalu_x + WOLF_WIDTH - 2),
                    y=self.nalu_y + 2.5,
                    text="SHIELD SMASH!",
                    color=(86, 214, 232),
                    ttl=16,
                )
            )
            return
        if self.endless_zen:
            self.combo = 0
            self.invuln_ticks = 20
            self.popups.append(
                Popup(
                    x=float(self.nalu_x + WOLF_WIDTH - 2),
                    y=self.nalu_y + 2.5,
                    text="BONK · KEEP RUNNING!",
                    color=(240, 200, 98),
                    ttl=16,
                )
            )
            return
        self.hearts -= 1
        self.combo = 0
        self.invuln_ticks = 28
        if self.hearts <= 0:
            self.hearts = 0
            self.game_over = True
            self.best_score = max(self.best_score, self.score)
            self.popups.append(
                Popup(
                    x=float(self.nalu_x + 2),
                    y=self.nalu_y + 2.5,
                    text="PACK KO!",
                    color=(244, 122, 116),
                    ttl=30,
                )
            )
        else:
            self.popups.append(
                Popup(
                    x=float(self.nalu_x + WOLF_WIDTH - 2),
                    y=self.nalu_y + 2.5,
                    text="OUCH! -♥",
                    color=(244, 122, 116),
                    ttl=18,
                )
            )

    def step(self) -> None:
        """Advance simulation by one tick (~30 Hz)."""
        if self.paused or self.game_over:
            return

        self.tick += 1
        dx = 1.28 * self.speed
        self.distance += dx
        self.ground_scroll = (self.ground_scroll + dx) % 8.0
        if self.tick % 3 == 0:
            self.score += 1
            self.best_score = max(self.best_score, self.score)

        # Nalu jump & gravity physics
        if self.nalu_y > 0.0 or self.nalu_vy != 0.0:
            self.nalu_y += self.nalu_vy
            self.nalu_vy -= 0.165
            if self.nalu_y <= 0.0:
                self.nalu_y = 0.0
                self.nalu_vy = 0.0
                self.jumps_left = 2

        if self.duck_ticks > 0:
            self.duck_ticks -= 1
        if self.chomp_ticks > 0:
            self.chomp_ticks -= 1
        if self.invuln_ticks > 0:
            self.invuln_ticks -= 1

        # Parallax sky clouds
        for cl in self.clouds:
            cl.x -= dx * 0.22
            if cl.x < -len(cl.art):
                cl.x = float(self.width + self.rng.randint(2, 14))
                cl.y = self.rng.randint(0, max(1, self.play_rows // 3))

        # Spawn logos & hurdles
        self.next_logo_in -= dx
        if self.next_logo_in <= 0.0:
            self._spawn_logo_pattern()

        self.next_obstacle_in -= dx
        if self.next_obstacle_in <= 0.0:
            self._spawn_obstacle()

        # Move entities
        for target in self.logos:
            target.x -= dx
        for obs in self.obstacles:
            obs.x -= dx
        for pop in self.popups:
            pop.y += 0.10
            pop.ttl -= 1

        # Nalu bounding box (generous chomp zone in front, forgiving dodge hitbox for obstacles)
        nalu_left = float(self.nalu_x + 1)
        nalu_right = float(self.nalu_x + WOLF_WIDTH)
        nalu_bottom = self.nalu_y
        nalu_top = self.nalu_y + (2.0 if self.duck_ticks > 0 else 2.9)

        # Check logo eating first (slightly wider mouth reach so chomping feels snappy!)
        for target in self.logos:
            if target.eaten:
                continue
            bob = 0.25 * math.sin(self.tick * 0.18 + target.bob_phase) if target.y > 0.3 else 0.0
            ty = target.y + bob
            if (target.x <= nalu_right + 1.2 and target.x + target.width >= nalu_left - 0.5
                    and ty <= nalu_top + 0.7 and ty + 1.0 >= nalu_bottom - 0.6):
                self._on_eat_logo(target)

        # Check missed ground/low logos? (Never punish harshly, just gently let streak ride on eating)
        # Check obstacle collision (slightly tighter inset hitbox like Chrome Dino for fair jumps)
        dodge_left = float(self.nalu_x + 2.2)
        dodge_right = float(self.nalu_x + WOLF_WIDTH - 1.5)
        for obs in self.obstacles:
            if obs.smashed:
                continue
            if (obs.x + 0.3 <= dodge_right and obs.x + obs.width - 0.3 >= dodge_left
                    and nalu_bottom < float(obs.height) - 0.25):
                self._on_hit_obstacle(obs)

        # Prune off-screen / expired objects
        self.logos = [t for t in self.logos if not t.eaten and t.x + t.width >= -2.0]
        self.obstacles = [o for o in self.obstacles if not o.smashed and o.x + o.width >= -2.0]
        self.popups = [p for p in self.popups if p.ttl > 0]

    def _wolf_sprite(self) -> tuple[str, str, str]:
        if self.chomp_ticks > 0:
            return _WOLF_CHOMP
        if self.nalu_y > 0.25:
            return _WOLF_JUMP
        if self.duck_ticks > 0:
            return _WOLF_DUCK
        return _WOLF_RUN_A if (self.tick // 4) % 2 == 0 else _WOLF_RUN_B

    def render(self, *, force_color: bool | None = None) -> str:
        """Render one complete terminal frame as a single string."""
        use_color = (sys.stdout.isatty() and not os.environ.get("NO_COLOR")) if force_color is None else force_color
        is_light = brand.ground()[1] if use_color else False
        w = self.width
        rows = self.play_rows

        ink = brand.colour("ink") if use_color else None
        muted = brand.colour("muted") if use_color else None
        accent = brand.colour("blue") if use_color else None
        gold_c = brand.colour("eye") if use_color else None
        good_c = brand.colour("good") if use_color else None
        bad_c = brand.colour("bad") if use_color else None

        # Character grid + per-cell RGB overlay (None = default ink/muted)
        grid: list[list[str]] = [[" "] * w for _ in range(rows)]
        colors: list[list[tuple[RGB | None, bool]]] = [[(None, False)] * w for _ in range(rows)]

        def put(r: int, c: int, text: str, col: RGB | None = None, *, bold: bool = False) -> None:
            if r < 0 or r >= rows:
                return
            for i, ch in enumerate(text):
                cc = c + i
                if 0 <= cc < w and ch != " ":
                    grid[r][cc] = ch
                    colors[r][cc] = (col, bold)

        # 1. Parallax sky clouds
        for cl in self.clouds:
            put(cl.y, int(round(cl.x)), cl.art, muted, bold=False)

        # 2. Obstacles on ground
        obs_col = _adapt_color((244, 114, 114), is_light) if use_color else None
        for obs in self.obstacles:
            ox = int(round(obs.x))
            art_lines = obs.spec["art"]
            h = len(art_lines)
            for idx, line in enumerate(art_lines):
                r = rows - h + idx
                put(r, ox, line, obs_col, bold=True)

        # 3. Frontier Model Logos (scrolling targets to eat!)
        for target in self.logos:
            if target.eaten:
                continue
            bob = 0.25 * math.sin(self.tick * 0.18 + target.bob_phase) if target.y > 0.3 else 0.0
            row_from_bottom = int(round(target.y + bob))
            r = rows - 1 - row_from_bottom
            col = _adapt_color(target.spec["rgb"], is_light) if use_color else None
            put(r, int(round(target.x)), target.spec["badge"], col, bold=True)

        # 4. Nalu the Wolf (running left to right!)
        blink_hide = self.invuln_ticks > 0 and (self.invuln_ticks % 4) >= 2
        if not blink_hide:
            sprite = self._wolf_sprite()
            wolf_col = accent if self.shield else ink
            base_row = rows - WOLF_HEIGHT - int(round(self.nalu_y))
            for i, line in enumerate(sprite):
                put(base_row + i, self.nalu_x, line, wolf_col, bold=True)
            if self.shield and base_row + 1 < rows:
                # Subtle front shield aura glinting ahead of Nalu
                put(base_row + 1, self.nalu_x + WOLF_WIDTH, ")", _adapt_color((86, 214, 232), is_light), bold=True)

        # 5. Floating CHOMP / +HEART / SHIELD popups
        for pop in self.popups:
            r = rows - 1 - int(round(pop.y))
            pcol = _adapt_color(pop.color, is_light) if use_color else None
            put(r, int(round(pop.x)), pop.text, pcol, bold=True)

        # Assemble HUD header (compact layout at <=88 cols so nothing truncates)
        mode_tag = "ZEN" if self.endless_zen else "DINO"
        hearts_str = ("♥" * self.hearts) + ("♡" * max(0, 3 - self.hearts))
        if w >= 92:
            shield_str = " ◈SHIELD" if self.shield else f" [{self.shield_progress}/8→◈]"
            hud_left = f" NALU HUNT · {'ENDLESS ZEN' if self.endless_zen else 'DINO RUN'}"
            hud_mid = f"SCORE {self.score:06d}  BEST {self.best_score:06d}  EATEN {self.eaten_total:3d}  x{max(1, self.combo)}"
            hud_right = f"{hearts_str}{shield_str}  {self.speed:.1f}x "
            top_line = f"{hud_left}  |  {hud_mid}  |  {hud_right}"[:w].ljust(w)
        else:
            shield_str = "◈" if self.shield else f"{self.shield_progress}/8"
            top_line = (
                f" NALU HUNT ({mode_tag}) | {self.score:06d} HI:{self.best_score:06d} "
                f"| EAT:{self.eaten_total:2d} x{max(1, self.combo)} | {hearts_str} {shield_str} {self.speed:.1f}x"
            )[:w].ljust(w)

        # Trophy ticker showing how many of each rival frontier model logo Nalu has eaten!
        trophy_parts = [f"{m['glyph']}{m['tag']}:{self.eaten_by_id.get(m['id'], 0)}" for m in FRONTIER_LOGOS]
        trophy_line = ("  EATEN: " + "  ".join(trophy_parts))[:w].ljust(w)

        # Ground strip scrolling right-to-left
        offset = int(self.ground_scroll) % 8
        tile = "═╤═══╧══"
        ground_str = ((tile[offset:] + tile[:offset]) * ((w // 8) + 2))[:w]

        # Build styled rows
        out_lines: list[str] = []
        out_lines.append(_paint(top_line, accent, bold=True, use_color=use_color))
        out_lines.append(_paint(trophy_line, muted, bold=False, use_color=use_color))
        out_lines.append(_paint("─" * w, muted, bold=False, use_color=use_color))

        for r in range(rows):
            if not use_color:
                out_lines.append("".join(grid[r]))
                continue
            # Run-length merge ANSI spans for ultra-fast, flicker-free terminal paint
            parts: list[str] = []
            cur_style: tuple[RGB | None, bool] | None = None
            buf: list[str] = []
            for c in range(w):
                st = colors[r][c]
                ch = grid[r][c]
                if st != cur_style:
                    if buf:
                        parts.append(_paint("".join(buf), cur_style[0], bold=cur_style[1], use_color=True) if cur_style and cur_style[0] else "".join(buf))
                        buf = []
                    cur_style = st
                buf.append(ch)
            if buf:
                parts.append(_paint("".join(buf), cur_style[0], bold=cur_style[1], use_color=True) if cur_style and cur_style[0] else "".join(buf))
            out_lines.append("".join(parts))

        out_lines.append(_paint(ground_str, gold_c if self.combo >= 3 else muted, bold=False, use_color=use_color))

        # Overlay status banner if paused or game over
        if self.paused:
            banner = "  PAUSED — press [P] or [Space] to keep hunting, [E] toggle Endless Zen, [Q] quit  "
            out_lines.append(_paint(banner[:w].center(w), gold_c, bold=True, use_color=use_color))
        elif self.game_over:
            banner = f"  GAME OVER · SCORE {self.score} · EATEN {self.eaten_total} LOGOS — [Space/R] Run Again  [E] Endless Zen  [Q] Quit  "
            out_lines.append(_paint(banner[:w].center(w), bad_c, bold=True, use_color=use_color))
        else:
            controls = (
                "  [Space/↑/W] Jump (2x)   [↓/S] Fast-Drop/Duck   [E] Endless Zen   [P] Pause   [R] Restart   [Q] Quit"
                if w >= 102
                else "  [Space/↑] Jump(2x) [↓] Drop [E] Zen [P] Pause [R] Restart [Q] Quit"
            )
            out_lines.append(_paint(controls[:w].ljust(w), good_c if self.chomp_ticks > 0 else muted, bold=False, use_color=use_color))

        return "\n".join(out_lines)


def _read_keys_nonblocking(fd: int) -> list[str]:
    """Drain any queued keypresses without blocking the 30 FPS game loop."""
    keys: list[str] = []
    try:
        while select.select([fd], [], [], 0.0)[0]:
            raw = os.read(fd, 32)
            if not raw:
                break
            i = 0
            while i < len(raw):
                b = raw[i]
                if b == 0x1B:  # Escape sequence (arrow keys or bare ESC)
                    if i + 2 < len(raw) and raw[i + 1] in (ord("["), ord("O")):
                        code = chr(raw[i + 2])
                        if code == "A":
                            keys.append("UP")
                        elif code == "B":
                            keys.append("DOWN")
                        i += 3
                        continue
                    keys.append("ESC")
                    i += 1
                    continue
                if b in (3, 4):  # Ctrl+C / Ctrl+D
                    keys.append("QUIT")
                    i += 1
                    continue
                keys.append(chr(b))
                i += 1
    except Exception:
        pass
    return keys


def play_nalu_hunt(
    *,
    endless_zen: bool = False,
    speed: float = 1.0,
    demo_frames: int = 0,
    force_color: bool | None = None,
) -> dict[str, Any]:
    """Run Nalu Hunt interactively in a TTY, or render a short demo preview when non-interactive."""
    saved = load_saved_scores()
    cols, lines = shutil.get_terminal_size(fallback=(86, 20))
    game = NaluHuntGame(
        width=max(56, min(116, cols - 2)),
        height=max(13, min(20, lines - 2)),
        endless_zen=endless_zen,
        base_speed=speed,
        best_score=saved["bestScore"],
    )

    # Headless / piped / explicit demo preview mode (never hangs waiting on TTY!)
    if demo_frames > 0 or not (sys.stdin.isatty() and sys.stdout.isatty()) or termios is None or tty is None:
        n_frames = demo_frames if demo_frames > 0 else 28
        for f in range(n_frames):
            # Demo autopilot jumps over nearby obstacles and grabs mid-air logos
            near_obs = any(0 < (o.x - (game.nalu_x + WOLF_WIDTH)) < 7 for o in game.obstacles)
            high_logo = any(0 < (t.x - (game.nalu_x + WOLF_WIDTH)) < 6 and t.y >= 1.5 for t in game.logos)
            if (near_obs or high_logo) and game.nalu_y <= 0.1:
                game.jump()
            game.step()
        print(game.render(force_color=force_color))
        return {
            "ok": True,
            "mode": "demo",
            "score": game.score,
            "bestScore": game.best_score,
            "eaten": game.eaten_total,
            "byModel": dict(game.eaten_by_id),
        }

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    fps = 30.0
    frame_dt = 1.0 / fps

    # Accumulate stats across restarts in one session
    session_best = saved["bestScore"]
    session_best_eaten = saved["bestEaten"]
    lifetime_eaten = saved["lifetimeEaten"]
    lifetime_by_model = dict(saved["byModel"])
    committed_eaten = 0
    committed_by_model: dict[str, int] = {}

    def _commit_run() -> None:
        nonlocal session_best, session_best_eaten, lifetime_eaten, committed_eaten
        session_best = max(session_best, game.score)
        session_best_eaten = max(session_best_eaten, game.eaten_total)
        delta = max(0, game.eaten_total - committed_eaten)
        lifetime_eaten += delta
        committed_eaten = game.eaten_total
        for mid, cnt in game.eaten_by_id.items():
            prev_c = committed_by_model.get(mid, 0)
            if cnt > prev_c:
                lifetime_by_model[mid] = int(lifetime_by_model.get(mid, 0)) + (cnt - prev_c)
                committed_by_model[mid] = cnt

    try:
        tty.setcbreak(fd)
        # Switch to alternate screen buffer & hide cursor
        sys.stdout.write("\033[?1049h\033[?25l\033[2J\033[H")
        sys.stdout.flush()

        running = True
        while running:
            t0 = time.monotonic()
            # Responsive resize support
            c_now, l_now = shutil.get_terminal_size(fallback=(86, 20))
            game.width = max(56, min(116, c_now - 2))
            game.height = max(13, min(20, l_now - 2))

            for k in _read_keys_nonblocking(fd):
                kl = k.lower()
                if k in ("QUIT", "ESC") or kl == "q":
                    running = False
                    break
                if kl == "p":
                    game.toggle_pause()
                elif kl == "e":
                    game.toggle_endless()
                elif kl == "r":
                    _commit_run()
                    game.best_score = max(session_best, game.score)
                    game.reset(keep_best=True)
                    committed_eaten = 0
                    committed_by_model.clear()
                elif k in (" ", "UP") or kl in ("w", "k"):
                    if game.game_over:
                        _commit_run()
                        game.best_score = max(session_best, game.score)
                        game.reset(keep_best=True)
                        committed_eaten = 0
                        committed_by_model.clear()
                    elif game.paused:
                        game.paused = False
                    else:
                        game.jump()
                elif k == "DOWN" or kl in ("s", "j"):
                    game.duck_or_drop()

            if not running:
                break

            game.step()
            frame = game.render(force_color=force_color)
            sys.stdout.write("\033[H" + frame.replace("\n", "\033[K\n") + "\033[K\033[J")
            sys.stdout.flush()

            sleep_for = frame_dt - (time.monotonic() - t0)
            if sleep_for > 0.001:
                time.sleep(sleep_for)
    finally:
        _commit_run()
        save_scores({
            "bestScore": session_best,
            "bestEaten": session_best_eaten,
            "lifetimeEaten": lifetime_eaten,
            "byModel": lifetime_by_model,
        })
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        except Exception:
            pass
        sys.stdout.write("\033[?25h\033[?1049l")
        sys.stdout.flush()

    summary = (
        f"\n  Nalu Hunt finished — Score: {game.score:,} (Best: {session_best:,}) · "
        f"Logos eaten: {game.eaten_total} (Lifetime: {lifetime_eaten}) · Max combo: x{max(1, game.max_combo)}\n"
    )
    print(summary)
    return {
        "ok": True,
        "mode": "interactive",
        "score": game.score,
        "bestScore": session_best,
        "eaten": game.eaten_total,
        "lifetimeEaten": lifetime_eaten,
        "maxCombo": game.max_combo,
        "byModel": dict(game.eaten_by_id),
    }


if __name__ == "__main__":
    play_nalu_hunt()
