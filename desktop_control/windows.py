"""What the app needs from Windows: the sheet, the keys meant for it, one copy per session."""
from __future__ import annotations

import ctypes
import os
import queue
import signal
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QCursor

from .core.model import Control
from .core.win import HANDLE, WinBody, box_of, character, gdi, kernel, process_of, user, watch
from .ink import surface
from .ink.surface import ESCAPE, RETURN

__all__ = ["Body", "Hands", "Sheet", "alone", "knock", "listen", "prepare", "tell_applications"]

SPACE, RETURN_KEY, ESCAPE_KEY, BACK, TAB = 0x20, 0x0D, 0x1B, 0x08, 0x09
MODIFIERS = frozenset({0x10, 0x11, 0x12, 0x14, 0x5B, 0x5C, *range(0xA0, 0xA6)})
QT_KEYS = {RETURN_KEY: Qt.Key.Key_Return, ESCAPE_KEY: Qt.Key.Key_Escape, BACK: Qt.Key.Key_Backspace, TAB: Qt.Key.Key_Tab}
ELSEWHERE = 0.6      # seconds for the controls of all other windows together
SMALLEST = 80        # pixels; a smaller window has nothing to offer
DESKTOP = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"})
QUIT_WAIT = 8        # seconds a running copy has to close by itself: its engine and its AI may take 7


class Body(WinBody):
    origin = (0, 0)      # the top left corner of the chosen screen, the main one until another is chosen

    def __init__(self, app) -> None:
        super().__init__()
        self.app = app
        self.asked: queue.SimpleQueue | None = None      # readings of the other windows, for a thread of their own

    def probe(self, frame, x: int, y: int):
        return self.hints.probe(frame, x, y, active=self.window_at(x * frame.scale, y * frame.scale) or self.active_info())

    def elsewhere(self, frame) -> list[Control]:
        """The controls of the other visible windows, front to back, in pixels of `frame`, numbered from 1.

        They are read in a thread of their own, by a reader that is not the one of the window in front, since one
        request of UI Automation cannot be cut short. What is not read within ELSEWHERE seconds is left out.
        """
        deadline = time.monotonic() + ELSEWHERE
        if self.asked is None:
            self.asked = queue.SimpleQueue()
            threading.Thread(target=self._read_elsewhere, daemon=True).start()
        windows: list[list[Control]] = []
        done = threading.Event()
        self.asked.put((frame, self.origin, deadline, windows, done))
        done.wait(max(0.0, deadline - time.monotonic()))
        found = [c for each in windows[:] for c in each]
        return [Control(n, c.role, c.name, c.box, c.source) for n, c in enumerate(found, 1)]

    def _read_elsewhere(self) -> None:
        reader = self.reader()
        while True:
            frame, reader.origin, deadline, windows, done = self.asked.get()
            try:
                front = self.active_info()[2]
                for window in self._others(front):
                    if time.monotonic() >= deadline:
                        break
                    try:
                        windows.append(self._read(reader, frame, window))
                    except Exception:      # it closed, or its application does not answer
                        continue
            except Exception:
                pass
            done.set()

    def _read(self, reader, frame, window: int) -> list[Control]:
        """The controls of one window that lie on the chosen screen, where it is the one on top."""
        box, kept, (left, top) = box_of(window), [], self.origin
        box = box and (box[0] - left, box[1] - top, box[2], box[3])
        if not box or box[0] >= frame.width * frame.scale or box[1] >= frame.height * frame.scale \
                or box[0] + box[2] <= 0 or box[1] + box[3] <= 0:
            return kept
        for c in reader.controls(frame, active=(process_of(window), box, (window,))):
            x, y = c.box[0] + c.box[2] / 2, c.box[1] + c.box[3] / 2
            if not (0 <= x < frame.width and 0 <= y < frame.height):
                continue
            at = self.window_at(x * frame.scale, y * frame.scale)
            if at and at[2] == (window,):
                kept.append(c)
        return kept

    @staticmethod
    def _others(front) -> list[int]:
        """The visible top-level windows of other applications, front to back, without the one in front."""
        found: list[int] = []
        user.EnumWindows.argtypes = [ctypes.c_void_p, ctypes.c_ssize_t]
        user.IsIconic.argtypes = [HANDLE]
        user.GetClassNameW.argtypes = [HANDLE, ctypes.c_wchar_p, ctypes.c_int]
        each = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(ctypes.c_int, HANDLE, ctypes.c_ssize_t)(
            lambda window, _: found.append(window) or True)
        user.EnumWindows(each, 0)
        name = ctypes.create_unicode_buffer(64)
        kept = []
        for window in found:
            try:
                if not window or window in front or not user.IsWindowVisible(window) or user.IsIconic(window) \
                        or _cloaked(window) or process_of(window) in (0, os.getpid()):
                    continue
                box = box_of(window)
                user.GetClassNameW(window, name, len(name))
                if box and box[2] >= SMALLEST and box[3] >= SMALLEST and name.value not in DESKTOP:
                    kept.append(window)
            except Exception:
                continue
        return kept

    def hide_pointer(self, hidden: bool) -> None:
        """Windows has no way to hide the pointer for everyone. It is back where it was within a tenth of a second."""


def _cloaked(window: int) -> bool:
    """Whether the system hides it while it counts as visible: on another virtual desktop, or a suspended app."""
    value = ctypes.c_uint32()
    return ctypes.WinDLL("dwmapi").DwmGetWindowAttribute(HANDLE(window), 14, ctypes.byref(value), 4) == 0 and bool(value.value)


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

    def place(self, screen) -> None:
        """Lie over the screen the work is on."""
        if self.geometry() != screen:
            self.setGeometry(screen)


class Hands(QObject):
    """Ctrl+Space, Escape, and the keys typed into the edge."""

    pressed = Signal(int)
    summoned = Signal()
    typed = Signal(int, str)

    def __init__(self, scale: float) -> None:
        super().__init__()
        self.scale = scale
        self.origin = (0, 0)      # the top left corner of the chosen screen, in real pixels
        self.claimed = False
        self.listening = False      # only Escape is for us then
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
        elif self.claimed and vk in (RETURN_KEY, ESCAPE_KEY) or self.listening and vk == ESCAPE_KEY:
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
            if not gdi.StretchBlt(memory, 0, 0, size, size, screen, self.origin[0] + round(x * self.scale) - half,
                                  self.origin[1] + round(y * self.scale) - half, 2 * half, 2 * half, 0x00CC0020):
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
    """Declare per-monitor scaling before any window exists. Qt's own later call is refused once a window is there,
    and then everything is blurred and offset above 100 %. A refusal here means it is declared already."""
    user.SetProcessDpiAwarenessContext.argtypes, user.SetProcessDpiAwarenessContext.restype = [HANDLE], ctypes.c_int
    user.SetProcessDpiAwarenessContext(-4)      # per monitor, version 2
    return ""


LOCK = Path(tempfile.gettempdir()) / "desktop-control.lock"


def _holder(fd: int) -> int | None:
    """The process number of the copy that holds the lock. One small read: a buffered one runs into byte 64."""
    os.lseek(fd, 0, os.SEEK_SET)
    pid = os.read(fd, 16).strip()
    return int(pid) if pid.isdigit() else None


def _tell(kind: str, pid: int) -> bool:
    """Set the running copy's event: quit or open."""
    kernel.OpenEventW.restype, kernel.OpenEventW.argtypes = HANDLE, [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    kernel.SetEvent.argtypes = kernel.CloseHandle.argtypes = [HANDLE]
    handle = kernel.OpenEventW(0x0002, False, f"desktop-control-{kind}-{pid}")
    if not handle:
        return False
    try:
        return bool(kernel.SetEvent(handle))
    finally:
        kernel.CloseHandle(handle)


def alone(leave: bool = False):
    """One ink per session. The lock, or None while another one holds it; `leave` asks that one to go.

    It is asked through its quit event, so that it closes as usual. Only if it is still there after
    QUIT_WAIT seconds is it ended, and then there are two more seconds to take the lock.
    """
    import msvcrt
    lock = open(LOCK, "a+", encoding="ascii")
    asked: dict[int, float] = {}
    start = time.monotonic()
    while time.monotonic() - start < QUIT_WAIT + 2:
        try:
            lock.seek(64)      # the bytes before it stay readable for the others
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            if not leave:
                lock.close()
                return None
            try:
                pid = _holder(lock.fileno())
            except OSError:
                pid = None
            if pid is not None:
                if pid not in asked:
                    _tell("quit", pid)
                    asked[pid] = time.monotonic()
                elif time.monotonic() - asked[pid] >= QUIT_WAIT:
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except OSError:
                        pass
            time.sleep(0.1)
            continue
        lock.truncate(0)
        lock.seek(0)
        lock.write(str(os.getpid()))
        lock.flush()
        return lock
    lock.close()
    return None


def knock() -> bool:
    """A second start: the running copy opens its edge. False if it cannot be told."""
    try:
        with open(LOCK, "rb", buffering=0) as lock:
            pid = _holder(lock.fileno())
    except OSError:
        return False
    return pid is not None and _tell("open", pid)


class _Doors(QObject):
    knocked = Signal(int)

    def __init__(self, quit, open_edge) -> None:
        super().__init__()
        self.answers = (quit, open_edge)
        self.knocked.connect(self._answer)
        kernel.CreateEventW.restype, kernel.CreateEventW.argtypes = HANDLE, [HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
        kernel.WaitForMultipleObjects.restype = ctypes.c_uint32
        kernel.WaitForMultipleObjects.argtypes = [ctypes.c_uint32, ctypes.POINTER(HANDLE), ctypes.c_int, ctypes.c_uint32]
        self.events = (HANDLE * 2)(*(kernel.CreateEventW(None, False, False, f"desktop-control-{kind}-{os.getpid()}")
                                     for kind in ("quit", "open")))
        if all(self.events):
            threading.Thread(target=self._wait, daemon=True).start()

    def _wait(self) -> None:
        while (which := kernel.WaitForMultipleObjects(2, self.events, False, 0xFFFFFFFF)) in (0, 1):
            self.knocked.emit(which)

    def _answer(self, which: int) -> None:
        self.answers[which]()      # on the drawing thread


def listen(quit, open_edge) -> _Doors:
    """Hear `--quit` and a second start, by two named events that carry this process number. Keep the result."""
    return _Doors(quit, open_edge)


def tell_applications() -> None:
    """Applications answer UI Automation by themselves."""
    threading.Thread(target=watch, daemon=True).start()
