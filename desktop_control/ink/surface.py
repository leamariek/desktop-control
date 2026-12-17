"""The sheet the ink lies on: one transparent window above everything on X11.

It never takes focus, lets every click through except on our own words, redraws only where
ink moved, and draws nothing at all while the ink rests.
"""
from __future__ import annotations

import sys
import threading
import time

import numpy as np
from PySide6.QtCore import QObject, QRect, QRectF, QSocketNotifier, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QRegion
from PySide6.QtWidgets import QWidget

from . import material
from .presence import Presence

if sys.platform != "win32":
    from Xlib import X, XK, display
    from Xlib.ext import record, shape, xtest
    from Xlib.protocol import rq

    LOCKS = (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask)   # Caps Lock and Num Lock

RETURN, ESCAPE = 0xFF0D, 0xFF1B


class Sheet(QWidget):
    key = Signal(int, str)
    clicked = Signal(float, float)

    def __init__(self, presence: Presence, scale: float, tick) -> None:
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.BypassWindowManagerHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("ink")
        self.setMouseTracking(True)
        self.presence, self.scale, self.tick = presence, scale, tick
        self.setGeometry(self.screen().geometry())
        self.images: list = []
        self.painted = QRegion()
        self.regions: list[tuple[int, int, int, int]] | None = None
        self._attach()
        self.show()
        self.last = time.perf_counter()
        self.frames: list[float] = []
        self.clock = QTimer(self, timerType=Qt.TimerType.PreciseTimer)
        self.clock.timeout.connect(self._frame)
        self.clock.start(16)
        presence.wake = self.wake

    def _attach(self) -> None:
        self.x11 = display.Display()

    def wake(self) -> None:
        if self.clock.interval() > 16:
            self.last = time.perf_counter()
            self.clock.start(16)

    def _frame(self) -> None:
        now = time.perf_counter()
        dt, self.last = min(0.05, now - self.last), now
        self.tick(dt)
        p = self.presence
        if p.still and self.painted.isEmpty() is False and getattr(self, "_drawn_still", False):
            self._input()
            if p.asleep:
                self.clock.setInterval(1000)      # nothing to draw until someone calls
            return
        self._drawn_still = p.still
        images, region = [], QRegion()
        for body in p.bodies():
            poured = material.pour(body, self.scale)
            if poured is None:
                continue
            image, corner = poured
            q = QPainter(image)
            q.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            q.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            q.translate(-corner.x(), -corner.y())
            p.write(q)
            q.end()
            images.append((image, corner))
            region += QRectF(corner.x(), corner.y(), image.width() / self.scale, image.height() / self.scale) \
                .toAlignedRect().adjusted(-1, -1, 1, 1)
        points = p.drawn()
        if len(points) > 1:
            xs, ys = [q[0] for q in points], [q[1] for q in points]
            region += QRect(int(min(xs)) - 8, int(min(ys)) - 8, int(max(xs) - min(xs)) + 17, int(max(ys) - min(ys)) + 17)
        self.images = images
        self.repaint(region + self.painted)
        self.painted = region
        self._input()
        self.frames.append(time.perf_counter() - now)

    def paintEvent(self, event) -> None:
        q = QPainter(self)
        q.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        q.fillRect(event.rect(), QColor(0, 0, 0, 0))
        q.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        material.stroke(q, self.presence.drawn(), self.presence.line_ink())
        for image, corner in self.images:
            q.drawImage(corner, image)

    def _input(self) -> None:
        """Only our own words are solid to the mouse; everything else passes through."""
        rects = [self.presence.edge_rect(), *self.presence.answer_rects()]
        now = [tuple(round(v * self.scale) for v in (r.x(), r.y(), r.width(), r.height())) for r in rects]
        if now != self.regions:
            self.regions = now
            window = self.x11.create_resource_object("window", int(self.winId()))
            window.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, now)
            self.x11.flush()

    def keyPressEvent(self, event) -> None:
        self.key.emit(event.key(), event.text())

    def mousePressEvent(self, event) -> None:
        self.clicked.emit(event.position().x(), event.position().y())

    def mouseMoveEvent(self, event) -> None:
        self.wake()
        self.presence.near = self.presence.edge_rect().contains(event.position())
        for i, r in enumerate(self.presence.answer_rects()):
            if r.contains(event.position()):
                self.presence.over = i

    def leaveEvent(self, event) -> None:
        self.wake()
        self.presence.near = False

    def take_keys(self, on: bool) -> None:
        """Typing goes to the edge while it is open. The application below keeps its focus."""
        self.windowHandle().setKeyboardGrabEnabled(on)


class Hands(QObject):
    """The agent's hands, and the watch that notices the person's. All X11."""

    moved = Signal(float, float)
    pressed = Signal(int)
    summoned = Signal()

    def __init__(self, scale: float) -> None:
        super().__init__()
        self.scale = scale
        self.out = display.Display()
        self.root = self.out.screen().root
        self.out.xfixes_query_version()
        self.busy_until = 0.0
        self.expected: tuple[int, int] | None = None
        self.grabs = display.Display()
        space = self.grabs.keysym_to_keycode(XK.XK_space)
        for extra in LOCKS:
            self.grabs.screen().root.grab_key(space, X.ControlMask | extra, True, X.GrabModeAsync, X.GrabModeAsync)
        self.grabs.sync()
        self._grab_note = QSocketNotifier(self.grabs.fileno(), QSocketNotifier.Type.Read, self)
        self._grab_note.activated.connect(self._grabbed)
        self._watch()

    # the person

    def _grabbed(self) -> None:
        while self.grabs.pending_events():
            event = self.grabs.next_event()
            if event.type == X.KeyPress:
                symbol = self.grabs.keycode_to_keysym(event.detail, 0)
                self.summoned.emit() if symbol == XK.XK_space else self.pressed.emit(symbol)

    def claim(self, on: bool) -> None:
        """Return and Escape answer a question, and only while one is open."""
        root = self.grabs.screen().root
        for symbol in (XK.XK_Return, XK.XK_Escape):
            code = self.grabs.keysym_to_keycode(symbol)
            for extra in LOCKS:     # not every modifier: window managers own some of those
                if on:
                    root.grab_key(code, extra, True, X.GrabModeAsync, X.GrabModeAsync)
                else:
                    root.ungrab_key(code, extra)
        self.grabs.sync()
        self._grabbed()

    def _watch(self) -> None:
        self.control, self.data = display.Display(), display.Display()
        kinds = {"core_requests": (0, 0), "core_replies": (0, 0), "ext_requests": (0, 0, 0, 0),
                 "ext_replies": (0, 0, 0, 0), "delivered_events": (0, 0), "errors": (0, 0),
                 "client_started": False, "client_died": False, "device_events": (X.KeyPress, X.MotionNotify)}
        context = self.control.record_create_context(0, [record.AllClients], [kinds])
        self.control.sync()

        def heard(reply) -> None:
            data = reply.data
            while reply.category == record.FromServer and len(data):
                event, data = rq.EventField(None).parse_binary_value(data, self.data.display, None, None)
                if event.type == X.KeyPress and self.data.keycode_to_keysym(event.detail, 0) == XK.XK_Escape:
                    self.pressed.emit(XK.XK_Escape)
                elif time.monotonic() < self.busy_until:
                    continue
                elif event.type in (X.MotionNotify, X.ButtonPress):
                    self.moved.emit(event.root_x / self.scale, event.root_y / self.scale)

        threading.Thread(target=lambda: self.data.record_enable_context(context, heard), daemon=True).start()

    # the agent

    def click(self, x: float, y: float) -> None:
        """Press at a point and give the person's pointer back where it was, unseen."""
        self.busy_until = time.monotonic() + 0.12
        at = self.root.query_pointer()
        self.root.xfixes_hide_cursor()
        xtest.fake_input(self.out, X.MotionNotify, x=round(x * self.scale), y=round(y * self.scale))
        xtest.fake_input(self.out, X.ButtonPress, 1)
        self.out.flush()

        def up() -> None:
            self.busy_until = time.monotonic() + 0.12
            xtest.fake_input(self.out, X.ButtonRelease, 1)
            xtest.fake_input(self.out, X.MotionNotify, x=at.root_x, y=at.root_y)
            self.root.xfixes_show_cursor()
            self.out.flush()

        QTimer.singleShot(20, up)

    def chord(self, *symbols: int) -> None:
        codes = [self.out.keysym_to_keycode(s) for s in symbols]
        for code in codes:
            xtest.fake_input(self.out, X.KeyPress, code)
        for code in reversed(codes):
            xtest.fake_input(self.out, X.KeyRelease, code)
        self.out.flush()

    def ground(self, x: float, y: float) -> float | None:
        """How light the screen is around a point, as the person sees it."""
        s, half = self.scale, 16
        left, top = max(0, round((x - half) * s)), max(0, round((y - half) * s))
        try:
            raw = self.root.get_image(left, top, round(2 * half * s), round(2 * half * s), X.ZPixmap, 0xFFFFFFFF).data
        except Exception:      # beyond the screen's edge: no opinion
            return None
        pixels = np.frombuffer(raw, np.uint8).reshape(-1, 4)[:, :3]
        return float(np.median(pixels @ np.array([0.11, 0.59, 0.30]))) / 255

    def type(self, character: str) -> None:
        symbol = {"\n": XK.XK_Return, " ": XK.XK_space, ",": XK.XK_comma, ".": XK.XK_period}.get(character, ord(character))
        code = self.out.keysym_to_keycode(symbol)
        shifted = self.out.keycode_to_keysym(code, 0) != symbol
        shift_key = self.out.keysym_to_keycode(XK.XK_Shift_L)
        if shifted:
            xtest.fake_input(self.out, X.KeyPress, shift_key)
        xtest.fake_input(self.out, X.KeyPress, code)
        xtest.fake_input(self.out, X.KeyRelease, code)
        if shifted:
            xtest.fake_input(self.out, X.KeyRelease, shift_key)
        self.out.flush()
