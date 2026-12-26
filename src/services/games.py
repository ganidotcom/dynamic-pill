"""Three mouse-native glassmorphic mini-games inside Dynamic Pill (zero focus-steal)."""

from __future__ import annotations

import math
import random
from typing import Callable

import cairo

from src.config import ConfigStore
from src.ui import icons


class MiniGamesEngine:
    """Glass Breaker (paddle), Flappy Orb (click), and Neon Snake (click-steer)."""

    GAME_IDS = ("breaker", "flappy", "snake")
    GAME_LABELS = {"breaker": "Breaker", "flappy": "Flappy", "snake": "Snake"}

    def __init__(
        self,
        config: ConfigStore,
        on_score: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self._on_score = on_score
        self.active_game: str = "breaker"
        self.running: bool = False
        self.game_over: bool = False
        self.score: int = 0
        self.best_scores: dict[str, int] = dict(
            config.get("game_scores", {"breaker": 0, "flappy": 0, "snake": 0})
        )

        # Arena geometry updated on draw
        self.arena_x: float = 0.0
        self.arena_y: float = 0.0
        self.arena_w: float = 464.0
        self.arena_h: float = 196.0

        # 1. Glass Breaker state
        self.paddle_x: float = 0.5  # normalized 0..1
        self.ball_x: float = 0.5
        self.ball_y: float = 0.72
        self.ball_vx: float = 0.42
        self.ball_vy: float = -0.56
        self.ball_trail: list[tuple[float, float]] = []
        self.bricks: list[tuple[int, int]] = []  # (row, col) alive

        # 2. Flappy Orb state
        self.orb_y: float = 0.48
        self.orb_vy: float = 0.0
        self.pipes: list[list[float]] = []  # [x_norm, gap_y_norm, scored_flag]
        self._pipe_timer: float = 0.0

        # 3. Neon Snake state (22 x 10 grid)
        self.grid_w: int = 22
        self.grid_h: int = 10
        self.snake: list[tuple[int, int]] = []
        self.snake_dir: tuple[int, int] = (1, 0)
        self.snake_next_dir: tuple[int, int] = (1, 0)
        self.food: tuple[int, int] = (14, 5)
        self._snake_accum: float = 0.0

        self.reset_game()

    @property
    def best_score(self) -> int:
        return int(self.best_scores.get(self.active_game, 0))

    def _record_score(self, val: int) -> None:
        self.score = val
        if val > self.best_scores.get(self.active_game, 0):
            self.best_scores[self.active_game] = val
            self.config.set("game_scores", dict(self.best_scores))
            if self._on_score:
                self._on_score()

    def select_game(self, game_id: str) -> None:
        if game_id not in self.GAME_IDS:
            return
        self.active_game = game_id
        self.running = False
        self.reset_game()

    def reset_game(self) -> None:
        self.score = 0
        self.game_over = False
        # Breaker
        self.paddle_x = 0.5
        self.ball_x = 0.5
        self.ball_y = 0.76
        angle = random.choice([-0.42, 0.42])
        self.ball_vx = angle
        self.ball_vy = -0.62
        self.ball_trail = []
        self.bricks = [(r, c) for r in range(4) for c in range(8)]
        # Flappy
        self.orb_y = 0.48
        self.orb_vy = 0.0
        self.pipes = [[1.05, 0.46, 0.0], [1.55, 0.58, 0.0]]
        self._pipe_timer = 0.0
        # Snake
        self.snake = [(8, 5), (7, 5), (6, 5), (5, 5)]
        self.snake_dir = (1, 0)
        self.snake_next_dir = (1, 0)
        self._snake_accum = 0.0
        self._spawn_food()

    def _spawn_food(self) -> None:
        occupied = set(self.snake)
        free = [
            (x, y)
            for x in range(self.grid_w)
            for y in range(self.grid_h)
            if (x, y) not in occupied
        ]
        self.food = random.choice(free) if free else (0, 0)

    def toggle_run(self) -> None:
        if self.game_over:
            self.reset_game()
            self.running = True
            return
        self.running = not self.running

    def on_pointer_move(self, mx: float, _my: float) -> None:
        if self.arena_w <= 1.0:
            return
        if self.active_game == "breaker":
            nx = (mx - self.arena_x) / self.arena_w
            self.paddle_x = max(0.11, min(0.89, nx))

    def on_arena_click(self, mx: float, my: float) -> None:
        if self.game_over:
            self.reset_game()
            self.running = True
            return
        if not self.running:
            self.running = True
            if self.active_game == "flappy":
                self.orb_vy = -0.78
            return
        if self.active_game == "flappy":
            self.orb_vy = -0.78
        elif self.active_game == "snake":
            # Steer toward click quadrant relative to snake head
            hx, hy = self.snake[0]
            head_px = self.arena_x + (hx + 0.5) * (self.arena_w / self.grid_w)
            head_py = self.arena_y + (hy + 0.5) * (self.arena_h / self.grid_h)
            dx, dy = mx - head_px, my - head_py
            if abs(dx) >= abs(dy):
                self.steer_snake((1, 0) if dx >= 0 else (-1, 0))
            else:
                self.steer_snake((0, 1) if dy >= 0 else (0, -1))

    def steer_snake(self, ndir: tuple[int, int]) -> None:
        if self.active_game != "snake":
            return
        if self.game_over:
            self.reset_game()
            self.running = True
        elif not self.running:
            self.running = True
        # Prevent 180-degree instant reversal
        if (ndir[0] + self.snake_dir[0], ndir[1] + self.snake_dir[1]) != (0, 0):
            self.snake_next_dir = ndir

    def step(self, dt: float) -> bool:
        if not self.running or self.game_over:
            return False
        dt = min(0.05, max(0.001, dt))
        if self.active_game == "breaker":
            self._step_breaker(dt)
        elif self.active_game == "flappy":
            self._step_flappy(dt)
        else:
            self._step_snake(dt)
        return self.running and not self.game_over

    def _step_breaker(self, dt: float) -> None:
        self.ball_trail.append((self.ball_x, self.ball_y))
        if len(self.ball_trail) > 8:
            self.ball_trail.pop(0)
        self.ball_x += self.ball_vx * dt
        self.ball_y += self.ball_vy * dt

        if self.ball_x < 0.025:
            self.ball_x = 0.025
            self.ball_vx = abs(self.ball_vx)
        elif self.ball_x > 0.975:
            self.ball_x = 0.975
            self.ball_vx = -abs(self.ball_vx)
        if self.ball_y < 0.04:
            self.ball_y = 0.04
            self.ball_vy = abs(self.ball_vy)

        # Paddle bounce (y ~ 0.89, half-width 0.105)
        if self.ball_vy > 0 and 0.855 <= self.ball_y <= 0.93:
            if abs(self.ball_x - self.paddle_x) <= 0.115:
                offset = (self.ball_x - self.paddle_x) / 0.115
                speed = min(1.08, math.hypot(self.ball_vx, self.ball_vy) * 1.015)
                ang = offset * 1.05
                self.ball_vx = math.sin(ang) * speed
                self.ball_vy = -max(0.38, math.cos(ang) * speed)
                self.ball_y = 0.854

        # Brick collisions (4 rows x 8 cols in y=[0.08..0.42])
        bw = 0.92 / 8.0
        bh = 0.34 / 4.0
        for b in list(self.bricks):
            r, c = b
            bx0 = 0.04 + c * bw
            by0 = 0.08 + r * bh
            if (bx0 - 0.015) <= self.ball_x <= (bx0 + bw + 0.015) and (by0 - 0.02) <= self.ball_y <= (by0 + bh + 0.02):
                self.bricks.remove(b)
                self.ball_vy = -self.ball_vy
                self._record_score(self.score + 10)
                if not self.bricks:
                    # Wave cleared -> bonus + fresh rack!
                    self._record_score(self.score + 50)
                    self.bricks = [(rr, cc) for rr in range(4) for cc in range(8)]
                break

        if self.ball_y > 1.03:
            self.game_over = True
            self.running = False

    def _step_flappy(self, dt: float) -> None:
        self.orb_vy += 2.15 * dt
        self.orb_y += self.orb_vy * dt
        gap_half = 0.165
        for p in self.pipes:
            p[0] -= 0.42 * dt
            if p[2] == 0.0 and p[0] < 0.24:
                p[2] = 1.0
                self._record_score(self.score + 1)
            # Collision at orb x = 0.24, radius ~ 0.036
            if abs(p[0] - 0.24) < 0.062:
                if abs(self.orb_y - p[1]) > (gap_half - 0.036):
                    self.game_over = True
                    self.running = False
        self.pipes = [p for p in self.pipes if p[0] > -0.10]
        if not self.pipes or self.pipes[-1][0] < 0.56:
            self.pipes.append([1.08, random.uniform(0.28, 0.72), 0.0])
        if self.orb_y < 0.04 or self.orb_y > 0.96:
            self.game_over = True
            self.running = False

    def _step_snake(self, dt: float) -> None:
        self._snake_accum += dt
        step_sec = max(0.075, 0.145 - self.score * 0.002)
        if self._snake_accum < step_sec:
            return
        self._snake_accum -= step_sec
        self.snake_dir = self.snake_next_dir
        hx, hy = self.snake[0]
        nx = (hx + self.snake_dir[0]) % self.grid_w
        ny = (hy + self.snake_dir[1]) % self.grid_h
        if (nx, ny) in self.snake[:-1]:
            self.game_over = True
            self.running = False
            return
        self.snake.insert(0, (nx, ny))
        if (nx, ny) == self.food:
            self._record_score(self.score + 1)
            self._spawn_food()
        else:
            self.snake.pop()

    def draw_arena(
        self,
        cr: cairo.Context,
        x: float,
        y: float,
        w: float,
        h: float,
        accent: tuple[float, float, float],
        alpha: float,
    ) -> None:
        self.arena_x, self.arena_y, self.arena_w, self.arena_h = x, y, w, h
        icons.draw_glass_card(cr, x, y, w, h, 14.0, alpha=alpha)

        cr.save()
        icons.rounded_rect(cr, x + 1.0, y + 1.0, w - 2.0, h - 2.0, 13.0)
        cr.clip()

        if self.active_game == "breaker":
            self._draw_breaker(cr, x, y, w, h, accent, alpha)
        elif self.active_game == "flappy":
            self._draw_flappy(cr, x, y, w, h, accent, alpha)
        else:
            self._draw_snake(cr, x, y, w, h, accent, alpha)

        if not self.running:
            cr.set_source_rgba(0.02, 0.03, 0.06, 0.46 * alpha)
            cr.rectangle(x, y, w, h)
            cr.fill()
            msg = f"Game Over · Score {self.score}" if self.game_over else f"{self.GAME_LABELS[self.active_game]}"
            sub = (
                "Click arena to play again"
                if self.game_over
                else {
                    "breaker": "Click to start · Move mouse to steer paddle",
                    "flappy": "Click anywhere inside arena to flap",
                    "snake": "Click arena or D-pad to steer",
                }[self.active_game]
            )
            icons.draw_text(
                cr, msg, x + w * 0.5, y + h * 0.5 - 10.0, size_px=14.0, weight=700,
                color=(1.0, 1.0, 1.0, 0.96 * alpha), align="center",
            )
            icons.draw_text(
                cr, sub, x + w * 0.5, y + h * 0.5 + 11.0, size_px=10.2, weight=500,
                color=(0.82, 0.88, 0.96, 0.84 * alpha), align="center",
            )
        cr.restore()

    def _draw_breaker(
        self, cr: cairo.Context, x: float, y: float, w: float, h: float,
        acc: tuple[float, float, float], alpha: float,
    ) -> None:
        row_cols = [
            (acc[0], acc[1], acc[2]),
            (min(1.0, acc[0] * 0.7 + 0.3), min(1.0, acc[1] * 0.85 + 0.15), 1.0),
            (0.32, 0.88, 0.72),
            (1.0, 0.72, 0.34),
        ]
        bw = (w * 0.92) / 8.0
        bh = (h * 0.34) / 4.0
        for r, c in self.bricks:
            bx = x + w * 0.04 + c * bw + 2.0
            by = y + h * 0.08 + r * bh + 2.0
            rc = row_cols[r % len(row_cols)]
            icons.rounded_rect(cr, bx, by, bw - 4.0, bh - 4.0, 4.5)
            cr.set_source_rgba(rc[0], rc[1], rc[2], 0.58 * alpha)
            cr.fill_preserve()
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.35 * alpha)
            cr.set_line_width(0.8)
            cr.stroke()

        # Glowing ball trail
        for i, (tx, ty) in enumerate(self.ball_trail):
            frac = (i + 1) / max(1, len(self.ball_trail))
            cr.new_sub_path()
            cr.arc(x + tx * w, y + ty * h, 2.5 + frac * 3.0, 0.0, math.tau)
            cr.set_source_rgba(acc[0], acc[1], acc[2], 0.25 * frac * alpha)
            cr.fill()

        # Ball
        cr.new_sub_path()
        cr.arc(x + self.ball_x * w, y + self.ball_y * h, 5.5, 0.0, math.tau)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.96 * alpha)
        cr.fill()

        # Glass paddle
        pw = w * 0.21
        px = x + self.paddle_x * w - pw * 0.5
        py = y + h * 0.88
        icons.rounded_rect(cr, px, py, pw, 8.0, 4.0)
        cr.set_source_rgba(acc[0], acc[1], acc[2], 0.88 * alpha)
        cr.fill_preserve()
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.55 * alpha)
        cr.set_line_width(1.0)
        cr.stroke()

    def _draw_flappy(
        self, cr: cairo.Context, x: float, y: float, w: float, h: float,
        acc: tuple[float, float, float], alpha: float,
    ) -> None:
        gap_half = 0.165 * h
        pipe_w = 24.0
        for px_n, gy_n, _ in self.pipes:
            px = x + px_n * w - pipe_w * 0.5
            gy = y + gy_n * h
            top_h = max(0.0, gy - gap_half - y)
            bot_y = gy + gap_half
            bot_h = max(0.0, y + h - bot_y)
            for ry, rh in ((y, top_h), (bot_y, bot_h)):
                if rh > 1.0:
                    icons.rounded_rect(cr, px, ry, pipe_w, rh, 6.0)
                    cr.set_source_rgba(acc[0], acc[1], acc[2], 0.44 * alpha)
                    cr.fill_preserve()
                    cr.set_source_rgba(1.0, 1.0, 1.0, 0.36 * alpha)
                    cr.set_line_width(0.9)
                    cr.stroke()

        ox = x + 0.24 * w
        oy = y + self.orb_y * h
        cr.new_sub_path()
        cr.arc(ox, oy, 11.0, 0.0, math.tau)
        cr.set_source_rgba(acc[0], acc[1], acc[2], 0.28 * alpha)
        cr.fill()
        cr.new_sub_path()
        cr.arc(ox, oy, 7.0, 0.0, math.tau)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.96 * alpha)
        cr.fill()

    def _draw_snake(
        self, cr: cairo.Context, x: float, y: float, w: float, h: float,
        acc: tuple[float, float, float], alpha: float,
    ) -> None:
        cw = w / self.grid_w
        ch = h / self.grid_h
        # Food orb
        fx = x + (self.food[0] + 0.5) * cw
        fy = y + (self.food[1] + 0.5) * ch
        cr.new_sub_path()
        cr.arc(fx, fy, min(cw, ch) * 0.48, 0.0, math.tau)
        cr.set_source_rgba(1.0, 0.45, 0.55, 0.34 * alpha)
        cr.fill()
        cr.new_sub_path()
        cr.arc(fx, fy, min(cw, ch) * 0.30, 0.0, math.tau)
        cr.set_source_rgba(1.0, 0.72, 0.42, 0.96 * alpha)
        cr.fill()

        # Snake segments
        total = max(1, len(self.snake))
        for i, (sx, sy) in enumerate(self.snake):
            fade = 1.0 - (i / total) * 0.48
            icons.rounded_rect(cr, x + sx * cw + 1.5, y + sy * ch + 1.5, cw - 3.0, ch - 3.0, 4.5)
            if i == 0:
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.96 * alpha)
            else:
                cr.set_source_rgba(acc[0], acc[1], acc[2], 0.78 * fade * alpha)
            cr.fill()
