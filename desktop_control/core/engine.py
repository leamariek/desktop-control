"""The engine: one request at a time, streamed into actions, every rule of core/__init__.py enforced.

Threads. One worker thread runs turns: frame, brain stream, guard, body. Stop,
`request`, `approve`, `decline` and physical input arrive on other threads. They
never perform input; they raise the generation (when they cancel), notify the
worker and release what is held.

Generation. Every action belongs to the generation that was current when its turn
began. `alive()` for the body is `generation unchanged`, read without a lock, so
it turns false the instant Stop, a redirect or a takeover raises it. The worker
checks the generation after every streamed chunk, before every action and after
every `perform`; a late line of a cancelled stream is dropped unread, and when a
perform returns after cancellation the worker releases everything again, which
covers an event that was in flight when Stop released.

Internal cuts (a refusal, a stale target, a review) end the turn without raising
the generation: the worker alone performs input, so closing the stream there is
enough to make the rest of the turn unreachable.
"""

from __future__ import annotations

import builtins
import ctypes
import itertools
import math
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from . import actions
from .actions import LineParser, Refusal
from .brain import BrainError
from .guard import Context, Guard, _hit
from .model import Action, Body, Box, Brain, Control, Frame
from .x11 import XError

STATES = frozenset({"idle", "running", "paused", "review", "asking", "listening", "closed"})

NOTE_TAKEOVER = "The user used the mouse or keyboard and has paused. Fresh frame; continue from what you see."
NOTE_LOOK = "Fresh frame."
NOTE_STALE = "The screen changed around the target of `{kind}`; it was not performed. Fresh frame."
NOTE_REFUSED = "Line {line} was refused ({reason}); nothing after it ran. Fresh frame."
NOTE_GUARD = "`{kind}` was refused ({reason}); nothing after it ran. Fresh frame."
NOTE_INCOMPLETE = "`{kind}` did not complete; it is not repeated. Fresh frame."
NOTE_APPROVED = "The user approved `{kind}` and it was performed. Fresh frame."
NOTE_APPROVED_STALE = "The user approved `{kind}`, but the screen had changed around its target; not performed. Fresh frame."
NOTE_NO_END = "Your reply ended without look, ask, done or fail. Fresh frame."
NOTE_BRAIN_RETRY = "Your last reply broke off; nothing after its last performed action ran. Fresh frame."
NOTE_NO_KEY = "There is no key `{key}`; it was not pressed and nothing after it ran. Fresh frame."
# Guard refusals that tell the model what to do instead.
GUARD_NOTES = {
    "no-text-field": "The keyboard is on something that is pressed, not on a text field: click the field first. Fresh frame.",
    "enter-may-send": (
        "Enter may send here. For a line break in a longer text write \\n inside type."
        " To send, click the button or write review first. Fresh frame."
    ),
}
# What the HUD shows when the engine itself fails.
FAIL_SCREEN = "Could not see the screen"
FAIL_ERROR = "Stopped by an error"

# After input, the next turn's picture waits until two pictures this far apart agree, for at most `SETTLE_MOST`.
SETTLE_STEP = 0.08
SETTLE_MOST = 0.4
# How far a named target may move and still count as the same (rule 3).
TARGET_SLACK = 4
# Where the page or the window alone answers for a click, it is asked again this much later (rule 4).
ASK_AGAIN = 0.15

# BrainError kinds (brain.py) and what the HUD shows for each. The plan-limit
# text Claude Code reports may replace the refused line.
BRAIN_ERRORS = {
    "start": "{who} could not start.",
    "stall": "{who} stopped responding.",
    "crash": "{who} ended unexpectedly.",
    "refused": "{who} did not take the turn.",
}
RETRY_BRAIN_ERRORS = frozenset({"stall", "crash"})

Matcher = Callable[[Frame, Frame, Action, Sequence[Control]], bool]


def region_matches(
    old: Frame,
    new: Frame,
    action: Action,
    controls: Sequence[Control],
    radius: int = 24,
    tolerance: float = 10.0,
) -> bool:
    """Whether `new` still shows what `old` showed around the action's target (rule 3).

    The focused window, size and scale must be equal. For a positional action the
    pixels in a square of `radius` around each target point must agree within
    `tolerance` (mean absolute difference per channel, 0 to 255, absorbs JPEG
    noise). Frames are decoded through the system gdk-pixbuf, the library the X11
    body encodes them with; a frame it cannot decode never matches.
    """
    if new.window != old.window or (new.width, new.height, new.scale) != (old.width, old.height, old.scale):
        return False
    pts = actions.points(action, controls)
    if not pts or new.jpeg == old.jpeg:
        return True
    a, b = decode_jpeg(old.jpeg), decode_jpeg(new.jpeg)
    if a is None or b is None or a.size != b.size:
        return False
    width, height = a.size
    for x, y in pts:
        box = (max(0, x - radius), max(0, y - radius), min(width, x + radius + 1), min(height, y + radius + 1))
        if box[0] >= box[2] or box[1] >= box[3]:
            return False
        if max(_mean_difference(a, b, box)) > tolerance:
            return False
    return True


@dataclass(frozen=True)
class Pixels:
    """A decoded frame: packed rows of `channels` bytes per pixel, `stride` bytes apart."""

    size: tuple[int, int]
    channels: int
    stride: int
    data: bytes


def _mean_difference(a: Pixels, b: Pixels, box: Box) -> list[float]:
    """Mean absolute difference per RGB channel over `box` (left, top, right, bottom)."""
    left, top, right, bottom = box
    sums = [0, 0, 0]
    for y in range(top, bottom):
        ra = a.data[y * a.stride + left * a.channels : y * a.stride + right * a.channels]
        rb = b.data[y * b.stride + left * b.channels : y * b.stride + right * b.channels]
        for c in range(3):
            sums[c] += sum(abs(p - q) for p, q in zip(ra[c :: a.channels], rb[c :: b.channels]))
    count = (right - left) * (bottom - top)
    return [total / count for total in sums]


class _GdkPixbuf:
    """The JPEG decoder of the system gdk-pixbuf, bound once through ctypes."""

    _loaded: "_GdkPixbuf | None | bool" = False
    _lock = threading.Lock()

    @classmethod
    def get(cls) -> "_GdkPixbuf | None":
        with cls._lock:
            if cls._loaded is False:
                try:
                    cls._loaded = cls()
                except (OSError, AttributeError):
                    cls._loaded = None
            return cls._loaded  # type: ignore[return-value]

    def __init__(self) -> None:
        p = ctypes.CDLL("libgdk_pixbuf-2.0.so.0")
        gobject = ctypes.CDLL("libgobject-2.0.so.0")
        glib = ctypes.CDLL("libglib-2.0.so.0")
        vp, i, sz = ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t

        def bind(lib, name, restype, *argtypes):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = restype, list(argtypes)
            return fn

        self.new = bind(p, "gdk_pixbuf_loader_new", vp)
        self.write = bind(p, "gdk_pixbuf_loader_write", i, vp, ctypes.c_char_p, sz, ctypes.POINTER(vp))
        self.close = bind(p, "gdk_pixbuf_loader_close", i, vp, ctypes.POINTER(vp))
        self.pixbuf = bind(p, "gdk_pixbuf_loader_get_pixbuf", vp, vp)
        self.width = bind(p, "gdk_pixbuf_get_width", i, vp)
        self.height = bind(p, "gdk_pixbuf_get_height", i, vp)
        self.channels = bind(p, "gdk_pixbuf_get_n_channels", i, vp)
        self.bits = bind(p, "gdk_pixbuf_get_bits_per_sample", i, vp)
        self.stride = bind(p, "gdk_pixbuf_get_rowstride", i, vp)
        self.pixels = bind(p, "gdk_pixbuf_get_pixels", vp, vp)
        self.unref = bind(gobject, "g_object_unref", None, vp)
        self.error_free = bind(glib, "g_error_free", None, vp)

    def decode(self, data: bytes) -> Pixels | None:
        loader = self.new()
        if not loader:
            return None
        try:
            error = ctypes.c_void_p()
            written = self.write(loader, data, len(data), ctypes.byref(error))
            closed = self.close(loader, ctypes.byref(error)) if written else 0
            if error:
                self.error_free(error)
            if not (written and closed):
                return None
            pixbuf = self.pixbuf(loader)  # owned by the loader
            if not pixbuf:
                return None
            width, height = self.width(pixbuf), self.height(pixbuf)
            channels, stride = self.channels(pixbuf), self.stride(pixbuf)
            if width <= 0 or height <= 0 or channels < 3 or self.bits(pixbuf) != 8:
                return None
            raw = ctypes.string_at(self.pixels(pixbuf), stride * (height - 1) + width * channels)
            return Pixels((width, height), channels, stride, raw)
        finally:
            self.unref(loader)


def decode_jpeg(data: bytes) -> Pixels | None:
    """Decoded pixels of a JPEG frame, or None when it cannot be decoded here."""
    if sys.platform == "win32":
        from PySide6.QtGui import QImage
        image = QImage.fromData(data).convertToFormat(QImage.Format.Format_RGB888)
        return None if image.isNull() else Pixels((image.width(), image.height()), 3, image.bytesPerLine(), bytes(image.constBits()))
    codec = _GdkPixbuf.get()
    return None if codec is None else codec.decode(data)


class EventLog:
    """Diagnostic log under rule 6: kinds, timings, verdicts and codes only.

    Every string value must belong to a fixed vocabulary; anything else is stored
    as "redacted", so typed text, control names or window titles cannot enter it
    even by mistake.
    """

    def __init__(self, clock: Callable[[], float], vocabulary: frozenset[str]):
        self._clock = clock
        self._start = clock()
        self._vocabulary = vocabulary
        self._lock = threading.Lock()
        self.entries: list[dict[str, Any]] = []

    def record(self, event: str, /, **fields: Any) -> None:
        entry: dict[str, Any] = {"t": round(self._clock() - self._start, 4), "event": self._safe(event)}
        for key, value in fields.items():
            if isinstance(value, bool) or isinstance(value, (int, float)):
                entry[key] = value
            elif isinstance(value, str):
                entry[key] = self._safe(value)
            else:
                entry[key] = "redacted"
        with self._lock:
            self.entries.append(entry)

    def _safe(self, value: str) -> str:
        return value if value in self._vocabulary else "redacted"


LOG_EVENTS = frozenset(
    {
        "start", "request", "redirect", "stop", "takeover", "resume", "turn", "first-chunk", "line-refused",
        "verdict", "performed", "incomplete", "dropped-stale", "cancelled-in-flight", "review-pending",
        "approved", "declined", "expired", "ended", "error", "announce", "overlay", "say", "wait", "close",
        "turn-limit", "refusal-limit", "no-end", "brain-error", "retry",
    }
) | frozenset(BRAIN_ERRORS) | frozenset(
    name for name, value in vars(builtins).items() if isinstance(value, type) and issubclass(value, BaseException)
)


@dataclass
class _Job:
    message: str
    final: bool
    generation: int
    resume: bool = False
    words: bool = False  # a resumed job that still carries the words of the request


@dataclass
class _Review:
    """A question to the person. `action`, `frame` and `controls` are what the model
    planned on (the HUD draws from them); `judged`, `seen` and `offered` are what
    the question is about, and an approved action is performed against those."""

    token: int
    action: Action
    frame: Frame
    controls: Sequence[Control]
    generation: int
    reason: str
    judged: Action
    seen: Frame
    offered: Sequence[Control]
    at: Control | None = None  # what the application reports at the target in `seen`
    focus: Control | None = None  # what had the keyboard in `seen`
    decision: str | None = None


@dataclass
class _Turn:
    """What one streamed turn ended with."""

    kind: str  # "look", "end", "review", "dead"
    note: str = NOTE_LOOK
    review: _Review | None = None
    refused: bool = False


# Keys that leave the keyboard focus where the last click put it.
FOCUS_KEEPS = frozenset(
    {"enter", "return", "backspace", "delete", "space", "left", "right", "up", "down", "home", "end",
     "ctrl+home", "ctrl+end", "ctrl+a", "ctrl+c", "ctrl+x", "ctrl+v", "ctrl+z", "ctrl+s"}
)


class Engine:
    """Session, generation, Stop, takeover, review and event log.

    `on_event(kind, data)` feeds the HUD: say, ask, done, fail, review, overlay and
    state changes. Unlike the log it may carry text, and it is never written to disk
    by the engine. It may run under the engine lock: it must return at once and hand
    work to its own thread.
    """

    def __init__(
        self,
        brain: Brain,
        body: Body,
        guard: Guard | None = None,
        *,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        matcher: Matcher = region_matches,
        rest: float = 1.5,
        settle: float = 0.08,
        review_timeout: float = 120.0,
        max_turns: int = 40,
        max_refusals: int = 3,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.brain = brain
        self.body = body
        self.guard = guard or Guard()
        self.rest = rest
        self.settle = settle
        self.review_timeout = review_timeout
        self.max_turns = max_turns
        self.max_refusals = max_refusals
        self._on_event = on_event
        self._matcher = matcher
        self._clock = clock
        from .guard import REASONS

        self.log = EventLog(
            clock,
            LOG_EVENTS | actions.KINDS | actions.REFUSAL_REASONS | REASONS | STATES | frozenset(GUARD_NOTES)
            | {"allow", "review", "refuse", "look", "end", "dead", "done", "fail", "ask"},
        )
        self._cv = threading.Condition(threading.RLock())
        self._generation = 0
        self._job: _Job | None = None
        self._review: _Review | None = None
        self._streaming = False
        self._glance = False
        self._glanced: tuple[Frame, Any, list[Control]] | None = None
        self._last_physical = -math.inf
        self._unheard = ""  # the words of a request, until the first piece of its answer arrives
        self._held = False  # the person is speaking: no turn starts
        self._announced = False  # the model wrote `review`, and no question has come of it yet
        self._input_at = -math.inf  # the last input we performed, until the next turn's picture settles
        self._landed: tuple[str, Control] | None = None  # window and element of the last click
        self._closed = False
        self._state = "idle"
        self._tokens = itertools.count(1)
        self._thread: threading.Thread | None = None

    # Public surface, safe from any thread.

    @property
    def state(self) -> str:
        return self._state

    @property
    def generation(self) -> int:
        return self._generation

    def start(self) -> None:
        self.brain.start()
        self.body.on_physical_input(self.physical_input)
        self._thread = threading.Thread(target=self._work, name="desktop-engine", daemon=True)
        self._thread.start()
        self.log.record("start")

    def request(self, text: str, final: bool = True) -> int:
        """Start a request, replacing whatever runs (a redirect). Returns its generation."""
        with self._cv:
            if self._closed:
                raise RuntimeError("engine closed")
            redirect = self._state in ("running", "paused", "review")
            if self._state == "idle":
                # A new task: the brain carries nothing of the last one. An answer to
                # `ask`, final speech after `listening` and a redirect continue it.
                start_task = getattr(self.brain, "start_task", None)
                if start_task is not None:
                    start_task(text)
            generation = self._raise()
            self._last_physical = -math.inf  # asking is the person's go: only what follows is a takeover
            self._job = _Job(text, final, generation)
            self._unheard, self._held, self._announced = text, False, False
            self._set_state("running")
            streaming = self._streaming
            self._cv.notify_all()
        self.log.record("redirect" if redirect else "request", final=final, generation=generation)
        if redirect:
            self._quiesce(streaming)
        return generation

    def glance(self) -> None:
        """Someone is about to ask. Read the screen now: if it stays as it is, the first turn starts at once."""
        with self._cv:
            if self._state == "idle":
                self._glance = True
                self._cv.notify_all()

    def stop(self) -> None:
        """Rule 1: raise the generation, release everything held, interrupt the brain."""
        with self._cv:
            self._raise()
            self._job, self._unheard, self._held, self._announced = None, "", False, False
            streaming = self._streaming
            if not self._closed:
                self._set_state("idle")
            self._cv.notify_all()
        self.log.record("stop")
        self._quiesce(streaming)

    def physical_input(self) -> None:
        """Rule 2. Called by the body for input it did not send itself, from any thread."""
        with self._cv:
            self._last_physical = self._clock()
            take = self._state in ("running", "paused") and not self._closed
            if take:
                current = self._job
                generation = self._raise()
                final = current.final if current is not None else self._final
                # Words the AI has not begun to answer go with the note, or the request would be lost.
                note = f"{self._unheard}\n\n({NOTE_TAKEOVER})" if self._unheard else NOTE_TAKEOVER
                self._job = _Job(note, final, generation, resume=True, words=bool(self._unheard))
                self._set_state("paused")
                streaming = self._streaming
            self._cv.notify_all()
        if take:
            self.log.record("takeover", generation=generation)
            self._quiesce(streaming)

    def hold(self, on: bool) -> None:
        """The person is speaking to us. While running or paused this takes over as
        physical input does, and no turn starts until it is switched off. An open
        question is left alone."""
        with self._cv:
            take = on and self._state in ("running", "paused") and not self._closed
            self._held = take
            self._cv.notify_all()
        if take:
            self.physical_input()

    def approve(self, token: int) -> bool:
        return self._decide(token, "approved")

    def decline(self, token: int) -> bool:
        return self._decide(token, "declined")

    def close(self) -> None:
        self.stop()
        with self._cv:
            self._closed = True
            self._set_state("closed")
            self._cv.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.brain.close()
        self.log.record("close")

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """For tests and the HUD: wait until no request is running."""
        with self._cv:
            return self._cv.wait_for(
                lambda: self._job is None and self._state in ("idle", "asking", "listening", "closed"),
                timeout=timeout,
            )

    # Internals. `_raise` and `_set_state` run under the lock.

    _final = True

    def _raise(self) -> int:
        self._generation += 1
        self._landed = None
        self._review = None
        return self._generation

    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self._emit("state", state=state)

    def _current(self, generation: int) -> bool:
        return self._generation == generation and not self._closed

    def _quiesce(self, streaming: bool) -> None:
        self.body.release_all()
        if streaming:
            self.brain.interrupt()

    def _decide(self, token: int, decision: str) -> bool:
        with self._cv:
            review = self._review
            if review is None or review.token != token or not self._current(review.generation):
                return False
            if review.decision is None:
                review.decision = decision
            self._cv.notify_all()
            return True

    def _emit(self, kind: str, /, **data: Any) -> None:
        if self._on_event is not None:
            try:
                self._on_event(kind, data)
            except Exception:
                pass

    def _end(self, generation: int, state: str, outcome: str) -> None:
        with self._cv:
            if self._current(generation) and self._job is None:
                self._set_state(state)
                self._cv.notify_all()
        self.log.record("ended", outcome=outcome, generation=generation)

    # Worker.

    def _work(self) -> None:
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._job is not None or self._closed or self._glance)
                if self._closed:
                    return
                glance, self._glance = self._glance and self._job is None, False
            if glance:
                try:
                    frame = self.body.frame()
                    self._glanced = (frame, self.body.controls(frame), self._elsewhere(frame))
                except Exception as error:
                    self.log.record("glance", type=type(error).__name__)
                continue
            with self._cv:
                if self._job is None:
                    continue
                job, self._job = self._job, None
                self._final = job.final
            try:
                self._run(job)
            except Exception as error:  # never leave anything held after a fault
                self.log.record("error", generation=job.generation, type=type(error).__name__)
                try:
                    self.body.release_all()
                finally:
                    with self._cv:
                        current = self._current(job.generation)
                    if current:
                        self._emit("fail", text=FAIL_SCREEN if isinstance(error, XError) else FAIL_ERROR)
                    self._end(job.generation, "idle", "fail")
            finally:
                with self._cv:
                    if self._current(job.generation) and self._job is None and self._state in ("running", "paused"):
                        self._set_state("idle")
                    self._cv.notify_all()

    def _same(self, old: Frame, new: Frame) -> bool:
        if (old.window, old.width, old.height, old.scale) != (new.window, new.width, new.height, new.scale):
            return False
        same = getattr(self.body, "same_picture", None)
        return old.jpeg == new.jpeg or bool(same and same(old, new))

    def _settled_frame(self, generation: int) -> Frame:
        """The next turn's picture. Right after input, wait until two pictures
        `SETTLE_STEP` apart agree, at most `SETTLE_MOST`: the application is still
        drawing what the input did, and the controls read next must match it."""
        frame = self.body.frame()
        if self._input_at == -math.inf:
            return frame
        self._input_at = -math.inf
        deadline = self._clock() + SETTLE_MOST
        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                return frame
            with self._cv:
                if self._cv.wait_for(lambda: not self._current(generation), timeout=min(SETTLE_STEP, remaining)):
                    return frame
            later = self.body.frame()
            if self._same(frame, later):
                return later
            frame = later

    def _wait_rest(self, generation: int) -> bool:
        """Rule 2: no turn starts and no approved action runs within `rest` of physical input."""
        with self._cv:
            while self._current(generation):
                if self._held:
                    self._cv.wait()
                    continue
                remaining = self._last_physical + self.rest - self._clock()
                if remaining <= 0:
                    return True
                self._cv.wait(remaining)
            return False

    def _run(self, job: _Job) -> None:
        generation = job.generation
        message = job.message
        turns = 0
        refusals = 0
        retried = False
        while True:
            if not self._wait_rest(generation):
                return
            with self._cv:
                if not self._current(generation):
                    return
                self._set_state("running")
            if job.resume and turns == 0:
                self.log.record("resume", generation=generation)
            if turns >= self.max_turns:
                self.log.record("turn-limit", generation=generation)
                self._emit("fail", text="turn limit reached")
                self._end(generation, "idle", "fail")
                return
            turns += 1
            frame = self._settled_frame(generation)
            glanced, self._glanced = self._glanced, None
            first = turns == 1 and (not job.resume or job.words)
            if glanced and self._same(glanced[0], frame):
                hints, others = glanced[1], glanced[2]      # not a pixel has changed since
            else:
                hints = self.body.controls(frame)
                others = self._elsewhere(frame) if first else []
            controls = list(hints)
            if first and others:
                # Other windows, for the AI only: the guard reads the window in front afresh.
                start = max((c.number for c in controls), default=0) + 1
                controls += [replace(c, number=n) for n, c in enumerate(others, start)]
            if not self._current(generation):
                return
            self.log.record("turn", generation=generation, number=turns)
            # What the guard may rely on for this turn. A plain sequence from the
            # body says nothing about its coverage, so it counts as incomplete.
            state: dict[str, Any] = {
                "input_at": -math.inf,
                "performed": 0,
                "complete": bool(getattr(hints, "complete", False)),
                "active": getattr(hints, "active", None),
            }
            try:
                result = self._turn(job, generation, message, frame, controls, state)
            except BrainError as error:
                if not self._current(generation):
                    return
                kind = error.kind if error.kind in BRAIN_ERRORS else "crash"
                self.log.record("brain-error", kind=kind, generation=generation)
                if kind in RETRY_BRAIN_ERRORS and not retried:
                    # The brain starts a fresh process carrying the task state; one
                    # more turn on a fresh frame. A turn that already performed input
                    # is not replayed: the model is told where it broke off.
                    retried = True
                    self.log.record("retry", kind=kind, generation=generation)
                    if state["performed"]:
                        message = NOTE_BRAIN_RETRY
                    continue
                self.body.release_all()
                self._emit("fail", text=self._brain_reason(error, kind))
                self._end(generation, "idle", "fail")
                return
            retried = False
            if result.kind == "dead":
                return
            if result.kind == "end":
                return
            if result.refused:
                refusals += 1
                if refusals >= self.max_refusals:
                    self.log.record("refusal-limit", generation=generation)
                    self._emit("fail", text="too many refused actions")
                    self._end(generation, "idle", "fail")
                    return
            else:
                refusals = 0
            if result.kind == "review":
                assert result.review is not None
                note = self._await_review(job, result.review)
                if note is None:
                    return
                message = note
                continue
            message = result.note

    def _brain_reason(self, error: BrainError, kind: str) -> str:
        """Plain words for the HUD. Only a plan-limit report passes through verbatim."""
        if kind == "refused":
            text = str(error)
            detail = text.split(": ", 1)[1] if ": " in text else ""
            if "limit" in detail.lower():
                return detail
        return BRAIN_ERRORS[kind].format(who=getattr(self.brain, "name", "Claude"))

    def _turn(
        self, job: _Job, generation: int, message: str, frame: Frame, controls: list[Control], state: dict[str, Any]
    ) -> _Turn:
        parser = LineParser(frame.id, generation)
        with self._cv:
            if not self._current(generation):
                return _Turn("dead")
            self._streaming = True
        result: _Turn | None = None
        stream = None
        first = True
        sent = self._clock()
        try:
            stream = iter(self.brain.send(message, frame, controls))
            for chunk in stream:
                if not self._current(generation):
                    result = _Turn("dead")
                    break
                if first:
                    first = False
                    with self._cv:
                        if self._current(generation):
                            self._unheard = ""  # the AI has the words now
                    self.log.record("first-chunk", generation=generation, after=round(self._clock() - sent, 4))
                for item in parser.feed(chunk):
                    result = self._handle(item, job, generation, frame, controls, state)
                    if result is not None:
                        break
                if result is not None:
                    break
            else:
                if not self._current(generation):
                    result = _Turn("dead")
                else:
                    for item in parser.finish():
                        result = self._handle(item, job, generation, frame, controls, state)
                        if result is not None:
                            break
        finally:
            with self._cv:
                self._streaming = False
            if result is not None and stream is not None:
                # The rest of this reply must never run: stop the brain and drop the stream.
                self.brain.interrupt()
                close = getattr(stream, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception:
                        pass
        if result is None:
            if not self._current(generation):
                return _Turn("dead")
            self.log.record("no-end", generation=generation)
            return _Turn("look", NOTE_NO_END)
        return result

    def _handle(
        self,
        item: Action | Refusal,
        job: _Job,
        generation: int,
        frame: Frame,
        controls: list[Control],
        state: dict[str, Any],
    ) -> _Turn | None:
        """One parsed line. Returns how the turn ends, or None to keep reading."""
        if not self._current(generation):
            return _Turn("dead")
        if isinstance(item, Refusal):
            self.log.record("line-refused", reason=item.reason, line=item.line, generation=generation)
            return _Turn("look", NOTE_REFUSED.format(line=item.line, reason=item.reason), refused=True)
        action = item
        kind = action.kind
        if kind == "review":
            with self._cv:
                if self._current(generation):
                    self._announced = True
            self.log.record("announce", generation=generation)
            self._emit("announce", text=action.args[0])
            return None
        if kind == "say":
            self.log.record("say", generation=generation)
            self._emit("say", text=action.args[0])
            return None
        if kind == "wait":
            ms = int(action.args[0])
            self.log.record("wait", ms=ms, generation=generation)
            with self._cv:
                self._cv.wait_for(lambda: not self._current(generation), timeout=ms / 1000)
            return _Turn("dead") if not self._current(generation) else None
        if kind == "look":
            return _Turn("look", NOTE_LOOK)
        if kind in ("done", "fail", "ask"):
            self.log.record(kind, generation=generation)
            self._emit(kind, text=action.args[0])
            self._end(generation, "asking" if kind == "ask" else "idle", kind)
            return _Turn("end")

        judged, seen, offered = action, frame, controls
        if kind == "key":
            can_press = getattr(self.body, "can_press", None)
            if can_press is not None and not can_press(str(action.args[0])):
                self.log.record("line-refused", reason="bad-arguments", kind=kind, generation=generation)
                return _Turn("look", NOTE_NO_KEY.format(key=action.args[0]), refused=True)
        if kind in actions.INPUT:
            # Judge every input on what the screen offers now: the model took time to
            # answer, an earlier action may have changed the screen, and browsers report
            # page controls late. Where it lands is checked against the planned frame in
            # `_perform`.
            with self._cv:
                self._cv.wait_for(
                    lambda: not self._current(generation),
                    timeout=max(0.0, state["input_at"] + self.settle - self._clock()),
                )
            if not self._current(generation):
                return _Turn("dead")
            if kind in ("click", "double", "right") and action.args[0] == "#":
                if actions.control_by_number(controls, int(action.args[1])) is None:
                    return _Turn("look", NOTE_GUARD.format(kind=kind, reason="unknown-control"), refused=True)
            seen = self.body.frame()
            if seen.window != frame.window:
                # Not the window the model planned on: nothing to judge, nothing to ask about.
                self.log.record("dropped-stale", kind=kind, generation=generation)
                return _Turn("look", NOTE_STALE.format(kind=kind))
            hints = self.body.controls(seen)
            if not self._current(generation):
                return _Turn("dead")
            offered = list(hints)
            state["complete"] = bool(getattr(hints, "complete", False))
            state["active"] = getattr(hints, "active", None)
            judged = actions.resolve(action, controls, frame_id=seen.id)
        context = self._context(job, seen, offered, state)
        verdict = self.guard.check(judged, context)
        if verdict.kind == "review" and self.guard.unanswered(judged, context):
            # Only the page or the window answered: a page may not yet report a button it already shows.
            # The page twice is an empty spot only where the first reading found nothing either.
            first, empty = verdict, self.guard.empty(judged, verdict, context)
            with self._cv:
                self._cv.wait_for(lambda: not self._current(generation), timeout=ASK_AGAIN)
            if not self._current(generation):
                return _Turn("dead")
            seen = self.body.frame()
            if seen.window != frame.window:
                self.log.record("dropped-stale", kind=kind, generation=generation)
                return _Turn("look", NOTE_STALE.format(kind=kind))
            hints = self.body.controls(seen)
            if not self._current(generation):
                return _Turn("dead")
            offered = list(hints)
            state["complete"] = bool(getattr(hints, "complete", False))
            state["active"] = getattr(hints, "active", None)
            judged = actions.resolve(action, controls, frame_id=seen.id)
            context = replace(self._context(job, seen, offered, state), again=empty)
            verdict = self.guard.check(judged, context)
            if verdict.kind == "review" and verdict.reason == "unidentified-target":
                verdict = first     # the second reading knows less: the question says what the first one found
        self.log.record("verdict", kind=kind, verdict=verdict.kind, reason=verdict.reason, generation=generation)
        if verdict.kind == "refuse":
            if verdict.reason == "partial-speech":
                self._end(generation, "listening", "refuse")
                return _Turn("end")
            note = GUARD_NOTES.get(verdict.reason) or NOTE_GUARD.format(kind=kind, reason=verdict.reason)
            return _Turn("look", note, refused=True)
        if kind in actions.OVERLAY:
            self.log.record("overlay", kind=kind, generation=generation)
            self._emit("overlay", kind=kind, args=actions.resolve(action, controls).args, frame=frame.id)
            return None
        if verdict.kind == "review":
            pts = actions.points(judged, offered)
            if not self._matcher(frame, seen, judged, controls) and not (
                len(pts) == 1
                and self._same_target((frame.window, _hit(controls, *pts[0])), (seen.window, _hit(offered, *pts[0])))
            ):
                # The model planned on something that is no longer there: look again, do not ask.
                self.log.record("dropped-stale", kind=kind, generation=generation)
                return _Turn("look", NOTE_STALE.format(kind=kind))
            review = _Review(
                next(self._tokens), action, frame, controls, generation, verdict.reason, judged, seen, offered,
                at=self._ask_body("probe", seen, *pts[0]) if len(pts) == 1 else None,
                focus=self._focus(seen) if kind in ("key", "type") else None,
            )
            self._announced = False  # the announcement led to this question
            return _Turn("review", review=review)
        landing = None
        if kind in ("click", "double"):
            landing = self._ask_body("probe", seen, *actions.points(judged, offered)[0])
        outcome = self._perform(generation, action, frame, controls)
        if outcome in ("performed", "incomplete"):
            if kind in ("click", "double"):
                self._landed = (seen.window, landing) if landing is not None else None
            elif kind != "type" and not (kind == "key" and str(action.args[0]).lower() in FOCUS_KEEPS):
                self._landed = None
            state["input_at"] = self._input_at = self._clock()
            state["performed"] += 1
        if outcome == "dead":
            return _Turn("dead")
        if outcome == "stale":
            return _Turn("look", NOTE_STALE.format(kind=kind))
        if outcome == "incomplete":
            return _Turn("end") if self._barred(generation) else _Turn("look", NOTE_INCOMPLETE.format(kind=kind))
        return None

    def _context(self, job: _Job, seen: Frame, offered: list[Control], state: dict[str, Any]) -> Context:
        """What the guard judges on, the application asked once per point."""
        asked: dict[tuple[int, int], Control | None] = {}

        def probe(x: int, y: int) -> Control | None:
            if (x, y) not in asked:
                asked[x, y] = self._ask_body("probe", seen, x, y)
            return asked[x, y]

        return Context(
            seen,
            offered,
            announced=self._announced,
            final=job.final,
            complete=state["complete"],
            active=state["active"],
            probe=probe,
            focus=lambda: self._focus(seen),
        )

    def _barred(self, generation: int) -> bool:
        """After an input that did not complete: the body says why nothing can reach the window."""
        reason = getattr(self.body, "barred", "")
        if not reason or not isinstance(reason, str):
            return False
        self._emit("fail", text=reason)
        self._end(generation, "idle", "fail")
        return True

    def _elsewhere(self, frame: Frame) -> list[Control]:
        """The controls of the other visible windows, for the AI. None when the body cannot say."""
        read = getattr(self.body, "elsewhere", None)
        try:
            return [c for c in read(frame) if isinstance(c, Control)] if read is not None else []
        except Exception:
            return []

    def _ask_body(self, name: str, *args: Any) -> Control | None:
        """An optional question to the body; no answer leaves the target unidentified."""
        question = getattr(self.body, name, None)
        try:
            return question(*args) if question is not None else None
        except Exception:
            return None

    def _focus(self, frame: Frame) -> Control | None:
        """What has the keyboard, for the guard. Where the application is unsure, where the last click landed."""
        found = self._ask_body("focus", frame)
        if found is None or found.source == "focus-unsure":
            return self._landed_in(frame)
        return found

    @staticmethod
    def _same_target(old: tuple[str, Control | None], new: tuple[str, Control | None]) -> bool:
        """The same window, and at the point the same role and non-empty name, moved by a few pixels at most."""
        (old_window, a), (new_window, b) = old, new
        if old_window != new_window or a is None or b is None or not a.name.strip():
            return False
        moved = max(abs(p - q) for p, q in zip(a.box, b.box))
        return (a.role, a.name) == (b.role, b.name) and moved <= TARGET_SLACK

    def _landed_in(self, frame: Frame) -> Control | None:
        """Where the last click landed, while nothing since could have moved the focus."""
        return self._landed[1] if self._landed is not None and self._landed[0] == frame.window else None

    def _perform(
        self, generation: int, action: Action, frame: Frame, controls: Sequence[Control], review: _Review | None = None
    ) -> str:
        """Last-moment validation, then one action. Returns performed, incomplete, stale or dead.

        An approved action is checked against what the question was about: where the
        pixels around it changed (the pointer over a button), the target the
        application reports there must be the same; a key or text must go to the same
        field."""
        fresh = self.body.frame()
        if not self._current(generation):
            return "dead"
        if not self._matcher(frame, fresh, action, controls) and not self._still_there(review, fresh):
            self.log.record("dropped-stale", kind=action.kind, generation=generation)
            return "stale"
        if review is not None and action.kind in ("key", "type"):
            # The keyboard must be where it was when asked; unknown then and known now is somewhere else.
            now, then = self._focus(fresh), review.focus
            if (now is None) != (then is None) or (
                now is not None and then is not None and (now.role, now.name) != (then.role, then.name)
            ):
                self.log.record("dropped-stale", kind=action.kind, generation=generation)
                return "stale"
        ready = actions.resolve(action, controls, frame_id=fresh.id)
        ready = Action(ready.kind, ready.args, ready.frame_id, generation)
        alive = lambda: self._generation == generation and not self._closed  # noqa: E731
        started = self._clock()
        try:
            ok = self.body.perform(ready, alive)
        finally:
            if not alive():
                # Stop or takeover released while this action ran: release again after
                # its last event, so nothing in flight stays held.
                self.body.release_all()
        took = round(self._clock() - started, 4)
        if not alive():
            self.log.record("cancelled-in-flight", kind=action.kind, took=took, generation=generation)
            return "dead"
        self.log.record("performed" if ok else "incomplete", kind=action.kind, took=took, generation=generation)
        return "performed" if ok else "incomplete"

    def _still_there(self, review: _Review | None, fresh: Frame) -> bool:
        if review is None or review.at is None:
            return False
        pts = actions.points(review.judged, review.offered)
        if len(pts) != 1:
            return False  # a drag is judged by its pixels alone
        return self._same_target((review.seen.window, review.at), (fresh.window, self._ask_body("probe", fresh, *pts[0])))

    def _await_review(self, job: _Job, review: _Review) -> str | None:
        """Pause for the user. Returns the next turn's note, or None when the request ends."""
        generation = review.generation
        with self._cv:
            if not self._current(generation):
                return None
            self._review = review
            self._set_state("review")
        self.log.record("review-pending", kind=review.action.kind, reason=review.reason, generation=generation)
        self._emit(
            "review",
            token=review.token,
            kind=review.action.kind,
            args=review.action.args,
            reason=review.reason,
            frame=review.frame.id,
        )
        with self._cv:
            self._cv.wait_for(
                lambda: review.decision is not None or not self._current(generation),
                timeout=self.review_timeout,
            )
            decision = review.decision
            if not self._current(generation):
                return None
            self._review = None
            if decision is None:
                decision = "expired"
            if decision != "approved":
                self._set_state("idle")
        if decision != "approved":
            self.log.record(decision, kind=review.action.kind, generation=generation)
            self._emit(decision, token=review.token)
            self._end(generation, "idle", decision)
            return None
        self.log.record("approved", kind=review.action.kind, generation=generation)
        # The approving click may itself be physical input: wait for rest, then
        # validate the target against the frame the question was about.
        if not self._wait_rest(generation):
            return None
        with self._cv:
            if not self._current(generation):
                return None
            self._set_state("running")
        outcome = self._perform(generation, review.judged, review.seen, review.offered, review)
        if outcome in ("performed", "incomplete"):
            self._input_at = self._clock()
        if outcome == "dead":
            return None
        if outcome == "stale":
            return NOTE_APPROVED_STALE.format(kind=review.action.kind)
        if outcome == "incomplete":
            return None if self._barred(generation) else NOTE_INCOMPLETE.format(kind=review.action.kind)
        return NOTE_APPROVED.format(kind=review.action.kind)
