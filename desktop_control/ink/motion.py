"""Time: springs for things that settle, one travel curve for things that go somewhere."""
from __future__ import annotations

import math


class Spring:
    """A value that follows its target. `response` is seconds per oscillation, `damping` 1 never overshoots."""

    __slots__ = ("value", "target", "velocity", "response", "damping")

    def __init__(self, value: float = 0.0, response: float = 0.3, damping: float = 1.0) -> None:
        self.value = self.target = float(value)
        self.velocity = 0.0
        self.response, self.damping = response, damping

    def to(self, target: float, response: float | None = None, damping: float | None = None) -> "Spring":
        self.target = float(target)
        if response is not None:
            self.response = response
        if damping is not None:
            self.damping = damping
        return self

    def set(self, value: float) -> None:
        self.value = self.target = float(value)
        self.velocity = 0.0

    def step(self, dt: float) -> float:
        omega = 2 * math.pi / self.response
        for _ in range(4):
            h = dt / 4
            pull = omega * omega * (self.target - self.value) - 2 * self.damping * omega * self.velocity
            self.velocity += pull * h
            self.value += self.velocity * h
        if abs(self.target - self.value) < 1e-3 and abs(self.velocity) < 1e-2:
            self.value, self.velocity = self.target, 0.0
        return self.value

    @property
    def resting(self) -> bool:
        return self.value == self.target and self.velocity == 0.0


def glide(t: float) -> float:
    """The speed profile of a hand: quick to start, long to land."""
    t = min(1.0, max(0.0, t))
    s = t ** 0.82
    return s * s * s * (10 - 15 * s + 6 * s * s)


def smooth(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


class Travel:
    """One movement from a to b along a slight arc, timed by distance like a hand's."""

    def __init__(self, a: tuple[float, float], b: tuple[float, float], pace: float = 1.0) -> None:
        self.a, self.b = a, b
        dx, dy = b[0] - a[0], b[1] - a[1]
        self.distance = math.hypot(dx, dy)
        self.seconds = (0.16 + 0.085 * math.log2(1 + self.distance / 14)) * pace
        bend = min(46.0, self.distance * 0.085) * (1 if dx >= 0 else -1)
        length = self.distance or 1.0
        self.bend = (dy / length * bend, -dx / length * bend)
        self.elapsed = 0.0

    def step(self, dt: float) -> tuple[float, float]:
        self.elapsed += dt
        s = glide(self.elapsed / self.seconds)
        lift = 4 * s * (1 - s)
        return (self.a[0] + (self.b[0] - self.a[0]) * s + self.bend[0] * lift,
                self.a[1] + (self.b[1] - self.a[1]) * s + self.bend[1] * lift)

    @property
    def done(self) -> bool:
        return self.elapsed >= self.seconds
