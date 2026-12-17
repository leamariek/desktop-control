"""What the ink is doing. One drop, one edge, and the words on them.

The edge is the ink resting on the top of the screen: it opens to take a request and
keeps the word Stop while work is under way. The drop is the agent: pointer, caret, pen,
note and question are its forms, never separate things. `step` advances time, `bodies`
says what to pour, `write` sets the words. Nothing here knows about windows or input.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QPainter

from . import material as m
from .motion import Spring, Travel, smooth

BLACK, WHITE = QColor("#101010"), QColor("#F6F4EF")
FLAME = QColor("#FF5B2E")
ON_FLAME = QColor("#1A0803")
REST = (34.0, 3.5)
LINE = 22.0
WIDEST = 560.0
PAD = 20.0


def font(size: float, weight: int = 500) -> QFont:
    if not font.family:
        path = Path(__file__).parent / "fonts" / "Inter.ttf"
        font.family = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(str(path)))[0]
    f = QFont(font.family)
    f.setPixelSize(size)
    f.setVariableAxis(QFont.Tag("wght"), weight)
    f.setVariableAxis(QFont.Tag("opsz"), min(32.0, max(14.0, size)))
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    f.setStyleStrategy(QFont.StyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.NoSubpixelAntialias))
    return f


font.family = ""


def mix(a: QColor, b: QColor, t: float) -> QColor:
    t = min(1.0, max(0.0, t))
    return QColor.fromRgbF(*(a.getRgbF()[i] + (b.getRgbF()[i] - a.getRgbF()[i]) * t for i in range(4)))


class Presence:
    def __init__(self, width: float, dark: bool) -> None:
        self.width, self.middle = width, width / 2
        self.dark = dark
        self.ink, self.paper = (WHITE, BLACK) if dark else (BLACK, WHITE)
        # The edge keeps the desktop's tone. The drop takes the one that reads where it is going.
        self.tone = Spring(1.0 if dark else 0.0, 0.16)
        self.ground = lambda x, y: None      # how light the screen is there, 0 to 1
        self.drawn_tone = self.tone.value
        self.text_font, self.word_font = font(16, 480), font(14, 560)
        self.text_size, self.word_size = QFontMetricsF(self.text_font), QFontMetricsF(self.word_font)
        self.now = 0.0
        self.wake = lambda: None      # whoever draws sleeps while nothing moves
        self.pace = 1.0      # 1.5 deliberate, 0.5 fast

        # the edge
        self.w = Spring(REST[0], 0.36, 0.86)
        self.h = Spring(REST[1], 0.30, 0.90)
        self.origin = Spring(0, 0.20)
        self.open = False
        self.near = False
        self.text = ""
        self.born: list[float] = []
        self.sinking: list[tuple[str, float, float, float]] = []
        self.sunk_at = -9.0
        self.steady = False
        self.caret_on = False
        self.loudness = Spring(0, 0.16)
        self.working = False
        self.stop_word = Spring(0, 0.22)
        self.sendable = False        # the edge offers Send beside the words
        self.send_word = Spring(0, 0.16)
        self.who, self.who_before = "", ""      # the AI at work
        self.roll = Spring(1, 0.30, 0.82)
        self.who_room = Spring(0, 0.30, 0.9)
        self.result = ""
        self.result_word = Spring(0, 0.26)
        self.result_until = 0.0

        # the drop
        self.alive = False
        self.x, self.y = self.middle, 0.0
        self.vx = self.vy = 0.0
        self.size = Spring(0, 0.28, 0.72)
        self.tip = Spring(0, 0.22, 0.8)
        self.caret = Spring(0, 0.24, 0.95)
        self.press = Spring(0, 0.09)
        self.think = Spring(0, 0.35)
        self.warm = Spring(0, 0.22)
        self.pause = Spring(0, 0.22, 0.9)   # 1 while the person has the mouse
        self.level = 0.0                    # how far it has swollen back
        self.away = (Spring(0, 0.4, 0.8), Spring(0, 0.4, 0.8))
        self.travel: Travel | None = None
        self.fall: float | None = None
        self.follow: tuple[float, float] | None = None
        self.second: list[float] | None = None   # a new instruction on its way to the drop
        # its other forms
        self.line: list[tuple[float, float, float]] = []
        self.line_from, self.line_to = 0.0, 0.0
        self.gathering = False
        self.note = ""
        self.note_shown = 0.0
        self.note_w, self.note_on = Spring(0, 0.20, 0.95), Spring(0, 0.24, 0.9)
        self.around: tuple[float, float, float, float] | None = None
        self.question, self.answers = "", ("Yes", "Not yet")
        self.hold = Spring(0, 0.34, 0.82)
        self.over = -1

    # ---- the edge --------------------------------------------------------------------

    def lines(self) -> list[tuple[int, str]]:
        """The request, wrapped: (index of the first character, characters)."""
        out, start = [], 0
        while True:
            rest = self.text[start:]
            if self.text_size.horizontalAdvance(rest) <= WIDEST or " " not in rest:
                return out + [(start, rest)]
            cut = rest.rfind(" ", 0, next(i for i in range(len(rest) + 1)
                                          if self.text_size.horizontalAdvance(rest[:i]) > WIDEST))
            if cut <= 0:
                return out + [(start, rest)]
            out.append((start, rest[:cut + 1]))
            start += cut + 1

    def listen(self) -> None:
        self.wake()
        self.open, self.result_until = True, 0.0
        self.text, self.born = "", []
        self.origin.set(0)

    def set_text(self, text: str) -> None:
        keep = 0
        while keep < min(len(text), len(self.text)) and text[keep] == self.text[keep]:
            keep += 1
        self.born = self.born[:keep] + [self.now + 0.007 * i for i in range(len(text) - keep)]
        was_empty = not self.text
        self.text = text
        if was_empty:
            self.origin.set(-self.text_size.horizontalAdvance(text) / 2)

    def hear(self, words: str, names: tuple[str, ...] = ("Claude", "Codex", "Grok")) -> None:
        """Show what was said so far. A name at the front picks the AI and leaves the sentence."""
        first, _, rest = words.partition(" ")
        if first.rstrip(",.:").lower() in (n.lower() for n in names):
            self.use(next(n for n in names if n.lower() == first.rstrip(",.:").lower()))
            words = rest
        words = words[:1].upper() + words[1:]
        if words != self.text:
            self.set_text(words)

    def close(self) -> None:
        self.open, self.text, self.born, self.caret_on = False, "", [], False
        self.loudness.to(0)

    def release(self) -> None:
        """Let the request go: the words sink, gather, and fall off the edge as the drop."""
        self.sinking = [(c, x, y, 0.0) for c, x, y, _ in self._glyphs()]
        self.sunk_at = self.now
        self.close()
        self.steady = self.alive     # Stop stays in sight through every later request
        if self.alive:
            self.second = [self.middle + self._input_shift(), self.h.value - 10, 0.0]
            return
        self.alive, self.working = True, True
        self.tone.set(1.0 if self.dark else 0.0)
        self.x, self.y, self.fall = self.middle, self.h.value - 12, 0.0
        self.vx = self.vy = 0
        for s in (self.tip, self.caret, self.warm, self.pause, self.think, self.hold, self.note_on):
            s.set(0)
        self.size.set(0.75)
        self.size.to(1)

    def say(self, text: str, seconds: float = 2.4) -> None:
        self.wake()
        self.result, self.result_until = text, self.now + seconds

    def _stop_room(self) -> float:
        return self.word_size.horizontalAdvance("Stop")

    def _input_shift(self) -> float:
        if not self.open:
            return 0.0
        return (self.who_room.value - self._right_room()) / 2

    def _right_room(self) -> float:
        """What stands to the right of the words: Send, and Stop while there is work."""
        return (self.word_size.horizontalAdvance("Send") + 22 if self.sendable and self.text else 0) \
            + (self._stop_room() + 22 if self.working else 0)

    def use(self, who: str) -> None:
        """Change which AI takes the next request. The names roll like a counter."""
        if who != self.who:
            self.wake()
            self.who_before, self.who = self.who, who
            self.roll.set(0)
            self.roll.to(1)

    def _edge_target(self) -> tuple[float, float]:
        if self.open:
            rows = self.lines()
            widest = max(self.text_size.horizontalAdvance(t) for _, t in rows)
            w = max(96.0, widest + 2 * PAD) + self._right_room()
            return w + self.who_room.target, 42 + LINE * (len(rows) - 1)
        if self.now < self.result_until:
            return self.text_size.horizontalAdvance(self.result) + 2 * PAD, 40
        if self.working:
            return self._stop_room() + 34 + self.who_room.target, 30
        return (REST[0] + 12, REST[1] + 3) if self.near else REST

    def _glyphs(self):
        """(character, x, baseline, age) for the request as it stands."""
        shift = self.middle + self._input_shift()
        for row, (start, text) in enumerate(self.lines()):
            left = self.origin.value if row == 0 and len(self.lines()) == 1 else -self.text_size.horizontalAdvance(text) / 2
            for i, c in enumerate(text):
                yield c, shift + left + self.text_size.horizontalAdvance(text[:i]), 26.5 + LINE * row, \
                    self.now - self.born[start + i]

    def stop_rect(self) -> QRectF:
        room = self._stop_room()
        right = self.middle + self.w.value / 2 - (PAD if self.open else 17)
        return QRectF(right - room - 10, 0, room + 22, min(self.h.value, 42))

    def send_rect(self) -> QRectF:
        if not (self.open and self.sendable and self.text):
            return QRectF()
        room = self.word_size.horizontalAdvance("Send")
        right = self.middle + self.w.value / 2 - PAD - (self._stop_room() + 22 if self.working else 0)
        return QRectF(right - room - 10, 0, room + 20, min(self.h.value, 42))

    def edge_rect(self) -> QRectF:
        grow = 14 if not self.open and not self.working else 2
        return QRectF(self.middle - self.w.value / 2 - grow, 0, self.w.value + 2 * grow, self.h.value + 4)

    # ---- the drop --------------------------------------------------------------------

    def go(self, x: float, y: float, pace: float = 1.0) -> None:
        self.follow = None
        self.travel = Travel((self.x, self.y), (x, y), pace * self.pace)
        self.read_ground(x, y)

    def read_ground(self, x: float, y: float) -> None:
        light = self.ground(x + 7.6, y + 10.6)      # where the body will lie, not its tip
        if light is not None:      # in between, stay as it is: no flicker over grey
            self.tone.to(0.0 if light > 0.55 else 1.0 if light < 0.42 else round(self.tone.target))

    def home(self, pace: float = 0.9) -> None:
        self.go(self.middle, 6, pace)
        self.tone.to(1.0 if self.dark else 0.0)

    def vanish(self) -> None:
        self.alive = self.working = False
        self.travel = self.fall = self.follow = self.second = None
        self.around, self.note, self.line = None, "", []
        self.gathering = False
        self.hold.set(0)
        self.note_on.set(0)

    def draw(self, points: list[tuple[float, float, float]]) -> None:
        self.line, self.line_from, self.line_to, self.gathering = points, 0.0, 0.0, False
        self.drawn_tone = self.tone.target

    def gather(self) -> None:
        self.gathering = True

    def write_note(self, text: str) -> None:
        self.note, self.note_shown = text, 0.0
        self.note_w.set(17)
        self.note_on.to(1)

    def drop_note(self) -> None:
        self.note_on.to(0)

    def ask(self, around: tuple[float, float, float, float], question: str) -> None:
        self.around, self.question, self.over = around, question, -1
        self.warm.to(1)
        self.hold.to(1)

    def settle_question(self) -> None:
        self.hold.to(0)
        self.warm.to(0)

    def _question_box(self) -> tuple[float, float, float, float]:
        x0, y0, x1, y1 = self.around
        w = (self.text_size.horizontalAdvance(self.question) + 44
             + sum(self.word_size.horizontalAdvance(a) + 20 for a in self.answers))
        h = 40
        top = (y0 + y1) / 2 - h / 2
        if x1 + 20 + w < self.width - 12:
            return x1 + 17, top, x1 + 17 + w, top + h
        return x0 - 17 - w, top, x0 - 17, top + h

    def answer_rects(self) -> list[QRectF]:
        if not self.around or self.hold.value < 0.6:
            return []
        x0, y0, x1, y1 = self._question_box()
        x = x0 + 16 + self.text_size.horizontalAdvance(self.question) + 14
        out = []
        for a in self.answers:
            w = self.word_size.horizontalAdvance(a)
            out.append(QRectF(x, y0, w + 20, y1 - y0))
            x += w + 20
        return out

    # ---- time ------------------------------------------------------------------------

    def step(self, dt: float, held: bool = False) -> None:
        self.now += dt
        self.who_room.to(self.word_size.horizontalAdvance(self.who) + 16 if self.who else 0)
        w, h = self._edge_target()
        self.w.to(w)
        self.h.to(h)
        self.stop_word.to(1 if self.working and self.now >= self.result_until
                          and (self.steady or self.now - self.sunk_at > 0.26) else 0)
        self.send_word.to(1 if self.open and self.sendable and self.text else 0)
        self.result_word.to(1 if self.now < self.result_until - 0.22 else 0)
        if self.text:
            self.origin.to(-self.text_size.horizontalAdvance(self.text) / 2)
        for s in (self.w, self.h, self.origin, self.loudness, self.stop_word, self.send_word, self.result_word, self.size,
                  self.tip, self.caret, self.press, self.think, self.warm, self.pause, *self.away,
                  self.roll, self.who_room,
                  self.note_w, self.note_on, self.hold, self.tone):
            s.step(dt)
        if self.sinking and self.now - self.sunk_at > 0.6:
            self.sinking = []
        px, py = self.x, self.y
        if self.fall is not None:
            self.fall += dt
            t = self.fall / 0.46
            goal = 30 + 34
            if t < 1:
                # it hangs, stretches, then lets go
                self.y = 18 + (goal - 18) * (0.22 * smooth(t / 0.45) if t < 0.45 else
                                             0.22 + 0.78 * smooth((t - 0.45) / 0.55))
            else:
                self.y, self.fall = goal, None
        elif self.travel and not held:
            self.x, self.y = self.travel.step(dt)
            if self.travel.done:
                self.x, self.y = self.travel.b
                self.travel = None
        elif self.follow and not held:
            pull = 1 - math.exp(-dt / 0.004)
            self.x += (self.follow[0] - self.x) * pull
            self.y += (self.follow[1] - self.y) * pull
        if self.line and not held:
            if not self.gathering and self.line_to < 1:
                self.line_to = min(1.0, self.line_to + dt / 0.62)
                i = min(len(self.line) - 1, int(smooth(self.line_to) * (len(self.line) - 1)))
                self.x, self.y = self.line[i][0], self.line[i][1]
            elif self.gathering:
                self.line_from += dt / 0.30
                if self.line_from >= 1:
                    self.line, self.gathering = [], False
        if self.note:
            if not held and self.note_on.target:
                self.note_shown = min(len(self.note), self.note_shown + dt * 46)
            if self.note_on.target == 0 and self.note_on.value < 0.02:
                self.note = ""
            shown = self.text_size.horizontalAdvance(self.note[:int(self.note_shown)])
            self.note_w.to(shown + 28 if self.note_on.target else 17)
        if self.around and self.hold.target == 0 and self.hold.value < 0.02:
            self.around = None
        if self.second:
            s = self.second
            s[2] += dt
            t = smooth(max(0.0, s[2] - 0.12) / 0.42)
            fx, fy = self.middle + self._input_shift(), 30.0
            cx, cy = self.x + 7, self.y + 9
            s[0] = fx + (cx - fx) * t
            s[1] = fy + (cy - fy) * t + (1 - t) * 14 * smooth(s[2] / 0.12)
            if s[2] > 0.54:
                self.second = None
                self.size.velocity += 7.0
        if dt > 0:
            blend = 1 - math.exp(-dt / 0.018)
            self.vx += ((self.x - px) / dt - self.vx) * blend
            self.vy += ((self.y - py) / dt - self.vy) * blend

    @property
    def asleep(self) -> bool:
        """At rest on the edge: closed, no drop, nothing said, nobody near."""
        return self.still and not (self.open or self.alive or self.working or self.near or self.now < self.result_until)

    @property
    def still(self) -> bool:
        """Nothing moves: no frame needs drawing."""
        return (not self.alive and not self.open and not self.sinking and self.now >= self.result_until
                and self.w.resting and self.h.resting and self.stop_word.resting and self.result_word.resting)

    # ---- shape -----------------------------------------------------------------------

    def bodies(self) -> list[m.Body]:
        out = [self._edge_body()]
        if self.alive:
            out.append(self._drop_body())
        if self.second:
            x, y, t = self.second
            out.append(m.Body([m.circle(x, y, 6.5, 12)], self.ink))
        return m.merge(out)

    def drop_ink(self, ink: bool = True) -> QColor:
        t = self.tone.value
        return mix(BLACK, WHITE, t if ink else 1 - t)

    def line_ink(self) -> QColor:
        return mix(BLACK, WHITE, self.drawn_tone)

    def _edge_body(self) -> m.Body:
        w, h, x = max(8, self.w.value), max(1, self.h.value), self.middle
        loud, now = self.loudness.value, self.now
        surface = None
        if loud > 0.01:
            def surface(X):
                u = (X - x) / (w / 2)
                window = np.clip(1 - u * u, 0, 1) ** 1.5
                return loud * window * (3.4 * np.sin(X * 0.052 - now * 9.5) + 2.5 * np.sin(X * 0.083 + now * 7.1)
                                        + 1.5 * np.sin(X * 0.137 - now * 13.0))
        return m.Body([m.slab(x - w / 2, -60, x + w / 2, h, min(12, h * 0.7 + 1.5), 10, surface)],
                      self.ink, wet=min(17, 7 + h * 0.3))

    def _drop_body(self) -> m.Body:
        color = mix(self.drop_ink(), FLAME, self.warm.value)
        x, y = self.x + self.away[0].value, self.y + self.away[1].value
        s = max(0.0, self.size.value) * (1 - 0.16 * self.press.value)
        s *= 1 - 0.56 * self.pause.value * (1 - self.level)
        tip, caret, hold = self.tip.value, self.caret.value, self.hold.value
        note = self.note_on.value if self.note else 0.0
        shapes: list[m.Shape] = []
        lone = s * (1 - min(1, max(note, hold if self.around else 0) * 1.6))
        speed = math.hypot(self.vx, self.vy)
        cx, cy = x + 7.6 * tip * s, y + 10.6 * tip * s
        if lone > 0.06:
            stretch = min(17.0, speed * 0.0115) * (1 - caret)
            r = (7.6 * (1 - 0.22 * stretch / 17)) * lone
            r += (1.25 - r) * caret
            half = 8.6 * caret
            if caret > 0.02:
                shapes.append(m.taper(cx, cy - half, r, cx, cy + half, r))
            else:
                shapes.append(m.circle(cx, cy, r))
            if stretch > 0.6:
                ux, uy = self.vx / speed, self.vy / speed
                shapes.append(m.taper(cx, cy, r * 0.985, cx - ux * stretch, cy - uy * stretch, r * 0.42, 2))
            if tip > 0.03:
                dip = self.press.value * 1.6
                shapes.append(m.taper(cx, cy, r * 0.86, x + 0.3 + (cx - x) * (1 - tip) + dip,
                                      y + 0.4 + (cy - y) * (1 - tip) + dip, 0.45, 2))
            if self.think.value > 0.02:
                a, q = self.now * 5.2, self.think.value
                for i, (far, small) in enumerate(((7.2, 3.6), (6.2, 2.8))):
                    b = a * (1 if i == 0 else -0.73) + i * 2.1
                    shapes.append(m.circle(cx + math.cos(b) * far * q, cy + math.sin(b) * far * q, small * lone, 9))
        if note > 0.02:
            w = max(17, self.note_w.value)
            half = 8.5 + 9.5 * min(1, note)
            shapes.append(m.slab(x - 8.5, y - half, x - 8.5 + w, y + half, 8.5 + 1.5 * note, 8))
        if self.around and hold > 0.02:
            x0, y0, x1, y1 = self.around
            bx0, by0, bx1, by1 = self._question_box()
            grown = smooth(hold) if self.hold.target else hold
            if grown > 0.02:
                if bx0 > x1:
                    bx1 = bx0 - 6 + (bx1 - bx0 + 6) * grown
                else:
                    bx0 = bx1 + 6 - (bx1 - bx0 + 6) * grown
                cy_, hh = (by0 + by1) / 2, (by1 - by0) / 2 * (0.3 + 0.7 * grown)
                if not self.hold.target:      # drawn back into the drop, never left behind
                    back = 1 - smooth(hold / 0.9)
                    bx0, bx1 = bx0 + (x - 4 - bx0) * back, bx1 + (x + 8 - bx1) * back
                    cy_ += (y + 5 - cy_) * back
                shapes.append(m.slab(bx0, cy_ - hh, bx1, cy_ + hh, 10, 13))
                if self.hold.target:          # one solid body whose tip touches what it asks about
                    side, at = (bx0, x1 + 3) if bx0 > x1 else (bx1, x0 - 3)
                    inward = 9 if bx0 > x1 else -9
                    shapes.append(m.taper(side + inward, cy_, hh * 0.52, side + (at - side) * grown, cy_, 0.6, 9))
        return m.Body(shapes, color)

    def drawn(self) -> list[tuple[float, float, float]]:
        if not self.line:
            return []
        n = len(self.line) - 1
        a, b = int(smooth(self.line_from) * n), int(smooth(self.line_to) * n)
        return self.line[a:b + 1]

    # ---- words -----------------------------------------------------------------------

    def write(self, p: QPainter) -> None:
        """All words, in place. The caller clips them to the ink."""
        p.setFont(self.text_font)
        last = None
        for c, x, y, age in self._glyphs() if self.open else ():
            t = smooth(age / 0.16)
            p.setPen(self._tone(self.paper, t))
            p.drawText(QPointF(x, y + 3 * (1 - t)), c)
            last = (x + self.text_size.horizontalAdvance(c), y)
        if self.open and self.caret_on:
            x, y = last or (self.middle + self._input_shift(), 26.5)
            pulse = 0.5 + 0.5 * math.cos(self.now * 5.6)
            p.fillRect(QRectF(x + 1.5, y - 14, 1.5, 18), self._tone(self.paper, 0.15 + 0.85 * smooth(pulse * 1.6)))
        if self.sinking:
            bottom = 34.0
            for c, x, y, _ in self.sinking:
                far = x - self.middle
                t = smooth((self.now - self.sunk_at) / 0.24)
                if t >= 1:
                    continue
                p.save()
                # the line narrows as one, and its middle goes first
                p.translate(self.middle + far * (1 - 0.72 * t), y + (bottom - y) * t * math.exp(-(far / 90) ** 2))
                p.scale(1 - 0.72 * t, 1 - 0.45 * t)
                p.setPen(self._tone(self.paper, (1 - t) ** 1.3))
                p.drawText(QPointF(0, 0), c)
                p.restore()
        if self.result_word.value > 0.02:
            w = self.text_size.horizontalAdvance(self.result)
            p.setPen(self._tone(self.paper, self.result_word.value))
            p.drawText(QPointF(self.middle - w / 2, 25.5 - 3 * (1 - self.result_word.value)), self.result)
        if self.stop_word.value > 0.02:
            r = self.stop_rect()
            p.setFont(self.word_font)
            p.setPen(self._tone(self.paper, self.stop_word.value * (0.62 if self.open else 1)))
            p.drawText(QPointF(r.x() + 10, min(25.8, self.h.value * 0.5 + 4.7)), "Stop")
        if self.send_word.value > 0.02 and (r := self.send_rect()).width():
            p.setFont(self.word_font)
            p.setPen(self._tone(self.paper, self.send_word.value))
            p.drawText(QPointF(r.x() + 10, 25.8), "Send")
        if self.who and (self.open or (self.working and self.stop_word.value > 0.02)):
            t, seen = self.roll.value, 1.0 if self.open else self.stop_word.value
            p.setFont(self.word_font)
            left = self.middle - self.w.value / 2 + (PAD if self.open else 17)
            base = min(25.8, self.h.value * 0.5 + 4.7)
            for name, shift, alpha in ((self.who_before, -17 * t, 1 - t), (self.who, 17 * (1 - t), t)):
                p.setPen(self._tone(self.paper, max(0.0, min(1.0, alpha)) * 0.58 * seen))
                p.drawText(QPointF(left, base + shift), name)
        if self.note and self.note_shown >= 1:
            p.setFont(self.text_font)
            p.setPen(self._tone(self.drop_ink(False), self.note_on.value))
            p.drawText(QPointF(self.x + self.away[0].value + 5.5, self.y + self.away[1].value + 5.5),
                       self.note[:int(self.note_shown)])
        if self.around and self.hold.value > 0.5:
            t = smooth((self.hold.value - 0.5) / 0.45)
            x0, y0, _, y1 = self._question_box()
            base = (y0 + y1) / 2 + 5.5
            p.setFont(self.text_font)
            p.setPen(self._tone(ON_FLAME, t))
            p.drawText(QPointF(x0 + 16, base), self.question)
            p.setFont(self.word_font)
            for i, (rect, word) in enumerate(zip(self.answer_rects(), self.answers)):
                p.setPen(self._tone(ON_FLAME, t))
                p.drawText(QPointF(rect.x() + 10, base - 0.5), word)
                if i == (self.over if self.over >= 0 else 0):
                    p.fillRect(QRectF(rect.x() + 10, base + 4, rect.width() - 20, 1.5), self._tone(ON_FLAME, t))

    @staticmethod
    def _tone(color: QColor, alpha: float) -> QColor:
        out = QColor(color)
        out.setAlphaF(min(1.0, max(0.0, alpha)))
        return out
