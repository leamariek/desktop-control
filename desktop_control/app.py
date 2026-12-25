"""Desktop Control: the ink and the engine in one process.

    python -m desktop_control.app [Claude|Codex|Grok]

Two threads matter. Qt draws the ink and hears the person. The engine runs the AI and acts. The
engine never touches the ink directly: it posts a `Reach` and waits until the drop has arrived, so
what you see is what happens, in that order. Stop and takeover cut every wait short.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass, field

import numpy as np
from PySide6.QtCore import QObject, QPointF, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication

from . import minds
from .core.brain import SYSTEM_PROMPT
from .core.engine import Engine
from .core.model import Action, Alive, Frame
from .core.x11 import XError, _Stopped, scroll_buttons, to_screen
from .ink.motion import smooth
from .ink.presence import Presence
from .ink.settings import Settings, load, save
from .ink.sound import Voice
from .ink.surface import ESCAPE, RETURN

if sys.platform == "win32":
    from . import windows as system
else:
    from . import linux as system

REST = 1.5
# A spoken answer to a question counts only when it is nothing but one of these.
YES = frozenset({"yes", "yeah", "yep", "yes please", "yes send it", "send", "send it", "go ahead", "do it", "ok", "okay",
                 "sure", "ja", "ja bitte", "senden", "abschicken", "mach das"})
NO = frozenset({"no", "nope", "no thanks", "not yet", "dont", "do not", "dont send", "dont send it", "do not send it",
                "stop", "cancel", "wait", "nein", "noch nicht", "nicht", "nicht senden", "abbrechen", "halt", "stopp"})
# One of these anywhere in it means no: "yes, no, wait". Declining by mistake costs nothing. German "nein" is
# heard as "nine".
REFUSING = frozenset({"no", "nope", "not", "dont", "stop", "cancel", "wait", "nein", "nine", "nicht", "halt", "stopp", "abbrechen"})
ANSWER = 10.0      # seconds it listens for one
UNUSED = 12.0      # seconds the edge listens without hearing a word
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
- When a detail is missing, take the likely value from what is on the screen and name it in done.
  Ask only when a wrong guess could not be undone.
- In a spreadsheet, end every entry with \\n or key tab before you click elsewhere: a click into an
  open formula becomes part of it.
- Function names in a spreadsheet follow the language of the program: a German Excel wants SUMME, WENN
  and a semicolon between arguments. After a formula, look: the cell must show a value. An error such
  as #NAME? means the name was wrong, so correct it before done.
- Every word you show is plain: the fact and its number, the way a colleague would jot it
  down. No I, no enthusiasm, no filler.
- The words may have been spoken and misheard. Read them as the order they most likely were:
  "answered Mara" is answer Mara.
- Asked why a number changed, do not stop at the line that moved. Open what it is made of,
  another sheet or page if there is one, until you can name the one cause. Mark it there and
  name it in the note.
"""
POINTER = ("click", "double", "right", "move", "scroll", "drag")
MICROPHONE = ("no microphone", "the microphone went away")      # what the ear says of the microphone itself
AGAIN = (10, 30, 90)       # seconds until an AI that did not answer is asked again
DEAF = 60.0                # after listening failed, typing until it is tried again


@dataclass
class Reach:
    """Where the drop should be, and as what, before the engine goes on."""

    x: float
    y: float
    form: str = "point"        # point, write, stay
    done: threading.Event = field(default_factory=threading.Event)
    dropped: bool = False


class InkBody(system.Body):
    """The body of this system, acting through the ink."""

    def __init__(self, app: "App", ratio: float) -> None:
        super().__init__(app)
        self.ratio = ratio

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
            with self._lock:
                if self._frames.get(action.frame_id) != meta:      # another screen was chosen meanwhile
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
        reader, size = self.reader(), self.screen_size()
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
        motion = self.libs.XTestFakeMotionEvent
        kind = action.kind
        if kind != "move":
            self.hide_pointer(True)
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
                self.hide_pointer(False)


class App(QObject):
    reach = Signal(object)
    pressed = Signal()
    writing = Signal(bool)
    told = Signal(str, dict)
    touched = Signal()
    found = Signal(str, object)    # an AI, and whether it is signed in here: None when it did not answer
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
        self.hands = system.Hands(self.ratio)
        self.ink.ground = self.hands.ground
        self.settings: Settings | None = None
        self.sheet = system.Sheet(self.ink, self.ratio, self.tick)
        self.own.add(int(self.sheet.winId()))
        self.body = InkBody(self, self.ratio)
        self.minds = minds.Minds(MANNERS)
        self.opened = 0.0
        self.spoken = False          # the request came by voice, so a question may be answered by voice
        self.answering = False
        self.answer_until = self.yes_at = self.other_at = 0.0
        self.ear = None
        self.hearing = False
        self.deaf_until = 0.0        # listening failed: the keyboard until then
        self.unanswered: dict[str, int] = {}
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
        if hasattr(self.hands, "typed"):
            self.hands.typed.connect(self.typed)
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
        for screen in qt.screens():
            self.watch_screen(screen)
        qt.screenAdded.connect(self.watch_screen)
        qt.screenAdded.connect(self.on_screens)
        qt.screenRemoved.connect(self.on_screens)

    # ---- the person --------------------------------------------------------------------

    def adopt(self, settings: dict) -> None:
        if settings["listen"] != getattr(self, "kept", settings)["listen"]:
            self.deaf_until = 0.0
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

    def look_for(self, names: tuple[str, ...] = minds.NAMES) -> None:
        for name in names:
            threading.Thread(target=lambda n=name: self.found.emit(n, minds.signed_in(n)), daemon=True).start()

    def on_found(self, name: str, here: bool | None) -> None:
        """Whoever is signed in on this computer is connected, without a visit to Settings.
        No answer changes nothing: WSL may still be waking up, so it is asked again."""
        if here is None:
            tried = self.unanswered.get(name, 0)
            if tried < len(AGAIN):
                self.unanswered[name] = tried + 1
                QTimer.singleShot(AGAIN[tried] * 1000, lambda: self.look_for((name,)))
            return
        self.unanswered.pop(name, None)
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
            self.ear.finished.connect(self.on_sentence)
            self.ear.late.connect(self.on_late)
            self.ear.failed.connect(self.on_deaf)

    def on_words(self, words: str) -> None:
        if self.answering:
            return self.judge(words)
        if self.hearing:
            self.ink.hear(words, minds.NAMES)
            self.minds.use(self.ink.who)      # named first, so ready by the end of the sentence

    def judge(self, words: str) -> None:
        """No ends it at once. Yes waits a moment, in case the sentence goes on: "yes ... no, wait"."""
        said = " ".join("".join(c for c in words.lower() if c.isalpha() or c.isspace()).split())
        self.yes_at = self.other_at = 0.0
        if time.monotonic() < self.answer_until - ANSWER + 0.8:
            self.other_at = time.monotonic() + 0.3      # too soon to be an answer: a late word of the request
            return
        if said in NO or REFUSING & set(said.split()):
            self.answer(False)
        elif said in YES:
            self.yes_at = time.monotonic() + 0.5
        elif said:
            self.other_at = time.monotonic() + 1.2      # something else: once it is over, listen afresh

    def listen_for_answer(self) -> None:
        if self.spoken and self.ear is not None and self.kept["listen"] and time.monotonic() >= self.deaf_until:
            self.answering, self.answer_until, self.yes_at, self.other_at = True, time.monotonic() + ANSWER, 0.0, 0.0
            self.ear.listen()

    def quiet_answer(self) -> None:
        if self.answering:
            self.answering = False
            self.ear.rest()

    def on_sentence(self, words: str) -> None:
        if self.answering:
            return self.ear.listen() if not self.yes_at else None
        if self.hearing:
            self.submit() if words.strip() else self.by_hand()

    def on_late(self, words: str) -> None:
        """The sentence had one more word. Ask again with all of it, as long as nothing was done yet."""
        if self.state == "running" and self.untouched and not self.ink.open:
            first, _, rest = words.partition(" ")
            named = first.rstrip(",.:").lower() in (n.lower() for n in minds.NAMES)
            self.engine.request(rest if named else words)

    def hush(self) -> None:
        """The microphone closes, and the keyboard takes over."""
        if self.hearing:
            self.hearing = self.hands.listening = False
            self.ear.rest()
            self.ink.loudness.to(0)
            self.ink.caret_on = True

    def on_deaf(self, reason: str) -> None:
        """Listening failed. Words already there stay; with none, the edge closes and says why."""
        self.deaf_until = time.monotonic() + DEAF
        self.answering = False      # then the question waits for a key or a click
        if not self.hearing:
            return
        self.hush()
        if self.ink.open and not self.ink.text.strip():
            self.dismiss()
            self.ink.say("No microphone found, please type" if reason in MICROPHONE else "Codex cannot listen, please type")
        elif self.ink.open:
            self.by_hand()

    def chosen(self):
        """The screen of the window in front on Windows, matched by its top left corner, which Qt leaves unscaled.
        Elsewhere the main screen."""
        corner = self.body.front_corner() if hasattr(self.body, "front_corner") else None
        return next((s for s in self.qt.screens() if (s.geometry().x(), s.geometry().y()) == corner),
                    self.qt.primaryScreen())

    def settle(self, screen) -> None:
        """Scaling, size and place of everything on the screen the work is on. It stays there for the whole request."""
        box = screen.geometry()
        if hasattr(self.body, "use"):
            self.body.use((box.x(), box.y()))
        self.ratio = self.body.ratio = self.hands.scale = self.sheet.scale = screen.devicePixelRatio()
        self.hands.origin = getattr(self.body, "origin", (0, 0))
        self.ink.width, self.height = box.width(), box.height()
        if hasattr(self.ink, "middle"):
            self.ink.middle = box.width() / 2
        if hasattr(self.sheet, "place"):
            self.sheet.place(box)

    def watch_screen(self, screen) -> None:
        screen.geometryChanged.connect(self.on_screens)
        screen.logicalDotsPerInchChanged.connect(self.on_screens)

    def on_screens(self, *_) -> None:
        """Docking, undocking or a new scaling: settled again while nothing is under way."""
        if not self.ink.alive and not self.ink.open and self.state == "idle":
            self.settle(self.chosen())

    def send(self) -> None:
        """Send, by the word in the edge or by Ctrl+Space again. Spoken words go with the last one understood."""
        if self.hearing:
            self.ink.sendable = False
            self.ear.finish()
        else:
            self.submit()

    def by_hand(self) -> None:
        """From speaking to typing. What was heard stays, to be corrected or sent."""
        self.hush()
        self.ink.sendable = True
        self.sheet.take_keys(True)

    def request(self, words: str, who: str | None = None) -> None:
        """A request that came through the door. It shows in the edge as if typed, so whoever sits here sees it."""
        if self.ink.open:
            self.dismiss()
        self.summon(listen=False)
        if who:
            self.ink.use(who)
        self.ink.set_text(words)
        self.submit()

    def summon(self, listen: bool = True) -> None:
        self.quiet_answer()
        if self.ink.open:
            if not self.hearing:
                return self.dismiss()
            return self.send() if self.ink.text or self.ear.spoke else self.by_hand()
        if not self.ink.alive:
            self.settle(self.chosen())
        self.ink.listen()
        self.ink.sendable = True
        self.engine.hold(True)
        self.engine.glance()
        self.hearing = listen and self.ear is not None and self.kept["listen"] and time.monotonic() >= self.deaf_until
        self.ink.caret_on = not self.hearing
        if self.hearing:
            self.ear.listen()
        self.voice.play("open")
        self.opened = self.ink.now
        # While it listens the keyboard stays with the application in front: only Escape closes the edge.
        self.sheet.take_keys(not self.hearing)
        self.hands.listening = self.hearing

    def dismiss(self) -> None:
        self.hush()
        self.ink.close()
        self.sheet.take_keys(False)
        self.engine.hold(False)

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
            ink.set_text(ink.text[:-1])
        elif text and text.isprintable():
            ink.set_text(ink.text + text)

    def submit(self) -> None:
        ink = self.ink
        self.spoken = self.hearing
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
        self.drop_question()      # the new request replaces what was asked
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
            if symbol == ESCAPE or now - self.asked > 0.6:
                self.answer(symbol == RETURN)
        elif symbol == ESCAPE and self.hearing:
            self.dismiss()
        elif symbol == ESCAPE and self.ink.working and not self.ink.open:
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
        elif self.ink.send_rect().contains(at):
            self.send()
        elif y < 60 and self.hearing:
            self.by_hand()     # a click on the words: to correct them
        elif y < 60 and not self.ink.open:
            self.summon()

    def answer(self, yes: bool) -> None:
        token, self.token = self.token, None
        self.quiet_answer()
        if token is None:
            return
        self.hands.claim(False)
        self.ink.settle_question()
        (self.engine.approve if yes else self.engine.decline)(token)

    def drop_question(self) -> None:
        """The open question goes, and with it the keys it claimed and the words that announced it."""
        self.quiet_answer()
        if self.token is not None:
            self.token = None
            self.hands.claim(False)
        self.announced = ""
        self.ink.settle_question()

    def stop(self) -> None:
        self.engine.stop()
        self.drop_reach()
        self.drop_question()
        if self.ink.open:
            self.dismiss()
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
        self.listen_for_answer()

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
        if self.answering and self.yes_at and time.monotonic() > self.yes_at:
            self.answer(True)
        elif self.answering and self.other_at and time.monotonic() > self.other_at:
            self.other_at = 0.0
            self.ear.listen()
        elif self.answering and time.monotonic() > self.answer_until:
            self.quiet_answer()      # nobody answered: Return, Escape and the two words stay
        if self.hearing and not ink.text and ink.now - self.opened > UNUSED:
            self.dismiss()      # nobody spoke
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


def main() -> int:
    if "--quit" in sys.argv:
        system.alone(leave=True)
        return 0
    if problem := system.prepare():
        print(problem, file=sys.stderr)
        return 1
    lock = system.alone()
    if lock is None:
        if not (hasattr(system, "knock") and system.knock()):      # without a console, only the edge can answer
            print("Desktop Control is already running: press Ctrl+Space.", file=sys.stderr)
        return 0
    system.tell_applications()
    qt = QApplication(sys.argv[:1])
    qt.setQuitOnLastWindowClosed(False)
    dark = qt.styleHints().colorScheme() == Qt.ColorScheme.Dark or os.environ.get("INK_DARK") == "1"
    app = App(qt, dark)
    if hasattr(system, "listen"):      # --quit closes as usual, a second start opens the edge
        app.doors = system.listen(qt.quit, lambda: app.ink.open or app.summon())
    if app.kept.get("door") or os.environ.get("DESKTOP_CONTROL_DOOR") == "1":
        from .door import Door
        app.door = Door(app)      # for a program on this computer only, see door.py
    signal.signal(signal.SIGTERM, lambda *_: qt.quit())
    signal.signal(signal.SIGINT, lambda *_: qt.quit())
    print("ready", flush=True)
    code = qt.exec()
    app.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
