"""Action lines to `Action`, one complete line at a time. Grammar: core/__init__.py.

A line counts only once its newline has arrived. Anything that does not match the
grammar exactly is refused with a reason code and never repaired or guessed.
Refusals carry no line content, so they are safe to log.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from .model import Action, Control

# Kinds that send input events to the desktop.
POINTER = frozenset({"click", "double", "right", "move", "drag", "scroll"})
INPUT = POINTER | {"type", "key"}
# Kinds drawn by the HUD over the frame; they never send input.
OVERLAY = frozenset({"point", "circle", "note", "clear"})
# Kinds that end the turn.
TERMINAL = frozenset({"look", "ask", "done", "fail"})
KINDS = INPUT | OVERLAY | TERMINAL | {"wait", "say", "review"}
# Kinds that may follow from speech that is not final (rule 5): nothing here
# changes the state of an application. Not scroll: over a slider, spin button,
# combo box or volume control a wheel notch changes a value.
REVERSIBLE = frozenset({"move", "wait", "look", "say", "ask", "review"}) | OVERLAY

MAX_LINE = 4096
MAX_WAIT = 2000
MAX_SCROLL = 40  # wheel notches on each axis

_N = r"(\d{1,6})"
_S = r"(-?\d{1,6})"
_TEXT = r"(\S.*)"
# C0 and C1 control characters and DEL.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_PATTERNS: dict[str, re.Pattern[str]] = {
    "click": re.compile(rf"click (?:{_N} {_N}|#{_N})"),
    "double": re.compile(rf"double (?:{_N} {_N}|#{_N})"),
    "right": re.compile(rf"right (?:{_N} {_N}|#{_N})"),
    "move": re.compile(rf"move {_N} {_N}"),
    "drag": re.compile(rf"drag {_N} {_N} {_N} {_N}"),
    "scroll": re.compile(rf"scroll {_N} {_N} {_S} {_S}"),
    "type": re.compile(r"type (.+)", re.DOTALL),
    "key": re.compile(r"key ([A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*)"),
    "wait": re.compile(rf"wait {_N}"),
    "look": re.compile(r"look"),
    "clear": re.compile(r"clear"),
    "ask": re.compile(rf"ask {_TEXT}"),
    "say": re.compile(rf"say {_TEXT}"),
    "review": re.compile(rf"review {_TEXT}"),
    "done": re.compile(rf"done {_TEXT}"),
    "fail": re.compile(rf"fail {_TEXT}"),
    "point": re.compile(rf"point {_N} {_N} {_TEXT}"),
    "note": re.compile(rf"note {_N} {_N} {_TEXT}"),
    "circle": re.compile(rf"circle {_N} {_N} {_N} {_N}"),
}


@dataclass(frozen=True)
class Refusal:
    """A line that was not accepted. `reason` is a fixed code, `line` its number."""

    reason: str
    line: int


REFUSAL_REASONS = frozenset(
    {"unknown-verb", "bad-arguments", "bad-escape", "too-long", "incomplete", "too-long-wait", "too-far"}
)


class Malformed(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def unescape(text: str) -> str:
    r"""Undo the `type` escapes: `\n` is a newline, `\\` a backslash, nothing else."""
    out: list[str] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        if i + 1 >= len(text):
            raise Malformed("bad-escape")
        nxt = text[i + 1]
        if nxt == "n":
            out.append("\n")
        elif nxt == "\\":
            out.append("\\")
        else:
            raise Malformed("bad-escape")
        i += 2
    return "".join(out)


def parse_line(line: str, frame_id: int, generation: int) -> Action | None:
    """One complete line, without its newline, to an `Action`.

    Returns None for a blank line. Raises `Malformed` for anything else that is
    not in the grammar.
    """
    if line.endswith("\r"):
        line = line[:-1]
    if len(line) > MAX_LINE:
        raise Malformed("too-long")
    line = line.lstrip(" \t")
    verb = line.split(" ", 1)[0]
    if verb != "type":
        line = line.rstrip(" \t")
    if not line:
        return None
    pattern = _PATTERNS.get(verb)
    if pattern is None:
        raise Malformed("unknown-verb")
    match = pattern.fullmatch(line)
    if match is None:
        raise Malformed("bad-arguments")
    groups = [g for g in match.groups() if g is not None]
    args: tuple[int | str, ...]
    if verb in ("click", "double", "right"):
        if match.group(3) is not None:
            args = ("#", int(match.group(3)))
        else:
            args = (int(groups[0]), int(groups[1]))
    elif verb == "type":
        if _CONTROL.search(groups[0]):
            # A raw CR, tab, backspace or escape would be typed as that key: only
            # the escaped `\n` may put a line break into typed text.
            raise Malformed("bad-arguments")
        text = unescape(groups[0])
        if not text:
            raise Malformed("bad-arguments")
        args = (text,)
    elif verb == "key":
        args = (groups[0],)
    elif verb == "wait":
        ms = int(groups[0])
        if ms > MAX_WAIT:
            raise Malformed("too-long-wait")
        args = (ms,)
    elif verb == "scroll":
        args = tuple(int(g) for g in groups)
        if abs(int(args[2])) > MAX_SCROLL or abs(int(args[3])) > MAX_SCROLL:
            raise Malformed("too-far")  # never shortened: the model is told and looks again
    elif verb in ("point", "note"):
        args = (int(groups[0]), int(groups[1]), groups[2])
    elif verb in ("ask", "say", "review", "done", "fail"):
        args = (groups[0],)
    else:
        args = tuple(int(g) for g in groups)
    return Action(verb, args, frame_id, generation)


class LineParser:
    """Incremental parser over streamed text for one turn.

    `feed` returns the actions and refusals completed by a chunk, in order. A line
    over `MAX_LINE` is refused once and skipped up to its newline. `finish`
    refuses a last line that never received its newline.
    """

    def __init__(self, frame_id: int, generation: int):
        self.frame_id = frame_id
        self.generation = generation
        self._buffer = ""
        self._number = 0
        self._skipping = False

    def feed(self, chunk: str) -> list[Action | Refusal]:
        out: list[Action | Refusal] = []
        self._buffer += chunk
        while True:
            end = self._buffer.find("\n")
            if end < 0:
                break
            line, self._buffer = self._buffer[:end], self._buffer[end + 1 :]
            if self._skipping:
                self._skipping = False
                continue
            self._number += 1
            item = self._parse(line)
            if item is not None:
                out.append(item)
        if not self._skipping and len(self._buffer) > MAX_LINE:
            self._number += 1
            out.append(Refusal("too-long", self._number))
            self._buffer = ""
            self._skipping = True
        elif self._skipping:
            self._buffer = ""
        return out

    def finish(self) -> list[Action | Refusal]:
        rest, self._buffer = self._buffer, ""
        if self._skipping or not rest.strip():
            return []
        self._number += 1
        return [Refusal("incomplete", self._number)]

    def _parse(self, line: str) -> Action | Refusal | None:
        try:
            return parse_line(line, self.frame_id, self.generation)
        except Malformed as error:
            return Refusal(error.reason, self._number)


def control_by_number(controls: Sequence[Control], number: int) -> Control | None:
    for control in controls:
        if control.number == number:
            return control
    return None


def center(box: tuple[int, int, int, int]) -> tuple[int, int]:
    left, top, width, height = box
    return left + width // 2, top + height // 2


def points(action: Action, controls: Sequence[Control] = ()) -> list[tuple[int, int]]:
    """Image-pixel points an input action touches. Empty for focus-bound input."""
    args = action.args
    if action.kind in ("click", "double", "right"):
        if args[0] == "#":
            control = control_by_number(controls, int(args[1]))
            return [] if control is None else [center(control.box)]
        return [(int(args[0]), int(args[1]))]
    if action.kind in ("move", "scroll", "point", "note"):
        return [(int(args[0]), int(args[1]))]
    if action.kind in ("drag", "circle"):
        return [(int(args[0]), int(args[1])), (int(args[2]), int(args[3]))]
    return []


def resolve(action: Action, controls: Sequence[Control], frame_id: int | None = None) -> Action:
    """Replace `#N` with the center of control N in image pixels; optionally rebind the frame.

    Raises KeyError when the control is not among `controls`.
    """
    args = action.args
    if action.kind in ("click", "double", "right") and args and args[0] == "#":
        control = control_by_number(controls, int(args[1]))
        if control is None:
            raise KeyError(args[1])
        args = center(control.box)
    return Action(action.kind, tuple(args), action.frame_id if frame_id is None else frame_id, action.generation)
