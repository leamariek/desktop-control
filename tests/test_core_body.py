"""The X11 body and the accessibility hints: one test per real risk.

Pure parts (coordinate scaling, motion paths, key mapping, traversal limits) run
without a display. Native parts start their own Xvfb on a free display from :90
upward and never touch the user's display; without Xvfb they skip and say why.
"""

from __future__ import annotations

import ctypes
import os
import random
import select
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
from ctypes import POINTER, Structure, byref, c_char_p, c_int, c_long, c_uint, c_ulong, c_void_p
from pathlib import Path

from desktop_control.core import controls_linux as cl
from desktop_control.core import x11
from desktop_control.core.model import Action, Frame

SHOW = 1 << cl.SHOWING | 1 << cl.VISIBLE | 1 << cl.ENABLED
FOCUS = 1 << cl.FOCUSABLE


def _frame(width=1000, height=800, scale=1.0):
    return Frame(1, width, height, b"", scale, 0.0, "x11:1")


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class FakeTree:
    """ref -> (role, name, states, box, children); every node read costs `cost` seconds."""

    def __init__(self, nodes, clock=None, cost=0.0):
        self.nodes, self.clock, self.cost, self.calls = nodes, clock, cost, 0

    def node(self, ref, want_box=True):
        self.calls += 1
        if self.clock is not None:
            self.clock.t += self.cost
        if ref not in self.nodes:
            return None
        role, name, states, box, children = self.nodes[ref]
        return cl.Node(ref, role, name, states, box, len(children))

    def children(self, ref, limit=None):
        return list(self.nodes[ref][4])[:limit] if ref in self.nodes else []

    def pid(self, bus):
        return 100 if bus == ":1.5" else 200


def registry(n_buttons=3, active=True, table=0):
    """A browser (pid 100, active, with an open popup) in front of another app (pid 200)."""
    b = ":1.5"
    nodes = {
        cl.REGISTRY: ("desktop frame", "", SHOW, None, [(b, "app"), (":1.6", "app")]),
        (b, "app"): ("application", "browser", 0, None, [(b, "frame"), (b, "menu")]),
        (b, "frame"): ("frame", "Browser", SHOW | (1 << cl.ACTIVE if active else 0), (0, 0, 1000, 800), [(b, "doc"), (b, "hidden")]),
        (b, "hidden"): ("panel", "", 1 << cl.VISIBLE, (0, 0, 10, 10), [(b, "secret")]),
        (b, "secret"): ("push button", "Not showing", 1 << cl.VISIBLE, (5, 5, 20, 20), []),
        (b, "doc"): ("document web", "Page", SHOW, (0, 80, 1000, 720),
                     [(b, k) for k in ("link", "field", "div", "off", "table")] + [(b, f"b{i}") for i in range(n_buttons)]),
        (b, "link"): ("link", "Read  more\n", SHOW | FOCUS, (40, 100, 80, 20), [(b, "linktext")]),
        (b, "linktext"): ("text", "Read more", SHOW | FOCUS, (40, 100, 80, 20), []),
        (b, "field"): ("entry", "Search", SHOW | FOCUS, (300, 98, 200, 24), []),
        (b, "div"): ("section", "plain", SHOW, (0, 200, 1000, 50), []),
        (b, "off"): ("panel", "", SHOW, (0, 5000, 1000, 500), [(b, "offbutton")]),
        (b, "offbutton"): ("push button", "Far away", SHOW, (10, 5010, 50, 20), []),
        (b, "table"): ("table", "Sheet", SHOW, (0, 600, 900, 100), [(b, f"c{i}") for i in range(table)]),
        (b, "menu"): ("popup menu", "", SHOW, (500, 500, 100, 100), [(b, "item")]),
        (b, "item"): ("menu item", "Copy", SHOW, (505, 505, 90, 20), []),
        (":1.6", "app"): ("application", "other", 0, None, [(":1.6", "other")]),
        (":1.6", "other"): ("frame", "Other", SHOW, (0, 0, 1000, 800), [(":1.6", "behind")]),
        (":1.6", "behind"): ("push button", "Behind", SHOW, (10, 10, 50, 20), []),
    }
    for i in range(n_buttons):
        nodes[(b, f"b{i}")] = ("push button", f"Button {i}", SHOW | FOCUS, (20 + 60 * (i % 15), 300 + 30 * (i // 15), 50, 20), [])
    for i in range(table):
        nodes[(b, f"c{i}")] = ("table cell", f"C{i}", SHOW | FOCUS, (i % 9 * 100, 600, 100, 20), [])
    return nodes


class PureTests(unittest.TestCase):
    def test_coordinate_scaling_and_key_mapping(self):
        self.assertEqual(x11.fit(1280, 800), (1280, 800, 1.0))
        for size in ((1920, 1080), (3840, 2160), (5000, 400)):
            w, h, s = x11.fit(*size)
            self.assertLessEqual(w * h, x11.MAX_PIXELS)
            self.assertLessEqual(max(w, h), x11.MAX_EDGE)
            self.assertAlmostEqual(w * s, size[0], delta=s + 1)
        # Image pixel centres; the last image pixel stays on screen; outside is refused, not clamped.
        self.assertEqual(x11.to_screen(10, 10, 2.0, (50, 25), (100, 50)), (21, 21))
        self.assertEqual(x11.to_screen(49, 24, 2.0, (50, 25), (100, 50)), (99, 49))
        for x, y in ((-1, 0), (50, 0), (0, 25)):
            with self.assertRaises(ValueError):
                x11.to_screen(x, y, 2.0, (50, 25), (100, 50))
        self.assertEqual(x11.channel_offsets(0xFF0000, 0xFF00, 0xFF, False), (2, 1, 0))
        self.assertEqual(x11.channel_offsets(0xFF0000, 0xFF00, 0xFF, True), (1, 2, 3))
        with self.assertRaises(ValueError):
            x11.channel_offsets(0xF800, 0x7E0, 0x1F, False)
        padded = bytes([1, 2, 3, 0, 4, 5, 6, 0, 9, 9, 9, 9, 7, 8, 9, 0, 10, 11, 12, 0, 9, 9, 9, 9])
        self.assertEqual(x11.to_rgb(padded, 2, 2, 12, (2, 1, 0)), bytes([3, 2, 1, 6, 5, 4, 9, 8, 7, 12, 11, 10]))
        grid = b"".join(v.to_bytes(4, "little") for v in range(16))
        out = x11.scale_nearest(grid, 4, 4, 16, 2, 2)
        self.assertEqual([int.from_bytes(out[i : i + 4], "little") for i in range(0, 16, 4)], [5, 7, 13, 15])
        for scale in (1.2, 2.0, 2.7):
            k = x11.box_kernel(scale)
            self.assertGreaterEqual(k[0], scale - 1e-9)
            self.assertAlmostEqual(sum(k[2:]), 1.0)

        cases = {"a": 0x61, "Z": 0x5A, "é": 0xE9, "€": 0x10020AC, "✓": 0x1002713, "😀": 0x101F600, "\n": 0xFF0D, "\t": 0xFF09}
        for ch, sym in cases.items():
            self.assertEqual(x11.char_keysym(ch), sym, ch)
        for bad in ("\x00", "\x1b", "\x7f", "\x85", "ab"):
            with self.assertRaises(ValueError):
                x11.char_keysym(bad)
        ctrl, shift, alt = 0xFFE3, 0xFFE1, 0xFFE9
        chords = {
            "ctrl+s": ((ctrl,), 0x73), "ctrl+S": ((ctrl,), 0x73), "ctrl+shift+t": ((ctrl, shift), 0x74),
            "alt+F4": ((alt,), 0xFFC1), "ctrl++": ((ctrl,), 0x2B), "A": ((), 0x41), "Enter": ((), 0xFF0D),
            "PageDown": ((), 0xFF56), "esc": ((), 0xFF1B),
        }
        for chord, want in chords.items():
            self.assertEqual(x11.parse_chord(chord), want, chord)
        self.assertEqual(x11.parse_chord("XF86Calculator", lambda n: 0x1008FF1D), ((), 0x1008FF1D))
        for bad in ("", "+", "ctrl+", "ctrl+ctrl+a", "a+b", "ctrl+shift", "ctrl+alt+shift+super+altgr+a", "ctrl+nope"):
            with self.assertRaises(ValueError, msg=bad):
                x11.parse_chord(bad, lambda n: 0)
        self.assertEqual(x11.scroll_buttons(2, -1), [4, 7, 7])
        self.assertEqual(x11.scroll_buttons(-1, 3), [5, 5, 5, 6])
        with self.assertRaises(ValueError):
            x11.scroll_buttons(0, x11.MAX_NOTCHES + 1)
        self.assertEqual(x11._upper(0x1000101), 0x1000100)  # ā to Ā, for Caps Lock handling
        self.assertFalse(x11.is_ours(9, frozenset({4, 5})))

    def test_motion_is_visible_human_and_exact(self):
        path = x11.motion_path((100, 100), (900, 500), random.Random(7))
        self.assertGreater(len(path), 20)
        self.assertEqual(path[-1][:2], (900, 500))
        dist = 894.43
        total = sum(d for *_, d in path)
        # Steps that round onto the end point are dropped with their time.
        self.assertTrue(0.9 * x11.motion_duration(dist) <= total <= x11.motion_duration(dist) + 1e-9)
        self.assertTrue(0.3 < total < 1.2)
        for x, y, delay in path:
            off = abs(400 * x - 800 * y + 40000) / dist
            self.assertLessEqual(off, 0.12 * 600 + 2)
            self.assertTrue(99 <= x <= 901 and 99 <= y <= 501 and delay >= 0)
        points = [(x, y) for x, y, _ in path]
        self.assertTrue(all(p != q for p, q in zip(points, points[1:])))
        # Slow, fast, slow: a reach, not a constant-speed slide or a jump.
        line = x11.motion_path((0, 0), (1000, 0), random.Random(3))
        steps = [abs(b[0] - a[0]) for a, b in zip(line, line[1:])]
        third = len(steps) // 3
        middle = sum(steps[third : 2 * third])
        self.assertGreater(middle, sum(steps[:third]))
        self.assertGreater(middle, sum(steps[-third:]))
        slow = sum(d for *_, d in x11.motion_path((0, 0), (600, 300), random.Random(1), "deliberate"))
        fast = sum(d for *_, d in x11.motion_path((0, 0), (600, 300), random.Random(1), "fast"))
        self.assertGreater(slow, 2 * fast)
        self.assertEqual(x11.motion_path((5, 5), (5, 5), random.Random(1)), [])
        with self.assertRaises(ValueError):
            x11.motion_path((0, 0), (1, 1), random.Random(1), "warp")
        text = "Hello there. Fine"
        delays = x11.typing_delays(text, random.Random(5))
        self.assertEqual((len(delays), delays[0]), (len(text), 0.0))
        self.assertGreater(len(set(delays[1:])), 5)
        self.assertGreater(delays[12], sorted(delays[1:12])[5])  # after a sentence, a pause
        self.assertGreater(sum(x11.typing_delays(text, random.Random(5), "deliberate")),
                           3 * sum(x11.typing_delays(text, random.Random(5), "fast")))

    def test_traversal_limits_and_numbering(self):
        # Full reading: active window and its popup, web content in; hidden, off-screen,
        # plain generics, the inactive window and a link's own text out.
        reader = cl.Reader(clock=Clock())
        names = [c.name for c in reader.read(FakeTree(registry()), _frame())]
        self.assertTrue(reader.complete)
        self.assertEqual(reader.path, "walk")
        self.assertEqual(sorted(names), sorted(["Read more", "Search", "Button 0", "Button 1", "Button 2", "Copy"]))
        self.assertEqual(cl.Reader(clock=Clock()).read(FakeTree(registry(active=False)), _frame()), [])
        # No frame marked active: the window system's focused process and box choose it.
        hinted = cl.Reader(clock=Clock()).read(FakeTree(registry(active=False)), _frame(), (100, (0, 0, 1000, 800)))
        self.assertIn("Copy", [c.name for c in hinted])
        self.assertNotIn("Behind", [c.name for c in hinted])
        self.assertEqual(cl.Reader(exclude_pids=[100], clock=Clock()).read(FakeTree(registry()), _frame()), [])

        # Of a huge container only the first children are read; the reading says it is incomplete.
        tree = FakeTree(registry(table=100_000))
        reader = cl.Reader(clock=Clock())
        names = [c.name for c in reader.read(tree, _frame())]
        self.assertFalse(reader.complete)
        self.assertIn("C1", names)
        self.assertNotIn(f"C{cl.Limits().children}", names)
        self.assertLess(tree.calls, cl.Limits().children + 40)

        # A slow provider with thousands of controls: partial, numbered, within the time budget.
        clock = Clock()
        reader = cl.Reader(limits=cl.Limits(seconds=1.0), clock=clock)
        controls = reader.read(FakeTree(registry(n_buttons=3000), clock, 0.002), _frame())
        self.assertFalse(reader.complete)
        self.assertLessEqual(clock.t, 1.0 + 0.003)
        self.assertGreater(len(controls), 100)
        self.assertEqual([c.number for c in controls], list(range(1, len(controls) + 1)))
        nodes, complete = cl.walk(FakeTree(registry(200)), [(":1.5", "frame")], cl.Limits(nodes=50), (1000, 800))
        self.assertFalse(complete)
        chain = {i: ("panel", "", SHOW, None, [i + 1]) for i in range(100)}
        chain[100] = ("push button", "Deep", SHOW, (1, 1, 10, 10), [])
        chain[50] = ("panel", "", SHOW, None, [0, 51])  # a cycle
        self.assertEqual(cl.walk(FakeTree(chain), [0], cl.Limits(depth=20), (100, 100)), ([], False))

        # Collection fast path, its verification, and the fallback when unsupported.
        tree = FakeTree(registry())
        tree.matches = lambda root, roles, count: (
            [(":1.5", "item")] if root[1] == "menu" else [(":1.5", k) for k in ("b0", "b1", "offbutton", "div")]
        )
        reader = cl.Reader(clock=Clock())
        self.assertEqual(sorted(c.name for c in reader.read(tree, _frame())), ["Button 0", "Button 1", "Copy"])
        self.assertEqual(reader.path, "collection")
        tree.matches = lambda root, roles, count: None
        reader.read(tree, _frame())
        self.assertEqual(reader.path, "walk")

    def test_only_the_window_systems_focused_window_is_read(self):
        # The browser (pid 100) carries ACTIVE. Where X11 says another window has the
        # focus (another bus, another display, or a stale flag), the flag chooses nothing.
        def names(active):
            return sorted(c.name for c in cl.Reader(clock=Clock()).read(FakeTree(registry()), _frame(), active))

        browser = sorted(["Read more", "Search", "Button 0", "Button 1", "Button 2", "Copy"])
        self.assertEqual(names((100, (0, 0, 1000, 800))), browser)
        self.assertEqual(names((100, None)), browser)
        # Focus on pid 200: its own frame is read, never the browser's marked one.
        self.assertEqual(names((200, (0, 0, 1000, 800))), ["Behind"])
        # Right process, box elsewhere (the same pid cannot sit on two displays, but a
        # stale frame can): unknown context, empty reading.
        self.assertEqual(names((100, (3000, 3000, 400, 400))), [])
        # A process that has no frame on this bus at all: the user's desktop on :0
        # with its own ACTIVE frame must not stand in.
        self.assertEqual(names((4242, (0, 0, 1000, 800))), [])
        # X11 names no focused window, or a box without a process: nothing is read.
        self.assertEqual(names((None, None)), [])
        self.assertEqual(names((None, (0, 0, 1000, 800))), [])

    def test_desk_hands_on_its_private_bus_never_the_users(self):
        desk = load_desk().Desk(display=":95", authority="/x/auth", bus="unix:path=/tmp/desk-bus")
        user = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
                "AT_SPI_BUS_ADDRESS": "unix:path=/run/user/1000/at-spi/bus", "WAYLAND_DISPLAY": "wayland-0"}
        env = desk.env(user)
        self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/tmp/desk-bus")
        self.assertNotIn("AT_SPI_BUS_ADDRESS", env)
        self.assertNotIn("WAYLAND_DISPLAY", env)
        self.assertEqual(env["DISPLAY"], ":95")
        # Without dbus-daemon the desk has no bus; the user's is still not handed on.
        bare = load_desk().Desk(display=":95").env(user)
        self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", bare)
        # The applications keep the bus they are given, so they share the agent's.
        from suite import apps
        self.assertEqual(apps.app_env(env, Path("/w"))["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/tmp/desk-bus")
        self.assertNotIn("dbus-run-session", " ".join(apps.command("chrome", "chrome", "about:blank", Path("/w"))))
        bits = cl.role_bits(["push button", "link", "check box", "tree item"])
        self.assertEqual(bits, [1 << 7, 1 << 11, 1 << 24 | 1 << 27, 0])

        # Numbering: image pixels, clipped, deduplicated, reading order, single-line short names.
        mk = lambda name, box: cl.Node(name, "push button", name, SHOW, box, 0)  # noqa: E731
        nodes = [mk("right", (400, 100, 40, 20)), mk("left", (100, 104, 40, 20)), mk("below", (50, 300, 40, 20)),
                 mk("left", (100, 104, 40, 20)), mk("edge", (1900, 1000, 100, 100)), mk("gone", (3000, 10, 40, 20)),
                 mk("flat", (10, 10, 40, 1)), mk("none", None), mk("a\n b" + "c" * 200, (0, 1060, 10, 10))]
        controls = cl.number(nodes, _frame(1000, 540, 2.0), 300)
        self.assertEqual([c.name for c in controls][:4], ["left", "right", "below", "edge"])
        self.assertEqual(controls[0].box, (50, 52, 20, 10))
        self.assertEqual(controls[3].box, (950, 500, 50, 40))
        self.assertEqual(len(controls[4].name), cl.MAX_NAME)
        self.assertTrue(controls[4].name.startswith("a bc"))
        self.assertEqual(len(cl.number(nodes, _frame(1000, 540, 2.0), 2)), 2)
        self.assertEqual(cl.Reader(address="unix:abstract=/nonexistent/desktop-control-test").controls(_frame()), [])


# ---------------------------------------------------------------- native: private display only


def load_desk():
    """tools/desk.py, loaded the way the suite loads it."""
    from suite import runner

    return runner.load_desk()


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

    def test_capture_pointer_keys_land_where_the_frame_said(self):
        probe = self.probe
        probe.open_window(200, 150, 300, 200, color=0xFF0000)
        body, small = self.body(), self.body(max_edge=640)
        frame = body.frame()
        self.assertEqual(frame.jpeg[:3], b"\xff\xd8\xff")
        self.assertEqual((frame.width, frame.height, frame.scale), (1280, 800, 1.0))
        for b, at, red, black in ((body, 1, (350, 250), (100, 100)), (small, 2, (175, 125), (50, 50))):
            rgb, w, h, scale, _ = b.capture()
            self.assertEqual(scale, at)
            px = lambda x, y: rgb[(y * w + x) * 3 : (y * w + x) * 3 + 3]  # noqa: E731
            self.assertEqual(px(*red), b"\xff\x00\x00")
            self.assertEqual(px(*black), b"\x00\x00\x00")

        # A visible reach, not a jump, ending exactly on target (read back from the server).
        probe.open_window(0, 0, 1280, 800)
        frame = body.frame()
        body.perform(Action("move", (10, 10), frame.id, 1), lambda: True)
        probe.events()
        self.assertTrue(body.perform(Action("move", (900, 600), frame.id, 1), lambda: True))
        motions = [e for e in probe.events() if e["type"] == MotionNotify]
        self.assertGreater(len(motions), 10)
        self.assertGreater(motions[-1]["time"] - motions[0]["time"], 80)
        self.assertEqual(probe.pointer()[:2], (900, 600))

        # Clicks at scale 2 land on the centre of the image pixel; outside or unknown frames are refused.
        sframe = small.frame()
        for kind in ("click", "right", "double"):
            self.assertTrue(small.perform(Action(kind, (150, 100), sframe.id, 1), lambda: True))
        self.assertTrue(small.perform(Action("scroll", (150, 100, 1, -2), sframe.id, 1), lambda: True))
        self.assertFalse(small.perform(Action("click", (640, 5), sframe.id, 1), lambda: True))
        self.assertFalse(small.perform(Action("click", (5, 5), 10**6, 1), lambda: True))
        presses = [e for e in probe.events() if e["type"] == ButtonPress]
        self.assertEqual([e["detail"] for e in presses], [1, 3, 1, 1, 4, 4, 7])
        self.assertTrue(all((e["x"], e["y"]) == (301, 201) for e in presses))

        # Unicode text through temporarily bound keycodes, then the keymap is as before.
        text = "aZ é✓日\n"
        self.assertTrue(body.perform(Action("type", (text,), frame.id, 1), lambda: True))
        self.assertTrue(body.perform(Action("key", ("ctrl+shift+t",), frame.id, 1), lambda: True))
        self.assertFalse(body.perform(Action("key", ("ctrl+nonsense",), frame.id, 1), lambda: True))
        keys = [e for e in probe.events(timeout=0.5) if e["type"] == KeyPress and e["keysym"] not in (0xFFE1, 0xFFE3)]
        self.assertEqual([e["keysym"] for e in keys[:-1]], [x11.char_keysym(c) for c in text])
        self.assertEqual(keys[-1]["state"] & (ShiftMask | ControlMask), ShiftMask | ControlMask)
        self.assertIn(keys[-1]["keysym"], (0x54, 0x74))
        self.assertEqual(probe.keys_down(), [])
        body.release_all()  # bound keycodes stay until release, then the keymap is as before
        self.assertFalse(probe.mapped(0x1002713) or probe.mapped(0x10065E5))
        self.assertFalse(probe.pointer()[2] & 0x1F00)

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


class NativeHintsTests(unittest.TestCase):
    """Hints from a real browser page on the private display, a click on one, and a large page."""

    PAGE = (
        "<title>start</title><body style='margin:40px'>"
        "<button onclick=\"document.title='clicked alpha'\">Alpha</button> "
        "<button>Beta</button> <a href='#x'>Gamma link</a> <input aria-label='Query'>"
        "<div id=many></div><script>if(location.hash=='#large'){for(let i=0;i<3000;i++){"
        "let b=document.createElement('button');b.textContent='B'+i;many.append(b)}}</script></body>"
    )

    @classmethod
    def setUpClass(cls):
        cls.procs = []
        cls.chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        launcher = next((p for p in ("/usr/libexec/at-spi-bus-launcher", "/usr/lib/at-spi2-core/at-spi-bus-launcher")
                         if os.path.exists(p)), None)
        if not cls.chrome or not launcher or not shutil.which("dbus-daemon"):
            raise unittest.SkipTest("needs Chrome or Chromium, dbus-daemon and at-spi-bus-launcher")
        try:
            import dbus
        except ImportError:
            raise unittest.SkipTest("python3-dbus is missing")
        proc, cls.display, cls.home = start_xvfb()
        cls.procs.append(proc)
        try:
            bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
            cls.procs.append(bus)
            address = bus.stdout.readline().decode().strip()
            env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS")}
            env.update(DISPLAY=cls.display, DBUS_SESSION_BUS_ADDRESS=address, ACCESSIBILITY_ENABLED="1",
                       XDG_SESSION_TYPE="x11")
            cls.env = env
            quiet = dict(env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            if shutil.which("openbox"):
                cls.procs.append(subprocess.Popen(["openbox", "--sm-disable"], **quiet))
            cls.procs.append(subprocess.Popen([launcher, "--launch-immediately"], **quiet))
            session = dbus.bus.BusConnection(address)
            cls.a11y, deadline = None, time.monotonic() + 10
            while cls.a11y is None and time.monotonic() < deadline:
                try:
                    cls.a11y = str(session.get_object("org.a11y.Bus", "/org/a11y/bus").GetAddress(dbus_interface="org.a11y.Bus"))
                except dbus.DBusException:
                    time.sleep(0.1)
            if cls.a11y is None:
                raise unittest.SkipTest("the accessibility bus did not start")
            cls.profile = tempfile.mkdtemp(prefix="body-chrome-")
        except BaseException:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        for proc in reversed(cls.procs):
            stop(proc)
        shutil.rmtree(getattr(cls, "home", ""), ignore_errors=True)
        shutil.rmtree(getattr(cls, "profile", ""), ignore_errors=True)

    def open_page(self, fragment=""):
        url = "data:text/html," + urllib.parse.quote(self.PAGE) + fragment
        proc = subprocess.Popen(
            [self.chrome, f"--user-data-dir={self.profile}", "--no-first-run", "--no-default-browser-check",
             "--force-renderer-accessibility", "--disable-gpu", "--password-store=basic", "--disable-extensions",
             "--window-position=0,0", "--window-size=1200,760", f"--app={url}"],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        return proc

    def wait_for(self, reader, body, want, timeout=30):
        deadline, controls = time.monotonic() + timeout, []
        while time.monotonic() < deadline:
            frame = body.frame()
            controls = body.controls(frame)
            if want(controls):
                return frame, controls
            time.sleep(0.5)
        self.fail(f"hints never appeared: {[(c.role, c.name) for c in controls][:20]}")

    def test_browser_page_hints_click_and_large_page(self):
        body = x11.X11Body(self.display, speed="fast")
        self.addCleanup(body.close)
        reader = body.hints = cl.Reader(address=self.a11y)
        browser = self.open_page()
        try:
            frame, controls = self.wait_for(reader, body, lambda cs: any(c.name == "Alpha" for c in cs))
            by_name = {c.name: c for c in controls}
            self.assertIn("Beta", by_name)
            self.assertEqual(by_name["Gamma link"].role, "link")
            self.assertIn("Query", by_name)
            for c in controls:
                left, top, w, h = c.box
                self.assertTrue(left >= 0 and top >= 0 and left + w <= frame.width and top + h <= frame.height)
            box = by_name["Alpha"].box
            self.assertTrue(body.perform(Action("click", (box[0] + box[2] // 2, box[1] + box[3] // 2), frame.id, 1), lambda: True))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not title_seen(self.display, b"clicked alpha"):
                time.sleep(0.1)
            self.assertTrue(title_seen(self.display, b"clicked alpha"))
        finally:
            stop(browser)
        time.sleep(1)

        browser = self.open_page("#large")
        try:
            self.wait_for(reader, body, lambda cs: any(c.name.startswith("B1") for c in cs))
            started = time.monotonic()
            controls = body.controls(body.frame())
            self.assertLess(time.monotonic() - started, reader.limits.seconds + 2 * reader.limits.call_timeout + 1.5)
            self.assertFalse(reader.complete)
            self.assertLessEqual(len(controls), reader.limits.controls)
            self.assertEqual([c.number for c in controls], list(range(1, len(controls) + 1)))
        finally:
            stop(browser)


def _descends(pid, ancestor):
    """Whether `pid` is `ancestor` or one of its descendants."""
    for _ in range(64):
        if pid == ancestor:
            return True
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, TypeError, ValueError, IndexError):
            return False
        if pid <= 1:
            return False
    return False


class NativeDeskBusTests(unittest.TestCase):
    """The suite's desk: the agent and an application share one private bus with an a11y bus."""

    def test_agent_reads_the_desk_application_and_nothing_of_the_users_session(self):
        chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        desk_module = load_desk()
        absent = desk_module.missing() + [name for name in ("dbus-daemon",) if shutil.which(name) is None]
        if absent or desk_module.launcher() is None or not chrome:
            self.skipTest("needs Xvfb, openbox, xauth, dbus-daemon, at-spi-bus-launcher and Chrome; missing: "
                          + ", ".join(absent or ["at-spi-bus-launcher or Chrome"]))
        try:
            import dbus  # noqa: F401
        except ImportError:
            self.skipTest("python3-dbus is missing")
        from unittest import mock

        from suite import apps

        desk = desk_module.Desk().start()
        self.addCleanup(desk.stop)
        agent_env = desk.env()
        self.assertTrue(desk.bus)
        self.assertNotEqual(agent_env["DBUS_SESSION_BUS_ADDRESS"], os.environ.get("DBUS_SESSION_BUS_ADDRESS"))
        work = Path(tempfile.mkdtemp(prefix="body-desk-"))
        self.addCleanup(shutil.rmtree, work, True)
        (work / "home").mkdir()
        page = "data:text/html," + urllib.parse.quote(
            "<title>desk bus</title><button>Desk only</button><a href='#'>Desk link</a>")
        browser = apps.launch("chrome", chrome, page, work, agent_env)
        self.addCleanup(apps.close, browser)
        # The agent process: the desk's environment, its session bus found as the agent finds it.
        with mock.patch.dict(os.environ, agent_env, clear=True):
            body = x11.X11Body(desk.display, speed="fast")
            self.addCleanup(body.close)
            body.hints = cl.Reader()
            deadline, controls = time.monotonic() + 40, []
            while time.monotonic() < deadline:
                controls = body.controls(body.frame())
                if any(c.name == "Desk only" for c in controls):
                    break
                time.sleep(0.5)
            pids = {body.hints._connect().pid(app[0]) for app in body.hints._connect().children(cl.REGISTRY)}
        self.assertIn("Desk only", [c.name for c in controls], [(c.role, c.name) for c in controls][:20])
        # Every application on the agent's accessibility bus draws on this desk: the
        # browser, or a service the desk's private bus activated for it. None is on :0.
        self.assertTrue(pids)
        # Chrome overwrites its own /proc environ with its process title; it is known by descent.
        strays = [pid for pid in pids if not _descends(pid, browser.pid) and _display_of(pid) != desk.display]
        self.assertEqual(strays, [])


def _display_of(pid):
    """The DISPLAY a process of this user was started with."""
    try:
        environ = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except (OSError, TypeError):
        return None
    return next((v[8:].decode() for v in environ if v.startswith(b"DISPLAY=")), None)


def title_seen(display, needle):
    """Whether any window's _NET_WM_NAME contains `needle`, read straight from the server."""
    libs = x11._Libs.get()
    dpy = libs.open(display)
    try:
        todo = [libs.XRootWindow(dpy, libs.XDefaultScreen(dpy))]
        atom = libs.XInternAtom(dpy, b"_NET_WM_NAME", 0)
        for _ in range(2000):
            if not todo:
                break
            w = todo.pop()
            kind, fmt, n, after, data = c_ulong(), c_int(), c_ulong(), c_ulong(), c_void_p()
            if libs.XGetWindowProperty(dpy, w, atom, 0, 256, 0, 0, byref(kind), byref(fmt), byref(n), byref(after), byref(data)) == 0 and data.value:
                value = ctypes.string_at(data, n.value)
                libs.XFree(data)
                if needle in value:
                    return True
            r, p, children, count = x11.Window(), x11.Window(), POINTER(x11.Window)(), c_uint()
            if libs.XQueryTree(dpy, w, byref(r), byref(p), byref(children), byref(count)):
                todo.extend(children[i] for i in range(count.value))
                if children:
                    libs.XFree(children)
        return False
    finally:
        libs.XCloseDisplay(dpy)


if __name__ == "__main__":
    unittest.main()
