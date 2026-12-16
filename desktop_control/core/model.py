"""Shared types and protocols. The seams are described in core/__init__.py."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

Box = tuple[int, int, int, int]  # left, top, width, height
Alive = Callable[[], bool]


@dataclass(frozen=True)
class Frame:
    id: int
    width: int
    height: int
    jpeg: bytes
    scale: float  # screen pixels per image pixel
    taken: float  # time.monotonic()
    window: str  # opaque identity of the focused window, never logged


@dataclass(frozen=True)
class Control:
    number: int
    role: str
    name: str
    box: Box  # image pixels of the frame it was read for
    source: str


class Hints(tuple):
    """What `Body.controls` returns: the controls, and what the reading covered.

    `complete` is true only when the reading saw everything it looked for (no
    budget, timeout or error cut it short). `active` is the focused top-level
    window's box in image pixels of the frame, or None when unknown. A plain
    sequence from a body counts as incomplete with no active box, so the guard
    treats its context as unknown.
    """

    complete: bool
    active: Box | None

    def __new__(cls, controls: Sequence[Control] = (), complete: bool = False, active: Box | None = None):
        self = super().__new__(cls, controls)
        self.complete = bool(complete)
        self.active = active
        return self


@dataclass(frozen=True)
class Action:
    kind: str
    args: tuple[int | str, ...]
    frame_id: int
    generation: int


@dataclass(frozen=True)
class Verdict:
    kind: Literal["allow", "review", "refuse"]
    reason: str = ""


@dataclass(frozen=True)
class Usage:
    turns: int
    input_tokens: int
    output_tokens: int
    limit_note: str = ""  # what Claude Code reports about the plan, if anything


class Brain(Protocol):
    def start(self) -> None: ...
    def send(
        self, text: str, frame: Frame | None, controls: Sequence[Control]
    ) -> Iterator[str]: ...
    def interrupt(self) -> None: ...
    def usage(self) -> Usage: ...
    def close(self) -> None: ...
    def start_task(self, text: str) -> None: ...  # optional, see core/__init__.py


class Body(Protocol):
    def frame(self) -> Frame: ...
    def controls(self, frame: Frame) -> Sequence[Control]: ...  # a `Hints` where the body knows its coverage
    def perform(self, action: Action, alive: Alive) -> bool: ...
    def release_all(self) -> None: ...
    def on_physical_input(self, callback: Callable[[], None]) -> None: ...
