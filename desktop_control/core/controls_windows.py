"""Controls on the screen, read through UI Automation. The names of the roles are those of the Linux reader,
so that the guard judges both alike.

One request brings a window's controls with everything the guard needs. Nothing raises.
"""
from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes

from .controls_linux import MAX_NAME, OPENERS
from .model import Control, Frame

ROLES = {
    50000: "button", 50002: "check box", 50003: "combo box", 50004: "entry", 50005: "link", 50006: "image",
    50007: "list item", 50008: "list", 50009: "popup menu", 50010: "menu bar", 50011: "menu item", 50013: "radio button",
    50014: "scroll bar", 50015: "slider", 50016: "spin button", 50017: "status bar", 50018: "page tab list",
    50019: "page tab", 50020: "label", 50021: "tool bar", 50023: "tree", 50024: "tree item", 50026: "group",
    50028: "table", 50029: "table cell", 50030: "document web", 50031: "button", 50032: "window", 50033: "panel",
    50034: "heading", 50035: "table cell", 50036: "table", 50037: "title bar", 50038: "separator",
}
CONTROLS = (50000, 50002, 50003, 50004, 50005, 50007, 50011, 50013, 50015, 50016, 50019, 50024, 50029, 50031, 50032)
NAME, KIND, BOX, PASSWORD, OFFSCREEN, READ_ONLY, CLASS, ARIA = 30005, 30003, 30001, 30019, 30022, 30046, 30012, 30102
ARIA_ROLE, RUNTIME = 30101, 30000
INVOKE, TOGGLE, SELECT, EXPAND, VALUE, MODAL = 30031, 30041, 30036, 30028, 30043, 30077
# Not Outlook: in a list of mails Delete deletes mail.
WRITERS = frozenset({"winword.exe", "excel.exe", "powerpnt.exe", "soffice.bin"})
BROWSERS = frozenset({"msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe"})
# Kinds left out by the class of the window: Excel's cells and Explorer's rows and entries would fill the list.
# The AI sees them in the picture, and `probe` still identifies a click there.
LEFT_OUT = {"XLMAIN": (50029,), "CabinetWClass": (50004, 50007)}
DESKTOP = "#32769"      # the class of the root of UI Automation
MOST = 300

_thread = threading.local()


def _automation():
    """UI Automation for this thread, and the request that fetches all properties at once."""
    if not hasattr(_thread, "made"):
        import sys
        if "comtypes" not in sys.modules:
            sys.coinit_flags = 0      # any thread may use what another one found
        import comtypes
        import comtypes.client
        comtypes.CoInitializeEx(0)
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as u
        auto = comtypes.client.CreateObject("{e22ad333-b25f-460c-83d0-0581107395c9}", interface=u.IUIAutomation2)
        auto.ConnectionTimeout, auto.TransactionTimeout = 700, 1200
        request = auto.CreateCacheRequest()
        for each in (NAME, KIND, BOX, PASSWORD, OFFSCREEN, CLASS, ARIA, ARIA_ROLE, RUNTIME, INVOKE, TOGGLE, SELECT,
                     EXPAND, VALUE, READ_ONLY, MODAL):
            request.AddProperty(each)
        _thread.made = auto, request, _wanted(auto), u
    return _thread.made


def _wanted(auto) -> dict:
    """The search for controls by the class of the window, None for any other class."""
    shown = auto.CreatePropertyCondition(OFFSCREEN, False)
    return {cls: auto.CreateAndCondition(auto.CreateOrConditionFromArray(
        [auto.CreatePropertyCondition(KIND, k) for k in CONTROLS if k not in LEFT_OUT.get(cls, ())]), shown)
        for cls in (None, *LEFT_OUT)}


def _editable(element) -> bool:
    """Whether Word's editor takes typing: a message being written, not a mail being read. Unknown is no."""
    try:
        pattern = element.GetCurrentPattern(10014)       # the text pattern
        if not pattern:
            return False
        text = pattern.QueryInterface(_automation()[3].IUIAutomationTextPattern)
        return text.DocumentRange.GetAttributeValue(40015) is False      # IsReadOnly of the whole text
    except Exception:
        return False


def process_name(pid: int | None) -> str:
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid or 0)
    if not handle:
        return ""
    try:
        size, name = wintypes.DWORD(1024), ctypes.create_unicode_buffer(1024)
        kernel.QueryFullProcessImageNameW(wintypes.HANDLE(handle), 0, name, ctypes.byref(size))
        return os.path.basename(name.value).lower()
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


class Reader:
    def __init__(self) -> None:
        self.complete = False
        self.origin = (0, 0)      # the top left corner of the chosen screen: boxes count from there
        self._last = (None, "focus")    # the focused field last judged by `_field`, and its kind

    # `active` is (process id, box, window handle) as WinBody.active_info gives it

    def controls(self, frame: Frame, active=None) -> list[Control]:
        self.complete = False
        try:
            auto, request, wanted, u = _automation()
            found: list[Control] = []
            cut = False
            for handle in active[2] if active and len(active) > 2 else ():
                root = auto.ElementFromHandleBuildCache(handle, request)
                if (top := self._control(root, frame, "uia")) and top.role in ("dialog",):
                    found.append(top)
                kinds = wanted.get(root.GetCachedPropertyValue(CLASS), wanted[None])
                every = root.FindAllBuildCache(u.TreeScope_Descendants, kinds, request)
                cut |= every.Length > MOST
                for i in range(min(every.Length, MOST)):
                    control = self._control(every.GetElement(i), frame, "uia")
                    if control is not None and control.box[2] > 1 and control.box[3] > 1:
                        found.append(control)
            self.complete = not cut
            return [Control(n, c.role, c.name, c.box, c.source) for n, c in enumerate(found[:MOST], 1)]
        except Exception:
            return []

    def _control(self, element, frame: Frame, source: str) -> Control | None:
        get = element.GetCachedPropertyValue
        role = ROLES.get(int(get(KIND)), "unknown")
        if get(PASSWORD):
            role = "password text"
        elif role == "window" and (get(MODAL) is True or get(CLASS) == "#32770"):
            role = "dialog"
        elif role in ("entry", "group", "panel", "unknown") and "multiline=true" in (aria := str(get(ARIA) or "")) \
                and "readonly=true" not in aria:
            role = "text area"      # a page's own text box, such as the body of a mail in Gmail, comes as a group
        elif role == "document web" and (
                get(VALUE) and not get(READ_ONLY) or get(CLASS) == "_WwG" and _editable(element)):
            role = "text area"      # an editor calls its page a document; Word's, also Outlook's, has no value
            # and counts only while it takes typing: in a mail being read, Delete deletes the mail
        box = get(BOX)
        if not box:
            return None
        x, y, w, h = box[0] - self.origin[0], box[1] - self.origin[1], box[2], box[3]
        name = " ".join(str(get(NAME) or "").split())[:MAX_NAME]
        s = frame.scale
        return Control(0, role, name, (round(x / s), round(y / s), round(w / s), round(h / s)), source)

    @staticmethod
    def _acts(element) -> bool:
        return any(element.GetCachedPropertyValue(p) for p in (INVOKE, TOGGLE, SELECT, EXPAND))

    def probe(self, frame: Frame, x: int, y: int, active=None) -> Control | None:
        try:
            auto, request, _, u = _automation()
            at = u.tagPOINT(round(x * frame.scale) + self.origin[0], round(y * frame.scale) + self.origin[1])
            element = auto.ElementFromPointBuildCache(at, request)
            first = self._control(element, frame, "probe" if self._acts(element) else "probe-static")
            if first is None:
                return None
            walker, best = auto.ControlViewWalker, first
            for _ in range(4):      # the button around a label
                if self._acts(element) and (best.name or best.role == "text area"):
                    break
                element = walker.GetParentElementBuildCache(element, request)
                if not element:
                    break
                outer = self._control(element, frame, "probe")
                if outer and self._acts(element) and outer.name:
                    best = outer
                    break
            if best.role in ("group", "panel", "label", "unknown") and (field := self._field_under(auto, u, request, frame, x, y, active)):
                best = field      # a hint drawn over an empty text box, as in Gmail: the click goes into the box
            if best.name.strip().lower() in OPENERS and not self._writing(auto, u, active):
                best = Control(0, best.role, best.name, best.box, "probe-opener")
            return best
        except Exception:
            return None

    def _field_under(self, auto, u, request, frame: Frame, x: int, y: int, active) -> Control | None:
        """The text box that holds an image point, the smallest one, or None."""
        if not active or len(active) < 3 or not active[2]:
            return None
        boxes = auto.ElementFromHandle(active[2][0]).FindAllBuildCache(
            u.TreeScope_Descendants, auto.CreateAndCondition(auto.CreatePropertyCondition(KIND, 50004),
                                                             auto.CreatePropertyCondition(OFFSCREEN, False)), request)
        held = []
        for i in range(min(boxes.Length, 60)):
            field = self._control(boxes.GetElement(i), frame, "probe-static")
            if field and field.role in ("entry", "text area") and field.box[0] <= x < field.box[0] + field.box[2] \
                    and field.box[1] <= y < field.box[1] + field.box[3]:
                held.append(field)
        return min(held, key=lambda f: f.box[2] * f.box[3]) if held else None

    def _writing(self, auto, u, active) -> bool:
        """Whether a window shows a message being written: a field of several lines. Unknown counts as yes.

        A browser's own address bar and a page's search field are always there and say nothing.
        """
        if not active or len(active) < 3 or not active[2]:
            return True
        _, request, _, _ = _automation()
        root = auto.ElementFromHandle(active[2][0])
        root = root.FindFirst(u.TreeScope_Descendants, auto.CreatePropertyCondition(KIND, 50030)) or root
        open_ = auto.CreateAndCondition(auto.CreatePropertyCondition(READ_ONLY, False), auto.CreatePropertyCondition(VALUE, True))
        found = root.FindAllBuildCache(u.TreeScope_Descendants, open_, request)
        for i in range(found.Length):
            element = found.GetElement(i)
            field = self._control(element, Frame(0, 1, 1, b"", 1.0, 0.0, ""), "uia")
            if field and field.box[2] > 1 and (field.role == "text area" or (field.role == "entry" and self._lines(element))):
                return True
        return False

    def focus(self, frame: Frame, active=None) -> Control | None:
        try:
            auto, request, _, _ = _automation()
            element = auto.GetFocusedElementBuildCache(request)
            control = self._control(element, frame, "focus")
            program = process_name(active[0]) if active else ""
            if program in WRITERS and control and control.role not in ("button", "dialog"):
                return Control(0, "document text", "", (0, 0, 0, 0), "focus-document")
            if control and control.role == "entry" and self._lines(element):
                control = Control(0, "text area", control.name, control.box, "focus")
            if not control or control.role not in ("entry", "text area"):
                return control
            key = element.GetCachedPropertyValue(RUNTIME)
            key = (tuple(key), control.role, program) if isinstance(key, (tuple, list)) and key else None
            source = self._last[1] if key is not None and key == self._last[0] else \
                self._field(auto, request, element, control.role, program)
            self._last = key, source
            return Control(0, control.role, "" if source == "focus-document" else control.name, control.box, source)
        except Exception:
            return None

    @staticmethod
    def _field(auto, request, element, role: str, program: str) -> str:
        """What kind of field has the keyboard, as the source of `focus`. Unknown stays `focus`.

        `focus-document`: a rename box in Explorer's list or tree. `focus-search`: a search field, or a
        browser's own single-line field such as the address bar. `focus-page`: any other field inside a page.
        The walk counts as complete only when it reaches the desktop; a field cut off on the way stays `focus`.
        """
        try:
            if "searchbox" in str(element.GetCachedPropertyValue(ARIA_ROLE) or "").lower().split():
                return "focus-search"
            walker, listed = auto.ControlViewWalker, False
            for level in range(1, 40):
                parent = walker.GetParentElementBuildCache(element, request)
                if not parent:
                    if element.GetCachedPropertyValue(CLASS) != DESKTOP:
                        return "focus"      # detached or stale: its surroundings were not read
                    break
                element = parent
                kind = int(element.GetCachedPropertyValue(KIND))
                if kind == 50030:
                    return "focus-page"
                # Explorer's rename box hangs below the item, or below its list or tree.
                listed |= level <= 3 and kind in (50007, 50008, 50023, 50024)
            else:
                return "focus"
        except Exception:
            return "focus"
        if listed and role == "entry" and program == "explorer.exe":
            return "focus-document"
        return "focus-search" if program in BROWSERS and role == "entry" else "focus"

    @staticmethod
    def _lines(element) -> bool:
        """Whether a classic edit field takes several lines."""
        handle = element.CurrentNativeWindowHandle
        return bool(handle and ctypes.windll.user32.GetWindowLongW(wintypes.HWND(handle), -16) & 0x0004)

    def caret(self, frame: Frame, active=None) -> tuple[int, int, int] | None:
        """Where the text cursor is: left, top, height in pixels of the chosen screen."""
        class Info(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD), *((n, wintypes.HWND) for n in (
                "active", "focus", "capture", "menu", "move", "caret")), ("rect", wintypes.RECT)]

        try:
            user = ctypes.windll.user32
            info = Info(ctypes.sizeof(Info))
            user.GetForegroundWindow.restype = wintypes.HWND
            thread = user.GetWindowThreadProcessId(wintypes.HWND(user.GetForegroundWindow()), None)
            if user.GetGUIThreadInfo(thread, ctypes.byref(info)) and info.caret and info.rect.bottom > info.rect.top:
                at = wintypes.POINT(info.rect.left, info.rect.top)
                user.ClientToScreen(wintypes.HWND(info.caret), ctypes.byref(at))
                return at.x - self.origin[0], at.y - self.origin[1], info.rect.bottom - info.rect.top
            auto, _, _, u = _automation()
            pattern = auto.GetFocusedElement().GetCurrentPattern(10024)
            if not pattern:
                return None
            _, span = pattern.QueryInterface(u.IUIAutomationTextPattern2).GetCaretRange()
            boxes = span.GetBoundingRectangles()
            if not boxes:
                span.ExpandToEnclosingUnit(u.TextUnit_Character)
                boxes = span.GetBoundingRectangles()
            return (int(boxes[0]) - self.origin[0], int(boxes[1]) - self.origin[1], int(boxes[3])) if boxes else None
        except Exception:
            return None
