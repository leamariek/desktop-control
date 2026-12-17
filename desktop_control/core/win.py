"""Seeing and acting on Windows. Everything above the single events is shared with the X11 body.

Screenshots come from the screen itself, scaled by the system. Input goes through SendInput and is
marked as ours. What the person does is heard as raw input, which carries the device it came from:
what a program sends has none.
"""
from __future__ import annotations

import ctypes
import random
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from ctypes import wintypes

from .model import Alive
from .x11 import _PACE, MAX_EDGE, MAX_PIXELS, X11Body, XError, char_keysym, fit, hold_time, typing_delays

user = ctypes.WinDLL("user32", use_last_error=True)
gdi = ctypes.WinDLL("gdi32", use_last_error=True)
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
OURS = 0x0D5C0
HANDLE, LONG_PTR = ctypes.c_void_p, ctypes.c_ssize_t
for library, name, result, arguments in (
    (user, "GetDC", HANDLE, [HANDLE]), (user, "ReleaseDC", ctypes.c_int, [HANDLE, HANDLE]),
    (user, "GetForegroundWindow", HANDLE, []), (user, "GetAncestor", HANDLE, [HANDLE, wintypes.UINT]),
    (user, "WindowFromPoint", HANDLE, [wintypes.POINT]), (user, "GetLastActivePopup", HANDLE, [HANDLE]),
    (user, "FindWindowExW", HANDLE, [HANDLE, HANDLE, wintypes.LPCWSTR, wintypes.LPCWSTR]),
    (user, "GetWindowThreadProcessId", wintypes.DWORD, [HANDLE, ctypes.POINTER(wintypes.DWORD)]),
    (user, "GetWindowRect", wintypes.BOOL, [HANDLE, ctypes.POINTER(wintypes.RECT)]),
    (user, "IsWindowVisible", wintypes.BOOL, [HANDLE]), (user, "GetKeyboardLayout", HANDLE, [wintypes.DWORD]),
    (user, "DefWindowProcW", LONG_PTR, [HANDLE, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
    (user, "CreateWindowExW", HANDLE, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, *[ctypes.c_int] * 4,
                                       HANDLE, HANDLE, HANDLE, HANDLE]),
    (user, "SetWindowsHookExW", HANDLE, [ctypes.c_int, HANDLE, HANDLE, wintypes.DWORD]),
    (user, "CallNextHookEx", LONG_PTR, [HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]),
    (user, "GetMessageW", ctypes.c_int, [HANDLE, HANDLE, wintypes.UINT, wintypes.UINT]),
    (user, "GetRawInputData", wintypes.UINT, [HANDLE, wintypes.UINT, HANDLE, ctypes.POINTER(wintypes.UINT), wintypes.UINT]),
    (user, "ToUnicodeEx", ctypes.c_int, [wintypes.UINT, wintypes.UINT, HANDLE, wintypes.LPWSTR, ctypes.c_int, wintypes.UINT, HANDLE]),
    (kernel, "GetModuleHandleW", HANDLE, [wintypes.LPCWSTR]),
    (gdi, "CreateCompatibleDC", HANDLE, [HANDLE]), (gdi, "SelectObject", HANDLE, [HANDLE, HANDLE]),
    (gdi, "CreateDIBSection", HANDLE, [HANDLE, HANDLE, wintypes.UINT, ctypes.POINTER(HANDLE), HANDLE, wintypes.DWORD]),
    (gdi, "DeleteObject", wintypes.BOOL, [HANDLE]), (gdi, "DeleteDC", wintypes.BOOL, [HANDLE]),
    (gdi, "SetStretchBltMode", ctypes.c_int, [HANDLE, ctypes.c_int]),
    (gdi, "StretchBlt", wintypes.BOOL, [HANDLE, *[ctypes.c_int] * 4, HANDLE, *[ctypes.c_int] * 4, wintypes.DWORD]),
):
    function = getattr(library, name)
    function.restype, function.argtypes = result, arguments


class _Mouse(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Key(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("extra", ctypes.c_size_t)]


class _Either(ctypes.Union):
    _fields_ = [("mouse", _Mouse), ("key", _Key)]


class _Input(ctypes.Structure):
    _fields_ = [("kind", wintypes.DWORD), ("of", _Either)]


class Elevated(XError):
    """Windows keeps input away from a window that runs with higher rights."""


def send_mouse(flags: int, data: int = 0) -> None:
    event = _Input(0, _Either(mouse=_Mouse(0, 0, data & 0xFFFFFFFF, flags, 0, OURS)))
    if not user.SendInput(1, ctypes.byref(event), ctypes.sizeof(_Input)):
        raise Elevated("input was refused")


def send_key(vk: int, up: bool, unit: int = 0) -> None:
    flags = (2 if up else 0) | (4 if unit else 0) | (1 if vk in EXTENDED else 0)
    event = _Input(1, _Either(key=_Key(vk, unit or user.MapVirtualKeyW(vk, 0), flags, 0, OURS)))
    if not user.SendInput(1, ctypes.byref(event), ctypes.sizeof(_Input)):
        raise Elevated("input was refused")


BUTTONS = {1: (0x02, 0x04), 2: (0x20, 0x40), 3: (0x08, 0x10)}
EXTENDED = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0xA3, 0xA5, 0x2C})
KEYS = {0xFF08: 0x08, 0xFF09: 0x09, 0xFF0D: 0x0D, 0xFF8D: 0x0D, 0xFF1B: 0x1B, 0xFFFF: 0x2E, 0xFF50: 0x24, 0xFF51: 0x25,
        0xFF52: 0x26, 0xFF53: 0x27, 0xFF54: 0x28, 0xFF55: 0x21, 0xFF56: 0x22, 0xFF57: 0x23, 0xFF63: 0x2D, 0xFF67: 0x5D,
        0xFF61: 0x2C, 0xFF13: 0x13, 0x20: 0x20, 0xFFE1: 0xA0, 0xFFE2: 0xA1, 0xFFE3: 0xA2, 0xFFE4: 0xA3, 0xFFE9: 0xA4,
        0xFFEA: 0xA5, 0xFE03: 0xA5, 0xFFEB: 0x5B, 0xFFEC: 0x5C, 0xFFE5: 0x14, 0x1008FF12: 0xAD, 0x1008FF11: 0xAE,
        0x1008FF13: 0xAF, 0x1008FF14: 0xB3, 0x1008FF15: 0xB2, 0x1008FF16: 0xB1, 0x1008FF17: 0xB0}
KEYS.update({0xFFBE + n: 0x70 + n for n in range(24)})


class _Events:
    """The calls the shared body makes for single events, answered by SendInput."""

    @staticmethod
    def XTestFakeMotionEvent(_dpy, _screen, x, y, _delay) -> None:
        if not user.SetCursorPos(int(x), int(y)):
            raise Elevated("the pointer was refused")

    @staticmethod
    def XTestFakeButtonEvent(_dpy, button, down, _delay) -> None:
        if button in BUTTONS:
            send_mouse(BUTTONS[button][0 if down else 1])
        elif down:      # the wheel has no release
            send_mouse(0x0800 if button < 6 else 0x1000, 120 if button in (4, 7) else -120)

    @staticmethod
    def XFlush(_dpy) -> None: ...

    @staticmethod
    def XSync(_dpy, _discard) -> None: ...


def box_of(window: int) -> tuple[int, int, int, int] | None:
    rect = wintypes.RECT()
    if ctypes.WinDLL("dwmapi").DwmGetWindowAttribute(HANDLE(window), 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0 \
            and not user.GetWindowRect(window, ctypes.byref(rect)):
        return None
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def process_of(window: int) -> int:
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(window, ctypes.byref(pid))
    return pid.value


class WinBody(X11Body):
    def __init__(self, speed: str = "balanced", quality: int = 80, seed: int | None = None, sleep=time.sleep) -> None:
        self.libs, self.dpy = _Events(), 0
        self.speed, self.quality = speed, quality
        self.max_edge, self.max_pixels = MAX_EDGE, MAX_PIXELS
        self.rng, self._sleep = random.Random(seed), sleep
        self._reader = None
        self.hints = self.reader()
        self._lock = threading.RLock()
        self._frames: OrderedDict[int, tuple[float, int, int]] = OrderedDict()
        self._next_id = 1
        self._held_keys: list[int] = []
        self._held_buttons: list[int] = []
        self._callbacks: list[Callable[[], None]] = []
        self._closed = False
        self._shot = None

    @staticmethod
    def reader():
        from .controls_windows import Reader
        return Reader()

    def close(self) -> None:
        if not self._closed:
            self.release_all()
            self._closed = True

    def _lost(self) -> bool:
        return False

    # -- seeing

    def screen_size(self) -> tuple[int, int]:
        return user.GetSystemMetrics(0), user.GetSystemMetrics(1)

    def capture(self):
        with self._lock:
            self._check()
            sw, sh = self.screen_size()
            iw, ih, scale = fit(sw, sh, self.max_edge, self.max_pixels)
            if self._shot is None or self._shot[0] != (iw, ih):
                header = (ctypes.c_uint32 * 10)(40, iw, (-ih) & 0xFFFFFFFF, 1 | 32 << 16)
                memory, bits = gdi.CreateCompatibleDC(None), HANDLE()
                bitmap = gdi.CreateDIBSection(memory, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
                gdi.SelectObject(memory, bitmap)
                gdi.SetStretchBltMode(memory, 4)      # averages, so that small text stays readable
                self._shot = (iw, ih), memory, bits
            _, memory, bits = self._shot
            screen = user.GetDC(None)
            try:
                if not gdi.StretchBlt(memory, 0, 0, iw, ih, screen, 0, 0, sw, sh, 0x00CC0020):
                    raise XError("no picture of the screen")
            finally:
                user.ReleaseDC(None, screen)
            gdi.GdiFlush()
            return ctypes.string_at(bits, iw * ih * 4), iw, ih, scale, self.active_window()

    def _encode(self, pixels: bytes, width: int, height: int) -> bytes:
        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QImage
        out = QBuffer()
        out.open(QIODevice.OpenModeFlag.WriteOnly)
        QImage(pixels, width, height, width * 4, QImage.Format.Format_RGB32).save(out, "JPEG", self.quality)
        return bytes(out.data())

    def active_window(self) -> int:
        return user.GetForegroundWindow() or 0

    def active_info(self):
        """Process, box and handles of the window in front: itself, what it opened, and an open menu."""
        window = self.active_window()
        if not window:
            return None, None, ()
        pid, handles = process_of(window), [window]
        popup = user.GetLastActivePopup(window)
        if popup and popup != window and user.IsWindowVisible(popup):
            handles.insert(0, popup)
        menu = user.FindWindowExW(None, None, "#32768", None)
        if menu and user.IsWindowVisible(menu) and process_of(menu) == pid:
            handles.append(menu)
        return pid, box_of(window), tuple(handles)

    def window_at(self, x: float, y: float):
        window = user.GetAncestor(user.WindowFromPoint(wintypes.POINT(int(x), int(y))), 2)
        return (process_of(window), box_of(window), (window,)) if window else None

    def pointer(self) -> tuple[int, int, int]:
        at = wintypes.POINT()
        user.GetCursorPos(ctypes.byref(at))
        return at.x, at.y, 0

    # -- acting

    def on_physical_input(self, callback: Callable[[], None]) -> None:
        self._callbacks.append(callback)
        watch().touched.append(callback)

    def _release_held(self) -> None:
        with self._lock:
            for button in reversed(self._held_buttons):
                send_mouse(BUTTONS[button][1])
            for vk in reversed(self._held_keys):
                send_key(vk, True)
            self._held_buttons.clear()
            self._held_keys.clear()

    def _at(self, target: tuple[int, int]) -> bool:
        x, y, _ = self.pointer()
        return abs(x - target[0]) <= 1 and abs(y - target[1]) <= 1

    def _press_button(self, button: int, alive: Alive) -> None:
        super()._press_button(button, alive)
        if button not in BUTTONS:
            self._held_buttons.remove(button)

    def _press(self, vk: int, alive: Alive) -> None:
        with self._lock:
            self._send(alive, lambda _dpy: send_key(vk, False))
            self._held_keys.append(vk)

    def _lift(self, vk: int) -> None:
        with self._lock:
            if vk in self._held_keys:
                send_key(vk, True)
                self._held_keys.remove(vk)

    def _type(self, text: str, alive: Alive) -> bool:
        try:
            for ch in text:
                char_keysym(ch)
        except ValueError:
            return False
        for ch, delay in zip(text, typing_delays(text, self.rng, self.speed)):
            self._pause(delay)
            if ch in "\n\r\t\b":
                vk = {"\n": 0x0D, "\r": 0x0D, "\t": 0x09, "\b": 0x08}[ch]
                self._press(vk, alive)
                self._lift(vk)
                continue
            units = ch.encode("utf-16-le")
            for up in (False, True):      # a character goes in as itself, whatever the keyboard layout
                for i in range(0, len(units), 2):
                    unit = int.from_bytes(units[i:i + 2], "little")
                    self._send(alive if not up else lambda: True, lambda _dpy, u=unit, o=up: send_key(0, o, u))
        return True

    def _lookup(self, name: str) -> int:
        return 0

    def _vk(self, symbol: int) -> tuple[int, int]:
        """Virtual key, and the modifiers the layout needs for it (1 shift, 2 ctrl, 4 alt)."""
        if symbol in KEYS:
            return KEYS[symbol], 0
        if symbol > 0xFF and not 0x01000000 < symbol < 0x01010000:
            return 0, 0
        layout = user.GetKeyboardLayout(user.GetWindowThreadProcessId(self.active_window(), None))
        user.VkKeyScanExW.argtypes, user.VkKeyScanExW.restype = [wintypes.WCHAR, HANDLE], ctypes.c_short
        found = user.VkKeyScanExW(chr(symbol & 0xFFFF), layout)
        return (0, 0) if found == -1 else (found & 0xFF, found >> 8 & 7)

    def _chord(self, mods: tuple[int, ...], main: int, alive: Alive) -> bool:
        vk, needs = self._vk(main)
        if not vk:
            return False
        held = [KEYS[m] for m in mods]
        for bit, key, same in ((1, 0xA0, (0xA0, 0xA1)), (2, 0xA2, (0xA2, 0xA3)), (4, 0xA4, (0xA4, 0xA5))):
            if needs & bit and not any(k in held for k in same):
                held.append(key)
        try:
            for key in held:
                self._press(key, alive)
                self._pause(0.02 * _PACE[self.speed])
            self._press(vk, alive)
            try:
                self._pause(hold_time(self.rng, self.speed))
            finally:
                self._lift(vk)
        finally:
            for key in reversed(held):
                self._pause(0.01)
                self._lift(key)
        return True


class _KeyEvent(ctypes.Structure):
    _fields_ = [("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("extra", ctypes.c_size_t)]


class _RawDevice(ctypes.Structure):
    _fields_ = [("page", wintypes.USHORT), ("usage", wintypes.USHORT), ("flags", wintypes.DWORD), ("window", HANDLE)]


class _RawHeader(ctypes.Structure):
    _fields_ = [("kind", wintypes.DWORD), ("size", wintypes.DWORD), ("device", HANDLE), ("w", wintypes.WPARAM)]


class _Class(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("proc", HANDLE), ("a", ctypes.c_int), ("b", ctypes.c_int), ("instance", HANDLE),
                ("icon", HANDLE), ("cursor", HANDLE), ("brush", HANDLE), ("menu", wintypes.LPCWSTR), ("name", wintypes.LPCWSTR)]


class Watch(threading.Thread):
    """The person's hands. The mouse is only listened to, so it never waits for us.

    Keys pass a hook, because some of them are for us: `key(vk, scan, down)` returns True for those.
    """

    def __init__(self) -> None:
        super().__init__(name="watch", daemon=True)
        self.touched: list[Callable[[], None]] = []
        self.moved: list[Callable[[], None]] = []
        self.key: Callable[[int, int, bool], bool] = lambda vk, scan, down: False
        self.last = 0.0
        self.ready = threading.Event()
        self.start()
        self.ready.wait(3)

    def _physical(self) -> None:
        now = time.monotonic()
        if now - self.last > 0.05:
            self.last = now
            for callback in list(self.touched):
                callback()

    def run(self) -> None:
        @ctypes.WINFUNCTYPE(LONG_PTR, HANDLE, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        def window(handle, message, w, l):
            if message == 0x00FF:
                header, size = _RawHeader(), wintypes.UINT(ctypes.sizeof(_RawHeader))
                user.GetRawInputData(l, 0x10000005, ctypes.byref(header), ctypes.byref(size), ctypes.sizeof(_RawHeader))
                if header.device:
                    self._physical()
                    for callback in self.moved:
                        callback()
            return user.DefWindowProcW(handle, message, w, l)

        @ctypes.WINFUNCTYPE(LONG_PTR, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        def keys(code, w, l):
            if code == 0:
                event = ctypes.cast(l, ctypes.POINTER(_KeyEvent)).contents
                if event.extra != OURS:
                    down = w in (0x100, 0x104)
                    try:
                        if self.key(event.vk, event.scan, down):
                            return 1
                    except Exception:
                        pass
                    if down and not event.flags & 0x10:
                        self._physical()
            return user.CallNextHookEx(None, code, w, l)

        self.kept = window, keys      # the system calls them later
        instance = kernel.GetModuleHandleW(None)
        kind = _Class(proc=ctypes.cast(window, HANDLE), instance=instance, name="desktop-control-watch")
        user.RegisterClassW(ctypes.byref(kind))
        handle = user.CreateWindowExW(0, kind.name, None, 0, 0, 0, 0, 0, HANDLE(-3), None, instance, None)
        device = _RawDevice(1, 2, 0x100, handle)      # the mouse, also while another window is in front
        user.RegisterRawInputDevices(ctypes.byref(device), 1, ctypes.sizeof(device))
        user.SetWindowsHookExW(13, ctypes.cast(keys, HANDLE), instance, 0)
        self.ready.set()
        message = wintypes.MSG()
        while user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user.DispatchMessageW(ctypes.byref(message))


_watch: Watch | None = None


def watch() -> Watch:
    global _watch
    if _watch is None:
        _watch = Watch()
    return _watch


def character(vk: int, scan: int) -> str:
    """What a pressed key writes in the layout of the window in front."""
    state = (ctypes.c_ubyte * 256)()
    for key in (0x10, 0x11, 0x12, 0x14, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5):
        held = user.GetAsyncKeyState(key) & 0x8000
        state[key] = (0x80 if held else 0) | (user.GetKeyState(key) & 1 if key == 0x14 else 0)
    layout = user.GetKeyboardLayout(user.GetWindowThreadProcessId(user.GetForegroundWindow(), None))
    out = ctypes.create_unicode_buffer(8)
    count = user.ToUnicodeEx(vk, scan, state, out, 8, 4, layout)
    return out.value[:count] if count > 0 else ""
