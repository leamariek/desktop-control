"""The X11 body: capture, pointer, keys and the physical-input watch. Seams: core/__init__.py.

Everything talks to the system X libraries through ctypes; nothing here imports Qt.
Input goes through XTEST, so every event we send arrives from the server's XTEST
slave devices. The watch listens to XInput2 raw events on a second connection and
treats an event from any other slave device as the user's own hand.

The pure parts (scaling, motion paths, timing, key names) need no display and are
tested without one. `X11Body` opens the display it is given and never assumes :0.
"""

from __future__ import annotations

import array
import ctypes
import math
import os
import random
import select
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from ctypes import (
    POINTER,
    Structure,
    byref,
    c_char_p,
    c_int,
    c_long,
    c_size_t,
    c_ubyte,
    c_uint,
    c_ulong,
    c_void_p,
)
from operator import itemgetter

from .model import Action, Alive, Control, Frame, Hints

# ---------------------------------------------------------------- pure parts

MAX_EDGE = 1568
MAX_PIXELS = 1_150_000
SPEEDS = ("deliberate", "balanced", "fast")
# Duration multiplier for pointer motion and typing per speed setting.
_PACE = {"deliberate": 1.6, "balanced": 1.0, "fast": 0.55}
_TYPE_BASE = {"deliberate": 0.11, "balanced": 0.055, "fast": 0.02}
MAX_TEXT = 2000
MAX_NOTCHES = 40
MAX_WAIT_MS = 2000
REBIND_REST = 0.5  # seconds a bound keycode rests before it is rebound


def fit(width: int, height: int, max_edge: int = MAX_EDGE, max_pixels: int = MAX_PIXELS) -> tuple[int, int, float]:
    """Image size for a screen and the scale that maps image pixels to screen pixels."""
    if width <= 0 or height <= 0:
        raise ValueError("empty screen")
    scale = max(1.0, width / max_edge, height / max_edge, math.sqrt(width * height / max_pixels))
    w = max(1, min(width, int(width / scale)))
    h = max(1, min(height, int(height / scale)))
    if scale == 1.0:
        return width, height, 1.0
    return w, h, scale


def to_screen(x: float, y: float, scale: float, image: tuple[int, int], screen: tuple[int, int]) -> tuple[int, int]:
    """Image pixel to screen pixel. Points outside the image are refused, never clamped."""
    iw, ih = image
    if not (0 <= x < iw and 0 <= y < ih):
        raise ValueError("point outside the frame")
    sw, sh = screen
    # The centre of the image pixel, so a scaled click lands inside what was seen.
    sx = int((x + 0.5) * scale)
    sy = int((y + 0.5) * scale)
    return min(max(sx, 0), sw - 1), min(max(sy, 0), sh - 1)


def _ease(t: float) -> float:
    """Minimum-jerk profile: the bell-shaped speed of a human reach."""
    return t * t * t * (10 + t * (-15 + 6 * t))


def motion_duration(distance: float, speed: str = "balanced") -> float:
    """Fitts-like movement time in seconds for a target about 24 pixels wide."""
    if distance < 1:
        return 0.0
    return _PACE[speed] * min(1.1, 0.07 + 0.1 * math.log2(distance / 24 + 1))


def motion_path(
    start: tuple[int, int],
    end: tuple[int, int],
    rng: random.Random,
    speed: str = "balanced",
    rate: float = 125.0,
    slower: float = 1.0,
) -> list[tuple[int, int, float]]:
    """Points `(x, y, delay before it)` of a visible, human-like reach from start to end.

    A gently bent cubic Bezier is walked with a minimum-jerk profile at about `rate`
    events per second. The last point is exactly `end`; the bend stays within
    12 percent of the distance (at most 72 pixels) of the straight line. Steps that
    round onto the start or the end point are dropped with their time, so the first
    event follows one step after the start.
    """
    if speed not in _PACE:
        raise ValueError("unknown speed")
    (x0, y0), (x1, y1) = start, end
    dx, dy = x1 - x0, y1 - y0
    distance = math.hypot(dx, dy)
    if distance < 1:
        return []
    duration = motion_duration(distance, speed) * slower
    steps = max(2, round(duration * rate))
    nx, ny = -dy / distance, dx / distance
    bend = rng.uniform(-0.12, 0.12) * min(distance, 600)
    c1 = (x0 + dx * 0.3 + nx * bend, y0 + dy * 0.3 + ny * bend)
    c2 = (x0 + dx * 0.75 + nx * bend * 0.5, y0 + dy * 0.75 + ny * bend * 0.5)
    tick = duration / steps
    out: list[tuple[int, int, float]] = []
    previous = (x0, y0)
    waited = 0.0
    for i in range(1, steps + 1):
        waited += tick
        if i == steps:
            point = (x1, y1)
        else:
            s = _ease(i / steps)
            u = 1 - s
            bx = u * u * u * x0 + 3 * u * u * s * c1[0] + 3 * u * s * s * c2[0] + s * s * s * x1
            by = u * u * u * y0 + 3 * u * u * s * c1[1] + 3 * u * s * s * c2[1] + s * s * s * y1
            point = (round(bx), round(by))
        if point == previous:
            if not out:
                waited = 0.0  # the slow start has not moved a pixel yet: nobody sees this time, so it is not waited
            continue
        out.append((point[0], point[1], waited))
        previous = point
        waited = 0.0
    return out


def typing_delays(text: str, rng: random.Random, speed: str = "balanced") -> list[float]:
    """Seconds to wait before each character: uneven, longer after a word or sentence."""
    base = _TYPE_BASE[speed]
    out = []
    for i, ch in enumerate(text):
        if i == 0:
            out.append(0.0)
            continue
        d = base * min(2.5, max(0.4, rng.lognormvariate(0, 0.35)))
        before = text[i - 1]
        if before in " \t":
            d *= 1.4
        elif before in ".,;:!?\n":
            d *= 2.0
        out.append(d)
    return out


def hold_time(rng: random.Random, speed: str = "balanced") -> float:
    """How long a key or button stays down."""
    return max(0.008, _TYPE_BASE[speed] * 0.7 * rng.uniform(0.7, 1.3))


# Keysym values from X11/keysymdef.h for names a model is likely to use.
KEYSYMS: dict[str, int] = {
    "backspace": 0xFF08, "tab": 0xFF09, "return": 0xFF0D, "enter": 0xFF0D,
    "escape": 0xFF1B, "esc": 0xFF1B, "delete": 0xFFFF, "del": 0xFFFF,
    "home": 0xFF50, "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54,
    "pageup": 0xFF55, "page_up": 0xFF55, "prior": 0xFF55, "pgup": 0xFF55,
    "pagedown": 0xFF56, "page_down": 0xFF56, "next": 0xFF56, "pgdn": 0xFF56,
    "end": 0xFF57, "insert": 0xFF63, "ins": 0xFF63, "menu": 0xFF67,
    "print": 0xFF61, "printscreen": 0xFF61, "pause": 0xFF13,
    "space": 0x20, "spacebar": 0x20, "minus": 0x2D, "plus": 0x2B, "equal": 0x3D,
    "comma": 0x2C, "period": 0x2E, "slash": 0x2F, "backslash": 0x5C,
    "shift": 0xFFE1, "shift_l": 0xFFE1, "shift_r": 0xFFE2,
    "ctrl": 0xFFE3, "control": 0xFFE3, "control_l": 0xFFE3, "ctrl_l": 0xFFE3,
    "control_r": 0xFFE4, "ctrl_r": 0xFFE4,
    "alt": 0xFFE9, "alt_l": 0xFFE9, "alt_r": 0xFFEA, "altgr": 0xFE03,
    "super": 0xFFEB, "super_l": 0xFFEB, "win": 0xFFEB, "meta": 0xFFEB, "cmd": 0xFFEB,
    "super_r": 0xFFEC, "capslock": 0xFFE5, "caps_lock": 0xFFE5,
    "kp_enter": 0xFF8D,
    "volumemute": 0x1008FF12, "volumedown": 0x1008FF11, "volumeup": 0x1008FF13,
    "mediaplay": 0x1008FF14, "mediastop": 0x1008FF15,
    "mediaprev": 0x1008FF16, "medianext": 0x1008FF17,
}
KEYSYMS.update({f"f{n}": 0xFFBE + n - 1 for n in range(1, 25)})
MODIFIERS = frozenset({0xFFE1, 0xFFE2, 0xFFE3, 0xFFE4, 0xFFE9, 0xFFEA, 0xFFEB, 0xFFEC, 0xFE03})
_CHAR_SYMS = {"\n": 0xFF0D, "\r": 0xFF0D, "\t": 0xFF09, "\b": 0xFF08}


def char_keysym(ch: str) -> int:
    """The keysym that produces one character (X11 Unicode keysym rule)."""
    if len(ch) != 1:
        raise ValueError("one character")
    if ch in _CHAR_SYMS:
        return _CHAR_SYMS[ch]
    cp = ord(ch)
    if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF:
        return cp
    if cp < 0x20 or 0x7F <= cp < 0xA0 or 0xD800 <= cp <= 0xDFFF:
        raise ValueError("control character")
    return 0x01000000 | cp


def keysym(name: str, lookup: Callable[[str], int] | None = None) -> int:
    """Keysym for a key name such as `enter`, `F5`, `a` or an X keysym name."""
    if not name:
        raise ValueError("empty key name")
    if len(name) == 1:
        return char_keysym(name)
    sym = KEYSYMS.get(name.lower())
    if sym is not None:
        return sym
    if lookup is not None:
        sym = lookup(name)
        if sym:
            return sym
    raise ValueError("unknown key name")


def parse_chord(chord: str, lookup: Callable[[str], int] | None = None) -> tuple[tuple[int, ...], int]:
    """`ctrl+shift+t` to modifier keysyms and the main keysym.

    Letters in a chord with modifiers are taken in lower case, so `ctrl+S` is ctrl+s;
    shift must be named. At most four modifiers and one non-modifier key.
    """
    parts = chord.split("+")
    if chord.endswith("++"):
        parts = chord[:-2].split("+") + ["+"]
    if not parts or any(p == "" for p in parts) or len(parts) > 5:
        raise ValueError("malformed chord")
    *mods, key = parts
    mod_syms = []
    for m in mods:
        sym = keysym(m, lookup)
        if sym not in MODIFIERS or sym in mod_syms:
            raise ValueError("not a modifier")
        mod_syms.append(sym)
    if mods and len(key) == 1 and key.isalpha():
        key = key.lower()
    main = keysym(key, lookup)
    if mods and main in MODIFIERS:
        raise ValueError("a chord ends in its key")
    return tuple(mod_syms), main


def scroll_buttons(dx: int, dy: int) -> list[int]:
    """Wheel button presses for notches: 4 up, 5 down, 6 left, 7 right."""
    if abs(dx) > MAX_NOTCHES or abs(dy) > MAX_NOTCHES:
        raise ValueError("scroll too far")
    vertical = [5 if dy > 0 else 4] * abs(dy)
    horizontal = [7 if dx > 0 else 6] * abs(dx)
    return vertical + horizontal


def channel_offsets(red_mask: int, green_mask: int, blue_mask: int, msb_first: bool) -> tuple[int, int, int]:
    """Byte offsets of red, green and blue inside one 32-bit pixel."""
    offsets = []
    for mask in (red_mask, green_mask, blue_mask):
        if mask not in (0xFF, 0xFF00, 0xFF0000, 0xFF000000):
            raise ValueError("unsupported pixel layout")
        shift = (mask.bit_length() - 8) // 8
        offsets.append(3 - shift if msb_first else shift)
    return offsets[0], offsets[1], offsets[2]


def to_rgb(pixels: bytes, width: int, height: int, stride: int, offsets: tuple[int, int, int]) -> bytes:
    """Packed RGB from 32-bit pixels, using slice copies only."""
    if stride != width * 4:
        pixels = b"".join(pixels[r * stride : r * stride + width * 4] for r in range(height))
    else:
        pixels = pixels[: width * height * 4]
    out = bytearray(width * height * 3)
    r, g, b = offsets
    out[0::3] = pixels[r::4]
    out[1::3] = pixels[g::4]
    out[2::3] = pixels[b::4]
    return bytes(out)


def scale_nearest(pixels: bytes, width: int, height: int, stride: int, out_w: int, out_h: int) -> bytes:
    """Nearest-neighbour resize of 32-bit pixels; the fallback when XRender is absent."""
    cols = [min(width - 1, int((i + 0.5) * width / out_w)) for i in range(out_w)]
    pick = itemgetter(*cols) if out_w > 1 else (lambda row: (row[cols[0]],))
    view = memoryview(pixels)
    out = array.array("I")
    for j in range(out_h):
        src = min(height - 1, int((j + 0.5) * height / out_h))
        out.extend(pick(view[src * stride : src * stride + width * 4].cast("I")))
    return out.tobytes()


def box_kernel(scale: float) -> list[float]:
    """XRender convolution parameters: a box filter as wide as one image pixel."""
    n = max(2, math.ceil(scale - 1e-9))
    return [float(n), float(n)] + [1.0 / (n * n)] * (n * n)


def is_ours(sourceid: int, ours: frozenset[int]) -> bool:
    """Whether a raw input event came from our XTEST devices."""
    return sourceid in ours


# ---------------------------------------------------------------- native binding

Display_p = c_void_p
Window = c_ulong
KeySym = c_ulong


class XImage(Structure):
    _fields_ = [
        ("width", c_int), ("height", c_int), ("xoffset", c_int), ("format", c_int),
        ("data", c_void_p), ("byte_order", c_int), ("bitmap_unit", c_int),
        ("bitmap_bit_order", c_int), ("bitmap_pad", c_int), ("depth", c_int),
        ("bytes_per_line", c_int), ("bits_per_pixel", c_int),
        ("red_mask", c_ulong), ("green_mask", c_ulong), ("blue_mask", c_ulong),
        ("obdata", c_void_p), ("funcs", c_void_p * 6),
    ]


class XShmSegmentInfo(Structure):
    _fields_ = [("shmseg", c_ulong), ("shmid", c_int), ("shmaddr", c_void_p), ("readOnly", c_int)]


class XErrorEvent(Structure):
    _fields_ = [
        ("type", c_int), ("display", c_void_p), ("resourceid", c_ulong), ("serial", c_ulong),
        ("error_code", c_ubyte), ("request_code", c_ubyte), ("minor_code", c_ubyte),
    ]


class XEvent(Structure):
    _fields_ = [("type", c_int), ("pad", c_long * 24)]


class XGenericEventCookie(Structure):
    _fields_ = [
        ("type", c_int), ("serial", c_ulong), ("send_event", c_int), ("display", c_void_p),
        ("extension", c_int), ("evtype", c_int), ("cookie", c_uint), ("data", c_void_p),
    ]


class XIRawEvent(Structure):
    _fields_ = [
        ("type", c_int), ("serial", c_ulong), ("send_event", c_int), ("display", c_void_p),
        ("extension", c_int), ("evtype", c_int), ("time", c_ulong), ("deviceid", c_int),
        ("sourceid", c_int), ("detail", c_int), ("flags", c_int),
    ]


class XIEventMask(Structure):
    _fields_ = [("deviceid", c_int), ("mask_len", c_int), ("mask", POINTER(c_ubyte))]


class XIDeviceInfo(Structure):
    _fields_ = [
        ("deviceid", c_int), ("name", c_char_p), ("use", c_int), ("attachment", c_int),
        ("enabled", c_int), ("num_classes", c_int), ("classes", c_void_p),
    ]


class XRenderPictureAttributes(Structure):
    _fields_ = [
        ("repeat", c_int), ("alpha_map", c_ulong), ("alpha_x_origin", c_int),
        ("alpha_y_origin", c_int), ("clip_x_origin", c_int), ("clip_y_origin", c_int),
        ("clip_mask", c_ulong), ("graphics_exposures", c_int), ("subwindow_mode", c_int),
        ("poly_edge", c_int), ("poly_mode", c_int), ("dither", c_ulong), ("component_alpha", c_int),
    ]


class XTransform(Structure):
    _fields_ = [("matrix", (c_int * 3) * 3)]


ZPixmap = 2
IncludeInferiors = 1
CPSubwindowMode = 1 << 8
PictOpSrc = 1
PictStandardRGB24 = 1
GenericEvent = 35
LockMask = 1 << 1
XI_RawKeyPress, XI_RawKeyRelease, XI_RawButtonPress, XI_RawButtonRelease, XI_RawMotion = 13, 14, 15, 16, 17
XI_HierarchyChanged = 11
XIAllDevices, XIAllMasterDevices = 0, 1
XISlavePointer, XISlaveKeyboard, XIFloatingSlave = 3, 4, 5
IPC_PRIVATE, IPC_CREAT, IPC_RMID = 0, 0o1000, 0

_ERROR_HANDLER = ctypes.CFUNCTYPE(c_int, c_void_p, POINTER(XErrorEvent))
_EXIT_HANDLER = ctypes.CFUNCTYPE(None, c_void_p, c_void_p)


class XError(RuntimeError):
    """The X server refused a request, or the connection is gone."""


def _bind(lib, name, restype, *argtypes):
    fn = getattr(lib, name)
    fn.restype = restype
    fn.argtypes = list(argtypes)
    return fn


class _Libs:
    """The system X libraries, loaded once. Optional ones are None when absent."""

    _instance: "_Libs | None" = None
    _guard = threading.Lock()

    @classmethod
    def get(cls) -> "_Libs":
        with cls._guard:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        x = ctypes.CDLL("libX11.so.6")
        self.x = x
        _bind(x, "XInitThreads", c_int)()
        self.XOpenDisplay = _bind(x, "XOpenDisplay", c_void_p, c_char_p)
        self.XCloseDisplay = _bind(x, "XCloseDisplay", c_int, c_void_p)
        self.XDefaultScreen = _bind(x, "XDefaultScreen", c_int, c_void_p)
        self.XRootWindow = _bind(x, "XRootWindow", Window, c_void_p, c_int)
        self.XDefaultVisual = _bind(x, "XDefaultVisual", c_void_p, c_void_p, c_int)
        self.XDefaultDepth = _bind(x, "XDefaultDepth", c_int, c_void_p, c_int)
        self.XFlush = _bind(x, "XFlush", c_int, c_void_p)
        self.XSync = _bind(x, "XSync", c_int, c_void_p, c_int)
        self.XFree = _bind(x, "XFree", c_int, c_void_p)
        self.XConnectionNumber = _bind(x, "XConnectionNumber", c_int, c_void_p)
        self.XPending = _bind(x, "XPending", c_int, c_void_p)
        self.XNextEvent = _bind(x, "XNextEvent", c_int, c_void_p, POINTER(XEvent))
        self.XGetEventData = _bind(x, "XGetEventData", c_int, c_void_p, POINTER(XGenericEventCookie))
        self.XFreeEventData = _bind(x, "XFreeEventData", None, c_void_p, POINTER(XGenericEventCookie))
        self.XQueryExtension = _bind(
            x, "XQueryExtension", c_int, c_void_p, c_char_p, POINTER(c_int), POINTER(c_int), POINTER(c_int)
        )
        self.XGetGeometry = _bind(
            x, "XGetGeometry", c_int, c_void_p, c_ulong, POINTER(Window), POINTER(c_int), POINTER(c_int),
            POINTER(c_uint), POINTER(c_uint), POINTER(c_uint), POINTER(c_uint),
        )
        self.XQueryPointer = _bind(
            x, "XQueryPointer", c_int, c_void_p, Window, POINTER(Window), POINTER(Window),
            POINTER(c_int), POINTER(c_int), POINTER(c_int), POINTER(c_int), POINTER(c_uint),
        )
        self.XQueryTree = _bind(
            x, "XQueryTree", c_int, c_void_p, Window, POINTER(Window), POINTER(Window),
            POINTER(POINTER(Window)), POINTER(c_uint),
        )
        self.XGetInputFocus = _bind(x, "XGetInputFocus", c_int, c_void_p, POINTER(Window), POINTER(c_int))
        self.XInternAtom = _bind(x, "XInternAtom", c_ulong, c_void_p, c_char_p, c_int)
        self.XGetWindowProperty = _bind(
            x, "XGetWindowProperty", c_int, c_void_p, Window, c_ulong, c_long, c_long, c_int, c_ulong,
            POINTER(c_ulong), POINTER(c_int), POINTER(c_ulong), POINTER(c_ulong), POINTER(c_void_p),
        )
        self.XGetImage = _bind(
            x, "XGetImage", POINTER(XImage), c_void_p, c_ulong, c_int, c_int, c_uint, c_uint, c_ulong, c_int
        )
        self.XDestroyImage = _bind(x, "XDestroyImage", c_int, POINTER(XImage))
        self.XCreatePixmap = _bind(x, "XCreatePixmap", c_ulong, c_void_p, c_ulong, c_uint, c_uint, c_uint)
        self.XFreePixmap = _bind(x, "XFreePixmap", c_int, c_void_p, c_ulong)
        self.XDisplayKeycodes = _bind(x, "XDisplayKeycodes", c_int, c_void_p, POINTER(c_int), POINTER(c_int))
        self.XGetKeyboardMapping = _bind(
            x, "XGetKeyboardMapping", POINTER(KeySym), c_void_p, c_ubyte, c_int, POINTER(c_int)
        )
        self.XChangeKeyboardMapping = _bind(
            x, "XChangeKeyboardMapping", c_int, c_void_p, c_int, c_int, POINTER(KeySym), c_int
        )
        self.XStringToKeysym = _bind(x, "XStringToKeysym", KeySym, c_char_p)
        self.XSetErrorHandler = _bind(x, "XSetErrorHandler", c_void_p, _ERROR_HANDLER)
        self.XSetIOErrorExitHandler = (
            _bind(x, "XSetIOErrorExitHandler", None, c_void_p, _EXIT_HANDLER, c_void_p)
            if hasattr(x, "XSetIOErrorExitHandler")
            else None
        )

        t = ctypes.CDLL("libXtst.so.6")
        self.XTestQueryExtension = _bind(
            t, "XTestQueryExtension", c_int, c_void_p, POINTER(c_int), POINTER(c_int), POINTER(c_int), POINTER(c_int)
        )
        self.XTestFakeMotionEvent = _bind(t, "XTestFakeMotionEvent", c_int, c_void_p, c_int, c_int, c_int, c_ulong)
        self.XTestFakeButtonEvent = _bind(t, "XTestFakeButtonEvent", c_int, c_void_p, c_uint, c_int, c_ulong)
        self.XTestFakeKeyEvent = _bind(t, "XTestFakeKeyEvent", c_int, c_void_p, c_uint, c_int, c_ulong)

        i = ctypes.CDLL("libXi.so.6")
        self.XIQueryVersion = _bind(i, "XIQueryVersion", c_int, c_void_p, POINTER(c_int), POINTER(c_int))
        self.XISelectEvents = _bind(i, "XISelectEvents", c_int, c_void_p, Window, POINTER(XIEventMask), c_int)
        self.XIQueryDevice = _bind(i, "XIQueryDevice", POINTER(XIDeviceInfo), c_void_p, c_int, POINTER(c_int))
        self.XIFreeDeviceInfo = _bind(i, "XIFreeDeviceInfo", None, POINTER(XIDeviceInfo))

        self.render = self._optional("libXrender.so.1")
        if self.render:
            r = self.render
            self.XRenderQueryExtension = _bind(r, "XRenderQueryExtension", c_int, c_void_p, POINTER(c_int), POINTER(c_int))
            self.XRenderFindVisualFormat = _bind(r, "XRenderFindVisualFormat", c_void_p, c_void_p, c_void_p)
            self.XRenderFindStandardFormat = _bind(r, "XRenderFindStandardFormat", c_void_p, c_void_p, c_int)
            self.XRenderCreatePicture = _bind(
                r, "XRenderCreatePicture", c_ulong, c_void_p, c_ulong, c_void_p, c_ulong,
                POINTER(XRenderPictureAttributes),
            )
            self.XRenderFreePicture = _bind(r, "XRenderFreePicture", None, c_void_p, c_ulong)
            self.XRenderSetPictureTransform = _bind(
                r, "XRenderSetPictureTransform", None, c_void_p, c_ulong, POINTER(XTransform)
            )
            self.XRenderSetPictureFilter = _bind(
                r, "XRenderSetPictureFilter", None, c_void_p, c_ulong, c_char_p, POINTER(c_int), c_int
            )
            self.XRenderComposite = _bind(
                r, "XRenderComposite", None, c_void_p, c_int, c_ulong, c_ulong, c_ulong,
                c_int, c_int, c_int, c_int, c_int, c_int, c_uint, c_uint,
            )

        self.ext = self._optional("libXext.so.6")
        self.libc = ctypes.CDLL(None, use_errno=True)
        if self.ext:
            e = self.ext
            self.XShmQueryExtension = _bind(e, "XShmQueryExtension", c_int, c_void_p)
            self.XShmCreateImage = _bind(
                e, "XShmCreateImage", POINTER(XImage), c_void_p, c_void_p, c_uint, c_int, c_void_p,
                POINTER(XShmSegmentInfo), c_uint, c_uint,
            )
            self.XShmAttach = _bind(e, "XShmAttach", c_int, c_void_p, POINTER(XShmSegmentInfo))
            self.XShmDetach = _bind(e, "XShmDetach", c_int, c_void_p, POINTER(XShmSegmentInfo))
            self.XShmGetImage = _bind(e, "XShmGetImage", c_int, c_void_p, c_ulong, POINTER(XImage), c_int, c_int, c_ulong)
            self.shmget = _bind(self.libc, "shmget", c_int, c_int, c_size_t, c_int)
            self.shmat = _bind(self.libc, "shmat", c_void_p, c_int, c_void_p, c_int)
            self.shmdt = _bind(self.libc, "shmdt", c_int, c_void_p)
            self.shmctl = _bind(self.libc, "shmctl", c_int, c_int, c_int, c_void_p)

        self.pixbuf = self._optional("libgdk_pixbuf-2.0.so.0")
        if self.pixbuf:
            p = self.pixbuf
            glib = ctypes.CDLL("libglib-2.0.so.0")
            gobject = ctypes.CDLL("libgobject-2.0.so.0")
            self.gdk_pixbuf_new_from_data = _bind(
                p, "gdk_pixbuf_new_from_data", c_void_p, c_void_p, c_int, c_int, c_int, c_int, c_int, c_int,
                c_void_p, c_void_p,
            )
            self.gdk_pixbuf_save_to_bufferv = _bind(
                p, "gdk_pixbuf_save_to_bufferv", c_int, c_void_p, POINTER(c_void_p), POINTER(c_size_t),
                c_char_p, POINTER(c_char_p), POINTER(c_char_p), POINTER(c_void_p),
            )
            self.g_object_unref = _bind(gobject, "g_object_unref", None, c_void_p)
            self.g_free = _bind(glib, "g_free", None, c_void_p)
            self.g_error_free = _bind(glib, "g_error_free", None, c_void_p)

        # Xlib's default handlers end the process. Ours record and return.
        self.errors: dict[int, int] = {}
        self.lost: set[int] = set()

        def on_error(display, event):
            self.errors[display or 0] = event.contents.error_code
            return 0

        def on_exit(display, _data):
            self.lost.add(display or 0)

        self._on_error = _ERROR_HANDLER(on_error)
        self._on_exit = _EXIT_HANDLER(on_exit)
        self.XSetErrorHandler(self._on_error)

    @staticmethod
    def _optional(name):
        try:
            return ctypes.CDLL(name)
        except OSError:
            return None

    def open(self, name: str | None) -> int:
        dpy = self.XOpenDisplay(name.encode() if name else None)
        if not dpy:
            raise XError("cannot open the X display")
        if self.XSetIOErrorExitHandler is not None:
            self.XSetIOErrorExitHandler(dpy, self._on_exit, None)
        return dpy


def encode_jpeg(rgb: bytes, width: int, height: int, quality: int = 80) -> bytes:
    """JPEG from packed RGB through the system gdk-pixbuf (libjpeg with real error handling)."""
    libs = _Libs.get()
    if not libs.pixbuf:
        raise XError("gdk-pixbuf is required to encode frames")
    data = ctypes.create_string_buffer(rgb, len(rgb))
    pixbuf = libs.gdk_pixbuf_new_from_data(data, 0, 0, 8, width, height, width * 3, None, None)
    if not pixbuf:
        raise XError("gdk-pixbuf refused the frame")
    try:
        out = c_void_p()
        size = c_size_t()
        error = c_void_p()
        keys = (c_char_p * 2)(b"quality", None)
        values = (c_char_p * 2)(str(int(quality)).encode(), None)
        if not libs.gdk_pixbuf_save_to_bufferv(pixbuf, byref(out), byref(size), b"jpeg", keys, values, byref(error)):
            if error:
                libs.g_error_free(error)
            raise XError("JPEG encoding failed")
        try:
            return ctypes.string_at(out, size.value)
        finally:
            libs.g_free(out)
    finally:
        libs.g_object_unref(pixbuf)


# ---------------------------------------------------------------- capture


class _Capture:
    """Root window to scaled 32-bit pixels: XRender scales in the server, XShm reads it."""

    def __init__(self, libs: _Libs, dpy: int, screen: int, root: int):
        self.libs, self.dpy, self.screen, self.root = libs, dpy, screen, root
        self.size: tuple[int, int, int, int] | None = None  # screen w, h, image w, h
        self.src = self.dst = self.pixmap = 0
        self.shm: XShmSegmentInfo | None = None
        self.image = None
        self.render = bool(libs.render) and libs.XRenderQueryExtension(dpy, byref(c_int()), byref(c_int()))
        self.use_shm = bool(libs.ext) and bool(libs.XShmQueryExtension(dpy))

    def close(self) -> None:
        libs, dpy = self.libs, self.dpy
        if self.src:
            libs.XRenderFreePicture(dpy, self.src)
        if self.dst:
            libs.XRenderFreePicture(dpy, self.dst)
        if self.pixmap:
            libs.XFreePixmap(dpy, self.pixmap)
        self.src = self.dst = self.pixmap = 0
        self._free_shm()
        self.size = None

    def _free_shm(self) -> None:
        if self.shm is not None:
            libs = self.libs
            libs.XShmDetach(self.dpy, byref(self.shm))
            libs.XSync(self.dpy, 0)
            libs.shmdt(c_void_p(self.shm.shmaddr))
            self.image.contents.data = None
            libs.XDestroyImage(self.image)
            self.shm = self.image = None

    def _prepare(self, sw: int, sh: int, iw: int, ih: int, scale: float) -> None:
        if self.size == (sw, sh, iw, ih):
            return
        self.close()
        libs, dpy = self.libs, self.dpy
        visual = libs.XDefaultVisual(dpy, self.screen)
        depth = libs.XDefaultDepth(dpy, self.screen)
        if self.render and scale != 1.0:
            fmt = libs.XRenderFindVisualFormat(dpy, visual)
            rgb24 = libs.XRenderFindStandardFormat(dpy, PictStandardRGB24)
            attrs = XRenderPictureAttributes(subwindow_mode=IncludeInferiors)
            self.src = libs.XRenderCreatePicture(dpy, self.root, fmt, CPSubwindowMode, byref(attrs))
            self.pixmap = libs.XCreatePixmap(dpy, self.root, iw, ih, 24)
            self.dst = libs.XRenderCreatePicture(dpy, self.pixmap, rgb24, 0, None)
            s = int(round(scale * 65536))
            t = XTransform()
            t.matrix[0][0], t.matrix[1][1], t.matrix[2][2] = s, s, 65536
            libs.XRenderSetPictureTransform(dpy, self.src, byref(t))
            params = [int(round(v * 65536)) for v in box_kernel(scale)]
            libs.XRenderSetPictureFilter(dpy, self.src, b"convolution", (c_int * len(params))(*params), len(params))
            depth = 24
        if self.use_shm:
            w, h = (iw, ih) if self.dst else (sw, sh)
            info = XShmSegmentInfo()
            image = libs.XShmCreateImage(dpy, visual, depth, ZPixmap, None, byref(info), w, h)
            if image:
                size = image.contents.bytes_per_line * image.contents.height
                info.shmid = libs.shmget(IPC_PRIVATE, size, IPC_CREAT | 0o600)
                addr = libs.shmat(info.shmid, None, 0) if info.shmid >= 0 else None
                ok = addr not in (None, ctypes.c_void_p(-1).value)
                if ok:
                    info.shmaddr = addr
                    image.contents.data = addr
                    info.readOnly = 0
                    libs.errors.pop(dpy, None)
                    ok = bool(libs.XShmAttach(dpy, byref(info)))
                    libs.XSync(dpy, 0)
                    ok = ok and dpy not in libs.errors
                if info.shmid >= 0:
                    # Marked for removal now; the kernel frees it after the last detach.
                    libs.shmctl(info.shmid, IPC_RMID, None)
                if ok:
                    self.shm, self.image = info, image
                else:
                    if addr not in (None, ctypes.c_void_p(-1).value):
                        libs.shmdt(c_void_p(addr))
                    image.contents.data = None
                    libs.XDestroyImage(image)
                    self.use_shm = False
            else:
                self.use_shm = False
        self.size = (sw, sh, iw, ih)

    def grab(self, sw: int, sh: int, iw: int, ih: int, scale: float) -> bytes:
        """Packed RGB of the whole screen at image size."""
        self._prepare(sw, sh, iw, ih, scale)
        libs, dpy = self.libs, self.dpy
        libs.errors.pop(dpy, None)
        if self.dst:
            libs.XRenderComposite(dpy, PictOpSrc, self.src, 0, self.dst, 0, 0, 0, 0, 0, 0, iw, ih)
            drawable, w, h = self.pixmap, iw, ih
        else:
            drawable, w, h = self.root, sw, sh
        if self.shm is not None:
            if not libs.XShmGetImage(dpy, drawable, self.image, 0, 0, 0xFFFFFFFF):
                raise XError("screen capture failed")
            image = self.image.contents
            pixels = ctypes.string_at(image.data, image.bytes_per_line * h)
            layout = image
        else:
            ptr = libs.XGetImage(dpy, drawable, 0, 0, w, h, 0xFFFFFFFF, ZPixmap)
            if not ptr:
                raise XError("screen capture failed")
            try:
                layout = ptr.contents
                pixels = ctypes.string_at(layout.data, layout.bytes_per_line * h)
                layout = _Layout(layout)
            finally:
                libs.XDestroyImage(ptr)
        if layout.bits_per_pixel != 32:
            raise XError("only 24 and 32 bit displays are supported")
        stride = layout.bytes_per_line
        offsets = channel_offsets(layout.red_mask or 0xFF0000, layout.green_mask or 0xFF00,
                                  layout.blue_mask or 0xFF, layout.byte_order == 1)
        if (w, h) != (iw, ih):
            pixels = scale_nearest(pixels, w, h, stride, iw, ih)
            stride = iw * 4
        return to_rgb(pixels, iw, ih, stride, offsets)


class _Layout:
    def __init__(self, image: XImage):
        self.bits_per_pixel = image.bits_per_pixel
        self.bytes_per_line = image.bytes_per_line
        self.red_mask, self.green_mask, self.blue_mask = image.red_mask, image.green_mask, image.blue_mask
        self.byte_order = image.byte_order


# ---------------------------------------------------------------- the watch


class _Watch(threading.Thread):
    """XInput2 raw events on their own connection. Calls back for the user's input only."""

    def __init__(self, libs: _Libs, display: str | None, notify: Callable[[], None], throttle: float = 0.05):
        super().__init__(name="x11-physical-input", daemon=True)
        self.libs = libs
        self.notify = notify
        self.throttle = throttle
        self.dpy = libs.open(display)
        self.ours: frozenset[int] = frozenset()
        self.known: frozenset[int] = frozenset()
        self.last = 0.0
        self.ready = threading.Event()
        self.r, self.w = os.pipe()
        opcode, first_event, first_error = c_int(), c_int(), c_int()
        if not libs.XQueryExtension(self.dpy, b"XInputExtension", byref(opcode), byref(first_event), byref(first_error)):
            libs.XCloseDisplay(self.dpy)
            raise XError("XInput2 is missing")
        major, minor = c_int(2), c_int(2)
        if libs.XIQueryVersion(self.dpy, byref(major), byref(minor)) != 0:
            libs.XCloseDisplay(self.dpy)
            raise XError("XInput 2.2 is missing")
        self.opcode = opcode.value
        root = libs.XRootWindow(self.dpy, libs.XDefaultScreen(self.dpy))
        raw = bytearray(4)
        for bit in (XI_RawKeyPress, XI_RawKeyRelease, XI_RawButtonPress, XI_RawButtonRelease, XI_RawMotion):
            raw[bit >> 3] |= 1 << (bit & 7)
        hierarchy = bytearray(4)
        hierarchy[XI_HierarchyChanged >> 3] |= 1 << (XI_HierarchyChanged & 7)
        self._masks = [(c_ubyte * 4).from_buffer_copy(raw), (c_ubyte * 4).from_buffer_copy(hierarchy)]
        masks = (XIEventMask * 2)(
            XIEventMask(XIAllMasterDevices, 4, ctypes.cast(self._masks[0], POINTER(c_ubyte))),
            XIEventMask(XIAllDevices, 4, ctypes.cast(self._masks[1], POINTER(c_ubyte))),
        )
        libs.XISelectEvents(self.dpy, root, masks, 2)
        self._devices()
        libs.XSync(self.dpy, 0)

    def _devices(self) -> None:
        libs = self.libs
        n = c_int()
        info = libs.XIQueryDevice(self.dpy, XIAllDevices, byref(n))
        ours, known = set(), set()
        try:
            for i in range(n.value):
                d = info[i]
                known.add(d.deviceid)
                if d.use in (XISlavePointer, XISlaveKeyboard, XIFloatingSlave) and b"XTEST" in (d.name or b""):
                    ours.add(d.deviceid)
        finally:
            if info:
                libs.XIFreeDeviceInfo(info)
        self.ours, self.known = frozenset(ours), frozenset(known)

    def stop(self) -> None:
        try:
            os.write(self.w, b"x")
        except OSError:
            pass

    def run(self) -> None:
        libs, dpy = self.libs, self.dpy
        fd = libs.XConnectionNumber(dpy)
        event = XEvent()
        self.ready.set()
        try:
            while dpy not in libs.lost:
                while libs.XPending(dpy):
                    libs.XNextEvent(dpy, byref(event))
                    if event.type == GenericEvent:
                        self._generic(event)
                readable, _, _ = select.select([fd, self.r], [], [], 1.0)
                if self.r in readable:
                    return
        finally:
            if dpy not in libs.lost:
                libs.XCloseDisplay(dpy)
            os.close(self.r)
            os.close(self.w)

    def _generic(self, event: XEvent) -> None:
        libs = self.libs
        cookie = ctypes.cast(byref(event), POINTER(XGenericEventCookie)).contents
        if cookie.extension != self.opcode or not libs.XGetEventData(self.dpy, byref(cookie)):
            return
        try:
            if cookie.evtype == XI_HierarchyChanged:
                self._devices()
                return
            raw = ctypes.cast(cookie.data, POINTER(XIRawEvent)).contents
            source = raw.sourceid
        finally:
            libs.XFreeEventData(self.dpy, byref(cookie))
        if source not in self.known:
            self._devices()
        if is_ours(source, self.ours):
            return
        now = time.monotonic()
        if now - self.last >= self.throttle:
            self.last = now
            self.notify()


# ---------------------------------------------------------------- the body


class _Stopped(Exception):
    pass


class X11Body:
    """`Body` for an X11 display: frames, controls as hints, XTEST input, the watch.

    `perform` checks `alive()` immediately before every input event, under the same
    lock that `release_all` takes, so once the engine has made `alive()` false and
    called `release_all`, no event but a release can follow.
    """

    def __init__(
        self,
        display: str | None = None,
        speed: str = "balanced",
        max_edge: int = MAX_EDGE,
        max_pixels: int = MAX_PIXELS,
        quality: int = 80,
        seed: int | None = None,
        controls: Callable[[Frame], Sequence[Control]] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if speed not in _PACE:
            raise ValueError("unknown speed")
        self.libs = _Libs.get()
        self.display = display if display is not None else os.environ.get("DISPLAY", "")
        self.speed = speed
        self.max_edge, self.max_pixels, self.quality = max_edge, max_pixels, quality
        self.rng = random.Random(seed)
        self._sleep = sleep
        self._reader = controls
        self.hints = None  # a controls_linux.Reader, made on first use
        self._lock = threading.RLock()
        self.dpy = self.libs.open(self.display)
        libs = self.libs
        if not libs.XTestQueryExtension(self.dpy, byref(c_int()), byref(c_int()), byref(c_int()), byref(c_int())):
            libs.XCloseDisplay(self.dpy)
            raise XError("XTEST is missing")
        self.screen = libs.XDefaultScreen(self.dpy)
        self.root = libs.XRootWindow(self.dpy, self.screen)
        self._capture = _Capture(libs, self.dpy, self.screen, self.root)
        self._frames: OrderedDict[int, tuple[float, int, int]] = OrderedDict()
        self._next_id = 1
        self._held_keys: list[int] = []
        self._held_buttons: list[int] = []
        self._remapped: dict[int, float] = {}  # bound spare keycode -> last use
        self._spare: list[int] = []
        self._callbacks: list[Callable[[], None]] = []
        self._watch: _Watch | None = None
        self._closed = False
        min_kc, max_kc = c_int(), c_int()
        libs.XDisplayKeycodes(self.dpy, byref(min_kc), byref(max_kc))
        self._kc_range = (min_kc.value, max_kc.value)
        self._active_atom = libs.XInternAtom(self.dpy, b"_NET_ACTIVE_WINDOW", 0)
        self._pid_atom = libs.XInternAtom(self.dpy, b"_NET_WM_PID", 0)

    # -- lifecycle

    def close(self) -> None:
        if self._closed:
            return
        try:
            self.release_all()
        finally:
            with self._lock:
                self._closed = True
                if self._watch is not None:
                    self._watch.stop()
                    self._watch.join(2)
                if not self._lost():
                    self._capture.close()
                    self.libs.XCloseDisplay(self.dpy)
            hints, self.hints = self.hints, None
            getattr(hints, "close", lambda: None)()  # its connections and threads

    def __enter__(self) -> "X11Body":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _lost(self) -> bool:
        return self.dpy in self.libs.lost

    def _check(self) -> None:
        if self._closed or self._lost():
            raise XError("the X display is gone")

    # -- seeing

    def screen_size(self) -> tuple[int, int]:
        with self._lock:
            self._check()
            root, x, y, w, h, border, depth = Window(), c_int(), c_int(), c_uint(), c_uint(), c_uint(), c_uint()
            if not self.libs.XGetGeometry(self.dpy, self.root, byref(root), byref(x), byref(y),
                                          byref(w), byref(h), byref(border), byref(depth)):
                raise XError("no screen geometry")
            return w.value, h.value

    def capture(self) -> tuple[bytes, int, int, float, int]:
        """Raw RGB of the screen at image size: (rgb, width, height, scale, window)."""
        with self._lock:
            self._check()
            sw, sh = self.screen_size()
            iw, ih, scale = fit(sw, sh, self.max_edge, self.max_pixels)
            rgb = self._capture.grab(sw, sh, iw, ih, scale)
            window = self.active_window()
            return rgb, iw, ih, scale, window

    def _encode(self, rgb: bytes, width: int, height: int) -> bytes:
        return encode_jpeg(rgb, width, height, self.quality)

    def frame(self) -> Frame:
        rgb, iw, ih, scale, window = self.capture()
        jpeg = self._encode(rgb, iw, ih)
        with self._lock:
            fid = self._next_id
            self._next_id += 1
            self._frames[fid] = (scale, iw, ih)
            while len(self._frames) > 32:
                self._frames.popitem(last=False)
        return Frame(fid, iw, ih, jpeg, scale, time.monotonic(), f"x11:{window:x}")

    def controls(self, frame: Frame) -> Hints:
        """Numbered hints for `frame`. `self.hints` reads them unless a reader was given.

        An empty reading is never complete: a window without one control is a toolkit
        that does not report them, not a window without anything to press.
        """
        try:
            if self._reader is not None:
                found = self._reader(frame)
                return found if isinstance(found, Hints) else Hints(found)
            if self.hints is None:
                from . import controls_linux

                self.hints = controls_linux.Reader()
            active = self.active_info()
            found = self.hints.controls(frame, active=active)
            box = None
            if active[1] is not None:
                x, y, w, h = active[1]
                left, top = round(x / frame.scale), round(y / frame.scale)
                box = (left, top, round((x + w) / frame.scale) - left, round((y + h) / frame.scale) - top)
            return Hints(found, complete=self.hints.complete and bool(found), active=box)
        except Exception:
            # Hints are optional; pixels remain the primary channel.
            return Hints()

    def probe(self, frame: Frame, x: int, y: int) -> Control | None:
        """What the application reports at an image point, or None when it cannot say."""
        hints = self.hints
        return hints.probe(frame, x, y, active=self.active_info()) if hasattr(hints, "probe") else None

    def focus(self, frame: Frame) -> Control | None:
        """The element with keyboard focus, or None when the application cannot say."""
        hints = self.hints
        return hints.focus(frame, active=self.active_info()) if hasattr(hints, "focus") else None

    def active_info(self) -> tuple[int | None, tuple[int, int, int, int] | None]:
        """Process id (`_NET_WM_PID`) and screen box of the focused top-level window."""
        with self._lock:
            client = self._focused_client()
            if not client:
                return None, None
            top = self._toplevel(client)
            pid = self._cardinal(client, self._pid_atom) or (self._cardinal(top, self._pid_atom) if top else None)
            box = None
            if top:
                root, x, y, w, h, bw, depth = Window(), c_int(), c_int(), c_uint(), c_uint(), c_uint(), c_uint()
                if self.libs.XGetGeometry(self.dpy, top, byref(root), byref(x), byref(y), byref(w), byref(h),
                                          byref(bw), byref(depth)):
                    box = (x.value, y.value, w.value, h.value)
            return pid, box

    def _cardinal(self, window: int, atom: int) -> int | None:
        libs, dpy = self.libs, self.dpy
        kind, fmt, n, after, data = c_ulong(), c_int(), c_ulong(), c_ulong(), c_void_p()
        value = None
        if libs.XGetWindowProperty(dpy, window, atom, 0, 1, 0, 6,  # XA_CARDINAL
                                   byref(kind), byref(fmt), byref(n), byref(after), byref(data)) == 0 and data.value:
            if n.value == 1 and fmt.value == 32:
                value = int(ctypes.cast(data, POINTER(c_ulong))[0])
            libs.XFree(data)
        return value

    def active_window(self) -> int:
        """The top-level window (direct child of the root) that has the focus, or 0."""
        with self._lock:
            window = self._focused_client()
            return self._toplevel(window) if window else 0

    def _focused_client(self) -> int:
        with self._lock:
            libs, dpy = self.libs, self.dpy
            window = 0
            kind, fmt, n, after, data = c_ulong(), c_int(), c_ulong(), c_ulong(), c_void_p()
            if (
                libs.XGetWindowProperty(dpy, self.root, self._active_atom, 0, 1, 0, 33,  # XA_WINDOW
                                        byref(kind), byref(fmt), byref(n), byref(after), byref(data)) == 0
                and data.value
            ):
                if n.value == 1 and fmt.value == 32:
                    window = ctypes.cast(data, POINTER(c_ulong))[0]
                libs.XFree(data)
            if not window:
                focus, revert = Window(), c_int()
                libs.XGetInputFocus(dpy, byref(focus), byref(revert))
                window = focus.value if focus.value > 1 else 0
            return window

    def _toplevel(self, window: int) -> int:
        libs, dpy = self.libs, self.dpy
        for _ in range(64):
            root, parent, children, n = Window(), Window(), POINTER(Window)(), c_uint()
            libs.errors.pop(dpy, None)
            if not libs.XQueryTree(dpy, window, byref(root), byref(parent), byref(children), byref(n)):
                return 0
            if children:
                libs.XFree(children)
            if parent.value in (0, root.value):
                return window if parent.value else 0
            window = parent.value
        return 0

    def pointer(self) -> tuple[int, int, int]:
        """Pointer position on the screen and the modifier and button mask."""
        with self._lock:
            self._check()
            r, c, rx, ry, wx, wy, mask = Window(), Window(), c_int(), c_int(), c_int(), c_int(), c_uint()
            self.libs.XQueryPointer(self.dpy, self.root, byref(r), byref(c), byref(rx), byref(ry),
                                    byref(wx), byref(wy), byref(mask))
            return rx.value, ry.value, mask.value

    # -- acting

    def on_physical_input(self, callback: Callable[[], None]) -> None:
        with self._lock:
            self._check()
            self._callbacks.append(callback)
            if self._watch is None:
                self._watch = _Watch(self.libs, self.display, self._physical)
                self._watch.start()
                self._watch.ready.wait(2)

    def _physical(self) -> None:
        for callback in list(self._callbacks):
            try:
                callback()
            except Exception:
                pass

    def perform(self, action: Action, alive: Alive) -> bool:
        """Run one input action. False when it was refused, cut short, or failed."""
        kind, args = action.kind, action.args
        try:
            if kind in ("click", "double", "right", "move", "scroll", "drag"):
                with self._lock:
                    meta = self._frames.get(action.frame_id)
                if meta is None:
                    return False
                scale, iw, ih = meta
                screen = self.screen_size()
                pts = [int(a) for a in args[: 4 if kind == "drag" else 2]]
                try:
                    a = to_screen(pts[0], pts[1], scale, (iw, ih), screen)
                    b = to_screen(pts[2], pts[3], scale, (iw, ih), screen) if kind == "drag" else a
                except ValueError:
                    return False
                if kind == "move":
                    return self._move(a, alive)
                if kind in ("click", "double", "right"):
                    if not self._move(a, alive):
                        return False
                    button = 3 if kind == "right" else 1
                    self._click(button, alive)
                    if kind == "double":
                        self._pause(self.rng.uniform(0.07, 0.12) * _PACE[self.speed] ** 0.5)
                        self._click(button, alive)
                    return self._at(a)
                if kind == "scroll":
                    buttons = scroll_buttons(int(args[2]), int(args[3]))
                    if not self._move(a, alive):
                        return False
                    for i, button in enumerate(buttons):
                        if i:
                            self._pause(self.rng.uniform(0.03, 0.06) * _PACE[self.speed])
                        self._click(button, alive, hold=0.0)
                    return self._at(a)
                return self._drag(a, b, alive)
            if kind == "type":
                text = str(args[0])
                if not text or len(text) > MAX_TEXT:
                    return False
                if "\n" in text and self._in_text_area():
                    for i, part in enumerate(text.split("\n")):
                        if i and not self._chord(*parse_chord("shift+enter", self._lookup), alive):
                            return False
                        if part and not self._type(part, alive):
                            return False
                    return True
                return self._type(text, alive)
            if kind == "key":
                try:
                    mods, main = parse_chord(str(args[0]), self._lookup)
                except ValueError:
                    return False
                return self._chord(mods, main, alive)
            if kind == "wait":
                ms = int(args[0])
                if not 0 <= ms <= MAX_WAIT_MS:
                    return False
                end = time.monotonic() + ms / 1000
                while time.monotonic() < end:
                    if not alive():
                        return False
                    self._sleep(min(0.02, max(0.0, end - time.monotonic())))
                return True
        except _Stopped:
            self._release_held()
            return False
        except XError:
            self._release_held()
            return False
        raise ValueError(f"not an input action: {kind}")

    def _in_text_area(self) -> bool:
        """Whether a line break is sent as Shift with Return: in a field of several lines, and
        wherever the focus is unknown, because a plain Return there may send."""
        w, h = self.screen_size()
        found = self.focus(Frame(0, w, h, b"", 1.0, 0.0, ""))
        return found is None or found.source == "focus-unsure" or found.role == "text area"

    def can_press(self, combo: str) -> bool:
        """Whether `combo` names a key this body can press."""
        try:
            parse_chord(combo, self._lookup)
        except ValueError:
            return False
        return True

    def release_all(self) -> None:
        """Release every key and button we hold and restore remapped keycodes. Never checks alive."""
        with self._lock:
            self._release_held()

    def _release_held(self) -> None:
        with self._lock:
            if self._closed or self._lost():
                return
            libs, dpy = self.libs, self.dpy
            for button in reversed(self._held_buttons):
                libs.XTestFakeButtonEvent(dpy, button, 0, 0)
            for keycode in reversed(self._held_keys):
                libs.XTestFakeKeyEvent(dpy, keycode, 0, 0)
            self._held_buttons.clear()
            self._held_keys.clear()
            libs.XSync(dpy, 0)
            self._restore_keymap()

    # -- event primitives (each checks alive right before it sends)

    def _send(self, alive: Alive, fn, *args) -> None:
        with self._lock:
            self._check()
            if not alive():
                raise _Stopped
            fn(self.dpy, *args)
            self.libs.XFlush(self.dpy)

    def _pause(self, seconds: float) -> None:
        if seconds > 0:
            self._sleep(seconds)

    def _move(self, target: tuple[int, int], alive: Alive, slower: float = 1.0) -> bool:
        x, y, _ = self.pointer()
        for px, py, delay in motion_path((x, y), target, self.rng, self.speed, slower=slower):
            self._pause(delay)
            self._send(alive, self.libs.XTestFakeMotionEvent, -1, px, py, 0)
        if (x, y) == target:
            # Already there: one event still makes the target see the pointer.
            self._send(alive, self.libs.XTestFakeMotionEvent, -1, target[0], target[1], 0)
        return self._at(target)

    def _at(self, target: tuple[int, int]) -> bool:
        with self._lock:
            self.libs.XSync(self.dpy, 0)
        x, y, _ = self.pointer()
        return (x, y) == target

    def _press_button(self, button: int, alive: Alive) -> None:
        with self._lock:
            self._send(alive, self.libs.XTestFakeButtonEvent, button, 1, 0)
            self._held_buttons.append(button)

    def _release_button(self, button: int) -> None:
        with self._lock:
            if button in self._held_buttons and not self._lost():
                self.libs.XTestFakeButtonEvent(self.dpy, button, 0, 0)
                self.libs.XFlush(self.dpy)
                self._held_buttons.remove(button)

    def _click(self, button: int, alive: Alive, hold: float | None = None) -> None:
        self._press_button(button, alive)
        try:
            self._pause(hold_time(self.rng, self.speed) if hold is None else hold)
        finally:
            self._release_button(button)

    def _drag(self, a: tuple[int, int], b: tuple[int, int], alive: Alive) -> bool:
        if not self._move(a, alive):
            return False
        self._press_button(1, alive)
        try:
            self._pause(0.08 * _PACE[self.speed])
            # Wake the drag threshold with a small first step before the reach.
            x0, y0 = a
            dx = 1 if b[0] >= x0 else -1
            self._send(alive, self.libs.XTestFakeMotionEvent, -1, x0 + 3 * dx, y0, 0)
            self._move(b, alive, slower=1.3)
            self._pause(0.08 * _PACE[self.speed])
        finally:
            self._release_button(1)
        return self._at(b)

    # -- keys

    def _lookup(self, name: str) -> int:
        return int(self.libs.XStringToKeysym(name.encode()))

    def _keymap(self) -> tuple[dict[int, tuple[int, int]], list[int], int]:
        """Keysym to (keycode, level 0 or 1), the empty keycodes, and keysyms per keycode."""
        libs, dpy = self.libs, self.dpy
        low, high = self._kc_range
        per = c_int()
        syms = libs.XGetKeyboardMapping(dpy, low, high - low + 1, byref(per))
        table: dict[int, tuple[int, int]] = {}
        spare: list[int] = []
        try:
            for i in range(high - low + 1):
                row = [syms[i * per.value + j] for j in range(per.value)]
                kc = low + i
                if not any(row):
                    spare.append(kc)
                    continue
                for level in (0, 1):
                    if level < len(row) and row[level] and row[level] not in table:
                        table[row[level]] = (kc, level)
                if len(row) > 1 and row[0] and not row[1]:
                    upper = _upper(row[0])
                    if upper != row[0] and upper not in table:
                        table[upper] = (kc, 1)
        finally:
            if syms:
                libs.XFree(syms)
        return table, spare, per.value

    def _plan(self, sym: int, table, spare: list[int], locked: bool) -> tuple[int, bool]:
        """Keycode and whether shift is needed; binds a spare keycode when the keysym is unmapped.

        Bindings stay until `release_all` or `close`: a client that reads its keymap
        lazily may translate a key event well after it arrived, and must still find
        the keysym there. When every spare keycode is bound, the least recently used
        binding is reused once it has rested for `REBIND_REST` seconds.
        """
        found = table.get(sym)
        if found is not None:
            kc, level = found
            if kc in self._remapped:
                self._remapped[kc] = time.monotonic()
                return kc, False
            shift = level == 1
            if locked and _upper(sym) != _lower(sym):
                shift = not shift
            return kc, shift
        free = [kc for kc in spare if kc not in self._remapped]
        if free:
            kc = free[-1]
        elif self._remapped:
            kc = min(self._remapped, key=self._remapped.get)
            self._pause(max(0.0, self._remapped[kc] + REBIND_REST - time.monotonic()))
        else:
            raise XError("no free keycode for this character")
        pair = (KeySym * 2)(sym, sym)
        with self._lock:
            self._check()
            self.libs.XChangeKeyboardMapping(self.dpy, kc, 2, pair, 1)
            self.libs.XSync(self.dpy, 0)
            self._remapped[kc] = time.monotonic()
        for k in [k for k, v in table.items() if v[0] == kc]:
            del table[k]
        table[sym] = (kc, 0)
        return kc, False

    def _restore_keymap(self) -> None:
        if not self._remapped:
            return
        empty = (KeySym * 2)(0, 0)
        for kc in sorted(self._remapped):
            self.libs.XChangeKeyboardMapping(self.dpy, kc, 2, empty, 1)
        self._remapped.clear()
        self.libs.XSync(self.dpy, 0)

    def _press_key(self, keycode: int, alive: Alive) -> None:
        with self._lock:
            self._send(alive, self.libs.XTestFakeKeyEvent, keycode, 1, 0)
            self._held_keys.append(keycode)

    def _release_key(self, keycode: int) -> None:
        with self._lock:
            if keycode in self._held_keys and not self._lost():
                self.libs.XTestFakeKeyEvent(self.dpy, keycode, 0, 0)
                self.libs.XFlush(self.dpy)
                self._held_keys.remove(keycode)

    def _tap(self, keycode: int, shift_kc: int | None, alive: Alive) -> None:
        if shift_kc is not None:
            self._press_key(shift_kc, alive)
        try:
            self._press_key(keycode, alive)
            try:
                self._pause(hold_time(self.rng, self.speed))
            finally:
                self._release_key(keycode)
        finally:
            if shift_kc is not None:
                self._release_key(shift_kc)

    def _type(self, text: str, alive: Alive) -> bool:
        try:
            syms = [char_keysym(ch) for ch in text]
        except ValueError:
            return False
        with self._lock:
            table, spare, _ = self._keymap()
            locked = bool(self.pointer()[2] & LockMask)
        shift = table.get(0xFFE1, (None, 0))[0]
        for sym, delay in zip(syms, typing_delays(text, self.rng, self.speed)):
            self._pause(delay)
            kc, needs_shift = self._plan(sym, table, spare, locked)
            if needs_shift and shift is None:
                return False
            self._tap(kc, shift if needs_shift else None, alive)
        return True

    def _chord(self, mods: tuple[int, ...], main: int, alive: Alive) -> bool:
        with self._lock:
            table, spare, _ = self._keymap()
        codes = []
        for sym in mods:
            if sym not in table:
                return False
            codes.append(table[sym][0])
        kc, needs_shift = self._plan(main, table, spare, False)
        shift = table.get(0xFFE1, (None, 0))[0]
        if needs_shift and 0xFFE1 not in mods and 0xFFE2 not in mods:
            if shift is None:
                return False
            codes.append(shift)
        pressed = []
        try:
            for code in codes:
                self._press_key(code, alive)
                pressed.append(code)
                self._pause(0.02 * _PACE[self.speed])
            self._tap(kc, None, alive)
        finally:
            for code in reversed(pressed):
                self._pause(0.01)
                self._release_key(code)
        return True


def _upper(sym: int) -> int:
    ch = _sym_char(sym)
    if ch is None:
        return sym
    up = ch.upper()
    return char_keysym(up) if len(up) == 1 else sym


def _lower(sym: int) -> int:
    ch = _sym_char(sym)
    if ch is None:
        return sym
    low = ch.lower()
    return char_keysym(low) if len(low) == 1 else sym


def _sym_char(sym: int) -> str | None:
    if 0x20 <= sym <= 0x7E or 0xA0 <= sym <= 0xFF:
        return chr(sym)
    if sym & 0xFF000000 == 0x01000000:
        return chr(sym & 0xFFFFFF)
    return None
