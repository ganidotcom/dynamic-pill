"""Sub-stepped 2nd-order Hookean spring physics for 60/120 FPS UI morphing."""

from __future__ import annotations

import math


class SpringValue:
    """Critically or gently underdamped 1D spring immune to frame-drop dt spikes."""

    __slots__ = ("value", "target", "velocity", "stiffness", "damping", "precision")

    def __init__(
        self,
        initial: float = 0.0,
        stiffness: float = 340.0,
        damping: float = 28.5,
        precision: float = 0.15,
    ) -> None:
        self.value = float(initial)
        self.target = float(initial)
        self.velocity = 0.0
        self.stiffness = float(stiffness)
        self.damping = float(damping)
        self.precision = float(precision)

    def set_target(self, target: float) -> None:
        self.target = float(target)

    def snap(self, value: float) -> None:
        v = float(value)
        self.value = v
        self.target = v
        self.velocity = 0.0

    @property
    def at_rest(self) -> bool:
        return (
            abs(self.value - self.target) <= self.precision
            and abs(self.velocity) <= self.precision * 4.0
        )

    def step(self, dt: float) -> float:
        if dt <= 0.0 or not math.isfinite(dt):
            return self.value
        if self.at_rest:
            self.value = self.target
            self.velocity = 0.0
            return self.value

        # Clamp dt against suspend/resume spikes and integrate in <=4ms sub-steps
        clamped_dt = min(dt, 0.05)
        steps = max(1, int(math.ceil(clamped_dt / 0.004)))
        h = clamped_dt / steps
        k = self.stiffness
        c = self.damping
        tgt = self.target
        val = self.value
        vel = self.velocity

        for _ in range(steps):
            acc = -k * (val - tgt) - c * vel
            vel += acc * h
            val += vel * h

        if not (math.isfinite(val) and math.isfinite(vel)):
            self.snap(tgt)
            return self.value

        self.value = val
        self.velocity = vel
        if self.at_rest:
            self.value = tgt
            self.velocity = 0.0
        return self.value


class SpringBank:
    """Manages multiple named springs and reports aggregate rest state."""

    def __init__(self) -> None:
        self.springs: dict[str, SpringValue] = {}

    def add(
        self,
        name: str,
        initial: float,
        stiffness: float = 340.0,
        damping: float = 28.5,
        precision: float = 0.15,
    ) -> SpringValue:
        sp = SpringValue(initial, stiffness, damping, precision)
        self.springs[name] = sp
        return sp

    def __getitem__(self, name: str) -> SpringValue:
        return self.springs[name]

    def set_target(self, name: str, target: float) -> None:
        self.springs[name].set_target(target)

    def snap(self, name: str, value: float) -> None:
        self.springs[name].snap(value)

    def step_all(self, dt: float) -> bool:
        """Advances all springs; returns True if ANY spring is still moving."""
        moving = False
        for sp in self.springs.values():
            sp.step(dt)
            if not sp.at_rest:
                moving = True
        return moving

    @property
    def all_at_rest(self) -> bool:
        return all(sp.at_rest for sp in self.springs.values())
