"""What the app needs from X11: pictures without the ink, the window under a point, one copy per screen."""
from __future__ import annotations

import fcntl
import os
import queue
import signal
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
from PySide6.QtGui import QImage
from Xlib import X, display

from .core.model import Control
from .core.x11 import X11Body
from .ink.surface import Hands, Sheet

__all__ = ["Body", "Hands", "Sheet", "alone", "prepare", "tell_applications"]

ELSEWHERE = 0.6      # seconds for the controls of all other windows together
LAST = 0.1           # seconds a reading may take past its own limit: its last portion of calls
SMALLEST = 80        # pixels; a smaller window has nothing to offer
NOT_WINDOWS = frozenset({"_NET_WM_WINDOW_TYPE_DESKTOP", "_NET_WM_WINDOW_TYPE_DOCK"})


class Body(X11Body):
    def __init__(self, app) -> None:
        super().__init__(os.environ["DISPLAY"])
        self.app = app
        self.lately: tuple = ()      # where the ink lay in the last two pictures
        self.below = display.Display(os.environ["DISPLAY"])
        self.below.xfixes_query_version()
        self.asked = None      # requests for the thread that reads the other windows, made on first use
        self.aside = None      # that thread

    def close(self) -> None:
        super().close()
        if self.asked is not None:
            self.asked.put(None)
            self.aside.join(2)
            self.asked = None
        if self.below is not None:
            self.below.close()
            self.below = None

    @staticmethod
    def reader():
        from .core.controls_linux import Reader
        return Reader()

    def hide_pointer(self, hidden: bool) -> None:
        root = self.below.screen().root
        root.xfixes_hide_cursor() if hidden else root.xfixes_show_cursor()
        self.below.flush()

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
        return hints.probe(frame, x, y, active=self.window_at(x * frame.scale, y * frame.scale) or self.active_info())

    def window_at(self, x: float, y: float):
        for window, g in self._stack(self.below):
            if g.x <= x < g.x + g.width and g.y <= y < g.y + g.height:
                try:
                    return self._client(self.below, window)[0], (g.x, g.y, g.width, g.height)
                except Exception:
                    continue
        return None

    def elsewhere(self, frame) -> list[Control]:
        """The controls of the other visible windows, front to back, in pixels of `frame`, numbered from 1.

        They are read in a thread of their own, by a reader that is not the one of the window in front, since an
        application that hangs holds a call for its whole timeout. A control counts only where its window is the
        one on top at its middle. What is not read within ELSEWHERE seconds is left out, and comes too late for
        any later call: each call collects into a list of its own.
        """
        deadline = time.monotonic() + ELSEWHERE
        try:
            front = self.active_window()
        except Exception:
            return []
        if self.asked is None or not self.aside.is_alive():
            self.asked = queue.SimpleQueue()
            self.aside = threading.Thread(target=self._read_elsewhere, args=(self.asked,), name="elsewhere",
                                          daemon=True)
            self.aside.start()
        windows: list[list[Control]] = []
        done = threading.Event()
        self.asked.put((frame, front, deadline, windows, done))
        done.wait(max(0.0, deadline - time.monotonic()))
        found = [c for each in windows[:] for c in each]
        return [Control(n, c.role, c.name, c.box, c.source) for n, c in enumerate(found, 1)]

    def _read_elsewhere(self, requests: queue.SimpleQueue) -> None:
        """Answers the requests of `elsewhere` until it is given None. Only the newest one is read."""
        conn = reader = None
        try:
            conn, reader = display.Display(os.environ["DISPLAY"]), self.reader()
            while (asked := requests.get()) is not None:
                while not requests.empty() and asked is not None:
                    asked = requests.get()      # a newer request: the older ones are too late
                if asked is None:
                    break
                frame, front, deadline, windows, done = asked
                try:
                    self._read_others(conn, reader, frame, front, deadline, windows)
                except Exception:
                    pass
                done.set()
        finally:
            for each in (reader, conn):
                try:
                    each is not None and each.close()
                except Exception:
                    pass

    def _read_others(self, conn, reader, frame, front, deadline: float, windows: list) -> None:
        stack = list(self._stack(conn))
        barred = {conn.intern_atom(name) for name in NOT_WINDOWS}
        for window, g in stack:
            if time.monotonic() >= deadline:
                break
            if window.id == front or g.width < SMALLEST or g.height < SMALLEST:
                continue
            try:
                pid, kinds = self._client(conn, window)
                left = deadline - time.monotonic() - LAST      # what is read after the deadline is lost
                if pid is None or pid == os.getpid() or kinds & barred or left <= 0:
                    continue
                reader.limits = replace(reader.limits, seconds=left)
                kept = []
                for c in reader.controls(frame, active=(pid, (g.x, g.y, g.width, g.height))):
                    x, y = (c.box[0] + c.box[2] / 2) * frame.scale, (c.box[1] + c.box[3] / 2) * frame.scale
                    if next((w for w, b in stack if b.x <= x < b.x + b.width and b.y <= y < b.y + b.height), None) is window:
                        kept.append(c)
                windows.append(kept)
            except Exception:      # it closed, or its application does not answer
                continue

    def _stack(self, conn):
        """The mapped top-level windows that are not ours, front to back, with their geometry."""
        for window in reversed(conn.screen().root.query_tree().children):
            try:
                if window.id in self.app.own or window.get_attributes().map_state != X.IsViewable:
                    continue
                yield window, window.get_geometry()
            except Exception:      # it closed in between
                continue

    @staticmethod
    def _client(conn, window) -> tuple[int | None, set[int]]:
        """The process of a top-level window, and the kinds (atoms) its application gives it."""
        inner = [window]
        while inner:
            each = inner.pop(0)
            found = each.get_full_property(conn.intern_atom("_NET_WM_PID"), X.AnyPropertyType)
            if found:
                told = each.get_full_property(conn.intern_atom("_NET_WM_WINDOW_TYPE"), X.AnyPropertyType)
                return int(found.value[0]), set(told.value) if told else set()
            inner += each.query_tree().children
        return None, set()


def prepare() -> str:
    """Why this cannot work here, or nothing."""
    if not os.environ.get("DISPLAY"):
        return "Desktop Control needs an X11 session."
    if os.environ.get("XDG_SESSION_TYPE") == "wayland":
        return "This is a Wayland session, where Desktop Control cannot see or click yet. Choose X11 when you sign in."
    os.environ["QT_QPA_PLATFORM"] = "xcb"
    return ""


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
