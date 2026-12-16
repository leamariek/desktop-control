"""Local, single-action desktop guide. Open with Ctrl+G."""

from __future__ import annotations

from .glass import Choice, enable_menu
import csv
import ctypes as C
import io
import math
import os
import platform
import re
import sys
import time
from pathlib import Path

from PyQt5 import QtCore as Q, QtGui as G, QtWidgets as W


def supported(platform_name, plugin, release, env):
    """Explicitly opt in to local native Windows or X11. Everything else is preview only."""
    if platform_name == "win32" and plugin == "windows":
        return "windows" if env.get("SESSIONNAME", "").lower() == "console" else None
    if platform_name != "linux" or plugin != "xcb":
        return None
    if any(
        env.get(x)
        for x in ("WSL_INTEROP", "WSL_DISTRO_NAME", "WAYLAND_DISPLAY", "SSH_CONNECTION")
    ):
        return None
    if "microsoft" in release.lower() or "wsl" in release.lower():
        return None
    if env.get("XDG_SESSION_TYPE", "").lower() != "x11":
        return None
    return "x11" if re.fullmatch(r":\d+(?:\.\d+)?", env.get("DISPLAY", "")) else None


def pixel_scale(mode, ratio, geometry, image_size):
    # A cropped QScreen grab uses logical coordinates. Native input uses pixels.
    if not mode or ratio not in ((1, 2) if mode == "windows" else (1,)):
        return None
    if geometry.topLeft() != Q.QPoint(0, 0) or image_size != geometry.size() * ratio:
        return None
    return int(ratio)


def plain(text):
    # No Enter, Tab, shortcuts, markup, command punctuation or control characters.
    return bool(text.strip() and re.fullmatch(r"[a-z0-9 ,.\-]{1,60}", text))


def find_word(tsv, word, width, height, *, windows_ocr=False):
    """Require one unambiguous contiguous phrase on a single recognized line."""
    query = word.casefold().split()
    if not query or len(query) > 12:
        return None
    hits, sequence = [], []
    previous = None
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        try:
            line = tuple(
                row.get(key) for key in ("page_num", "block_num", "par_num", "line_num")
            )
            if line != previous or not line[-1]:
                sequence.clear()
            previous = line
            if not windows_ocr and not 80 <= float(row["conf"]) <= 100:
                sequence.clear()
                continue
            x, y, w, h = (int(row[k]) for k in ("left", "top", "width", "height"))
            if not (0 <= x < x + w <= width and 0 <= y < y + h <= height):
                sequence.clear()
                continue
            if sequence:
                _, left, top, right, bottom = sequence[-1]
                if (
                    x <= left
                    or x - right > 3 * max(h, bottom - top)
                    or min(bottom, y + h) <= max(top, y)
                ):
                    sequence.clear()
            sequence.append((row["text"].casefold(), x, y, x + w, y + h))
            sequence = sequence[-len(query) :]
            if [i[0] for i in sequence] == query:
                hits.append(
                    (
                        (sequence[0][1] + sequence[-1][3]) // 2,
                        (min(i[2] for i in sequence) + max(i[4] for i in sequence))
                        // 2,
                    )
                )
                if len(hits) > 1:
                    return None
        except (KeyError, ValueError, TypeError, AttributeError):
            sequence.clear()
            continue
    return hits[0] if len(hits) == 1 else None


# These adapters expose one left click at the user's current cursor or one
# printable character at the current focus. Neither moves the cursor or selects
# a window. No external API accepts an action, a script or a sequence.
class Windows:
    def __init__(self):
        from ctypes import wintypes as T

        self.T = T
        u = self.u = C.WinDLL("user32", use_last_error=True)
        u.WindowFromPoint.argtypes = [T.POINT]
        u.WindowFromPoint.restype = T.HWND
        u.GetAncestor.argtypes = [T.HWND, T.UINT]
        u.GetAncestor.restype = T.HWND
        u.GetForegroundWindow.restype = T.HWND
        if u.GetSystemMetrics(0x1000):  # SM_REMOTESESSION
            raise RuntimeError("Remote session")

        class GUIInfo(C.Structure):
            _fields_ = (
                [("cbSize", T.DWORD), ("flags", T.DWORD)]
                + [
                    (n, T.HWND)
                    for n in ("active", "focus", "capture", "menu", "move", "caret")
                ]
                + [("rect", T.RECT)]
            )

        self.info = GUIInfo

    def state(self, point):
        u = self.u
        xy = self.T.POINT()
        if not u.GetCursorPos(C.byref(xy)):
            raise RuntimeError
        hit = u.WindowFromPoint(self.T.POINT(*point))
        focused = self.info()
        focused.cbSize = C.sizeof(focused)
        if not hit or not u.GetGUIThreadInfo(0, C.byref(focused)):
            raise RuntimeError
        pressed = lambda code: bool(u.GetAsyncKeyState(code) & 0x8000)
        if pressed(27):
            raise InterruptedError
        blocked = any(pressed(code) for code in range(2, 255))
        top = u.GetAncestor(hit, 2)
        focus = (
            focused.focus
            if (
                top
                and top == u.GetForegroundWindow()
                and focused.focus == hit
                and not focused.menu
            )
            else None
        )
        return (xy.x, xy.y), (top, hit), focus, pressed(1), blocked

    def emit(self, char):
        # Two events in a single SendInput call, with explicit key/button release.
        from ctypes import wintypes as T

        class Keyboard(C.Structure):
            _fields_ = [
                ("vk", T.WORD),
                ("scan", T.WORD),
                ("flags", T.DWORD),
                ("time", T.DWORD),
                ("extra", C.c_size_t),
            ]

        class Mouse(C.Structure):
            _fields_ = [
                ("x", T.LONG),
                ("y", T.LONG),
                ("data", T.DWORD),
                ("flags", T.DWORD),
                ("time", T.DWORD),
                ("extra", C.c_size_t),
            ]

        class Event(C.Union):
            _fields_ = [("keyboard", Keyboard), ("mouse", Mouse)]

        class Input(C.Structure):
            _fields_ = [("kind", T.DWORD), ("event", Event)]

        pair = (Input * 2)()
        for i, action in enumerate(pair):
            if char is None:
                action.event.mouse.flags = 2 if i == 0 else 4
            else:
                action.kind = 1
                action.event.keyboard = Keyboard(0, ord(char), 4 | (2 * i), 0, 0)
        sent = self.u.SendInput(2, pair, C.sizeof(Input))
        if sent == 1:
            self.u.SendInput(1, C.byref(pair[1]), C.sizeof(Input))
        if sent != 2:
            raise RuntimeError

    def scroll(self, direction):
        if direction not in (-1, 1):
            raise ValueError
        self.u.mouse_event(0x0800, 0, 0, C.c_uint32(direction * 120), 0)

    def close(self):
        pass


class X11:
    def __init__(self):
        self.x = x = C.CDLL("libX11.so.6")
        self.xt = C.CDLL("libXtst.so.6")
        x.XOpenDisplay.restype = C.c_void_p
        self.d = C.c_void_p(x.XOpenDisplay(None))
        if not self.d:
            raise RuntimeError
        x.XDefaultRootWindow.restype = C.c_ulong
        self.root = C.c_ulong(x.XDefaultRootWindow(self.d))
        x.XKeysymToKeycode.restype = C.c_ubyte
        self.escape = x.XKeysymToKeycode(self.d, C.c_ulong(0xFF1B))

    def state(self, point):
        x, d, root = self.x, self.d, self.root
        keys = (C.c_ubyte * 32)()
        x.XQueryKeymap(d, keys)
        if not self.escape or any(keys):
            raise InterruptedError
        dummy, child, focus = C.c_ulong(), C.c_ulong(), C.c_ulong()
        rx, ry, tmp, mask = C.c_int(), C.c_int(), C.c_int(), C.c_uint()
        if not x.XQueryPointer(
            d,
            root,
            C.byref(dummy),
            C.byref(child),
            C.byref(rx),
            C.byref(ry),
            C.byref(tmp),
            C.byref(tmp),
            C.byref(mask),
        ):
            raise RuntimeError
        if not x.XTranslateCoordinates(
            d, root, root, *point, C.byref(tmp), C.byref(tmp), C.byref(child)
        ):
            raise RuntimeError
        x.XGetInputFocus(d, C.byref(focus), C.byref(tmp))
        active = None
        if focus.value > 1:
            # Ensure the focused window belongs to the top-level window under the pin.
            win = focus.value
            for _ in range(12):
                if win == child.value:
                    active = focus.value
                    break
                if win in (0, root.value):
                    break
                parent, children, count = C.c_ulong(), C.c_void_p(), C.c_uint()
                if not x.XQueryTree(
                    d,
                    C.c_ulong(win),
                    C.byref(dummy),
                    C.byref(parent),
                    C.byref(children),
                    C.byref(count),
                ):
                    break
                if children:
                    x.XFree(children)
                win = parent.value
        if not child.value:
            raise RuntimeError
        # Permit only Num Lock and the primary mouse button.
        return (
            (rx.value, ry.value),
            child.value,
            active,
            bool(mask.value & 256),
            bool(mask.value & ~272),
        )

    def emit(self, char):
        if char is None:
            fn, code = self.xt.XTestFakeButtonEvent, 1
        else:
            code = self.x.XKeysymToKeycode(self.d, C.c_ulong(ord(char)))
            # XkbStateRec starts with the effective group. Never switch groups
            # or synthesize modifiers to type a character.
            keyboard = (C.c_ubyte * 64)()
            if self.x.XkbGetState(self.d, 0x0100, keyboard) != 0:
                raise RuntimeError
            if not code or self.x.XkbKeycodeToKeysym(
                self.d, code, keyboard[0], 0
            ) != ord(char):
                raise RuntimeError
            fn = self.xt.XTestFakeKeyEvent
        down = fn(self.d, code, 1, C.c_ulong(0))
        up = fn(self.d, code, 0, C.c_ulong(0))
        self.x.XSync(self.d, 0)
        if not down or not up:
            raise RuntimeError

    def scroll(self, direction):
        if direction not in (-1, 1):
            raise ValueError
        code = 4 if direction > 0 else 5
        down = self.xt.XTestFakeButtonEvent(self.d, code, 1, C.c_ulong(0))
        up = self.xt.XTestFakeButtonEvent(self.d, code, 0, C.c_ulong(0))
        self.x.XSync(self.d, 0)
        if not down or not up:
            raise RuntimeError

    def close(self):
        self.x.XCloseDisplay(self.d)


class Action:
    """Single-use confirmation. A new action requires a new preview and review."""

    def __init__(self, pin, target, text, now):
        if text and not plain(text):
            raise ValueError
        self.pin, self.target, self.text = pin, target, text
        self.last, self.expires = now, now + 15
        self.down = False
        self.locked = None
        self.sent = 0
        self.done = False

    def advance(self, state, pixels_match, now, emit):
        pointer, target, focus, button, unsafe = state
        if self.done or target != self.target or unsafe or now - self.last > 0.4:
            raise InterruptedError
        self.last = now
        if self.locked is None:
            if now > self.expires:
                raise InterruptedError
            if pointer != self.pin:
                if button or self.down:
                    raise InterruptedError
                dx, dy = self.pin[0] - pointer[0], self.pin[1] - pointer[1]
                return (
                    f"Move to the pin  •  {dx:+d} px across, {dy:+d} px down  •  "
                    f"{math.ceil(self.expires - now)}s left"
                )
            if button:
                if not self.text:
                    raise InterruptedError
                self.down = True
                return "Release the mouse and stay still."
            if self.text and not self.down:
                return "Click in the approved field once to give it focus."
            if not pixels_match or (self.text and not focus):
                raise InterruptedError
            self.locked = (pointer, focus)
            self.execute_at = now + 3
        if button or self.locked != (pointer, focus) or not pixels_match:
            raise InterruptedError
        if now < self.execute_at:
            return f"Hold still • {math.ceil(self.execute_at - now)} seconds • Move to cancel"
        self.done = True
        emit(self.text[self.sent] if self.text else None)
        self.sent += 1
        self.done = self.sent >= len(self.text)
        return (
            "Input requested. Check the result."
            if self.done
            else "Typing • Move to cancel"
        )


class Canvas(W.QWidget):
    selected = Q.pyqtSignal(tuple)

    def __init__(self):
        super().__init__()
        self.image, self.pin = G.QImage(), None
        self.setMinimumSize(330, 115)
        self.setCursor(Q.Qt.CrossCursor)

    def area(self):
        size = self.image.size().scaled(self.size(), Q.Qt.KeepAspectRatio)
        rect = Q.QRect(Q.QPoint(), size)
        rect.moveCenter(self.rect().center())
        return rect

    def mousePressEvent(self, event):
        if self.image.isNull() or event.button() != Q.Qt.LeftButton:
            return
        r = self.area()
        if r.contains(event.pos()):
            self.selected.emit(
                (
                    (event.x() - r.x()) * self.image.width() // r.width(),
                    (event.y() - r.y()) * self.image.height() // r.height(),
                )
            )

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.setPen(Q.Qt.NoPen)
        p.setBrush(G.QColor("#f0f0ed"))
        p.drawRoundedRect(self.rect(), 15, 15)
        if self.image.isNull():
            p.setPen(G.QColor("#51514d"))
            p.drawText(
                self.rect(),
                Q.Qt.AlignCenter,
                "Choose Capture to inspect a single frame.",
            )
            return
        area = self.area()
        p.drawImage(area, self.image)
        if self.pin:
            x, y = self.pin
            center = Q.QPoint(
                area.x() + round(x * area.width() / self.image.width()),
                area.y() + round(y * area.height() / self.image.height()),
            )
            p.setRenderHint(G.QPainter.Antialiasing)
            for color, width in [("#121212", 6), ("#ffffff", 3)]:
                p.setPen(G.QPen(G.QColor(color), width))
                p.drawEllipse(center, 13, 13)
                p.drawPoint(center)


class Entry(W.QLineEdit):
    """Manual single-line input. Disable shortcuts, drag/drop and clipboard access."""

    def __init__(self, hint):
        super().__init__()
        self.setPlaceholderText(hint)
        self.setMaxLength(60)
        self.setAcceptDrops(False)
        self.setContextMenuPolicy(Q.Qt.NoContextMenu)
        self.setAttribute(Q.Qt.WA_InputMethodEnabled, False)

    def keyPressEvent(self, event):
        if event.key() == Q.Qt.Key_Escape:
            event.ignore()
        elif event.key() == Q.Qt.Key_Backspace:
            self.setText(self.text()[:-1])
        elif re.fullmatch("[a-z0-9 ,.\\-]", event.text()) and not event.modifiers():
            self.setText(self.text() + event.text())

    def mousePressEvent(self, event):
        self.setFocus()

    def mouseMoveEvent(self, event):
        pass

    def mouseDoubleClickEvent(self, event):
        pass

    def mouseReleaseEvent(self, event):
        pass


class Marker(W.QWidget):
    """A transient, pointer-transparent ring, separate from the input path."""

    def __init__(self, parent):
        super().__init__(
            parent,
            Q.Qt.Tool
            | Q.Qt.FramelessWindowHint
            | Q.Qt.WindowStaysOnTopHint
            | Q.Qt.WindowTransparentForInput
            | Q.Qt.WindowDoesNotAcceptFocus,
        )
        self.setFixedSize(60, 60)
        self.setAttribute(Q.Qt.WA_ShowWithoutActivating)
        self.setAttribute(Q.Qt.WA_TranslucentBackground)
        self.setAttribute(Q.Qt.WA_TransparentForMouseEvents)
        self.duration = Q.QTimer(self)
        self.duration.setSingleShot(True)
        self.duration.timeout.connect(self.hide)

    def show_at(self, x, y):
        self.move(x - 30, y - 30)
        self.show()
        self.duration.start(3000)

    def paintEvent(self, event):
        painter = G.QPainter(self)
        painter.setRenderHint(G.QPainter.Antialiasing)
        for color, width in [("#202020", 9), ("#ffffff", 5)]:
            painter.setPen(G.QPen(G.QColor(color), width))
            painter.drawEllipse(Q.QPoint(30, 30), 21, 21)


def unchanged(before, current, for_text=False, typing=False):
    """Compare target context, tolerating only a narrow blinking caret for text."""
    if current.isNull() or before.size() != current.size():
        return False
    if before == current:
        return True
    if not for_text:
        return False
    if typing:
        # During a text run, changes on the current line are expected. Require
        # the bands above and below it to remain identical between characters.
        return all(
            before.copy(0, y, before.width(), 12)
            == current.copy(0, y, current.width(), 12)
            for y in (0, before.height() - 12)
        )
    # One insertion caret, at most three columns wide and 30 pixels high.
    left, right, top, bottom = before.width(), -1, before.height(), -1
    for y in range(before.height()):
        for x in range(before.width()):
            if before.pixel(x, y) != current.pixel(x, y):
                left, right = min(left, x), max(right, x)
                top, bottom = min(top, y), max(bottom, y)
                if right - left >= 3 or bottom - top >= 30:
                    return False
    return True


def tesseract_path():
    configured = os.environ.get("DESKTOP_CONTROL_TESSERACT")
    if configured:
        exe = Path(configured)
        if exe.is_absolute() and exe.is_file() and os.access(exe, os.X_OK):
            return str(exe)
        return None
    exe = Path(
        "C:/Program Files/Tesseract-OCR/tesseract.exe"
        if os.name == "nt"
        else "/usr/bin/tesseract"
    )
    return str(exe) if exe.is_file() and os.access(exe, os.X_OK) else None


def ocr_command():
    exe = tesseract_path()
    if exe:
        return exe, ["stdin", "stdout", "-l", "eng", "--psm", "11", "tsv"], False
    if os.name == "nt":
        shell = (
            Path(os.environ["SystemRoot"])
            / "System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        worker = Path(__file__).with_name("ocr_windows.ps1")
        if shell.is_file() and worker.is_file():
            return (
                str(shell),
                [
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    worker.read_text("utf-8"),
                ],
                True,
            )
    return None


class Guide(W.QWidget):
    def __init__(self, snapshot, native_input=False, bar=None):
        super().__init__()
        self.bar = bar
        self.snapshot = snapshot
        self.initial = self.snapshot()
        self.native_input = native_input
        self.scale = 1
        self.wheel = 0
        self.pending_revision = None
        self.marker = Marker(self)
        self.native, self.action, self.review, self.ocr = None, None, None, None
        self.baseline = None
        self.pending_capture = False
        self.ocr_mark = False
        self.setWindowTitle("Desktop Guide")
        self.setWindowFlags(
            Q.Qt.Window | Q.Qt.FramelessWindowHint | Q.Qt.WindowStaysOnTopHint
        )
        self.setAttribute(Q.Qt.WA_TranslucentBackground)
        self.drag_start = None
        self.paired = callable(getattr(bar, "submit", None))
        if self.paired:
            self.setFont(bar.font())
        self.setStyleSheet("""
            QWidget { color:#191918; font-size:14px; }
            QFrame#glass {background:qlineargradient(x1:0,y1:0,x2:0.8,y2:1,stop:0 rgba(255,255,255,250),stop:1 rgba(245,245,242,243));border:1px solid #ffffff;border-radius:24px}
            QLabel {background:transparent}
            QLabel#title {font-size:20px;font-weight:600;}
            QLabel#info {color:#545450;font-size:13px}
            QLabel#status {color:#272724;background:#eeeeeb;border-radius:13px;padding:10px}
            QPushButton,QLineEdit,QComboBox {border:1px solid #dededb;border-radius:16px;padding:7px 13px;background:#ffffff;selection-background-color:#282827;selection-color:white;}
            QLineEdit#request {padding:11px 16px;font-size:16px;border-radius:22px;}
            QPushButton#example {text-align:left;padding:9px 13px;border:none;background:transparent}
            QPushButton:hover,QPushButton#example:hover {background:#e9e9e6;}
            QPushButton#main, QPushButton#stop {background:#141414;color:white;border:1px solid #141414;font-weight:600;}
            QPushButton#main:hover,QPushButton#stop:hover {background:#373734}
            QPushButton:disabled,QLineEdit:disabled {color:#737371;background:#eeeeec;}
            QPushButton:focus,QLineEdit:focus,QComboBox:focus {border:1px solid #757570;}
            QPushButton#close {border-radius:15px;padding:0;font-size:19px;color:#444440;background:#ebebe9;border:none;}
            QPushButton#close:hover {background:#dadad8;}
        """)
        root = W.QVBoxLayout(self)
        root.setContentsMargins(15, 15, 15, 17)
        glass = W.QFrame()
        glass.setObjectName("glass")
        shadow = W.QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 4)
        shadow.setColor(G.QColor(0, 0, 0, 48))
        glass.setGraphicsEffect(shadow)
        root.addWidget(glass)
        layout = W.QVBoxLayout(glass)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(10)

        def row(*widgets):
            line = W.QHBoxLayout()
            for widget in widgets:
                line.addWidget(widget)
            layout.addLayout(line)

        def button(text, callback, style=""):
            b = W.QPushButton(text)
            b.setObjectName(style)
            b.clicked.connect(callback)
            return b

        def label(text, style="info"):
            item = W.QLabel(text)
            item.setTextFormat(Q.Qt.PlainText)
            item.setObjectName(style)
            item.setWordWrap(True)
            return item

        title = label("Desktop Guide", "title")
        title.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Preferred)
        close = button("×", self.close, "close")
        close.setFixedSize(30, 30)
        close.setAccessibleName("Close guide")
        self.inspect = button("Inspect screen", self.toggle_inspection)
        self.inspect.setVisible(self.paired)
        row(title, self.inspect, close)
        self.home = W.QWidget()
        home = W.QVBoxLayout(self.home)
        home.setContentsMargins(0, 4, 0, 0)
        home.setSpacing(6)
        layout.addWidget(self.home)
        if self.paired:
            from .capsule import Glyph

            request_row = W.QHBoxLayout()
            self.request = W.QLineEdit()
            enable_menu(self.request)
            self.request.setMaxLength(800)
            self.request.setObjectName("request")
            self.request.setPlaceholderText("Control computer")
            self.request.setAccessibleName("Type a request")
            self.request.returnPressed.connect(
                lambda: self.forward(self.request.text())
            )
            request_row.addWidget(self.request)
            self.microphone = Glyph(self, "mic", "Start live voice (Ctrl+Shift+D)")
            self.microphone.clicked.connect(lambda: self.forward(None))
            self.microphone.setEnabled(bool(bar.speech))
            request_row.addWidget(self.microphone)
            home.addLayout(request_row)
            examples = getattr(
                bar.commands,
                "examples",
                ("Control a window",),
            )
            for text in examples:
                home.addWidget(
                    button(
                        text, lambda checked=False, t=text: self.forward(t), "example"
                    )
                )
            home.addWidget(label("Screen capture is off. Press Esc to stop."))
            self.voice_shortcut = W.QShortcut(G.QKeySequence("Ctrl+Shift+D"), self)
            self.voice_shortcut.activated.connect(lambda: self.forward(None))
        self.inspector = W.QWidget()
        layout.addWidget(self.inspector)
        layout = W.QVBoxLayout(self.inspector)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        self.start = button("Capture", self.capture, "main")
        self.stop = button("Stop", self.clear, "stop")
        self.live = button("Live preview", self.toggle_live)
        self.scope = Choice()
        if self.bar is not None:
            self.scope.addItem("Control bar only", "demo")
        self.scope.addItem("Primary display", "primary")
        self.scope.setAccessibleName("Choose a capture source")
        self.scope.currentIndexChanged.connect(self.clear)
        self.live.setToolTip(
            "Show the primary screen locally for up to one minute. Freeze to select a point."
        )
        row(self.scope, self.start, self.live, self.stop)
        self.mode = label("Local preview  ·  Frames stay in memory")
        row(self.mode)
        self.canvas = Canvas()
        self.canvas.selected.connect(self.pin)
        layout.addWidget(self.canvas, 1)
        self.position = label(
            "Choose a point in the preview. Capture hides this panel briefly."
        )
        self.position.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Preferred)
        self.zoom = W.QLabel()
        self.zoom.setFixedSize(132, 58)
        self.point = button("Show pin", self.show_marker)
        row(self.position, self.point, self.zoom)
        self.word = W.QLineEdit()
        self.word.setAccessibleName("Find text in the captured frame")
        self.word.setMaxLength(100)
        self.word.returnPressed.connect(self.locate)
        enable_menu(self.word)
        self.text = Entry(
            "Plain text  •  a–z, digits, spaces, commas, periods, hyphens"
        )
        self.find = button("Find locally", self.locate)
        self.click = button("Review click", lambda: self.prepare(False))
        self.type_button = button("Review text", lambda: self.prepare(True))
        row(self.word, self.find, self.click)
        row(self.text, self.type_button)
        self.up = button("Review scroll up", lambda: self.prepare(False, 1))
        self.down = button("Review scroll down", lambda: self.prepare(False, -1))
        row(self.up, self.down)
        self.status = label(
            "Capture only a safe screen. Close private windows first.", "status"
        )
        self.status.setMinimumHeight(52)
        layout.addWidget(self.status)
        self.confirm = button("Confirm one action", self.arm, "main")
        self.confirm.hide()
        layout.addWidget(self.confirm)
        layout.addWidget(
            label(
                "Use only on reversible controls and ordinary text fields. Never target passwords, "
                "terminals, payments, signatures, Send or Submit. Nothing runs in the background."
            )
        )
        self.escape = W.QShortcut(G.QKeySequence("Escape"), self)
        self.escape.setContext(Q.Qt.WindowShortcut)
        self.escape.activated.connect(self.escape_guide)
        self.escape.activatedAmbiguously.connect(self.escape_guide)
        self.pulse = Q.QTimer(self)
        self.pulse.setInterval(55)
        self.pulse.timeout.connect(self.tick)
        self.delay = Q.QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.capture_frame)
        self.stream = Q.QTimer(self)
        self.stream.setInterval(250)
        self.stream.timeout.connect(self.preview_frame)
        self.sync()
        self.set_inspection(not self.paired)

    def set_inspection(self, enabled):
        self.inspector.setVisible(enabled)
        self.home.setVisible(not enabled)
        self.inspect.setText("Back" if enabled else "Inspect screen")
        area = self.geometry_available()
        self.resize(
            min(650 if enabled else 450, area.width() - 20),
            min(676 if enabled else self.sizeHint().height(), area.height() - 20),
        )
        self.move(
            area.center().x() - self.width() // 2,
            area.top() + (70 if self.paired else 10),
        )
        if not enabled:
            self.request.setFocus()

    def geometry_available(self):
        return (self.screen() or W.QApplication.primaryScreen()).availableGeometry()

    def toggle_inspection(self):
        self.clear()
        self.set_inspection(self.inspector.isHidden())
        if self.inspector.isVisible():
            self.status.setText(
                "Choose a source. Capture starts only when you select Capture or Live preview."
            )

    def forward(self, text):
        if text is not None and not text.strip():
            return
        panel = self.bar
        self.close()
        panel._guide = None
        panel.showNormal()
        panel.raise_()
        panel.activateWindow()
        if text is None:
            panel.toggle_live()
        else:
            panel.field.setText(text)
            panel.safe(panel.submit)
        panel.field.setFocus()

    def mousePressEvent(self, event):
        if event.button() == Q.Qt.LeftButton and event.y() < 76:
            self.drag_start = event.globalPos() - self.pos()

    def mouseMoveEvent(self, event):
        if self.drag_start is not None and event.buttons() & Q.Qt.LeftButton:
            self.move(event.globalPos() - self.drag_start)

    def mouseReleaseEvent(self, event):
        self.drag_start = None

    def escape_guide(self):
        if self.inspector.isHidden():
            self.close()
        else:
            self.clear()

    def sync(self):
        idle = (
            self.action is None
            and self.review is None
            and self.ocr is None
            and not self.pending_capture
        )
        self.live.setEnabled(idle)
        self.scope.setEnabled(idle and not self.stream.isActive())
        self.live.setText("Freeze" if self.stream.isActive() else "Live preview")
        idle = idle and not self.stream.isActive()
        image = not self.canvas.image.isNull()
        can_act = (
            idle
            and self.native is not None
            and bool(self.canvas.pin)
            and not self.ocr_mark
        )
        self.start.setEnabled(idle)
        self.canvas.setEnabled(idle)
        ocr_available = bool(ocr_command())
        self.word.setEnabled(idle and image and ocr_available)
        self.word.setPlaceholderText(
            "Find a visible word or phrase"
            if ocr_available
            else "Local OCR unavailable"
        )
        self.text.setEnabled(can_act)
        self.find.setEnabled(idle and image and ocr_available)
        self.find.setToolTip("Find text using local OCR. No click or typing.")
        self.click.setEnabled(can_act)
        preview_pin = (
            idle
            and image
            and bool(self.canvas.pin)
            and self.scope.currentData() == "primary"
        )
        self.point.setEnabled(preview_pin)
        self.type_button.setEnabled(can_act)
        self.up.setEnabled(can_act)
        self.down.setEnabled(can_act)
        self.confirm.setVisible(self.review is not None)
        for control in (
            self.click,
            self.type_button,
            self.text,
            self.up,
            self.down,
        ):
            control.setVisible(self.native is not None)
        self.point.setVisible(preview_pin or self.native is not None)
        for control in (self.word, self.find):
            control.setVisible(ocr_available)

    def clear(self):
        self.finish("Stopped. Preview, target and pending input cleared.")

    def finish(self, message):
        self.stream.stop()
        self.wheel = 0
        self.pending_revision = None
        self.delay.stop()
        self.pulse.stop()
        self.marker.hide()
        self.pending_capture = False
        self.action = self.review = self.baseline = None
        if self.native:
            self.native.close()
            self.native = None
        if self.ocr:
            job, self.ocr = self.ocr, None
            job.kill()
            job.waitForFinished(1000)
            job.deleteLater()
        self.canvas.image = G.QImage()
        self.ocr_mark = False
        self.canvas.pin = None
        self.canvas.update()
        self.zoom.clear()
        self.position.setText("Preview off")
        self.text.setText("")
        self.word.setText("")
        self.status.setText(message)
        self.sync()

    def changeEvent(self, event):
        if (
            event.type() == Q.QEvent.WindowStateChange
            and self.isMinimized()
            and hasattr(self, "stream")
        ):
            self.clear()
        super().changeEvent(event)

    def closeEvent(self, event):
        self.clear()
        super().closeEvent(event)

    def toggle_live(self):
        if self.stream.isActive():
            self.stream.stop()
            self.status.setText(
                "Frozen preview • Pin a point to inspect it. Use Capture once before native input."
            )
            self.sync()
            return
        self.clear()
        self.screen_ref = W.QApplication.primaryScreen()
        self.stop_at = time.monotonic() + 60
        self.position.setText("Live preview • Input disabled")
        self.stream.start()
        self.sync()
        self.preview_frame()

    def preview_frame(self):
        if not self.stream.isActive():
            return
        if (
            self.isMinimized()
            or not self.isVisible()
            or time.monotonic() >= self.stop_at
        ):
            self.finish("Live preview ended. Frames cleared.")
            return
        try:
            screen = self.screen_ref
            if screen is not W.QApplication.primaryScreen():
                raise RuntimeError
            image = self.frame(screen, mask=True)
            self.canvas.image = image
            self.canvas.update()
            self.status.setText(
                f"Live • {max(0, math.ceil(self.stop_at - time.monotonic()))} seconds left. Freeze to inspect. Stop clears the frame."
            )
        except (RuntimeError, OSError, AttributeError):
            self.finish("Screen unavailable. Live preview stopped.")

    def frame(self, screen, mask=False):
        if self.scope.currentData() == "demo":
            if self.bar is None or not self.bar.isVisible() or self.bar.isMinimized():
                raise RuntimeError
            # Render only the app widget. Never request any desktop pixels.
            image = self.bar.grab().toImage()
        else:
            image = screen.grabWindow(0).toImage()
            if mask and not image.isNull():
                rect = self.frameGeometry().translated(-screen.geometry().topLeft())
                painter = G.QPainter(image)
                painter.fillRect(rect.adjusted(-6, -6, 6, 6), G.QColor("#ecece8"))
                painter.end()
        if image.isNull():
            raise RuntimeError
        image = image.convertToFormat(G.QImage.Format_RGB32)
        image.setDevicePixelRatio(1)
        return image

    def capture(self):
        self.clear()
        self.screen_ref = W.QApplication.primaryScreen()
        self.pending_capture = True
        self.sync()
        if self.scope.currentData() == "primary":
            self.hide()
        self.delay.start(240)

    def eligible(self):
        app = W.QApplication.instance()
        screen = app.primaryScreen()
        if (
            self.scope.currentData() != "primary"
            or not self.native_input
            or len(app.screens()) != 1
            or screen is not self.screen_ref
        ):
            return None
        mode = supported(
            sys.platform, app.platformName(), platform.release(), os.environ
        )
        ratio = pixel_scale(
            mode, screen.devicePixelRatio(), screen.geometry(), self.canvas.image.size()
        )
        if not ratio:
            return None
        if mode == "windows":
            metrics = C.windll.user32.GetSystemMetrics
            if Q.QSize(metrics(0), metrics(1)) != self.canvas.image.size():
                return None
        self.scale = ratio
        return mode

    def capture_frame(self):
        if not self.pending_capture:
            return
        self.pending_capture = False
        try:
            if self.screen_ref is not W.QApplication.primaryScreen():
                raise RuntimeError
            self.canvas.image = self.frame(self.screen_ref)
            mode = self.eligible()
            if mode:
                self.native = (Windows if mode == "windows" else X11)()
        except (RuntimeError, OSError, AttributeError):
            self.native = None
        finally:
            self.show()
        self.canvas.update()
        if self.canvas.image.isNull():
            self.finish(
                "Capture unavailable. Check the desktop session and screen access."
            )
            return
        self.position.setText("Select a point in the preview to inspect it.")
        self.status.setText(
            "Panel only • No desktop pixels or input."
            if self.scope.currentData() == "demo"
            else "Supervised mode • Each action needs a separate confirmation."
            if self.native
            else "Preview only • Input needs opt-in and one local display at 100% or Windows at 200%."
        )
        self.sync()

    def pin(self, point):
        if (
            self.stream.isActive()
            or self.review
            or self.action
            or self.canvas.image.isNull()
        ):
            return
        self.marker.hide()
        self.ocr_mark = False
        if self.native:
            if not self.eligible():
                self.finish("Display changed. Capture again.")
                return
            point = tuple(v // self.scale * self.scale for v in point)
        x, y = point
        self.canvas.pin = point
        self.canvas.update()
        self.position.setText(f"Pinned at {x}, {y}. Inspect the magnified area.")
        region = self.canvas.image.copy(x - 33, y - 14, 66, 29)
        zoom = G.QPixmap.fromImage(region).scaled(132, 58)
        paint = G.QPainter(zoom)
        paint.setPen(G.QPen(G.QColor("#e64747"), 2))
        paint.drawEllipse(Q.QPoint(66, 28), 8, 8)
        paint.end()
        self.zoom.setPixmap(zoom)
        self.sync()

    def show_marker(self):
        if (
            self.action
            or self.review
            or self.ocr
            or not self.canvas.pin
            or self.scope.currentData() != "primary"
            or self.stream.isActive()
        ):
            return
        if not self.native:
            app = W.QApplication.instance()
            screen = app.primaryScreen()
            if (
                app.platformName() not in ("windows", "xcb")
                or len(app.screens()) != 1
                or screen is not self.screen_ref
                or screen.geometry().topLeft() != Q.QPoint(0, 0)
                or screen.geometry().size() * screen.devicePixelRatio()
                != self.canvas.image.size()
            ):
                self.status.setText(
                    "Check the pin in the preview. Desktop alignment is unavailable."
                )
                return
            self.scale = screen.devicePixelRatio()
        elif not self.eligible():
            return
        self.marker.show_at(*(round(v / self.scale) for v in self.canvas.pin))
        self.status.setText("Desktop pin visible for 3 seconds. No input requested.")

    def locate(self):
        command = ocr_command()
        query = self.word.text().strip()
        if self.stream.isActive() or self.review or self.action or self.pending_capture:
            return
        if not query or not command or self.ocr or self.canvas.image.isNull():
            self.status.setText(
                "Capture a frame and enter a short phrase for local search."
            )
            return
        exe, args, native_ocr = command
        self.canvas.pin = None
        self.marker.hide()
        self.canvas.update()
        self.zoom.clear()
        self.status.setText("Searching this frame locally…")
        job = self.ocr = Q.QProcess(self)
        self.sync()

        def end(success):
            if self.ocr is not job:
                return
            output = (
                bytes(job.readAllStandardOutput()).decode("utf-8", "replace")
                if success
                else ""
            )
            self.ocr = None
            if job.state() != Q.QProcess.NotRunning:
                job.kill()
                job.waitForFinished(1000)
            job.deleteLater()
            hit = find_word(
                output,
                query,
                self.canvas.image.width(),
                self.canvas.image.height(),
                windows_ocr=native_ocr,
            )
            if hit:
                self.pin(hit)
                self.ocr_mark = True
                self.status.setText(
                    "Text marked for guidance only. Select a point manually to review input."
                )
            elif not success:
                self.status.setText(
                    "Local recognition failed. Check the OCR engine and installed languages."
                )
            else:
                self.status.setText(
                    "No unique confident match. Pin the point manually."
                )
            self.sync()

        buf = Q.QBuffer()
        buf.open(Q.QIODevice.WriteOnly)
        if not self.canvas.image.save(buf, "PNG"):
            end(False)
            return
        job.finished.connect(
            lambda code, status: end(code == 0 and status == Q.QProcess.NormalExit)
        )
        job.errorOccurred.connect(lambda _: end(False))
        limits = Q.QTimer(job)
        limits.setSingleShot(True)
        limits.timeout.connect(lambda: end(False))
        limits.start(12000)
        job.start(exe, args)
        job.write(buf.data())
        job.closeWriteChannel()

    def sample(self, for_text):
        if (
            not self.native
            or not self.eligible()
            or not self.canvas.pin
            or not self.isVisible()
            or self.isMinimized()
        ):
            raise InterruptedError
        x, y = self.canvas.pin
        s = self.scale
        region = Q.QRect(x // s - 56, y // s - 32, 112, 64)
        pixels = Q.QRect(region.x() * s, region.y() * s, 112 * s, 64 * s)
        if (
            not self.canvas.image.rect().contains(pixels)
            or self.frameGeometry().intersects(region)
            or (
                self.bar is not None
                and self.bar.isVisible()
                and self.bar.frameGeometry().intersects(region)
            )
        ):
            raise InterruptedError
        frame = (
            self.screen_ref.grabWindow(0, *region.getRect())
            .toImage()
            .convertToFormat(G.QImage.Format_RGB32)
        )
        frame.setDevicePixelRatio(1)
        if frame.size() != pixels.size():
            raise InterruptedError
        state = self.native.state(self.canvas.pin)
        if state[-1] or not state[1] or not state[0]:
            raise InterruptedError
        matches = unchanged(
            self.baseline
            if self.baseline is not None
            else self.canvas.image.copy(pixels),
            frame,
            for_text,
            self.baseline is not None,
        )
        return state, matches, frame

    def prepare(self, typing, wheel=0):
        if self.ocr_mark or self.ocr:
            self.status.setText(
                "Text matches are guidance only. Select a point manually."
            )
            return
        if self.marker.isVisible():
            self.status.setText("Wait for the pin to disappear before reviewing input.")
            return
        text = self.text.text() if typing else ""
        if typing and not plain(text):
            self.status.setText(
                "Enter 1–60 plain characters. No shortcut or submission keys."
            )
            return
        try:
            state, matches, _ = self.sample(typing)
            if not matches:
                raise InterruptedError
        except (InterruptedError, RuntimeError, OSError):
            self.status.setText(
                "Target changed, near an edge or covered. Move the panel and recapture."
            )
            return
        self.review = (self.canvas.pin, state[1], text)
        self.pending_revision = self.initial["revision"]
        self.wheel = wheel
        x, y = self.canvas.pin
        action = f"Type “{text}”" if typing else "Left-click once"
        instruction = (
            "Click inside the field once" if typing else "Hover without clicking"
        )
        self.status.setText(
            f"{action} at {x}, {y}. {instruction} within 15 seconds. Hold still for 3 seconds."
        )
        self.confirm.setText("Confirm typing" if typing else "Confirm one left click")
        if wheel:
            direction = "up" if wheel > 0 else "down"
            self.status.setText(
                f"Scroll {direction} one notch at {x}, {y}. Hover within 15 seconds. Hold still for 3 seconds."
            )
            self.confirm.setText(f"Confirm one scroll {direction}")
        self.sync()

    def arm(self):
        if self.review is None or self.action:
            return
        try:
            if self.snapshot()["revision"] != self.pending_revision:
                raise InterruptedError
            state, matches, _ = self.sample(bool(self.review[2]))
            if not matches or state[1] != self.review[1]:
                raise InterruptedError
            self.action = Action(*self.review, time.monotonic())
        except (InterruptedError, RuntimeError, ValueError, OSError):
            self.finish("Approval expired. Recheck the target and preview.")
            return
        self.review = None
        self.sync()
        self.pulse.start()

    def tick(self):
        if not self.action:
            return
        try:
            state, matches, frame = self.sample(bool(self.action.text))

            def deliver(char):
                if self.snapshot()["revision"] != self.pending_revision:
                    raise InterruptedError
                latest, valid, _ = self.sample(bool(self.action.text))
                if (
                    not valid
                    or latest != state
                    or self.native.state(self.canvas.pin) != state
                    or time.monotonic() - self.action.last > 0.2
                ):
                    raise InterruptedError
                if self.wheel:
                    self.native.scroll(self.wheel)
                else:
                    self.native.emit(char)

            message = self.action.advance(state, matches, time.monotonic(), deliver)
            if self.action.done:
                # One fresh observation, never a silent retry or a claim of success.
                try:
                    _, same, _ = self.sample(False)
                    result = (
                        "No visible change confirmed."
                        if same
                        else "The target region changed."
                    )
                except (
                    InterruptedError,
                    RuntimeError,
                    OSError,
                    ValueError,
                    AttributeError,
                ):
                    result = "Target could not be observed again."
                self.finish(
                    result + " Check the result yourself before any further input."
                )
            else:
                if self.action.sent and self.baseline is None:
                    self.baseline = frame
                self.status.setText(message)
        except (InterruptedError, RuntimeError, OSError, ValueError, AttributeError):
            self.finish(
                "Canceled. Check the target for any partial input. Recapture before retrying."
            )
