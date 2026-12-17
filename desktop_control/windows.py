"""What the app needs from Windows: the sheet, the keys meant for it, one copy per session."""
from __future__ import annotations

import ctypes
import os
import signal
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QCursor

from .core.win import HANDLE, WinBody, character, gdi, user, watch
from .ink import surface
from .ink.surface import ESCAPE, RETURN

__all__ = ["Body", "Hands", "Sheet", "alone", "prepare", "tell_applications"]

SPACE, RETURN_KEY, ESCAPE_KEY, BACK, TAB = 0x20, 0x0D, 0x1B, 0x08, 0x09
MODIFIERS = frozenset({0x10, 0x11, 0x12, 0x14, 0x5B, 0x5C, *range(0xA0, 0xA6)})
QT_KEYS = {RETURN_KEY: Qt.Key.Key_Return, ESCAPE_KEY: Qt.Key.Key_Escape, BACK: Qt.Key.Key_Backspace, TAB: Qt.Key.Key_Tab}


class Body(WinBody):
    def __init__(self, app) -> None:
        super().__init__()
        self.app = app

    def probe(self, frame, x: int, y: int):
        return self.hints.probe(frame, x, y, active=self.window_at(x * frame.scale, y * frame.scale) or self.active_info())

    def hide_pointer(self, hidden: bool) -> None:
        """Windows has no way to hide the pointer for everyone. It is back where it was within a tenth of a second."""


class Sheet(surface.Sheet):
    """Every click passes through, except while the person's pointer is over our own words.

    The system leaves this window out of every picture of the screen, so the AI never sees the ink.
    """

    hovered = Signal()

    def _attach(self) -> None:
        self.setWindowFlag(Qt.WindowType.Tool)
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput)
        self.solid = False
        self.hovered.connect(self._hover)
        watch().moved.append(self.hovered.emit)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        user.SetWindowDisplayAffinity.argtypes = [HANDLE, ctypes.c_uint32]
        if not os.environ.get("INK_SHOWN"):      # for a recording of the ink itself
            user.SetWindowDisplayAffinity(int(self.winId()), 0x11)

    def _rects(self):
        return [self.presence.edge_rect(), *self.presence.answer_rects()]

    def _input(self) -> None: ...

    def _hover(self) -> None:
        at = self.mapFromGlobal(QCursor.pos())
        over = any(r.contains(at) for r in self._rects())
        if over != self.solid:
            self.solid = over
            handle = int(self.winId())
            user.GetWindowLongPtrW.argtypes, user.GetWindowLongPtrW.restype = [HANDLE, ctypes.c_int], ctypes.c_ssize_t
            user.SetWindowLongPtrW.argtypes, user.SetWindowLongPtrW.restype = [HANDLE, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t
            style = user.GetWindowLongPtrW(handle, -20)
            user.SetWindowLongPtrW(handle, -20, style & ~0x20 if over else style | 0x20)
            if not over:
                self.leaveEvent(None)

    def take_keys(self, on: bool) -> None:
        watch().taking = on


class Hands(QObject):
    """Ctrl+Space, Escape, and the keys typed into the edge."""

    pressed = Signal(int)
    summoned = Signal()
    typed = Signal(int, str)

    def __init__(self, scale: float) -> None:
        super().__init__()
        self.scale = scale
        self.claimed = False
        self.swallowed: set[int] = set()
        self.eye = watch()
        self.eye.taking = False
        self.eye.key = self._key

    def _key(self, vk: int, scan: int, down: bool) -> bool:
        """Runs in the watch's thread, for every key. True keeps it from the application."""
        if not down:
            if vk in self.swallowed:
                self.swallowed.discard(vk)
                return True
            return False
        if vk == SPACE and user.GetAsyncKeyState(0x11) & 0x8000 and not user.GetAsyncKeyState(0x12) & 0x8000:
            if vk not in self.swallowed:
                self.summoned.emit()
        elif self.eye.taking:
            if vk in MODIFIERS:
                return False
            text = "" if vk in QT_KEYS else character(vk, scan)
            self.typed.emit(int(QT_KEYS.get(vk, 0)), text)
        elif self.claimed and vk in (RETURN_KEY, ESCAPE_KEY):
            self.pressed.emit(RETURN if vk == RETURN_KEY else ESCAPE)
        else:
            if vk == ESCAPE_KEY:
                self.pressed.emit(ESCAPE)
            return False
        self.swallowed.add(vk)
        return True

    def claim(self, on: bool) -> None:
        """Return and Escape answer a question, and only while one is open."""
        self.claimed = on

    def ground(self, x: float, y: float) -> float | None:
        """How light the screen is around a point."""
        size = 16
        half = round(16 * self.scale)
        header = (ctypes.c_uint32 * 10)(40, size, (-size) & 0xFFFFFFFF, 1 | 32 << 16)
        memory, bits, screen = gdi.CreateCompatibleDC(None), HANDLE(), user.GetDC(None)
        bitmap = gdi.CreateDIBSection(memory, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        before = gdi.SelectObject(memory, bitmap)
        try:
            if not gdi.StretchBlt(memory, 0, 0, size, size, screen, round(x * self.scale) - half, round(y * self.scale) - half,
                                  2 * half, 2 * half, 0x00CC0020):
                return None
            gdi.GdiFlush()
            pixels = np.frombuffer(ctypes.string_at(bits, size * size * 4), np.uint8).reshape(-1, 4)[:, :3]
            return float(np.median(pixels @ np.array([0.11, 0.59, 0.30]))) / 255
        finally:
            gdi.SelectObject(memory, before)
            gdi.DeleteObject(bitmap)
            gdi.DeleteDC(memory)
            user.ReleaseDC(None, screen)


def prepare() -> str:
    return ""


def alone(leave: bool = False):
    """One ink per session. The lock, or None while another one holds it; `leave` asks that one to go."""
    import msvcrt
    path = Path(tempfile.gettempdir()) / "desktop-control.lock"
    lock = open(path, "a+", encoding="ascii")
    for _ in range(60):
        try:
            lock.seek(64)      # the bytes before it stay readable for the others
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            if not leave:
                return None
            lock.seek(0)
            if (pid := lock.read(16).strip()).isdigit():
                try:
                    os.kill(int(pid), signal.SIGTERM)
                except OSError:
                    pass
            time.sleep(0.1)
            continue
        lock.truncate(0)
        lock.seek(0)
        lock.write(str(os.getpid()))
        lock.flush()
        return lock
    return None


def tell_applications() -> None:
    """Applications answer UI Automation by themselves."""
    threading.Thread(target=watch, daemon=True).start()
