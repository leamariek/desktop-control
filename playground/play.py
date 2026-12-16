"""The ink on a real desktop, doing one prepared task.

The design, the motion, the clicks, the keystrokes, Stop, the pause when you touch the
mouse and the question before sending are real. What it decides to do is prepared: no
model runs. Ctrl+Space opens it. Type anything and press Return, or say nothing and it
hears the prepared request.
"""
from __future__ import annotations

import json
import math
import os
import random
import signal
import sys
import time
from pathlib import Path

SCALE, DARK = int(os.environ.get("INK_SCALE", "1")), os.environ.get("INK_DARK") == "1"
os.environ.update(QT_QPA_PLATFORM="xcb", QT_SCALE_FACTOR=str(SCALE), QT_QPA_PLATFORMTHEME="")
sys.path.insert(0, str(Path(__file__).parent.parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QFont, QFontMetricsF  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from Xlib import XK  # noqa: E402

from desktop_control.ink.motion import smooth  # noqa: E402
from desktop_control.ink.presence import Presence  # noqa: E402
from desktop_control.ink.settings import Settings, load  # noqa: E402
from desktop_control.ink.sound import Voice  # noqa: E402
from desktop_control.ink.surface import Hands, Sheet  # noqa: E402

# Where things are on the prepared desktop, in logical pixels.
TOTAL = (528, 562, 618, 588)
REPLY = (866, 391)
SEND = (828, 696, 900, 730)
TEXT = (828, 576, 544, 21)

REQUEST = "Find what December came to and answer Mara"
MORE = "Tell her why it went up"
REST = 1.5


def timed(words: str, pace: float = 0.21) -> list[tuple[float, str]]:
    """When each word is heard: longer words take longer, as in speech."""
    at, said, out = 0.25, "", []
    for word in words.split():
        at += pace * (0.55 + 0.10 * len(word))
        said = (said + " " + word).strip()
        out.append((at, said))
    return out


class Play:
    def __init__(self) -> None:
        self.app = QApplication(sys.argv[:1])
        self.ink = Presence(self.app.primaryScreen().geometry().width(), DARK)
        self.voice = Voice(audible="--silent" not in sys.argv)
        self.hands = Hands(SCALE)
        self.ink.ground = self.hands.ground
        self.settings: Settings | None = None
        self.adopt(load())
        self.sheet = Sheet(self.ink, SCALE, self.tick)
        self.hands.summoned.connect(self.summon)
        self.hands.pressed.connect(self.pressed)
        self.hands.moved.connect(self.moved)
        self.sheet.key.connect(self.typed_key)
        self.sheet.clicked.connect(self.clicked)
        self.job = None
        self.wake = 0.0
        self.held = False
        self.was_caret = 0.0
        self.touched = 0.0
        self.hearing: list[tuple[float, str]] = []
        self.opened = 0.0
        self.more = False
        self.answer: bool | None = None
        self.escaped = self.asked = 0.0
        self.script = [REQUEST, MORE]
        self.mail_font = QFont("Liberation Sans")
        self.mail_font.setPixelSize(14)
        self.mail_font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        self.mail_size = QFontMetricsF(self.mail_font)
        self.written = ""
        signal.signal(signal.SIGTERM, lambda *_: self.app.quit())

    # ---- the person ------------------------------------------------------------------

    def summon(self) -> None:
        if self.ink.open:
            return self.dismiss()
        self.ink.listen()
        self.voice.play("open")
        self.opened = self.ink.now
        self.hearing = timed(self.script[1 if self.ink.working else 0])
        self.sheet.take_keys(True)

    def dismiss(self) -> None:
        self.ink.close()
        self.hearing = []
        self.sheet.take_keys(False)

    def submit(self) -> None:
        self.ink.hear(self.ink.text, tuple(self.settled["connected"]))      # a typed name counts too
        if not self.ink.text.strip():
            return
        if self.ink.text.strip().lower().rstrip(".") in ("settings", "open settings") and not self.ink.working:
            return self.open_settings()
        self.sheet.take_keys(False)
        self.hearing = []
        self.voice.play("fall")
        again = self.ink.alive
        self.ink.release()
        if again:
            self.more = True
        else:
            self.more, self.written, self.answer, self.held = False, "", None, False
            self.job, self.wake = self.task(), 0.0

    def open_settings(self) -> None:
        self.dismiss()
        if self.settings is None:
            self.settings = Settings(DARK)
            self.settings.changed.connect(self.adopt)
            self.settings.closed.connect(lambda: setattr(self, "settings", None))
        self.settings.present()

    def adopt(self, settings: dict) -> None:
        self.settled = settings
        self.ink.use(settings["brain"])
        self.ink.pace = 1.5 - settings["speed"]
        self.voice.on = settings["sound"]

    def typed_key(self, key: int, text: str) -> None:
        if not self.ink.open:
            return
        if key == Qt.Key.Key_Tab:
            names = self.settled["connected"]
            self.ink.use(names[(names.index(self.ink.who) + 1) % len(names)] if self.ink.who in names else names[0])
        elif key == Qt.Key.Key_Comma and not self.ink.text and not text.strip(",\x0c"):
            self.open_settings()
        elif key == Qt.Key.Key_Escape:
            self.dismiss()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.submit()
        elif key == Qt.Key.Key_Backspace:
            self.hush()
            self.ink.set_text(self.ink.text[:-1])
        elif text and text.isprintable():
            self.hush()
            self.ink.set_text(self.ink.text + text)

    def hush(self) -> None:
        """The first key turns listening into typing."""
        if self.hearing:
            self.hearing = []
            self.ink.loudness.to(0)
            self.ink.set_text("")      # half a heard sentence is not a draft
        self.ink.caret_on = True

    def pressed(self, symbol: int) -> None:
        if self.answer is None and self.ink.around and self.ink.hold.target:
            # a Return already on its way when the question appeared is not an answer
            if symbol == XK.XK_Escape or self.ink.now - self.asked > 0.6:
                self.answer = symbol == XK.XK_Return
            return
        if symbol == XK.XK_Escape and self.ink.working and not self.ink.open:
            if 0.02 < self.ink.now - self.escaped < 1.0:
                self.stop()
            elif self.ink.now - self.escaped >= 1.0:
                self.escaped = self.ink.now

    def moved(self, x: float, y: float) -> None:
        self.touched = self.ink.now
        busy = self.job is not None and not (self.ink.around and self.ink.hold.target)
        if busy and not self.held and self.ink.fall is None:
            self.held = True
            self.ink.pause.to(1)
            self.ink.think.to(0)
            self.was_caret = self.ink.caret.target
            self.ink.caret.to(0)     # whole again, so the pause can be seen
        if self.held:
            # step aside for the person's hand
            dx, dy = self.ink.x - x, self.ink.y - y
            far = math.hypot(dx, dy) or 1
            push = max(0.0, 54 - far) * 0.8
            # off the line it was writing, so every letter stays readable
            self.ink.away[0].to(dx / far * push + (16 if self.was_caret else 0))
            self.ink.away[1].to(dy / far * push)

    def clicked(self, x: float, y: float) -> None:
        from PySide6.QtCore import QPointF
        for i, rect in enumerate(self.ink.answer_rects()):
            if rect.contains(QPointF(x, y)):
                self.answer = i == 0
                return
        if self.ink.working and self.ink.stop_rect().contains(QPointF(x, y)):
            self.stop()
        elif not self.ink.open and y < 60:
            self.summon()

    def stop(self) -> None:
        """Nothing is sent to any application after this line."""
        self.job, self.held = None, False
        self.hands.claim(False)
        if self.ink.open:
            self.dismiss()
        self.ink.settle_question()
        self.ink.pause.to(0)
        self.ink.gather()
        self.ink.drop_note()
        self.ink.caret.to(0)
        self.ink.tip.to(0)
        self.ink.working = False
        self.ink.fall = self.ink.follow = None
        self.ink.home(0.42)
        self.voice.play("stop")
        self.job = self.leave()

    # ---- time ------------------------------------------------------------------------

    def tick(self, dt: float) -> None:
        ink = self.ink
        if self.hearing:
            t = ink.now - self.opened
            spoken = [w for at, w in self.hearing if at <= t]
            if spoken:
                ink.hear(spoken[-1], tuple(self.settled["connected"]))
            end = self.hearing[-1][0]
            beat = 0.55 + 0.45 * math.sin(t * 13) * math.sin(t * 4.3 + 1)
            ink.loudness.to(beat if 0.15 < t < end + 0.1 else 0)
            if t > end + 0.75:
                self.submit()
        if self.held:
            quiet = ink.now - self.touched
            ink.level = smooth((quiet - 0.25) / (REST - 0.25))
            if quiet >= REST:
                self.held = False
                ink.pause.set(0)
                ink.caret.to(self.was_caret)
                ink.level = 0.0
                ink.away[0].to(0)
                ink.away[1].to(0)
        ink.step(dt, self.held)
        if self.job and not self.held and ink.now >= self.wake:
            try:
                self.wake = ink.now + (next(self.job) or 0)
            except StopIteration:
                self.job = None

    # ---- the prepared task -----------------------------------------------------------

    def arrive(self):
        while self.ink.travel:
            yield

    def look(self, seconds: float):
        self.ink.tip.to(0)
        self.ink.think.to(1)
        yield seconds
        self.ink.think.to(0)

    def reach(self, x: float, y: float):
        self.ink.tip.to(0.25)
        self.ink.go(x, y)
        while self.ink.travel:
            if self.ink.travel.elapsed > self.ink.travel.seconds * 0.6:
                self.ink.tip.to(1)
            yield
        yield 0.10

    @staticmethod
    def brush(x0: float, x1: float, y: float) -> list[tuple[float, float, float]]:
        """One solid stroke from left to right: it lands, swells, and lifts off."""
        out = []
        for i in range(61):
            u = i / 60
            out.append((x0 + (x1 - x0) * u, y + 1.6 * math.sin(math.pi * u * 1.15) - 1.4 * u,
                        0.5 + 1.75 * smooth(u * 4.5) * (1 - 0.62 * smooth((u - 0.45) / 0.55))))
        return out

    def press(self, x: float, y: float):
        self.ink.press.to(1)
        yield 0.06
        self.hands.click(x, y)
        self.voice.play("press")
        yield 0.05
        self.ink.press.to(0, 0.28, 0.5)
        yield 0.12
        self.ink.read_ground(x, y)      # what was pressed may be gone
        yield 0.08
        self.ink.press.response, self.ink.press.damping = 0.09, 1.0

    def caret_at(self, text: str) -> tuple[float, float]:
        x0, y0, wide, line = TEXT
        row, left = 0, 0.0
        for n, paragraph in enumerate(text.split("\n")):
            row += n > 0
            left = 0.0
            for word in paragraph.replace(" ", " \0").split("\0"):
                w = self.mail_size.horizontalAdvance(word)
                if left + self.mail_size.horizontalAdvance(word.rstrip()) > wide and left:
                    row, left = row + 1, 0.0
                left += w
        return x0 + left + 1.5, y0 + (row + 0.5) * line

    def write(self, text: str):
        rhythm = random.Random(3)
        for c in text:
            self.written += c
            self.ink.follow = self.caret_at(self.written)
            self.hands.type(c)
            yield self.ink.pace * (0.016 + rhythm.random() * 0.020 + (0.07 if c in ",.\n" else 0.0))

    def task(self):
        ink = self.ink
        while ink.fall is not None:
            yield
        yield from self.look(0.85)

        x0, y0, x1, y1 = TOTAL
        yield from self.reach(x1 - 9, (y0 + y1) / 2 + 4)
        yield from self.press(x1 - 9, (y0 + y1) / 2 + 4)
        yield 0.12
        ink.tip.to(0)
        ink.size.to(0.5)
        ring = self.brush(x0 + 38, x1 + 3, y1 - 3)
        ink.go(*ring[0][:2], 0.7)
        yield from self.arrive()
        ink.draw(ring)
        while ink.line and ink.line_to < 1:
            yield
        ink.go(ring[-1][0] + 26, ring[-1][1] - 2, 0.8)
        yield from self.arrive()
        ink.size.to(1)
        ink.write_note("3,170 more than November")
        while ink.note_shown < len(ink.note):
            yield
        yield 1.5
        ink.drop_note()
        ink.gather()
        yield 0.22

        yield from self.reach(REPLY[0] + 22, REPLY[1] + 4)
        yield from self.press(REPLY[0] + 22, REPLY[1] + 4)
        ink.tip.to(0)
        spot = self.caret_at("")
        ink.go(*spot)
        while ink.travel:
            if ink.travel.elapsed > ink.travel.seconds * 0.55:
                ink.caret.to(1)
            yield
        yield 0.1
        yield from self.write("Hi Mara,\n\nDecember came to 48,210, which is 3,170 more than November.")
        for _ in range(60):      # a moment in which the person may add something
            if self.more or ink.open or ink.second:
                break
            yield 0.01
        while ink.open or ink.second:
            yield
        if self.more:
            ink.caret.to(0)
            yield from self.look(0.75)
            ink.caret.to(1)
            yield 0.18
            yield from self.write(" Most of it is salaries.")
        yield from self.write("\n\nLea")
        yield 0.25

        ink.caret.to(0)
        yield from self.reach(SEND[2] - 4, SEND[3] - 7)
        self.answer = None
        self.asked = ink.now
        ink.ask(SEND, "Send to Mara?")
        self.voice.play("ask")
        self.hands.claim(True)
        while self.answer is None:
            yield
        self.hands.claim(False)
        ink.settle_question()
        yield 0.2
        if not self.answer:
            ink.say("Not sent")
        else:
            yield from self.press(SEND[2] - 4, SEND[3] - 7)
            yield 0.25
        yield from self.back("Sent to Mara" if self.answer else "Not sent")

    def back(self, words: str):
        self.ink.tip.to(0)
        self.ink.home()
        yield from self.arrive()
        self.voice.play("done" if self.answer else "stop")
        self.ink.vanish()
        self.ink.say(words)

    def leave(self):
        while self.ink.travel:
            yield
        self.ink.vanish()


if __name__ == "__main__":
    play = Play()
    print("ready", flush=True)
    code = play.app.exec()
    report = os.environ.get("INK_REPORT")
    if report:
        frames = sorted(play.sheet.frames)
        n = len(frames) or 1
        Path(report).write_text(json.dumps({"sounds": play.voice.log, "frames": n,
                                            "median_ms": frames[n // 2] * 1000 if frames else 0,
                                            "p95_ms": frames[int(n * .95)] * 1000 if frames else 0,
                                            "p99_ms": frames[int(n * .99)] * 1000 if frames else 0}))
    os._exit(code)
