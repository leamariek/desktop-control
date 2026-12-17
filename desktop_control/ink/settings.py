"""Settings: the one window Desktop Control opens. Its form is that of macOS 27, its accent is ink.

Corners of 20, a sidebar that runs to the window's edge behind a hairline, one seamless
toolbar, and selections and groups concentric with the corner they sit in. No glass, and no
Apple fonts or symbols: those are licensed for Apple's own systems only.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QPlainTextEdit, QWidget

from .. import minds
from ..core import place
from .motion import Spring, smooth
from .presence import font, mix

W, H, SIDE, CORNER = 660, 360, 188, 20
MARGIN = 48          # room for the shadow
BAR = 52
PANES = ("General", "Voice", "Subscriptions", "Instructions")
BRAINS = (("Claude", "claude"), ("Codex", "codex"), ("Grok", "grok"))
LIGHTS = (QColor("#FF5F57"), QColor("#FEBC2E"), QColor("#28C840"))
FILE = Path.home() / ".config" / "desktop-control" / "settings.json"
DEFAULTS = {"brain": "Claude", "connected": ["Claude"], "speed": 0.5, "sound": True, "listen": True, "instructions": ""}


def load() -> dict:
    try:
        return DEFAULTS | json.loads(FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save(value: dict) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(value, ensure_ascii=False, indent=1), "utf-8")


class Settings(QWidget):
    changed = Signal(dict)
    closed = Signal()
    signed = Signal(str, bool)
    looked = Signal(str, bool)

    def __init__(self, dark: bool) -> None:
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Settings")
        self.setFixedSize(QSize(W + 2 * MARGIN, H + 2 * MARGIN))
        self.setMouseTracking(True)
        ink, paper = (QColor("#F2F1EC"), QColor("#1E1E1D")) if dark else (QColor("#121212"), QColor("#FFFFFF"))
        self.dark, self.ink, self.paper = dark, ink, paper
        tint = QColor("white") if dark else QColor("black")
        self.side = mix(paper, tint, 0.045)
        self.group = mix(paper, tint, 0.035 if not dark else 0.06)
        self.hair = mix(paper, ink, 0.11 if not dark else 0.15)
        self.dim = mix(paper, ink, 0.56)
        self.body, self.strong, self.title = font(13.5, 450), font(13.5, 560), font(15, 620)
        self.measure = QFontMetricsF(self.body)
        self.value = load()
        self.pane = 0
        self.slide = Spring(0, 0.26, 0.82)
        self.shown = Spring(0, 0.30, 0.80)
        self.turn = Spring(1, 0.20)
        self.knobs = {k: Spring(float(self.value[k]), 0.22, 0.78) for k in ("sound", "listen")}
        self.speed = Spring(self.value["speed"], 0.12)
        self.fill = {name: Spring(float(name in self.value["connected"]), 1.1, 1.0) for name, _ in BRAINS}
        self.chosen = {name: Spring(float(self.value["brain"] == name), 0.22, 0.7) for name, _ in BRAINS}
        self.leaving = False
        self.dragging = False
        self.over_lights = False
        self.shadow = self._shadow()
        self.note = QPlainTextEdit(self)
        self.note.setPlainText(self.value["instructions"])
        self.note.setFont(self.body)
        self.note.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        self.note.setStyleSheet(f"QPlainTextEdit{{background:transparent;color:{ink.name()};"
                                f"selection-background-color:{ink.name()};selection-color:{paper.name()}}}")
        self.note.setCursorWidth(2)
        g = self._group(0)
        self.note.setGeometry(g.adjusted(10, 8, -10, 0).toRect().x(), int(g.y()) + 8, int(g.width()) - 20, int(g.height()) - 16)
        self.note.hide()
        self.note.textChanged.connect(lambda: self._keep("instructions", self.note.toPlainText()))
        self.signed.connect(self.on_signed)
        self.found: dict[str, bool] = {}      # which programs are here, once known
        self.gone = threading.Event()
        self.looked.connect(self.on_looked)
        for _, command in BRAINS:
            threading.Thread(target=self._look, args=(command,), daemon=True).start()
        self.clock = QTimer(self, timerType=Qt.TimerType.PreciseTimer)
        self.clock.timeout.connect(self._frame)

    def _look(self, command: str) -> None:
        """Asked away from drawing: inside WSL the answer may take half a minute, or not come."""
        while not self.gone.is_set():
            try:
                here = place.present(command)
            except place.NoAnswer:
                self.gone.wait(place.AGAIN)
                continue
            try:
                self.looked.emit(command, here)
            except RuntimeError:
                pass      # the window is gone
            return

    def on_looked(self, command: str, here: bool) -> None:
        self.found[command] = here
        self.update()

    def closeEvent(self, event) -> None:
        self.gone.set()
        super().closeEvent(event)

    def present(self) -> None:
        screen = self.screen().geometry()
        self.move((screen.width() - self.width()) // 2, int((screen.height() - self.height()) * 0.40))
        self.leaving = False
        self.shown.to(1)
        self.show()
        self.raise_()
        self.activateWindow()
        self.clock.start(16)

    def leave(self) -> None:
        self.leaving = True
        self.note.hide()
        self.shown.to(0, 0.18, 1.0)
        self.clock.start(16)

    def _keep(self, key: str, value) -> None:
        self.value[key] = value
        save(self.value)
        self.changed.emit(self.value)

    def _frame(self) -> None:
        springs = (self.slide, self.shown, self.turn, self.speed, *self.knobs.values(), *self.chosen.values(), *self.fill.values())
        for s in springs:
            s.step(0.0167)
        self.update()
        if self.leaving and self.shown.value < 0.03:
            self.clock.stop()
            self.closed.emit()
            self.close()
        elif all(s.resting for s in springs):
            self.clock.stop()

    # ---- places ----------------------------------------------------------------------

    def _item(self, i: int) -> QRectF:
        return QRectF(MARGIN + 11, MARGIN + BAR + 4 + i * 34, SIDE - 22, 31)

    def _group(self, rows: int) -> QRectF:
        return QRectF(MARGIN + SIDE + 22, MARGIN + BAR + 4, W - SIDE - 44, rows * 46 or H - BAR - 26)

    def _row(self, i: int) -> QRectF:
        g = self._group(1)
        return QRectF(g.x(), g.y() + 46 * i, g.width(), 46)

    def _track(self) -> QRectF:
        r = self._row(1)
        return QRectF(r.right() - 16 - 176, r.center().y() - 2.5, 176, 5)

    def _light(self, i: int) -> QRectF:
        return QRectF(MARGIN + 20 + i * 21, MARGIN + 20, 13, 13)

    # ---- the hand --------------------------------------------------------------------

    def mousePressEvent(self, event) -> None:
        at = event.position()
        if self._light(0).adjusted(-3, -3, 3, 3).contains(at):
            return self.leave()
        if self._light(1).adjusted(-3, -3, 3, 3).contains(at):
            return self.showMinimized()
        for i in range(len(PANES)):
            if self._item(i).contains(at):
                if i != self.pane:
                    self.pane = i
                    self.slide.to(i)
                    self.turn.set(0)
                    self.turn.to(1)
                    self.note.setVisible(i == 3)
                    if i == 3:
                        self.note.setFocus()
                self.clock.start(16)
                return
        if at.y() < MARGIN + BAR and self.windowHandle():
            self.windowHandle().startSystemMove()
            return
        row = next((i for i in range(4) if self._row(i).contains(at)), None)
        if self.pane == 0 and row == 1:
            self.dragging = True
            self._drag(at.x())
        elif self.pane == 0 and row == 2:
            self._flip("sound")
        elif self.pane == 1 and row == 0:
            self._flip("listen")
        elif self.pane == 2 and row is not None and row < 3 and self.found.get(BRAINS[row][1], True):
            name = BRAINS[row][0]
            if name not in self.value["connected"]:
                self.connect_to(name)
            else:
                self._choose(name)
        self.clock.start(16)

    def _choose(self, name: str) -> None:
        self._keep("brain", name)
        for other, spring in self.chosen.items():
            spring.to(float(other == name))

    def connect_to(self, name: str) -> None:
        """The program's own sign-in, in the browser. The button fills a little, and to the top once it is done."""
        if self.fill[name].target:
            return
        self.fill[name].set(0.0)
        self.fill[name].to(0.3)

        def wait() -> None:
            done = minds.sign_in(name)
            try:
                self.signed.emit(name, done)
            except RuntimeError:
                pass      # the window is gone; the next start finds the sign-in by itself
        threading.Thread(target=wait, daemon=True).start()

    def on_signed(self, name: str, done: bool) -> None:
        if done and name not in self.value["connected"]:
            self._keep("connected", [*self.value["connected"], name])
        self.fill[name].to(float(done))
        self.clock.start(16)

    def show_pane(self, i: int) -> None:
        self.pane = i
        self.slide.set(i)

    def mouseMoveEvent(self, event) -> None:
        if self.dragging:
            self._drag(event.position().x())
            self.clock.start(16)

    def mouseReleaseEvent(self, event) -> None:
        if self.dragging:
            self.dragging = False
            self._keep("speed", round(self.speed.target, 2))

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape or (event.key() == Qt.Key.Key_W
                                                and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.leave()

    def changeEvent(self, event) -> None:
        self.update()

    def _flip(self, key: str) -> None:
        self._keep(key, not self.value[key])
        self.knobs[key].to(float(self.value[key]))

    def _drag(self, x: float) -> None:
        t = self._track()
        v = min(1.0, max(0.0, (x - t.x()) / t.width()))
        for stop in (0.0, 0.5, 1.0):
            if abs(v - stop) < 0.05:
                v = stop
        self.speed.to(v)

    # ---- drawing ---------------------------------------------------------------------

    def _shadow(self) -> QImage:
        """One soft shadow, as any window has: built small, scaled up smooth."""
        image = QImage(self.width() // 4, self.height() // 4, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        p = QPainter(image)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(0.25, 0.25)
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(34):
            spread = 34 - i
            p.setBrush(QColor(0, 0, 0, 1))
            p.drawRoundedRect(QRectF(MARGIN - spread, MARGIN - spread + 9, W + 2 * spread, H + 2 * spread),
                              CORNER + spread, CORNER + spread)
        p.end()
        return image

    def paintEvent(self, _event) -> None:
        self.draw(QPainter(self))

    def draw(self, p: QPainter) -> None:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        s = self.shown.value
        p.setOpacity(min(1.0, smooth(s * 1.4)))
        # it comes from the edge of the screen, where it was asked for
        p.translate(self.width() / 2, 0)
        p.scale(0.94 + 0.06 * s, 0.94 + 0.06 * s)
        p.translate(-self.width() / 2, -16 * (1 - s))
        p.drawImage(QRectF(self.rect()), self.shadow)
        frame = QRectF(MARGIN, MARGIN, W, H)
        shape = QPainterPath()
        shape.addRoundedRect(frame, CORNER, CORNER)
        p.save()
        p.setClipPath(shape)
        p.fillRect(frame, self.paper)
        p.fillRect(QRectF(MARGIN, MARGIN, SIDE, H), self.side)
        p.fillRect(QRectF(MARGIN + SIDE, MARGIN, 0.5, H), self.hair)
        p.restore()
        p.setPen(Qt.PenStyle.NoPen)
        for i, color in enumerate(LIGHTS):
            p.setBrush(color if self.isActiveWindow() and i < 2 else mix(self.side, self.ink, 0.16))
            p.drawEllipse(self._light(i))
        chosen = self._item(0).translated(0, 34 * self.slide.value)
        p.setBrush(self.ink)
        p.drawRoundedRect(chosen, 9, 9)
        for i, name in enumerate(PANES):
            r = self._item(i)
            lit = max(0.0, 1 - abs(self.slide.value - i))
            self._text(p, r.x() + 12, r.center().y(), name, mix(self.ink, self.paper, lit), self.strong)
        t = smooth(self.turn.value)
        p.setOpacity(p.opacity() * t)
        p.translate(0, 5 * (1 - t))
        self._text(p, MARGIN + SIDE + 24, MARGIN + BAR / 2, PANES[self.pane], self.ink, self.title)
        (self._general, self._voice, self._brains, self._words)[self.pane](p)

    def _text(self, p: QPainter, x: float, middle: float, text: str, color: QColor, f=None, right=False) -> None:
        f = f or self.body
        p.setFont(f)
        p.setPen(color)
        size = QFontMetricsF(f)
        p.drawText(QPointF(x - (size.horizontalAdvance(text) if right else 0), middle + size.capHeight() / 2), text)
        p.setPen(Qt.PenStyle.NoPen)

    def _rows(self, p: QPainter, names) -> None:
        p.setBrush(self.group)
        p.drawRoundedRect(self._group(len(names)), 12, 12)
        for i, name in enumerate(names):
            r = self._row(i)
            if i:
                p.fillRect(QRectF(r.x() + 16, r.y(), r.width() - 32, 0.5), self.hair)
            self._text(p, r.x() + 16 + (20 if self.pane == 2 else 0), r.center().y(), name, self.ink)

    def _switch(self, p: QPainter, row: int, key: str) -> None:
        r, t = self._row(row), self.knobs[key].value
        box = QRectF(r.right() - 16 - 42, r.center().y() - 11, 42, 22)
        p.setBrush(mix(mix(self.paper, self.ink, 0.2), self.ink, t))
        p.drawRoundedRect(box, 11, 11)
        p.setBrush(mix(QColor("white"), self.paper, t))
        p.drawRoundedRect(QRectF(box.x() + 2 + 14 * t, box.y() + 2, 24, 18), 9, 9)

    def _general(self, p: QPainter) -> None:
        self._rows(p, ("Shortcut", "Speed", "Sounds"))
        r = self._row(0)
        self._text(p, r.right() - 16, r.center().y(), "Ctrl Space", self.dim, right=True)
        track, v = self._track(), self.speed.value
        p.setBrush(mix(self.paper, self.ink, 0.2))
        p.drawRoundedRect(track, 2.5, 2.5)
        p.setBrush(self.ink)
        p.drawRoundedRect(QRectF(track.x(), track.y(), max(5, track.width() * v), 5), 2.5, 2.5)
        x = track.x() + 13 + (track.width() - 26) * v
        p.setBrush(self.ink)
        p.drawRoundedRect(QRectF(x - 13, track.center().y() - 9, 26, 18), 9, 9)
        p.setPen(Qt.PenStyle.NoPen)
        self._switch(p, 2, "sound")

    def _voice(self, p: QPainter) -> None:
        self._rows(p, ("Listen when opened",))
        self._switch(p, 0, "listen")

    def _brains(self, p: QPainter) -> None:
        self._rows(p, [name for name, _ in BRAINS])
        for i, (name, command) in enumerate(BRAINS):
            r, t = self._row(i), self.chosen[name].value
            if t > 0.01:
                p.setBrush(self.ink)
                p.drawEllipse(QPointF(r.x() + 22, r.center().y()), 4 * t, 4 * t)
            if not self.found.get(command, True):
                self._text(p, r.right() - 16, r.center().y(), "Not installed", self.dim, right=True)
                continue
            # the button fills like the drop does, and is gone once it is full
            full = self.fill[name].value
            done = smooth((full - 0.93) / 0.07)
            if done > 0:
                p.setOpacity(p.opacity())
                self._text(p, r.right() - 16, r.center().y(), "Connected", mix(self.group, self.dim, done), right=True)
            if done < 1:
                box = QRectF(r.right() - 16 - 84, r.center().y() - 14, 84, 28)
                shape = QPainterPath()
                shape.addRoundedRect(box, 8, 8)
                p.save()
                p.fillPath(shape, mix(mix(self.paper, self.ink, 0.13), self.group, done))
                p.setClipPath(shape)
                p.fillRect(QRectF(box.x(), box.y(), box.width() * min(1.0, full * 1.04), 28), mix(self.ink, self.group, done))
                p.restore()
                word = self.strong
                width = QFontMetricsF(word).horizontalAdvance("Connect")
                x = box.center().x() - width / 2
                self._text(p, x, box.center().y(), "Connect", mix(self.ink, self.group, done), word)
                p.save()
                p.setClipRect(QRectF(box.x(), box.y(), box.width() * min(1.0, full * 1.04), 28))
                self._text(p, x, box.center().y(), "Connect", mix(self.paper, self.group, done), word)
                p.restore()

    def _words(self, p: QPainter) -> None:
        p.setBrush(self.group)
        p.drawRoundedRect(self._group(0), 12, 12)
