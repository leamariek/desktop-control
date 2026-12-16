"""Simulate Windows notifications without ever registering a desktop shortcut."""

import ctypes
from ctypes import wintypes
import unittest
from unittest.mock import Mock, patch

from desktop_control import hotkey

try:
    from PyQt5 import QtCore, sip
except ImportError:
    QtCore = None


class ShortcutTests(unittest.TestCase):
    def test_default_and_custom_keys(self):
        self.assertEqual(hotkey.DEFAULT_SHORTCUT, "Ctrl+Space")
        self.assertEqual(hotkey._parse(hotkey.DEFAULT_SHORTCUT), (2, 32))
        self.assertEqual(hotkey._parse("ctrl + Alt + j"), (3, ord("J")))
        self.assertEqual(hotkey._parse("Shift+Ctrl+9"), (6, ord("9")))
        self.assertEqual(hotkey._parse("Alt+F11"), (1, 0x7A))

    def test_unsupported_keys_do_not_attempt_registration(self):
        with patch.object(hotkey, "_user32") as api:
            for keys in (
                None,
                "",
                "A",
                "Shift+Z",
                "Ctrl++",
                "Ctrl+Ctrl+A",
                "Meta+S",
                "Alt+F4",
                "Alt+Space",
                "Ctrl+F12",
                "Ctrl+é",
                "Ctrl+K, Ctrl+A",
            ):
                with self.subTest(keys=keys):
                    self.assertIsNone(hotkey._parse(keys))
                    self.assertIsNone(hotkey.register_hotkey(Mock(), keys, Mock()))
            api.assert_not_called()

    def test_non_windows_fallback(self):
        with (
            patch.object(hotkey.sys, "platform", "linux"),
            patch.object(hotkey, "_user32") as api,
        ):
            self.assertIsNone(hotkey.register_hotkey(Mock(), callback=Mock()))
            api.assert_not_called()


@unittest.skipUnless(QtCore, "Optional PyQt5 runtime required")
class HotkeyFilterTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.app = Mock()
        self.app.platformName.return_value = "windows"
        self.app.thread.return_value = QtCore.QThread.currentThread()
        self.app.testAttribute.return_value = False
        self.callback = Mock()
        self.enterContext(patch.object(hotkey, "_user32", return_value=self.api))
        self.enterContext(patch.object(hotkey.sys, "platform", "win32"))

    def install(self):
        handle = hotkey.register_hotkey(self.app, callback=self.callback)
        self.assertIsInstance(handle, QtCore.QAbstractNativeEventFilter)
        self.addCleanup(handle.close)
        self.app.installNativeEventFilter.assert_called_once_with(handle)
        hwnd, self.identifier, flags, vk = self.api.RegisterHotKey.call_args.args
        self.assertEqual((hwnd, flags, vk), (None, 0x4002, 0x20))
        return handle

    def notify(self, handle, event=b"windows_dispatcher_MSG", **fields):
        args = dict(message=0x0312, wParam=self.identifier, lParam=(0x20 << 16) | 2)
        msg = wintypes.MSG(**(args | fields))
        return handle.nativeEventFilter(
            QtCore.QByteArray(event), sip.voidptr(ctypes.addressof(msg))
        )

    def test_only_dispatch_our_registered_chord(self):
        handle = self.install()
        for fields in (
            {"message": 0x0100},
            {"event": b"other"},
            {"hWnd": 1},
            {"wParam": self.identifier + 1},
            {"lParam": 0x200004},
        ):
            self.assertEqual(self.notify(handle, **fields), (False, 0))
        self.assertEqual(
            handle.nativeEventFilter(b"windows_dispatcher_MSG", None), (False, 0)
        )
        self.callback.assert_not_called()
        self.assertEqual(self.notify(handle), (True, 0))
        self.callback.assert_called_once_with()

    def test_qt5_thread_hotkey_uses_generic_event_on_windows(self):
        handle = self.install()
        self.assertEqual(self.notify(handle, event=b"windows_generic_MSG"), (True, 0))
        self.callback.assert_called_once_with()

    def test_quit_releases_once_and_ignores_late_events(self):
        handle = self.install()
        self.app.aboutToQuit.connect.call_args.args[0]()
        handle.close()
        self.api.UnregisterHotKey.assert_called_once_with(None, self.identifier)
        self.app.removeNativeEventFilter.assert_called_once_with(handle)
        self.assertEqual(self.notify(handle), (False, 0))
        self.callback.assert_not_called()

    def test_busy_shortcut_is_left_alone(self):
        self.api.RegisterHotKey.return_value = False
        self.assertIsNone(hotkey.register_hotkey(self.app, "Ctrl+Alt+J", self.callback))
        self.api.RegisterHotKey.assert_called_once()
        self.api.UnregisterHotKey.assert_not_called()
        self.app.installNativeEventFilter.assert_not_called()

    def test_failed_filter_install_releases_registration(self):
        self.app.installNativeEventFilter.side_effect = RuntimeError("Unavailable")
        self.assertIsNone(hotkey.register_hotkey(self.app, "Ctrl+Space", self.callback))
        self.api.UnregisterHotKey.assert_called_once_with(
            None, self.api.RegisterHotKey.call_args.args[1]
        )

    def test_offscreen_and_non_gui_threads_skip_registration(self):
        self.app.platformName.return_value = "offscreen"
        self.assertIsNone(hotkey.register_hotkey(self.app, callback=self.callback))
        self.app.platformName.return_value = "windows"
        self.app.thread.return_value = None
        self.assertIsNone(hotkey.register_hotkey(self.app, callback=self.callback))
        self.api.RegisterHotKey.assert_not_called()

    def test_callback_failure_does_not_escape_native_filter(self):
        handle = self.install()
        self.callback.side_effect = RuntimeError("Simulated failure")
        with self.assertLogs("desktop_control.hotkey", "ERROR"):
            self.assertEqual(self.notify(handle), (True, 0))
