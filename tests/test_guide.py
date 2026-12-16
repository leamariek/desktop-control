"""Run with QT_QPA_PLATFORM=offscreen. Never use real desktop capture or input."""

import unittest
from unittest.mock import Mock, patch

try:
    from desktop_control import guide
    from PyQt5.QtTest import QTest
except ImportError as exc:
    if not (exc.name or "").startswith("PyQt5"):
        raise
    guide = None


@unittest.skipIf(guide is None, "Optional PyQt5 is unavailable")
class GuideTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = guide.W.QApplication.instance() or guide.W.QApplication(
            ["guide-test", "-platform", "offscreen"]
        )
        if cls.app.platformName() != "offscreen":
            raise unittest.SkipTest("A synthetic offscreen display is required")

    def setUp(self):
        self.sent = []
        self.pin = (500, 310)
        self.state = (self.pin, 999, 888, False, False)

    def test_unsupported_desktops_are_preview_only(self):
        env = {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"}
        local = ("linux", "xcb", "linux")
        self.assertEqual(guide.supported(*local, env), "x11")
        self.assertIsNone(
            guide.supported("linux", "xcb", "5.15-microsoft-standard-WSL2", env)
        )
        for change in [
            {"WSL_INTEROP": "set"},
            {"DISPLAY": "host:0"},
            {"SSH_CONNECTION": "example"},
            {"XDG_SESSION_TYPE": "wayland"},
            {"WAYLAND_DISPLAY": "wayland-0"},
        ]:
            self.assertIsNone(guide.supported(*local, {**env, **change}))
        self.assertIsNone(guide.supported("darwin", "cocoa", "", {}))
        self.assertIsNone(
            guide.supported("win32", "windows", "", {"SESSIONNAME": "RDP"})
        )
        self.assertEqual(
            guide.supported("win32", "windows", "", {"SESSIONNAME": "Console"}),
            "windows",
        )

    def test_native_pixel_mapping_requires_exact_geometry(self):
        rect = guide.Q.QRect(0, 0, 1920, 1200)
        size = guide.Q.QSize(3840, 2400)
        self.assertEqual(guide.pixel_scale("windows", 2, rect, size), 2)
        self.assertEqual(guide.pixel_scale("x11", 1, rect, rect.size()), 1)
        for mode, scale in [(None, 2), ("x11", 2), ("windows", 1.5), ("windows", 1)]:
            self.assertIsNone(guide.pixel_scale(mode, scale, rect, size))
        self.assertIsNone(guide.pixel_scale("windows", 2, rect.translated(1, 0), size))

    def test_no_command_or_submission_characters(self):
        for text in (
            "",
            " ",
            "ok\n",
            "\t",
            "a;b",
            "python -c 'x'",
            "paste|run",
            "foo\rbar",
            "\x1b",
            "a" * 61,
        ):
            self.assertFalse(guide.plain(text), repr(text))
        self.assertTrue(guide.plain("test guide 1, version 2.0-beta"))

    def test_one_click_only_after_timeout(self):
        a = guide.Action(self.pin, 999, "", 0)
        for i in range(30):
            a.advance(self.state, True, i / 10, self.sent.append)
        self.assertEqual(self.sent, [])
        a.advance(self.state, True, 3.1, self.sent.append)
        self.assertEqual(self.sent, [None])
        self.assertRaises(
            InterruptedError, a.advance, self.state, True, 3.2, self.sent.append
        )
        self.assertEqual(self.sent, [None])

    def test_position_timeout_and_manual_focus(self):
        a = guide.Action(self.pin, 999, "", 0)
        outside = ((10, 20), 999, 888, False, False)
        for i in range(151):
            a.advance(outside, True, i / 10, self.sent.append)
        self.assertRaises(
            InterruptedError, a.advance, self.state, True, 15.1, self.sent.append
        )
        b = guide.Action(self.pin, 999, "ok", 0)
        b.advance((self.pin, 999, None, True, False), True, 0.1, self.sent.append)
        self.assertRaises(
            InterruptedError,
            b.advance,
            (self.pin, 999, None, False, False),
            True,
            0.2,
            self.sent.append,
        )
        self.assertEqual(self.sent, [])

    def test_cancel_on_changed_focus_target_mouse_button_pixels_or_delay(self):
        for state, same, time in [
            (((501, 310), *self.state[1:]), True, 0.1),
            ((self.pin, 123, 888, False, False), True, 0.1),
            ((self.pin, 999, 123, False, False), True, 0.1),
            ((self.pin, 999, 888, True, False), True, 0.1),
            ((self.pin, 999, 888, False, True), True, 0.1),
            (self.state, False, 0.1),
            (self.state, True, 3.1),
        ]:
            a = guide.Action(self.pin, 999, "", 0)
            a.advance(self.state, True, 0, self.sent.append)
            self.assertRaises(
                InterruptedError, a.advance, state, same, time, self.sent.append
            )
        self.assertEqual(self.sent, [])

    def test_text_needs_user_focus_and_checks_after_each_character(self):
        down = self.pin, 999, 888, True, False
        for cancel_after_one in (False, True):
            self.sent.clear()
            a = guide.Action(self.pin, 999, "ok", 0)
            for i in range(35):
                a.advance(self.state, True, i / 10, self.sent.append)
            self.assertEqual(self.sent, [])
            a.advance(down, True, 3.5, self.sent.append)
            for i in range(36, 67):
                a.advance(self.state, True, i / 10, self.sent.append)
            self.assertEqual(self.sent, ["o"])
            if cancel_after_one:
                self.assertRaises(
                    InterruptedError,
                    a.advance,
                    self.state,
                    False,
                    6.7,
                    self.sent.append,
                )
                self.assertEqual(self.sent, ["o"])
            else:
                a.advance(self.state, True, 6.7, self.sent.append)
                self.assertTrue(a.done)
                self.assertEqual(self.sent, ["o", "k"])

    def test_local_ocr_match_cannot_execute(self):
        header = "text\tconf\tleft\ttop\twidth\theight\n"
        entry = "Target\t98.0\t40\t50\t10\t10\n"
        self.assertEqual(guide.find_word(header + entry, "target", 100, 100), (45, 55))
        for rows in [
            entry * 2,
            entry.replace("98", "72"),
            entry.replace("40", "-1"),
            "broken",
        ]:
            self.assertIsNone(guide.find_word(header + rows, "target", 100, 100))

    def test_phrase_must_be_consecutive_and_unique(self):
        header = "line_num\ttext\tconf\tleft\ttop\twidth\theight\n"
        first = "1\tProject\t91\t10\t20\t30\t18\n"
        second = "1\tSettings\t92\t48\t20\t50\t18\n"
        query = "project SETTINGS"
        self.assertEqual(
            guide.find_word(header + first + second, query, 200, 100), (54, 29)
        )
        for rows in [
            first + second.replace("1\t", "2\t", 1),
            first + second.replace("92", "53"),
            first + second.replace("48", "143"),
            first + second.replace("20", "42"),
            (first + second) * 2,
        ]:
            self.assertIsNone(guide.find_word(header + rows, query, 200, 100))

    def test_text_mark_never_arms_input(self):
        ui = self.panel()
        ui.ocr_mark = True
        ui.native = Mock()
        ui.sync()
        self.assertFalse(ui.click.isEnabled())
        with patch.object(ui, "sample") as sample:
            ui.prepare(False)
            ui.prepare(True)
            ui.prepare(False, 1)
            sample.assert_not_called()
        self.assertIsNone(ui.review)
        ui.clear()
        self.assertFalse(ui.ocr_mark)

    def test_synthetic_phrase_recognized_if_installed(self):
        import os
        from pathlib import Path

        if not guide.ocr_command():
            self.skipTest("Optional OCR engine unavailable.")
        ui = self.panel()
        image = self.image(720, 140)
        painter = guide.G.QPainter(image)
        font = guide.G.QFont()
        if os.name == "nt":
            # Offscreen Windows Qt has no system font database by default.
            ttf = Path(os.environ["SystemRoot"]) / "Fonts" / "arial.ttf"
            if not ttf.is_file():
                painter.end()
                self.skipTest("Synthetic Windows font unavailable")
            identifier = guide.G.QFontDatabase.addApplicationFontFromData(
                ttf.read_bytes()
            )
            self.addCleanup(guide.G.QFontDatabase.removeApplicationFont, identifier)
            font.setFamily("Arial")
        font.setPixelSize(44)
        painter.setFont(font)
        painter.drawText(image.rect(), guide.Q.Qt.AlignCenter, "Project Settings")
        painter.end()
        self.assertNotEqual(image, self.image(720, 140))
        ui.canvas.image = image
        ui.word.setText("project settings")
        ui.locate()
        for _ in range(650):
            if not ui.ocr:
                break
            QTest.qWait(20)
        self.assertIsNone(ui.ocr)
        self.assertTrue(ui.ocr_mark, ui.status.text())
        x, y = ui.canvas.pin
        self.assertLess(abs(x - 360), 20)
        self.assertLess(abs(y - 70), 20)
        self.assertFalse(ui.click.isEnabled())
        ui.clear()
        self.assertTrue(ui.canvas.image.isNull())

    def image(self, w=112, h=64):
        image = guide.G.QImage(w, h, guide.G.QImage.Format_RGB32)
        image.fill(guide.G.QColor("white"))
        return image

    def test_pixel_change_and_caret(self):
        before = self.image()
        after = before.copy()
        for y in range(20, 42):
            after.setPixelColor(45, y, guide.G.QColor("black"))
        self.assertFalse(guide.unchanged(before, after))
        self.assertTrue(guide.unchanged(before, after, True))
        after.setPixelColor(70, 22, guide.G.QColor("black"))
        self.assertFalse(guide.unchanged(before, after, True))
        self.assertTrue(guide.unchanged(before, after, True, True))
        after.setPixelColor(70, 2, guide.G.QColor("black"))
        self.assertFalse(guide.unchanged(before, after, True, True))

    def panel(self):
        ui = guide.Guide(lambda: {"revision": 1})
        self.addCleanup(ui.close)
        ui.show()
        self.app.processEvents()
        self.assertTrue(ui.canvas.image.isNull())
        ui.canvas.image = self.image(1280, 800)
        ui.pin(self.pin)
        self.app.processEvents()
        return ui

    def test_preview_no_input_and_escape_clears(self):
        ui = self.panel()
        self.assertFalse(ui.click.isEnabled())
        self.assertFalse(ui.type_button.isEnabled())
        QTest.keyClick(ui, guide.Q.Qt.Key_Escape)
        self.app.processEvents()
        self.assertTrue(ui.canvas.image.isNull())
        self.assertIsNone(ui.canvas.pin)

    def test_transient_marker_prevents_input_and_clears(self):
        ui = self.panel()
        ui.native = native = Mock()
        with patch.object(ui, "eligible", return_value="x11"):
            ui.show_marker()
        self.assertTrue(ui.marker.isVisible())
        self.assertTrue(ui.marker.windowFlags() & guide.Q.Qt.WindowTransparentForInput)
        self.assertTrue(ui.marker.duration.isActive())
        ui.prepare(False)
        self.assertIsNone(ui.review)
        ui.clear()
        self.assertFalse(ui.marker.isVisible())
        native.emit.assert_not_called()

    def test_confirmation_and_kill_switch(self):
        ui = self.panel()
        ui.native = mock_native = Mock()
        ui.sample = Mock(return_value=(self.state, True, self.image()))
        ui.prepare(False)
        self.assertIsNotNone(ui.review)
        self.assertFalse(ui.pulse.isActive())
        mock_native.emit.assert_not_called()
        with patch.object(ui, "snapshot", return_value=ui.initial):
            ui.arm()
        self.assertTrue(ui.pulse.isActive())
        ui.sample.side_effect = InterruptedError
        ui.tick()
        self.assertFalse(ui.pulse.isActive())
        self.assertIsNone(ui.action)
        self.assertTrue(ui.canvas.image.isNull())
        mock_native.emit.assert_not_called()

    def test_stale_plan_prevents_action(self):
        ui = self.panel()
        ui.native = native = Mock()
        ui.sample = Mock(return_value=(self.state, True, self.image()))
        ui.prepare(False)
        with patch.object(ui, "snapshot", return_value={"revision": 2}):
            ui.arm()
        native.emit.assert_not_called()
        self.assertIsNone(ui.action)
        self.assertIsNone(ui.review)

    def test_one_shot_preview_with_synthetic_screen(self):
        ui = self.panel()
        screen = Mock()
        screen.grabWindow.return_value = guide.G.QPixmap.fromImage(
            self.image(1280, 800)
        )
        with (
            patch.object(guide.W.QApplication, "primaryScreen", return_value=screen),
            patch.object(ui, "eligible", return_value=None),
        ):
            ui.capture()
            screen.grabWindow.assert_not_called()
            ui.capture_frame()
            ui.capture_frame()
            screen.grabWindow.assert_called_once_with(0)
        self.assertIn("Preview only", ui.status.text())
        self.assertFalse(ui.click.isEnabled())
        self.assertFalse(ui.canvas.image.isNull())
        ui.stop.click()
        self.assertTrue(ui.canvas.image.isNull())

    def test_nearby_points_cannot_trigger_click(self):
        a = guide.Action(self.pin, 999, "", 0)
        for i in range(45):
            a.advance(((501, 310), *self.state[1:]), True, i / 10, self.sent.append)
        self.assertFalse(self.sent)

    def test_changed_target_during_revision_read(self):
        ui = self.panel()
        ui.native = native = Mock()
        native.state.return_value = self.state
        ui.sample = Mock(return_value=(self.state, True, self.image()))
        ui.prepare(False)
        ui.arm()
        ui.tick()
        ui.action.execute_at = 0
        ui.sample.side_effect = [
            (self.state, True, self.image()),
            (((501, 310), *self.state[1:]), True, self.image()),
        ]
        ui.tick()
        native.emit.assert_not_called()
        self.assertIsNone(ui.action)

    def test_one_wheel_notch_and_fresh_observation(self):
        ui = self.panel()
        ui.native = native = Mock()
        native.state.return_value = self.state
        ui.sample = Mock(return_value=(self.state, True, self.image()))
        ui.prepare(False, -1)
        ui.arm()
        ui.tick()
        ui.action.execute_at = 0
        ui.tick()
        native.scroll.assert_called_once_with(-1)
        native.emit.assert_not_called()
        self.assertIn("No visible change", ui.status.text())
        self.assertIsNone(ui.action)
