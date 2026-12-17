"""Seeing and acting on Windows. Everything above the single events is shared with the X11 body.

Screenshots come from the screen itself, scaled by the system. Input goes through SendInput and is
marked as ours. What the person does is heard as raw input: it comes from a device, or at least without
our mark, since a precision touchpad may name no device.
"""
from __future__ import annotations

import ctypes
import logging
import math
import random
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from ctypes import wintypes

from .model import Action, Alive
from .x11 import _PACE, MAX_EDGE, MAX_PIXELS, X11Body, XError, _Stopped, char_keysym, fit, hold_time, typing_delays

log = logging.getLogger(__name__)
user = ctypes.WinDLL("user32", use_last_error=True)
gdi = ctypes.WinDLL("gdi32", use_last_error=True)
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
advapi = ctypes.WinDLL("advapi32", use_last_error=True)
OURS = 0x0D5C0
BARRED = "This window runs as administrator"
CARET = (4, 60)      # the largest stroke in a picture that still counts as a blinking text cursor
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
    (user, "UnhookWindowsHookEx", wintypes.BOOL, [HANDLE]),
    (user, "SetTimer", ctypes.c_size_t, [HANDLE, ctypes.c_size_t, wintypes.UINT, HANDLE]),
    (user, "CallNextHookEx", LONG_PTR, [HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]),
    (user, "GetMessageW", ctypes.c_int, [HANDLE, HANDLE, wintypes.UINT, wintypes.UINT]),
    (user, "GetRawInputData", wintypes.UINT, [HANDLE, wintypes.UINT, HANDLE, ctypes.POINTER(wintypes.UINT), wintypes.UINT]),
    (user, "ToUnicodeEx", ctypes.c_int, [wintypes.UINT, wintypes.UINT, HANDLE, wintypes.LPWSTR, ctypes.c_int, wintypes.UINT, HANDLE]),
    (user, "GetDesktopWindow", HANDLE, []), (user, "GetShellWindow", HANDLE, []),
    (user, "MonitorFromWindow", HANDLE, [HANDLE, wintypes.DWORD]), (user, "MonitorFromPoint", HANDLE, [wintypes.POINT, wintypes.DWORD]),
    (user, "GetMonitorInfoW", wintypes.BOOL, [HANDLE, HANDLE]),
    (user, "PostThreadMessageW", wintypes.BOOL, [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
    (kernel, "GetModuleHandleW", HANDLE, [wintypes.LPCWSTR]), (kernel, "GetCurrentThreadId", wintypes.DWORD, []),
    (kernel, "OpenProcess", HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
    (kernel, "GetCurrentProcess", HANDLE, []), (kernel, "CloseHandle", wintypes.BOOL, [HANDLE]),
    (kernel, "GetExitCodeProcess", wintypes.BOOL, [HANDLE, ctypes.POINTER(wintypes.DWORD)]),
    (advapi, "OpenProcessToken", wintypes.BOOL, [HANDLE, wintypes.DWORD, ctypes.POINTER(HANDLE)]),
    (advapi, "GetTokenInformation", wintypes.BOOL, [HANDLE, ctypes.c_int, HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]),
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


class _Monitor(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("box", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


def _screen(monitor) -> tuple[int, int, int, int] | None:
    """Left, top, width and height of a screen in real pixels."""
    info = _Monitor(ctypes.sizeof(_Monitor))
    if not monitor or not user.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return None
    box = info.box
    return box.left, box.top, box.right - box.left, box.bottom - box.top


class Elevated(XError):
    """Windows keeps input away from a window that runs with higher rights."""


def _mouse(flags: int, data: int = 0, at: tuple[int, int] = (0, 0)) -> _Input:
    return _Input(0, _Either(mouse=_Mouse(at[0], at[1], data & 0xFFFFFFFF, flags, 0, OURS)))


def _move_to(x: int, y: int) -> _Input:
    """An absolute move over all screens. Windows rounds down on the way back to pixels, so round up here."""
    left, top, width, height = (user.GetSystemMetrics(n) for n in (76, 77, 78, 79))
    at = (math.ceil((x - left) * 65536 / width), math.ceil((y - top) * 65536 / height))
    return _mouse(0x0001 | 0x8000 | 0x4000, at=at)


def send_mouse(*events: _Input) -> None:
    """Events of one call reach the system together, never mixed with the person's."""
    batch = (_Input * len(events))(*events)
    if user.SendInput(len(events), batch, ctypes.sizeof(_Input)) != len(events):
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
    """The calls the shared body makes for single events, answered by SendInput.

    A button goes out together with a move to the place that was checked, so that the person's pointer
    cannot come in between and have it land elsewhere.
    """

    def __init__(self) -> None:
        self.target: tuple[int, int] | None = None      # on the chosen screen
        self.origin = (0, 0)      # its top left corner among all screens
        self.check: Callable[[tuple[int, int]], None] = lambda at: None      # raises when the target may not get it

    def XTestFakeMotionEvent(self, _dpy, _screen, x, y, _delay) -> None:
        self.target = int(x), int(y)
        send_mouse(self._to(self.target))

    def XTestFakeButtonEvent(self, _dpy, button, down, _delay) -> None:
        if down and self.target:
            self.check(self.target)
        if button in BUTTONS:
            event = _mouse(BUTTONS[button][0 if down else 1])
        elif down:      # the wheel has no release
            event = _mouse(0x0800 if button < 6 else 0x1000, 120 if button in (4, 7) else -120)
        else:
            return
        send_mouse(*([self._to(self.target)] if self.target else []), event)

    def _to(self, at: tuple[int, int]) -> _Input:
        return _move_to(at[0] + self.origin[0], at[1] + self.origin[1])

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


def level(process) -> int | None:
    """The integrity level of a process (0x2000 normal, 0x3000 administrator), None when its token is closed to us."""
    token = HANDLE()
    if not advapi.OpenProcessToken(process, 0x0008, ctypes.byref(token)):
        return None
    try:
        label, size = (ctypes.c_byte * 64)(), wintypes.DWORD()
        if not advapi.GetTokenInformation(token, 25, label, ctypes.sizeof(label), ctypes.byref(size)):
            return None
        sid = ctypes.c_void_p.from_buffer(label).value      # the label starts with the address of its SID
        count = ctypes.c_ubyte.from_address(sid + 1).value
        return wintypes.DWORD.from_address(sid + 8 + 4 * (count - 1)).value
    finally:
        kernel.CloseHandle(token)


class WinBody(X11Body):
    def __init__(self, speed: str = "balanced", quality: int = 80, seed: int | None = None, sleep=time.sleep) -> None:
        self.libs, self.dpy = _Events(), 0
        self.speed, self.quality = speed, quality
        self.max_edge, self.max_pixels = MAX_EDGE, MAX_PIXELS
        self.rng, self._sleep = random.Random(seed), sleep
        self._reader = None
        self.origin, self.size = (0, 0), None      # the chosen screen; no size is the main one, as Windows reports it now
        self.hints = self.reader()
        self._lock = threading.RLock()
        self._frames: OrderedDict[int, tuple[float, int, int]] = OrderedDict()
        self._next_id = 1
        self._held_keys: list[int] = []
        self._held_buttons: list[int] = []
        self._callbacks: list[Callable[[], None]] = []
        self._closed = False
        self._shot = None
        self.barred, self._alive = "", lambda: True
        self.libs.check = self._clear
        self._own = level(kernel.GetCurrentProcess()) or 0x2000
        self._rights: dict[int, tuple[int, bool]] = {}      # process number: a handle kept open, and the answer

    def reader(self):
        from .controls_windows import Reader
        reader = Reader()
        reader.origin = self.origin
        return reader

    def close(self) -> None:
        if not self._closed:
            self.release_all()
            self._closed = True
            self._forget()

    def _forget(self) -> None:
        for handle, _ in self._rights.values():
            kernel.CloseHandle(handle)
        self._rights.clear()

    def _lost(self) -> bool:
        return False

    # -- the screen: everything above these calls counts in pixels of the chosen screen

    def front_corner(self) -> tuple[int, int]:
        """The top left corner of the screen that holds the window in front."""
        found = _screen(user.MonitorFromWindow(self.active_window(), 1))      # the main one when there is none
        return found[:2] if found else (0, 0)

    def use(self, corner: tuple[int, int]) -> None:
        """Work on the screen with this top left corner. Pictures of another screen are forgotten, so that
        nothing planned there lands here."""
        found = _screen(user.MonitorFromPoint(wintypes.POINT(*corner), 1)) if corner != (0, 0) else None
        origin, size = (found[:2], found[2:]) if found else ((0, 0), None)
        with self._lock:
            if (origin, size) != (self.origin, self.size):
                self._frames.clear()
            self.origin = self.libs.origin = origin
            self.size = size
            if self.hints is not None:
                self.hints.origin = origin

    def _local(self, box):
        return box and (box[0] - self.origin[0], box[1] - self.origin[1], *box[2:])

    def screen_size(self) -> tuple[int, int]:
        return self.size or (user.GetSystemMetrics(0), user.GetSystemMetrics(1))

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
                if not gdi.StretchBlt(memory, 0, 0, iw, ih, screen, *self.origin, sw, sh, 0x00CC0020):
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

    def same_picture(self, old, new) -> bool:
        """Whether two pictures agree, but for a blinking text cursor: one upright stroke, at most CARET wide and high."""
        import numpy as np
        from PySide6.QtGui import QImage
        a, b = (QImage.fromData(f.jpeg).convertToFormat(QImage.Format.Format_RGB888) for f in (old, new))
        if a.size() != b.size() or a.isNull():
            return False
        rows = [np.frombuffer(i.constBits(), np.uint8).reshape(i.height(), i.bytesPerLine())[:, :i.width() * 3].astype(np.int16)
                for i in (a, b)]
        changed = (np.abs(rows[0] - rows[1]) > 24).reshape(a.height(), a.width(), 3).any(axis=2)
        ys, xs = np.nonzero(changed)
        return not len(xs) or xs.max() - xs.min() < CARET[0] and ys.max() - ys.min() < CARET[1]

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
        return pid, self._local(box_of(window)), tuple(handles)

    def window_at(self, x: float, y: float):
        window = self._under((int(x), int(y)))
        return (process_of(window), self._local(box_of(window)), (window,)) if window else None

    def _under(self, at: tuple[int, int]):
        return user.GetAncestor(user.WindowFromPoint(wintypes.POINT(at[0] + self.origin[0], at[1] + self.origin[1])), 2)

    def pointer(self) -> tuple[int, int, int]:
        at = wintypes.POINT()
        user.GetCursorPos(ctypes.byref(at))
        return at.x - self.origin[0], at.y - self.origin[1], 0

    # -- rights

    def _higher(self, window: int | None) -> bool:
        """Whether a window belongs to a process with more rights than ours. Windows drops our input there in silence."""
        shell = user.GetShellWindow()
        if not window or window in (shell, user.GetDesktopWindow()):
            return False
        pid = process_of(window)
        if not pid or shell and pid == process_of(shell):      # the taskbar and Explorer live with the desktop
            return False
        if pid in self._rights:      # the handle we keep stops Windows from giving the number to a new process
            return self._rights[pid][1]
        process = kernel.OpenProcess(0x1000, False, pid)
        if not process:
            return ctypes.get_last_error() == 5      # refused, unlike a process that has ended meanwhile
        code = wintypes.DWORD()
        if kernel.GetExitCodeProcess(process, ctypes.byref(code)) and code.value != 259:
            kernel.CloseHandle(process)
            return False
        theirs = level(process)
        if len(self._rights) >= 64:
            self._forget()
        self._rights[pid] = process, theirs is None or theirs > self._own
        return self._rights[pid][1]

    def _clear(self, at: tuple[int, int] | None = None) -> None:
        """Raises before input that the window in front, or the one under the target, would never get."""
        if self._higher(self.active_window()) or at and self._higher(self._under((int(at[0]), int(at[1])))):
            self.barred = BARRED
            raise Elevated(BARRED)

    # -- acting

    def perform(self, action: Action, alive: Alive) -> bool:
        self.barred, self._alive = "", alive
        return super().perform(action, alive)

    def _send(self, alive: Alive, fn, *args) -> None:
        with self._lock:
            self._check()
            if not alive():
                raise _Stopped
            self._clear()
            fn(self.dpy, *args)

    def _move(self, target: tuple[int, int], alive: Alive, slower: float = 1.0) -> bool:
        if alive():
            self._clear(target)
        return super()._move(target, alive, slower)

    def on_physical_input(self, callback: Callable[[], None]) -> None:
        self._callbacks.append(callback)
        watch().touched.append(callback)

    def _release_held(self) -> None:
        """Each release is tried, also after one was refused. A button goes up where the pointer is now."""
        with self._lock:
            releases = [lambda b=b: send_mouse(_mouse(BUTTONS[b][1])) for b in reversed(self._held_buttons)]
            releases += [lambda k=k: send_key(k, True) for k in reversed(self._held_keys)]
            self._held_buttons.clear()
            self._held_keys.clear()
            for release in releases:
                try:
                    release()
                except XError:
                    log.warning("a release was refused")

    def _at(self, target: tuple[int, int]) -> bool:
        """SendInput moves the pointer a moment later, so a place not reached yet is read again for up to 30 ms."""
        end = time.monotonic() + 0.03
        while True:
            x, y, _ = self.pointer()
            if abs(x - target[0]) <= 1 and abs(y - target[1]) <= 1:
                return True
            if time.monotonic() > end or not self._alive():
                return False
            time.sleep(0.002)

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
                    if up:
                        with self._lock:
                            send_key(0, True, unit)
                    else:
                        self._send(alive, lambda _dpy, u=unit: send_key(0, False, u))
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


class _RawMouse(ctypes.Structure):
    _fields_ = [("flags", wintypes.USHORT), ("buttons", wintypes.ULONG), ("raw", wintypes.ULONG), ("x", wintypes.LONG),
                ("y", wintypes.LONG), ("extra", wintypes.ULONG)]


class _Raw(ctypes.Structure):
    _fields_ = [("header", _RawHeader), ("mouse", _RawMouse)]


def by_person(packet: _Raw) -> bool:
    """A device names the person. A precision touchpad may name none, so without one only our mark tells us apart."""
    return bool(packet.header.device) or packet.mouse.extra != OURS


class _Class(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("proc", HANDLE), ("a", ctypes.c_int), ("b", ctypes.c_int), ("instance", HANDLE),
                ("icon", HANDLE), ("cursor", HANDLE), ("brush", HANDLE), ("menu", wintypes.LPCWSTR), ("name", wintypes.LPCWSTR)]


class _Relay(threading.Thread):
    """Runs callbacks in a thread of its own: at most once per gap, and always once after the last note."""

    def __init__(self, callbacks: list[Callable[[], None]], gap: float) -> None:
        super().__init__(name="relay", daemon=True)
        self.callbacks, self.gap, self.due = callbacks, gap, threading.Event()
        self.start()

    def note(self) -> None:
        self.due.set()

    def run(self) -> None:
        while True:
            self.due.wait()
            self.due.clear()
            for callback in list(self.callbacks):
                try:
                    callback()
                except Exception:
                    log.exception("a callback of the watch failed")
            time.sleep(self.gap)


class Watch(threading.Thread):
    """The person's hands. The mouse is only listened to, so it never waits for us.

    Keys pass a hook in a thread of its own, because some of them are for us: `key(vk, scan, down)` returns True
    for those. Both threads only take note: `touched` and `moved` are called from relays, since Windows drops
    a hook that answers too slowly.
    """

    def __init__(self) -> None:
        super().__init__(name="watch", daemon=True)
        self.touched: list[Callable[[], None]] = []
        self.moved: list[Callable[[], None]] = []
        self.key: Callable[[int, int, bool], bool] = lambda vk, scan, down: False
        self.touch, self.move = _Relay(self.touched, 0.05), _Relay(self.moved, 1 / 60)
        self.ready = threading.Semaphore(0)
        self.start()
        threading.Thread(target=self._keys, name="keys", daemon=True).start()
        for _ in range(2):
            self.ready.acquire(timeout=3)

    def heard(self, packet: _Raw) -> None:
        if by_person(packet):
            self.touch.note()
            self.move.note()

    def pressed(self, event: _KeyEvent, w: int) -> bool:
        """Runs in the hook for every key and answers at once. True keeps the key from the application."""
        if event.extra == OURS:
            return False
        down = w in (0x100, 0x104)
        try:
            if self.key(event.vk, event.scan, down):
                return True
        except Exception:
            log.exception("a key could not be handled")
        if down and not event.flags & 0x10:
            self.touch.note()
        return False

    def run(self) -> None:
        @ctypes.WINFUNCTYPE(LONG_PTR, HANDLE, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        def window(handle, message, w, l):
            if message == 0x00FF:
                packet, size = _Raw(), wintypes.UINT(ctypes.sizeof(_Raw))
                if user.GetRawInputData(l, 0x10000003, ctypes.byref(packet), ctypes.byref(size),
                                        ctypes.sizeof(_RawHeader)) != 0xFFFFFFFF:
                    self.heard(packet)
            return user.DefWindowProcW(handle, message, w, l)

        self.kept = window      # the system calls it later
        instance = kernel.GetModuleHandleW(None)
        kind = _Class(proc=ctypes.cast(window, HANDLE), instance=instance, name="desktop-control-watch")
        user.RegisterClassW(ctypes.byref(kind))
        handle = user.CreateWindowExW(0, kind.name, None, 0, 0, 0, 0, 0, HANDLE(-3), None, instance, None)
        device = _RawDevice(1, 2, 0x100, handle)      # the mouse, also while another window is in front
        user.RegisterRawInputDevices(ctypes.byref(device), 1, ctypes.sizeof(device))
        self.ready.release()
        message = wintypes.MSG()
        while user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user.DispatchMessageW(ctypes.byref(message))

    def _keys(self) -> None:
        @ctypes.WINFUNCTYPE(LONG_PTR, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        def keys(code, w, l):
            if code == 0 and self.pressed(ctypes.cast(l, ctypes.POINTER(_KeyEvent)).contents, w):
                return 1
            return user.CallNextHookEx(None, code, w, l)

        self.kept_keys = keys
        instance = kernel.GetModuleHandleW(None)
        if not user.SetTimer(None, 0, 30000, None):      # Windows drops a slow hook without a word, so it is renewed
            log.warning("no timer to renew the keyboard hook (error %d), a thread renews it", ctypes.get_last_error())
            thread = kernel.GetCurrentThreadId()

            def tick() -> None:
                while True:
                    time.sleep(30)
                    if not user.PostThreadMessageW(thread, 0x0113, 0, 0):
                        return

            threading.Thread(target=tick, name="keys-timer", daemon=True).start()
        message, hook, first = wintypes.MSG(), None, True
        while True:
            if hook:
                user.UnhookWindowsHookEx(hook)
            hook = user.SetWindowsHookExW(13, ctypes.cast(keys, HANDLE), instance, 0)
            if not hook:
                log.warning("the keyboard hook could not be installed (error %d)", ctypes.get_last_error())
            if first:
                self.ready.release()
                first = False
            while (got := user.GetMessageW(ctypes.byref(message), None, 0, 0)) > 0 and message.message != 0x0113:
                user.DispatchMessageW(ctypes.byref(message))
            if got <= 0:
                return


_watch: Watch | None = None
_watch_lock = threading.Lock()


def watch() -> Watch:
    global _watch
    with _watch_lock:      # asked for from two threads at the start, and two hooks would hear every key twice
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
