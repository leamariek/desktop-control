"""The X11 body and the accessibility hints: one test per real risk.

Pure parts (coordinate scaling, motion paths, key mapping, traversal limits) run
without a display. Native parts start their own Xvfb on a free display from :90
upward and never touch the user's display; without Xvfb they skip and say why.
"""

from __future__ import annotations

import ctypes
import os
import select
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from ctypes import POINTER, Structure, byref, c_char_p, c_int, c_long, c_uint, c_ulong, c_void_p
from pathlib import Path

from desktop_control.core import x11
from desktop_control.core.model import Action


# ---------------------------------------------------------------- native: private display only


def start_xvfb(size="1280x800x24"):
    """Xvfb on a free display from :90. Returns (process, display, scratch dir) or raises SkipTest."""
    if shutil.which("Xvfb") is None:
        raise unittest.SkipTest("Xvfb is not installed; native X11 tests need a private display")
    for name in ("libX11.so.6", "libXtst.so.6", "libXi.so.6"):
        try:
            ctypes.CDLL(name)
        except OSError:
            raise unittest.SkipTest(f"{name} is missing")
    home = tempfile.mkdtemp(prefix="body-test-")
    for number in range(90, 200):
        if Path(f"/tmp/.X{number}-lock").exists():
            continue
        r, w = os.pipe()
        proc = subprocess.Popen(
            ["Xvfb", f":{number}", "-screen", "0", size, "-nolisten", "tcp", "-noreset", "-displayfd", str(w)],
            pass_fds=(w,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        os.close(w)
        got, deadline = b"", time.monotonic() + 10
        while time.monotonic() < deadline and not got.endswith(b"\n") and proc.poll() is None:
            if select.select([r], [], [], 0.2)[0]:
                chunk = os.read(r, 16)
                if not chunk:
                    break
                got += chunk
        os.close(r)
        if got.strip():
            return proc, f":{got.strip().decode()}", home
        stop(proc)
    raise unittest.SkipTest("no private X display could be started")


def stop(proc):
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(5)


class XKeyEvent(Structure):
    _fields_ = [
        ("type", c_int), ("serial", c_ulong), ("send_event", c_int), ("display", c_void_p),
        ("window", c_ulong), ("root", c_ulong), ("subwindow", c_ulong), ("time", c_ulong),
        ("x", c_int), ("y", c_int), ("x_root", c_int), ("y_root", c_int),
        ("state", c_uint), ("detail", c_uint), ("same_screen", c_int),
    ]


KeyPress, ButtonPress, ButtonRelease, MotionNotify, MapNotify, MappingNotify = 2, 4, 5, 6, 19, 34
ShiftMask, ControlMask, Button1Mask = 1, 4, 1 << 8


class Probe:
    """An independent client on the private display: one window, its events, server readbacks."""

    def __init__(self, display):
        self.libs = x11._Libs.get()
        X = self.X = self.libs.x
        for name, res, args in [
            ("XCreateSimpleWindow", c_ulong, [c_void_p, c_ulong, c_int, c_int, c_uint, c_uint, c_uint, c_ulong, c_ulong]),
            ("XMapRaised", c_int, [c_void_p, c_ulong]),
            ("XSelectInput", c_int, [c_void_p, c_ulong, c_long]),
            ("XSetInputFocus", c_int, [c_void_p, c_ulong, c_int, c_ulong]),
            ("XLookupString", c_int, [c_void_p, c_char_p, c_int, POINTER(c_ulong), c_void_p]),
            ("XRefreshKeyboardMapping", c_int, [c_void_p]),
            ("XQueryKeymap", c_int, [c_void_p, c_char_p]),
            ("XDestroyWindow", c_int, [c_void_p, c_ulong]),
        ]:
            fn = getattr(X, name)
            fn.restype, fn.argtypes = res, args
        self.dpy = self.libs.open(display)
        self.root = self.libs.XRootWindow(self.dpy, self.libs.XDefaultScreen(self.dpy))
        self.window = 0

    def open_window(self, x, y, w, h, color=0x202020):
        X, libs = self.X, self.libs
        if self.window:
            X.XDestroyWindow(self.dpy, self.window)
        self.window = X.XCreateSimpleWindow(self.dpy, self.root, x, y, w, h, 0, 0, color)
        X.XSelectInput(self.dpy, self.window, 0b11 | 0b1100 | 1 << 6 | 1 << 17)  # keys, buttons, motion, structure
        X.XMapRaised(self.dpy, self.window)
        self.events(until=MapNotify, timeout=3)
        X.XSetInputFocus(self.dpy, self.window, 1, 0)
        libs.XSync(self.dpy, 0)
        self.events(timeout=0.1)

    def events(self, until=None, timeout=0.3):
        """Drain events in order; key presses carry the keysym the keymap gave them on arrival."""
        X, libs = self.X, self.libs
        out, ev = [], x11.XEvent()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            libs.XSync(self.dpy, 0)
            while libs.XPending(self.dpy):
                libs.XNextEvent(self.dpy, byref(ev))
                if ev.type == MappingNotify:
                    X.XRefreshKeyboardMapping(byref(ev))
                    continue
                k = ctypes.cast(byref(ev), POINTER(XKeyEvent)).contents
                item = dict(type=ev.type, x=k.x, y=k.y, state=k.state, detail=k.detail, time=k.time)
                if ev.type == KeyPress:
                    sym = c_ulong()
                    X.XLookupString(byref(ev), ctypes.create_string_buffer(32), 32, byref(sym), None)
                    item["keysym"] = sym.value
                out.append(item)
                if ev.type == until:
                    return out
            time.sleep(0.01)
        return out

    def pointer(self):
        r, c, rx, ry, wx, wy, mask = x11.Window(), x11.Window(), c_int(), c_int(), c_int(), c_int(), c_uint()
        self.libs.XQueryPointer(self.dpy, self.root, byref(r), byref(c), byref(rx), byref(ry), byref(wx), byref(wy), byref(mask))
        return rx.value, ry.value, mask.value

    def keys_down(self):
        buf = ctypes.create_string_buffer(32)
        self.X.XQueryKeymap(self.dpy, buf)
        return [i * 8 + b for i, v in enumerate(buf.raw) for b in range(8) if v >> b & 1]

    def mapped(self, sym):
        low, high, per = c_int(), c_int(), c_int()
        self.libs.XDisplayKeycodes(self.dpy, byref(low), byref(high))
        count = high.value - low.value + 1
        syms = self.libs.XGetKeyboardMapping(self.dpy, low.value, count, byref(per))
        try:
            return any(syms[i] == sym for i in range(count * per.value))
        finally:
            self.libs.XFree(syms)

    def close(self):
        if self.window:
            self.X.XDestroyWindow(self.dpy, self.window)
        self.libs.XCloseDisplay(self.dpy)


def person_keyboard(display):
    """Press a key on the server's own keyboard device: to the watch, a person typing. None if absent."""
    libs = x11._Libs.get()
    xi, xtst = ctypes.CDLL("libXi.so.6"), ctypes.CDLL("libXtst.so.6")
    xi.XOpenDevice.restype, xi.XOpenDevice.argtypes = c_void_p, [c_void_p, c_ulong]
    xtst.XTestFakeDeviceKeyEvent.argtypes = [c_void_p, c_void_p, c_uint, c_int, POINTER(c_int), c_int, c_ulong]
    dpy = libs.open(display)
    n = c_int()
    info = libs.XIQueryDevice(dpy, x11.XIAllDevices, byref(n))
    ids = [info[i].deviceid for i in range(n.value) if info[i].use == x11.XISlaveKeyboard and b"XTEST" not in info[i].name]
    libs.XIFreeDeviceInfo(info)
    dev = xi.XOpenDevice(dpy, ids[0]) if ids else None
    if not dev:
        libs.XCloseDisplay(dpy)
        return None

    def press():
        xtst.XTestFakeDeviceKeyEvent(dpy, dev, 50, 1, None, 0, 0)
        xtst.XTestFakeDeviceKeyEvent(dpy, dev, 50, 0, None, 0, 0)
        libs.XSync(dpy, 0)

    return press


class Alive:
    """alive() that turns false after `allow` calls and counts the false answers."""

    def __init__(self, allow):
        self.allow, self.calls, self.after = allow, 0, 0

    def __call__(self):
        self.calls += 1
        if self.calls > self.allow:
            self.after += 1
            return False
        return True


class NativeBodyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc, cls.display, cls.home = start_xvfb()

    @classmethod
    def tearDownClass(cls):
        stop(cls.proc)
        shutil.rmtree(cls.home, ignore_errors=True)

    def setUp(self):
        self.probe = Probe(self.display)
        self.addCleanup(self.probe.close)

    def body(self, **kw):
        body = x11.X11Body(self.display, controls=lambda f: [], **{"speed": "fast", "seed": 4, **kw})
        self.addCleanup(body.close)
        return body


    def test_stop_releases_and_own_input_is_not_physical(self):
        probe = self.probe
        probe.open_window(0, 0, 1280, 800)
        body = self.body()
        hits = []
        body.on_physical_input(lambda: hits.append(time.monotonic()))

        # alive() turning false mid-drag: nothing more is sent but the release.
        frame = body.frame()
        body.perform(Action("move", (100, 100), frame.id, 1), lambda: True)
        probe.events()
        alive = Alive(allow=6)
        self.assertFalse(body.perform(Action("drag", (100, 100, 1000, 700), frame.id, 1), alive))
        self.assertEqual(alive.after, 1)
        events = probe.events()
        self.assertEqual(events[-1]["type"], ButtonRelease)
        self.assertLess(probe.pointer()[0], 500)
        self.assertFalse(probe.pointer()[2] & Button1Mask)

        # Stop from another thread while a slow drag holds the button.
        slow = self.body(speed="deliberate")
        sframe = slow.frame()
        flag, result = {"alive": True}, {}
        worker = threading.Thread(target=lambda: result.update(
            ok=slow.perform(Action("drag", (10, 10, 1200, 700), sframe.id, 1), lambda: flag["alive"])))
        worker.start()
        deadline = time.monotonic() + 3
        while not probe.pointer()[2] & Button1Mask and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(probe.pointer()[2] & Button1Mask)
        flag["alive"] = False  # the engine raises the generation first, then releases
        slow.release_all()
        self.assertFalse(probe.pointer()[2] & Button1Mask)
        where = probe.pointer()[:2]
        probe.events()
        worker.join(3)
        self.assertFalse(result["ok"])
        time.sleep(0.15)
        self.assertEqual([e for e in probe.events() if e["type"] in (MotionNotify, ButtonPress)], [])
        self.assertEqual(probe.pointer()[:2], where)

        # Our own XTEST input never counts as the user's; another device does.
        body.perform(Action("click", (600, 400), frame.id, 1), lambda: True)
        body.perform(Action("type", ("ok",), frame.id, 1), lambda: True)
        time.sleep(0.3)
        self.assertEqual(hits, [])
        person = person_keyboard(self.display)
        if person is None:
            self.skipTest("this server has no non-XTEST keyboard to stand in for a person")
        person()
        deadline = time.monotonic() + 2
        while not hits and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(hits)


if __name__ == "__main__":
    unittest.main()
