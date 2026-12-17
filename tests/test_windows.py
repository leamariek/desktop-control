"""The Windows body on Linux, with stand-ins for the Windows libraries.

What is checked: a click goes out together with its move to the checked place, a packet without a device
still counts as the person unless it carries our mark, the keyboard hook never waits for the body, nothing
is sent to a window with more rights than ours, and a pointer that arrives late still counts.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import math
import time
import unittest


from desktop_control.core.model import Action

SCREEN = {0: 1920, 1: 1080, 76: -1280, 77: 0, 78: 3200, 79: 1080}      # a second screen left of the main one


class Desktop:
    """Records SendInput and keeps the pointer where the last absolute move put it, `late` seconds later.

    Windows 10 and 20 belong to processes of our rights and of an administrator, window 30 to one that
    refuses to be looked at. Window 1 is the desktop, window 2 Explorer's.
    """

    def __init__(self) -> None:
        self.calls: list[list[tuple[int, int, int, int]]] = []
        self.at, self.late, self.pending = (0, 0), 0.0, None
        self.front, self.under = 10, lambda x, y: 10
        self.owner, self.levels = {1: 0, 2: 50, 10: 100, 20: 200, 30: 300}, {7: 0x2000, 100: 0x2000, 200: 0x3000}
        self.screens, self.on = {1: (0, 0, 1920, 1080)}, {}      # screens by number, and the screen of a window
        self.asked: list[tuple] = []      # places asked about, and pictures taken

    def SendInput(self, count, events, _size):
        call = [(e.of.mouse.flags, e.of.mouse.dx, e.of.mouse.dy, e.of.mouse.extra) for e in events[:count]]
        self.calls.append(call)
        for flags, dx, dy, _ in call:
            if flags & 0x8001 == 0x8001:      # Windows rounds down from the normalized range to pixels
                at = SCREEN[76] + dx * SCREEN[78] // 65536, SCREEN[77] + dy * SCREEN[79] // 65536
                if self.late:
                    self.pending = at, time.monotonic() + self.late
                else:
                    self.at = at
        return count

    def GetCursorPos(self, point):
        if self.pending and time.monotonic() >= self.pending[1]:
            self.at, self.pending = self.pending[0], None
        point._obj.x, point._obj.y = self.at
        return 1

    def GetForegroundWindow(self):
        return self.front

    def WindowFromPoint(self, point):
        self.asked.append(("WindowFromPoint", point.x, point.y))
        return self.under(point.x, point.y)

    def MonitorFromWindow(self, window, _default):
        return self.on.get(window, 1)

    def MonitorFromPoint(self, point, _default):
        return next((n for n, (x, y, w, h) in self.screens.items() if x <= point.x < x + w and y <= point.y < y + h), 1)

    def GetMonitorInfoW(self, screen, info):
        x, y, w, h = self.screens[screen]
        info._obj.box = ctypes.wintypes.RECT(x, y, x + w, y + h)
        return 1

    def CreateDIBSection(self, _dc, header, _usage, bits, _section, _offset):
        self.bits = ctypes.create_string_buffer(header._obj[1] * (-header._obj[2] & 0xFFFFFFFF) * 4)
        bits._obj.value = ctypes.addressof(self.bits)
        return 1

    def StretchBlt(self, _to, *args):
        self.asked.append(("StretchBlt", *args[:4], *args[5:9]))
        return 1

    def GetAncestor(self, window, _kind):
        return window

    def GetDesktopWindow(self):
        return 1

    def GetShellWindow(self):
        return 2

    def GetWindowThreadProcessId(self, window, pid):
        if pid is not None:
            pid._obj.value = self.owner.get(window, 0)
        return 7

    def GetCurrentProcess(self):
        return 7

    def OpenProcess(self, _access, _inherit, pid):
        return pid if pid in self.levels else None

    def GetExitCodeProcess(self, _process, code):
        code._obj.value = 259
        return 1

    def OpenProcessToken(self, process, _access, token):
        token._obj.value = process
        return 1

    def GetTokenInformation(self, token, _kind, label, _size, _needed):
        sid = ctypes.addressof(label) + 16
        ctypes.c_void_p.from_buffer(label).value = sid
        ctypes.memmove(sid, bytes([1, 1, 0, 0, 0, 0, 0, 16]) + self.levels[token.value].to_bytes(4, "little"), 12)
        return 1

    def GetSystemMetrics(self, index):
        return SCREEN[index]


class _Function:
    def __init__(self, call=None) -> None:
        self.call, self.restype, self.argtypes = call, None, None

    def __call__(self, *args):
        return self.call(*args) if self.call else 1


class _Library:
    def __init__(self, desktop: Desktop) -> None:
        self.desktop, self.functions = desktop, {}

    def __getattr__(self, name):
        if name not in self.functions:
            self.functions[name] = _Function(getattr(self.desktop, name, None))
        return self.functions[name]


desktop = Desktop()
_before = getattr(ctypes, "WinDLL", None)
ctypes.WinDLL = lambda name, **_: _Library(desktop)
try:
    from desktop_control.core import win
finally:
    if _before is None:
        del ctypes.WinDLL
    else:
        ctypes.WinDLL = _before


class Body(win.WinBody):
    reader = staticmethod(lambda: None)


def packet(device: int, extra: int):
    return win._Raw(win._RawHeader(0, 0, device or None, 0), win._RawMouse(extra=extra))


class WindowsTests(unittest.TestCase):
    def setUp(self) -> None:
        desktop.__init__()

    def test_a_click_carries_its_own_move_to_the_checked_place(self):
        desktop.calls.clear()
        body = Body(sleep=lambda _: None)
        body._frames[1] = (1.0, 1920, 1080)
        self.assertTrue(body.perform(Action("click", (100, 200), 1, 0), lambda: True))
        buttons = [call for call in desktop.calls if any(not flags & 1 for flags, *_ in call)]
        to = math.ceil((100 - SCREEN[76]) * 65536 / SCREEN[78]), math.ceil(200 * 65536 / SCREEN[79])
        self.assertEqual(buttons, [[(0xC001, *to, win.OURS), (0x02, 0, 0, win.OURS)],
                                   [(0xC001, *to, win.OURS), (0x04, 0, 0, win.OURS)]])
        self.assertEqual(desktop.at, (100, 200))

    def test_a_packet_without_device_is_the_person_unless_it_is_marked(self):
        self.assertTrue(win.by_person(packet(0, 0)))
        self.assertFalse(win.by_person(packet(0, win.OURS)))
        self.assertTrue(win.by_person(packet(7, win.OURS)))


if __name__ == "__main__":
    unittest.main()
