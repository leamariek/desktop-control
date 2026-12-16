"""Optional Windows panel shortcut. Register and close on Qt's GUI thread."""

import ctypes
from ctypes import wintypes
import logging
import sys


DEFAULT_SHORTCUT = "Ctrl+Space"
_MODIFIERS = {"CTRL": 0x02, "ALT": 0x01, "SHIFT": 0x04}
_MOD_NOREPEAT = 0x4000
_WM_HOTKEY = 0x0312
# Application IDs must stay below 0xC000. Don't reuse IDs for queued events.
_IDS = iter(range(0x4100, 0xC000))
_LOG = logging.getLogger(__name__)


def _parse(shortcut):
    """Limit global bindings to unambiguous keys. Leave Meta and F12 to Windows."""
    if not isinstance(shortcut, str) or not shortcut.isascii():
        return None
    *parts, key = (part.strip().upper() for part in shortcut.split("+"))
    modifiers = 0
    for part in parts:
        bit = _MODIFIERS.get(part)
        if not bit or modifiers & bit:
            return None
        modifiers |= bit
    if not modifiers & (_MODIFIERS["CTRL"] | _MODIFIERS["ALT"]):
        return None
    if modifiers == _MODIFIERS["ALT"] and key in ("SPACE", "F4"):
        return None
    if key == "SPACE":
        return modifiers, 0x20
    if len(key) == 1 and key.isalnum():
        return modifiers, ord(key)
    if key in {f"F{i}" for i in range(1, 12)}:
        return modifiers, 0x70 + int(key[1:]) - 1
    return None


def _user32():
    api = ctypes.WinDLL("user32", use_last_error=True)
    api.RegisterHotKey.argtypes = (
        wintypes.HWND,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.UINT,
    )
    api.RegisterHotKey.restype = wintypes.BOOL
    api.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
    api.UnregisterHotKey.restype = wintypes.BOOL
    return api


def register_hotkey(app, shortcut_string=DEFAULT_SHORTCUT, callback=None):
    """Return a handle to retain until quit, or None for app-local fallback.

    No alternate global shortcut is attempted if the requested one is busy.
    """
    keys = _parse(shortcut_string)
    if sys.platform != "win32" or not keys or not callable(callback):
        return None
    try:
        from PyQt5.QtCore import QAbstractNativeEventFilter, QThread, Qt

        if (
            app.platformName() != "windows"
            or app.thread() != QThread.currentThread()
            or app.testAttribute(Qt.AA_PluginApplication)
        ):
            return None
        api = _user32()
    except (ImportError, AttributeError, OSError, RuntimeError):
        return None

    modifiers, vk = keys
    hotkey_id = next(_IDS, None)
    if hotkey_id is None:
        return None

    class Hotkey(QAbstractNativeEventFilter):
        active = False

        def nativeEventFilter(self, event_type, message):
            if (
                not self.active
                or event_type not in (b"windows_dispatcher_MSG", b"windows_generic_MSG")
                or not message
            ):
                return False, 0
            # RegisterHotKey(NULL, ...) posts to the registering thread.
            msg = wintypes.MSG.from_address(int(message))
            if (
                msg.message != _WM_HOTKEY
                or msg.hWnd
                or msg.wParam != hotkey_id
                or msg.lParam != (vk << 16 | modifiers)
            ):
                return False, 0
            try:
                callback()
            except Exception:
                # Exceptions escaping a PyQt virtual method can terminate the app.
                _LOG.error("The panel could not respond to the Windows shortcut.")
            return True, 0

        def close(self):
            if not self.active:
                return
            self.active = False
            try:
                if not api.UnregisterHotKey(None, hotkey_id):
                    _LOG.warning("Windows did not confirm shortcut release.")
            finally:
                app.removeNativeEventFilter(self)
                try:
                    app.aboutToQuit.disconnect(self.close)
                except (RuntimeError, TypeError):
                    pass

    handle = Hotkey()
    try:
        if not api.RegisterHotKey(None, hotkey_id, modifiers | _MOD_NOREPEAT, vk):
            return None
        handle.active = True
        app.installNativeEventFilter(handle)
        app.aboutToQuit.connect(handle.close)
    except (AttributeError, OSError, RuntimeError, TypeError):
        handle.close()
        return None
    return handle
