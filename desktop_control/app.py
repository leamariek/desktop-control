"""Desktop Control: the ink and the engine in one process.

    python -m desktop_control.app [Claude|Codex|Grok]

Two threads matter. Qt draws the ink and hears the person. The engine runs the AI and acts. The
engine never touches the ink directly: it posts a `Reach` and waits until the drop has arrived, so
what you see is what happens, in that order. Stop and takeover cut every wait short.
"""
from __future__ import annotations

import fcntl
import json
import os
import signal
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QPointF, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from Xlib import XK, X, display

from . import minds
from .core.brain import SYSTEM_PROMPT
from .core.engine import Engine
from .core.model import Action, Alive
from .core.x11 import X11Body, XError, _Stopped, scroll_buttons, to_screen
from .ink.motion import smooth
from .ink.presence import Presence
from .ink.settings import Settings, load, save
from .ink.sound import Voice
from .ink.surface import Hands, Sheet

REST = 1.5
# How the AI shows itself here. The grammar and the rules are the engine's.
MANNERS = SYSTEM_PROMPT + """
You are seen as a drop of ink that points, writes and draws. The user watches you.
- When the answer to a question is on the screen, show it: circle exactly the words or number
  that answer it (a tight box), then note beside it with at most six words of insight, then
  wait 1600, then done. Never circle a whole table.
- done takes at most six words and no full stop, such as: Sent to Mara
- review takes the effect in two to five words, such as: Send to Mara. Write it and then, on the
  next line, the action itself. The user answers it on screen: never use ask for a confirmation.
- Put nothing in say that the user can already see.
- Every word you show is plain: the fact and its number, the way a colleague would jot it
  down. No I, no enthusiasm, no filler.
"""
POINTER = ("click", "double", "right", "move", "scroll", "drag")


@dataclass
class Reach:
    """Where the drop should be, and as what, before the engine goes on."""

    x: float
    y: float
    form: str = "point"        # point, write, stay
    done: threading.Event = field(default_factory=threading.Event)
    dropped: bool = False


class InkBody(X11Body):
    """The X11 body, acting through the ink and looking past it."""

    def __init__(self, name: str, app: "App", ratio: float) -> None:
        super().__init__(name)
        self.app, self.ratio = app, ratio
        self.lately: tuple = ()      # where the ink lay in the last two pictures
        self.below = display.Display(name)
        self.below.xfixes_query_version()

    # -- seeing: the ink is not part of what the AI sees

    def capture(self):
        before = self.app.covered
        rgb, width, height, scale, window = super().capture()
        rects = [*before, *self.app.covered]
        self.lately = (*self.lately[-1:], (scale, rects))
        if rects:
            image = np.frombuffer(rgb, np.uint8).reshape(height, width, 3).copy()
            for rect in rects:
                self._uncover(image, rect, scale)
            rgb = image.tobytes()
        return rgb, width, height, scale, window

    def same_picture(self, old, new) -> bool:
        """Whether the last two pictures agree everywhere the ink did not lie."""
        a, b = (QImage.fromData(f.jpeg).convertToFormat(QImage.Format.Format_RGB888) for f in (old, new))
        if a.size() != b.size() or a.isNull():
            return False
        rows = [np.frombuffer(i.constBits(), np.uint8).reshape(i.height(), i.bytesPerLine())[:, :i.width() * 3].astype(np.int16)
                for i in (a, b)]
        changed = (np.abs(rows[0] - rows[1]) > 24).reshape(a.height(), a.width(), 3).any(axis=2)
        for scale, rects in self.lately:
            for x0, y0, x1, y1 in rects:
                changed[max(0, int(y0 / scale) - 8):int(y1 / scale) + 9, max(0, int(x0 / scale) - 8):int(x1 / scale) + 9] = False
        return not changed.any()

    def _uncover(self, image: np.ndarray, rect: tuple[int, int, int, int], scale: float) -> None:
        """Paint back what the windows below hold where the ink lies. A compositor keeps their pixels."""
        left, top = int(max(0, rect[0]) / scale), int(max(0, rect[1]) / scale)
        right = min(image.shape[1], int(np.ceil(rect[2] / scale)) + 1)
        bottom = min(image.shape[0], int(np.ceil(rect[3] / scale)) + 1)
        if right <= left or bottom <= top:
            return
        x0, y0 = int(left * scale), int(top * scale)
        w, h = int(np.ceil((right - left) * scale)) + 2, int(np.ceil((bottom - top) * scale)) + 2
        patch = self._under(x0, y0, w, h)
        if patch is None:
            return
        total = np.zeros((bottom - top, right - left, 3), np.float32)
        steps = max(1, round(scale * 2))
        for i in range(steps):
            for j in range(steps):
                ys = np.minimum(((np.arange(bottom - top) + (i + .5) / steps) * scale).astype(int), patch.shape[0] - 1)
                xs = np.minimum(((np.arange(right - left) + (j + .5) / steps) * scale).astype(int), patch.shape[1] - 1)
                total += patch[np.ix_(ys, xs)]
        image[top:bottom, left:right] = (total / steps ** 2).astype(np.uint8)

    def _under(self, x: int, y: int, w: int, h: int) -> np.ndarray | None:
        root = self.below.screen().root
        out = np.zeros((h, w, 3), np.float32)
        for window in root.query_tree().children:
            try:
                if window.id in self.app.own or window.get_attributes().map_state != X.IsViewable:
                    continue
                g = window.get_geometry()
                x0, y0 = max(x, g.x), max(y, g.y)
                x1, y1 = min(x + w, g.x + g.width), min(y + h, g.y + g.height)
                if x1 <= x0 or y1 <= y0 or g.depth not in (24, 32):
                    continue
                raw = window.get_image(x0 - g.x, y0 - g.y, x1 - x0, y1 - y0, X.ZPixmap, 0xFFFFFFFF).data
            except Exception:      # it closed, or draws nothing
                continue
            pixels = np.frombuffer(raw, np.uint8).reshape(y1 - y0, x1 - x0, 4).astype(np.float32)
            part = out[y0 - y:y1 - y, x0 - x:x1 - x]
            keep = 1 - pixels[..., 3:] / 255 if g.depth == 32 else 0
            part[:] = pixels[..., 2::-1] + part * keep
        return np.clip(out, 0, 255)

    def probe(self, frame, x: int, y: int):
        """Ask the window a click would reach, also when another one is in front."""
        hints = self.hints
        if not hasattr(hints, "probe"):
            return None
        return hints.probe(frame, x, y, active=self._window_at(x * frame.scale, y * frame.scale) or self.active_info())

    def _window_at(self, x: float, y: float):
        for window in reversed(self.below.screen().root.query_tree().children):
            try:
                if window.id in self.app.own or window.get_attributes().map_state != X.IsViewable:
                    continue
                g = window.get_geometry()
                if not (g.x <= x < g.x + g.width and g.y <= y < g.y + g.height):
                    continue
                pid, inner = None, [window]
                while inner and pid is None:
                    each = inner.pop(0)
                    found = each.get_full_property(self.below.intern_atom("_NET_WM_PID"), X.AnyPropertyType)
                    pid = int(found.value[0]) if found else None
                    inner += each.query_tree().children
                return pid, (g.x, g.y, g.width, g.height)
            except Exception:
                continue
        return None

    # -- acting

    def _pause(self, seconds: float) -> None:
        super()._pause(seconds * self.app.hurry)

    def perform(self, action: Action, alive: Alive) -> bool:
        if action.kind in POINTER:
            with self._lock:
                meta = self._frames.get(action.frame_id)
            if meta is None:
                return False
            scale, iw, ih = meta
            try:
                points = [to_screen(int(action.args[i]), int(action.args[i + 1]), scale, (iw, ih), self.screen_size())
                          for i in ((0, 2) if action.kind == "drag" else (0,))]
            except ValueError:
                return False
            if not self._reach(points[0], alive):
                return False
            try:
                return self._act(action, points, alive)
            except (_Stopped, XError):
                self._release_held()
                return False
        if action.kind == "type":
            self.app.typing_now = True
            self.app.writing.emit(True)
            threading.Thread(target=self._follow, args=(alive,), daemon=True).start()
            try:
                return super().perform(action, alive)
            finally:
                self.app.typing_now = False
                self.app.writing.emit(False)
        return super().perform(action, alive)

    def _follow(self, alive: Alive) -> None:
        """Tell the ink where the text cursor is while text is being typed."""
        from .core.controls_linux import Reader
        from .core.model import Frame
        reader, size = Reader(), self.screen_size()
        while self.app.typing_now and alive():
            found = reader.caret(Frame(0, *size, b"", 1.0, 0.0, ""), self.active_info())
            if found and self.app.typing_now:
                x, y, h = found
                self.app.caret.emit(x / self.ratio, (y + h / 2) / self.ratio)
            time.sleep(0.02)

    def _reach(self, at: tuple[int, int], alive: Alive, form: str = "point") -> bool:
        reach = Reach(at[0] / self.ratio, at[1] / self.ratio, form)
        self.app.reach.emit(reach)
        while not reach.done.wait(0.01):
            if not alive():
                reach.dropped = True
                return False
        return alive()

    def _act(self, action: Action, points: list[tuple[int, int]], alive: Alive) -> bool:
        """Act where the drop is, and leave the person's pointer where it was."""
        home = self.pointer()[:2]
        root = self.below.screen().root
        motion = self.libs.XTestFakeMotionEvent
        kind = action.kind
        if kind != "move":
            root.xfixes_hide_cursor()
            self.below.flush()
        try:
            self._send(alive, motion, -1, *points[0], 0)
            self._pause(0.03)
            if kind == "move":
                return True        # hovering is the point: the pointer stays
            self.app.pressed.emit()
            if kind == "drag":
                return self._drag(*points, alive)
            if kind == "scroll":
                for button in scroll_buttons(int(action.args[2]), int(action.args[3])):
                    self._click(button, alive, hold=0.0)
                    self._pause(0.03)
                return True
            button = 3 if kind == "right" else 1
            self._click(button, alive, hold=0.045)
            if kind == "double":
                self._pause(0.08)
                self._click(button, alive, hold=0.045)
            self._pause(0.06)
            return True
        finally:
            if kind != "move":
                if alive() and self.pointer()[:2] in points:
                    self._send(lambda: True, motion, -1, *home, 0)
                root.xfixes_show_cursor()
                self.below.flush()


class App(QObject):
    reach = Signal(object)
    pressed = Signal()
    writing = Signal(bool)
    told = Signal(str, dict)
    touched = Signal()
    found = Signal(str, bool)      # an AI, and whether it is signed in here
    caret = Signal(float, float)

    def __init__(self, qt: QApplication, dark: bool) -> None:
        super().__init__()
        screen = qt.primaryScreen()
        self.qt, self.dark = qt, dark
        self.ratio = screen.devicePixelRatio()
        self.covered: tuple = ()
        self.own: set[int] = set()
        self.hurry, self.typing_now = 0.3, False
        self.ink = Presence(screen.geometry().width(), dark)
        self.height = screen.geometry().height()
        self.voice = Voice()
        self.hands = Hands(self.ratio)
        self.ink.ground = self.hands.ground
        self.settings: Settings | None = None
        self.sheet = Sheet(self.ink, self.ratio, self.tick)
        self.own.add(int(self.sheet.winId()))
        self.body = InkBody(os.environ["DISPLAY"], self, self.ratio)
        self.minds = minds.Minds(MANNERS)
        self.ear = None
        self.hearing = False
        self.untouched = False       # nothing has been shown or done for this request yet
        self.engine = Engine(self.minds, self.body, on_event=lambda kind, data: self.told.emit(kind, data))
        first = {"brain": sys.argv[1]} if sys.argv[1:] and sys.argv[1] in minds.NAMES else {}
        self.adopt(load() | first)
        self.going: Reach | None = None
        self.state = "idle"
        self.quiet = 0.0             # since the drop last had something to do
        self.last_touch = 0.0
        self.escaped = self.asked = -9.0
        self.token: int | None = None
        self.announced = ""
        self.typing = False
        self.leaving: str | None = None
        self.listen_at: float | None = None
        self.look_down: float | None = None
        self.waiting_note: tuple[str, float, float] | None = None
        self.after_note: tuple[str, float, bool] | None = None
        self.note_until = 0.0
        self.hands.summoned.connect(self.summon)
        self.hands.pressed.connect(self.key)
        self.sheet.key.connect(self.typed)
        self.sheet.clicked.connect(self.clicked)
        self.reach.connect(self.on_reach)
        self.pressed.connect(self.on_press)
        self.writing.connect(self.on_writing)
        self.told.connect(self.on_told)
        self.touched.connect(self.on_touch)
        self.caret.connect(self.on_caret)
        self.found.connect(self.on_found)
        self.look_for()
        self.engine.start()
        self.body.on_physical_input(self.touched.emit)

    # ---- the person --------------------------------------------------------------------

    def adopt(self, settings: dict) -> None:
        self.kept = settings
        self.ink.use(settings["brain"])
        self.ink.pace = 1.5 - settings["speed"]
        self.hurry = 0.3 * self.ink.pace
        self.voice.on = settings["sound"]
        self.minds.instructions = settings["instructions"]
        self.minds.use(settings["brain"])
        for name in settings["connected"]:
            self.minds.ready(name)
        self.open_ear()

    def look_for(self) -> None:
        for name in minds.NAMES:
            threading.Thread(target=lambda n=name: self.found.emit(n, minds.signed_in(n)), daemon=True).start()

    def on_found(self, name: str, here: bool) -> None:
        """Whoever is signed in on this computer is connected, without a visit to Settings."""
        names = [n for n in minds.NAMES if (here if n == name else n in self.kept["connected"])]
        if names != self.kept["connected"]:
            self.adopt(self.kept | {"connected": names})
            save(load() | {"connected": names})

    def open_ear(self) -> None:
        """Codex listens, whoever works. Without it, or without its parts, there is the keyboard."""
        if self.ear is None and self.kept["listen"] and "Codex" in self.kept["connected"]:
            try:
                import aiortc  # noqa: F401

                from .ear import Ear
            except ImportError:
                return
            self.ear = Ear()
            self.ear.words.connect(self.on_words)
            self.ear.level.connect(lambda v: self.ink.loudness.to(v if self.hearing else 0.0))
            self.ear.finished.connect(lambda _: self.hearing and self.submit())
            self.ear.late.connect(self.on_late)
            self.ear.failed.connect(lambda _: self.hush())

    def on_words(self, words: str) -> None:
        if self.hearing:
            self.ink.hear(words, minds.NAMES)
            self.minds.use(self.ink.who)      # named first, so ready by the end of the sentence

    def on_late(self, words: str) -> None:
        """The sentence had one more word. Ask again with all of it, as long as nothing was done yet."""
        if self.state == "running" and self.untouched and not self.ink.open:
            first, _, rest = words.partition(" ")
            self.engine.request(rest if first.rstrip(",.:") in minds.NAMES else words)

    def hush(self) -> None:
        """The microphone closes, and the keyboard takes over."""
        if self.hearing:
            self.hearing = False
            self.ear.rest()
            self.ink.loudness.to(0)
            self.ink.caret_on = True

    def summon(self) -> None:
        if self.ink.open:
            return self.dismiss()
        self.ink.listen()
        self.engine.glance()
        self.hearing = self.ear is not None and self.kept["listen"]
        self.ink.caret_on = not self.hearing
        if self.hearing:
            self.ear.listen()
        self.voice.play("open")
        self.sheet.take_keys(True)

    def dismiss(self) -> None:
        self.hush()
        self.ink.close()
        self.sheet.take_keys(False)

    def typed(self, key: int, text: str) -> None:
        ink = self.ink
        if not ink.open:
            return
        if key == Qt.Key.Key_Escape:
            self.dismiss()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.submit()
        elif key == Qt.Key.Key_Tab:
            names = self.kept["connected"]
            ink.use(names[(names.index(ink.who) + 1) % len(names)] if ink.who in names else names[0])
        elif key == Qt.Key.Key_Backspace:
            self.hush()
            ink.set_text(ink.text[:-1])
        elif text and text.isprintable():
            if self.hearing:
                self.hush()
                ink.set_text("")      # half a heard sentence is not a draft
            ink.set_text(ink.text + text)

    def submit(self) -> None:
        ink = self.ink
        self.hush()
        ink.hear(ink.text, minds.NAMES)
        words = ink.text.strip()
        if not words:
            return
        if words.lower().rstrip(".") in ("settings", "open settings"):
            self.dismiss()
            return self.open_settings()
        self.sheet.take_keys(False)
        if ink.who not in self.kept["connected"]:
            who = ink.who
            self.dismiss()
            ink.use(self.kept["brain"])
            self.open_settings(2)
            return ink.say(f"Connect {who} first")
        self.minds.use(ink.who)
        self.voice.play("fall")
        ink.drop_note()
        self.leaving = None
        ink.release()
        self.untouched = True
        self.engine.request(words)

    def open_settings(self, pane: int = 0) -> None:
        if self.settings is None:
            self.settings = Settings(self.dark)
            self.settings.changed.connect(self.adopt)
            self.settings.closed.connect(lambda: setattr(self, "settings", None))
            self.settings.show_pane(pane)
        self.settings.present()

    def key(self, symbol: int) -> None:
        now = self.ink.now
        if self.token is not None:
            if symbol == XK.XK_Escape or now - self.asked > 0.6:
                self.answer(symbol == XK.XK_Return)
        elif symbol == XK.XK_Escape and self.ink.working and not self.ink.open:
            if 0.02 < now - self.escaped < 1.0:
                self.stop()
            elif now - self.escaped >= 1.0:
                self.escaped = now

    def clicked(self, x: float, y: float) -> None:
        at = QPointF(x, y)
        for i, rect in enumerate(self.ink.answer_rects()):
            if rect.contains(at):
                return self.answer(i == 0)
        if self.ink.working and self.ink.stop_rect().contains(at):
            self.stop()
        elif not self.ink.open and y < 60:
            self.summon()

    def answer(self, yes: bool) -> None:
        token, self.token = self.token, None
        if token is None:
            return
        self.hands.claim(False)
        self.ink.settle_question()
        (self.engine.approve if yes else self.engine.decline)(token)

    def stop(self) -> None:
        self.engine.stop()
        self.drop_reach()
        if self.token is not None:
            self.token = None
            self.hands.claim(False)
        if self.ink.open:
            self.dismiss()
        self.ink.settle_question()
        self.voice.play("stop")
        self.leave("")

    def on_touch(self) -> None:
        self.last_touch = self.ink.now

    # ---- the engine, heard on the Qt thread ---------------------------------------------

    def drop_reach(self) -> None:
        if self.going:
            self.going.dropped = True
            self.going = None
        self.ink.travel = None

    def on_reach(self, reach: Reach) -> None:
        if reach.dropped or not self.ink.alive:
            reach.done.set()
            return
        ink = self.ink
        self.untouched = False
        self.going = reach
        self.quiet = 0.0
        self.waiting_note, self.note_until = None, 0.0
        ink.size.to(1)
        ink.drop_note()
        ink.gather()
        ink.think.to(0)
        ink.caret.to(0)
        ink.tip.to(0.25)
        if ink.fall is None:
            ink.go(reach.x, reach.y)

    def on_press(self) -> None:
        self.quiet = 0.0
        self.ink.press.value = 1.0
        self.ink.press.to(0, 0.28, 0.5)
        self.voice.play("press")
        self.look_down = self.ink.now + 0.16      # what was pressed may be gone

    def on_writing(self, on: bool) -> None:
        self.typing, self.quiet = on, 0.0
        self.ink.follow = None
        self.ink.think.to(0)
        if on:
            self.ink.tip.to(0)
            self.ink.caret.to(1)

    def on_caret(self, x: float, y: float) -> None:
        ink = self.ink
        if not self.typing or not ink.alive or self.going:
            return
        if abs(ink.x - x) + abs(ink.y - y) > 60 and ink.follow is None:
            if ink.travel is None:
                ink.go(x, y, 0.6)
            else:
                ink.travel.b = (x, y)
        elif ink.travel is None:
            ink.follow = (x, y)

    def place(self, data: dict, *xy: int) -> tuple[float, float]:
        with self.body._lock:
            scale = self.body._frames.get(data.get("frame"), (1.0, 0, 0))[0]
        return xy[0] * scale / self.ratio, xy[1] * scale / self.ratio

    def tell(self, text: str, seconds: float = 2.6) -> None:
        ink = self.ink
        text = text if len(text) <= 64 else text[:61].rstrip() + "..."
        room = ink.width - ink.text_size.horizontalAdvance(text) - 34
        if ink.x > room:
            ink.x = max(12.0, room)
        ink.caret.to(0)
        ink.tip.to(0)
        ink.write_note(text)
        self.note_until = ink.now + seconds + len(text) / 46

    def on_told(self, kind: str, data: dict) -> None:
        if os.environ.get("INK_LOG"):
            print("told", kind, data.get("state") or data.get("reason") or "", flush=True)
        ink, args = self.ink, data.get("args", ())
        if kind != "state":
            self.untouched = False
        if kind == "state":
            before, self.state = self.state, data["state"]
            if self.state == "paused":
                self.drop_reach()
                self.last_touch = ink.now
                ink.pause.to(1)
                ink.think.to(0)
            elif before == "paused":
                ink.pause.set(0)
                ink.level = 0.0
        elif kind == "say" and ink.alive:
            self.tell(data["text"])
        elif kind == "announce":
            self.announced = data["text"]
        elif kind == "overlay" and ink.alive:
            self.draw(data["kind"], args, data)
        elif kind == "review":
            self.question(data)
        elif kind == "ask":
            self.leave(data["text"], 5.0, listen=True)
        elif kind == "done":
            self.voice.play("done")
            self.leave(data["text"])
        elif kind == "fail":
            self.voice.play("stop")
            self.leave(data["text"], 4.0)
        elif kind in ("declined", "expired"):
            self.leave("Left as it is")

    def draw(self, kind: str, args: tuple, data: dict) -> None:
        """Marks on the screen are strokes under things, never lines around them."""
        ink = self.ink
        if kind == "clear":
            ink.gather()
            ink.drop_note()
        elif kind == "circle":
            x0, y0 = self.place(data, *args[:2])
            x1, y1 = self.place(data, *args[2:4])
            xs = np.linspace(0, 1, 61)
            ink.size.to(0.5)
            ink.draw([(x0 + (x1 - x0) * u, y1 + 1.6 * np.sin(np.pi * u * 1.15) - 1.4 * u,
                       0.5 + 1.75 * smooth(u * 4.5) * (1 - 0.62 * smooth((u - 0.45) / 0.55))) for u in xs])
        else:
            self.waiting_note = (str(args[2]), *self.place(data, *args[:2]))

    def question(self, data: dict) -> None:
        ink, args = self.ink, data["args"]
        x, y = ink.x, ink.y
        box = (x - 16, y - 14, x + 16, y + 14)
        if data["kind"] in ("click", "double", "right"):
            control = None
            if args[0] == "#":
                with self.engine._cv:
                    pending = self.engine._review
                control = next((c for c in pending.controls if c.number == int(args[1])), None) if pending else None
            if control:
                a = self.place(data, control.box[0], control.box[1])
                b = self.place(data, control.box[0] + control.box[2], control.box[1] + control.box[3])
                box = (*a, *b)
            elif args[0] != "#":
                cx, cy = self.place(data, int(args[0]), int(args[1]))
                box = (cx - 30, cy - 16, cx + 30, cy + 16)
        words = (self.announced or "Go ahead").strip().rstrip(".?!")
        words = words[0].upper() + words[1:]
        ink.think.to(0)
        ink.caret.to(0)
        ink.go(box[2] - 4, box[3] - 7)
        ink.ask(box, (words if len(words) <= 44 else words[:41].rstrip() + "...") + "?")
        self.announced = ""
        self.token, self.asked = data["token"], ink.now
        self.voice.play("ask")
        self.hands.claim(True)

    def leave(self, words: str, seconds: float = 2.8, listen: bool = False) -> None:
        ink = self.ink
        if words and (self.note_until or self.waiting_note):
            self.after_note = (words, seconds, listen)      # what it shows is read first
            return
        self.waiting_note = self.after_note = None
        self.note_until = 0.0
        self.drop_reach()
        ink.working = False
        for spring in (ink.tip, ink.caret, ink.think, ink.pause):
            spring.to(0)
        ink.gather()
        ink.drop_note()
        ink.fall = ink.follow = None
        self.leaving, self.leave_for, self.leave_listen = words, seconds, listen
        if ink.alive:
            ink.home(0.5 if not words else 0.9)

    # ---- time --------------------------------------------------------------------------

    def tick(self, dt: float) -> None:
        ink = self.ink
        held = self.state == "paused"
        if held:
            ink.level = smooth((ink.now - self.last_touch - 0.2) / (REST - 0.2))
        going = self.going
        if going and ink.fall is None and not held:
            if ink.travel is None and (abs(ink.x - going.x) > 0.6 or abs(ink.y - going.y) > 0.6):
                ink.go(going.x, going.y)
            elif ink.travel and ink.travel.elapsed > ink.travel.seconds * 0.6:
                ink.tip.to(1)
            elif ink.travel is None:
                ink.tip.to(1)
                self.going = None
                going.done.set()
        ink.step(dt, held)
        if self.waiting_note and not (ink.line and ink.line_to < 1) and ink.fall is None and not ink.travel:
            text, x, y = self.waiting_note
            if ink.line:            # beside the stroke it explains, never over it
                x, y = ink.line[-1][0] + 26, ink.line[-1][1] - 15
            if abs(ink.x - x) + abs(ink.y - y) > 1:
                ink.go(x, y, 0.8)
            else:
                self.waiting_note = None
                ink.size.to(1)
                self.tell(text, 2.2)
        if self.note_until and ink.now > self.note_until:
            self.note_until = 0.0
            ink.drop_note()
            ink.gather()
            ink.size.to(1)
            if self.after_note:
                (words, seconds, listen), self.after_note = self.after_note, None
                self.leave(words, seconds, listen)
        if self.look_down is not None and ink.now > self.look_down:
            self.look_down = None
            if ink.alive and not ink.travel and not ink.around:
                ink.read_ground(ink.x, ink.y)
        self.quiet += dt
        if ink.alive and ink.working and self.state == "running" and not (going or self.typing or ink.note or ink.line or self.waiting_note) \
                and ink.fall is None and self.quiet > 0.35:
            ink.caret.to(0)
            ink.tip.to(0)
            ink.think.to(1)
        if self.leaving is not None and not ink.travel and not ink.line:
            words, self.leaving = self.leaving, None
            ink.vanish()
            if words:
                ink.say(words if len(words) <= 80 else words[:77].rstrip() + "...", self.leave_for)
            self.listen_at = ink.now + self.leave_for if self.leave_listen else None
        if self.listen_at is not None and ink.now > self.listen_at:
            self.listen_at = None
            if not ink.open:
                self.summon()
        region = [(r.x() * self.ratio, r.y() * self.ratio, (r.x() + r.width()) * self.ratio,
                   (r.y() + r.height()) * self.ratio) for r in self.sheet.painted]
        self.covered = tuple(tuple(int(v) for v in r) for r in region)

    def close(self) -> None:
        self.engine.close()
        if self.ear is not None:
            self.ear.close()
        self.body.close()
        if path := os.environ.get("INK_LOG"):      # kinds, codes and times only
            with open(path, "w", encoding="utf-8") as out:
                json.dump(self.engine.log.entries, out)


def alone(leave: bool = False):
    """One ink per screen. The lock, or None while another one holds it; `leave` asks that one to go."""
    screen = "".join(c for c in os.environ.get("DISPLAY", "") if c.isalnum())
    path = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / f"desktop-control-{os.getuid()}-{screen}"
    lock = open(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+")
    for _ in range(100):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not leave:
                return None
            lock.seek(0)
            if (pid := lock.read().strip()).isdigit():
                os.kill(int(pid), signal.SIGTERM)
            time.sleep(0.1)
            continue
        lock.seek(0)
        lock.truncate()
        lock.write(str(os.getpid()))
        lock.flush()
        return lock
    return None


def tell_applications() -> None:
    """Ask applications to say what their controls are called, as a screen reader would."""
    try:
        import dbus
        dbus.SessionBus().get_object("org.a11y.Bus", "/org/a11y/bus").Set(
            "org.a11y.Status", "IsEnabled", True, dbus_interface="org.freedesktop.DBus.Properties", timeout=2)
    except Exception:
        pass      # then the picture has to do


def main() -> int:
    if "--quit" in sys.argv:
        alone(leave=True)
        return 0
    if not os.environ.get("DISPLAY"):
        print("Desktop Control needs an X11 session.", file=sys.stderr)
        return 1
    if os.environ.get("XDG_SESSION_TYPE") == "wayland":
        print("This is a Wayland session, where Desktop Control cannot see or click yet. Choose X11 when you sign in.", file=sys.stderr)
        return 1
    os.environ["QT_QPA_PLATFORM"] = "xcb"
    lock = alone()
    if lock is None:
        print("Desktop Control is already running: press Ctrl+Space.", file=sys.stderr)
        return 0
    tell_applications()
    qt = QApplication(sys.argv[:1])
    qt.setQuitOnLastWindowClosed(False)
    dark = qt.styleHints().colorScheme() == Qt.ColorScheme.Dark or os.environ.get("INK_DARK") == "1"
    app = App(qt, dark)
    signal.signal(signal.SIGTERM, lambda *_: qt.quit())
    signal.signal(signal.SIGINT, lambda *_: qt.quit())
    print("ready", flush=True)
    code = qt.exec()
    app.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
