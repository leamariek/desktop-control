"""Local, explicit window selection. Never route unrecognized input to native controls."""

import atexit, sys, os, json, time, re, threading
from pathlib import Path

from . import speech
from .worker import Worker, validate_reply
from hashlib import sha256

d = Path(__file__).resolve().parent
windows = sys.platform == "win32"
_worker = Worker()
atexit.register(_worker.close)


def snapshot():
    source = Path(__file__).resolve()
    return {"revision": sha256(source.read_bytes()).hexdigest(), "file": str(source)}


def request(req, cancel=None, only=None):
    payload = json.dumps(
        dict(req, self=os.getpid(), only=only), allow_nan=False
    ).encode("ascii")
    if windows:
        if os.environ.get("SESSIONNAME", "").lower() != "console":
            raise ValueError("Console required")
        exe = (
            Path(os.environ["SystemRoot"])
            / "System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        cmd = [
            str(exe),
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (d / "access_windows.ps1").read_text(),
        ]
        return _worker.call(cmd, payload, cancel)
    else:
        cmd = ["/usr/bin/python3", "-IB", str(d / "access_linux.py")]
    raw = speech._run(
        cmd,
        9,
        "Accessibility unavailable. Check the selected window.",
        pcm=payload,
        cancel=cancel,
    )
    return validate_reply(json.loads(raw.decode("utf-8-sig")))


def safe_name(t):
    return (
        isinstance(t, str)
        and len(t) <= 110
        and t.isprintable()
        and not re.search(
            r"(?i)terminal|console|shell|password|login|log in|sign in|keychain|vault|authentication|credential|passcode|secret|credit card|payment|bank|verification code|security code|private key|API key|pin code",
            t,
        )
    )


def windows_list(event, only=None):
    return [
        w
        for w in request({"op": "windows"}, event, only)["windows"]
        if safe_name(w["title"])
        and w["title"] not in ("desktop-control", "Desktop Guide", "Program Manager")
    ]


def foreground():
    """Remember only the foreground process and handle at a Windows shortcut."""
    if not windows:
        return None
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("user32", use_last_error=True)
    api.GetForegroundWindow.restype = wintypes.HWND
    api.GetWindowThreadProcessId.argtypes = (
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    )
    handle = api.GetForegroundWindow()
    pid = wintypes.DWORD()
    if not handle or not api.GetWindowThreadProcessId(handle, ctypes.byref(pid)):
        return None
    if not pid.value or pid.value == os.getpid():
        return None
    return pid.value, int(handle)


def resolve_foreground(event, reference):
    pid, handle = reference
    matches = [
        w
        for w in windows_list(event, only=pid)
        if w["pid"] == pid and w.get("handle") == handle
    ]
    return matches if len(matches) == 1 else []


DISPLAY_OPTIONS = frozenset(
    ("dark mode", "show grid", "wrap text", "line numbers", "show ruler")
)


def inspect(target, cancel):
    if not safe_name(target["title"]):
        raise ValueError
    return [
        x
        for x in request(dict(op="inspect", window=target), cancel)["items"]
        if safe_name(x["name"])
        and (
            x["kind"] != "toggle"
            or (
                x["name"].casefold() in DISPLAY_OPTIONS
                and type(x.get("checked")) is bool
            )
        )
        and (
            x["kind"] != "click"
            or x["name"].lower()
            in (
                "back",
                "next",
                "previous",
                "forward",
                "zoom in",
                "zoom out",
                "find next",
                "find previous",
            )
        )
    ]


def match(items, kind, label):
    hits = [
        x
        for x in items
        if x["kind"] == kind and (not label or x["name"].casefold() == label.casefold())
    ]
    if len(hits) != 1:
        raise ValueError("Choose a single accessible control by its label.")
    return hits[0]


def parse(text):
    t = text.strip()
    if m := re.fullmatch(
        r"(?i)(?:turn|switch) (on|off) (?:the )?([a-z ]{1,40})[.?!]?", t
    ):
        if m[2].casefold() not in DISPLAY_OPTIONS:
            raise ValueError("Only supported display settings can be changed.")
        return "toggle", m[2], "", 1 if m[1].lower() == "on" else -1
    if m := re.fullmatch(r"(?i)(?:highlight|open) (?:the )?(.{1,70}?) tab[.?!]?", t):
        return "tab", m[1], "", 0
    if m := re.fullmatch(
        r"(?i)(?:click|press) (?:the )?([a-z ]{1,40}?)(?: button)?[.?!]?", t
    ):
        return "click", m[1], "", 0
    if m := re.fullmatch(r"(?i)scroll (up|down)(?: in (.{1,55}?))?[.?!]?", t):
        return "scroll", m[2] or "", "", 1 if m[1].lower() == "down" else -1
    if m := re.fullmatch(
        r"(?i)(?:type|write)(?: (?:in|into) ([^:]{1,55}):)? (.{1,140})", t
    ):
        if not m[1] and re.match(r"(?i)^(?:in|into) [^:]+:", m[2]):
            raise ValueError("Check the field label and text length.")
        value = m[2].strip()
        if (
            value.isprintable()
            and value
            and value[0] not in "=+-@"
            and safe_name(value)
        ):
            return "type", m[1] or "", value, 0
    raise ValueError("Try “Type hello”, “Click Next” or “Scroll down”.")


class Review:
    def __init__(self, target, text, event, *, previous=None):
        self.window = target
        self.expected = ""
        self.undo = False
        if previous is None:
            kind, label, self.text, self.direction = parse(text)
            self.item = match(inspect(target, event), kind, label)
        else:
            if (
                previous.window != target
                or previous.item["kind"] != "type"
                or not previous.text
                or not previous.verified
                or previous.undo
                or previous.version != snapshot()
                or event.is_set()
            ):
                raise ValueError("Previous write is unavailable")
            self.undo = text is None
            self.expected = previous.text
            self.text = previous.expected if self.undo else text
            if not self.undo and (
                parse("Type " + text)[2] != text or text == self.expected
            ):
                raise ValueError("Check the new text")
            self.direction = 0
            self.item = previous.item.copy()
            rows = request(
                dict(
                    op="inspect", window=target, item=self.item, expected=self.expected
                ),
                event,
            )["items"]
            if [i for i in rows if i == self.item] != [self.item]:
                raise ValueError("The field changed")
        self.verified = False
        self.version = snapshot()
        self.expires = time.time() + 30
        self.used = False
        self.lock = threading.Lock()

    def execute(self, event):
        if self.item["kind"] == "toggle" and (
            self.item["name"].casefold() not in DISPLAY_OPTIONS
            or self.direction not in (-1, 1)
        ):
            raise ValueError("Unsupported setting")
        with self.lock:
            if (
                self.used
                or event.is_set()
                or self.expires < time.time()
                or self.version != snapshot()
            ):
                raise ValueError("Expired")
            self.used = True
        result = request(
            dict(
                op="apply",
                item=self.item,
                expected=self.expected,
                text=self.text,
                direction=self.direction,
                window=self.window,
                file=self.version["file"],
                digest=self.version["revision"],
                expires=self.expires,
            ),
            event,
        )["result"]
        self.verified = result == "verified" and not event.is_set()
        return result
