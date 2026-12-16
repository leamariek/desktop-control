"""Local bar behavior with an isolated window catalog and no desktop access."""

import os
import tempfile
from pathlib import Path
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5 import QtCore, QtWidgets
from PyQt5.QtTest import QTest
from desktop_control import access, control, tasks


class Commands(unittest.TestCase):
    def setUp(self):
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.target = dict(title="Garden notes", pid=9)
        self.bar = control.Desktop()
        self.bar.show()
        self.addCleanup(self.bar.close)
        self.items = [
            dict(name="Note", kind="type", id="editor"),
            dict(name="Settings", kind="tab", id="settings", position="80,120"),
        ]
        for method, value in (("windows_list", [self.target]), ("inspect", self.items)):
            mock = patch.object(access, method, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def wait(self):
        end = time.monotonic() + 2
        while self.bar.busy() and time.monotonic() < end:
            QTest.qWait(10)
        self.assertFalse(self.bar.busy())

    def send(self, text):
        self.bar.field.setText(text)
        self.bar.submit()
        self.wait()

    def test_first_action_survives_picker(self):
        self.send("Type in Note: Tulips")
        p = self.bar
        self.assertTrue(p.picker)
        act = p.picker.actions()[0]
        p.picker.close()
        act.trigger()
        self.wait()
        self.assertEqual(p.review.text, "Tulips")
        self.assertFalse(p.review.used)

    def test_summon_requires_explicit_choice(self):
        with (
            patch.object(access, "foreground", return_value=(9, 112)),
            patch.object(self.bar, "isActiveWindow", return_value=False),
            patch.object(
                access, "resolve_foreground", return_value=[self.target]
            ) as resolver,
        ):
            self.bar.shortcut_summon()
            resolver.assert_not_called()
            self.assertIsNone(self.bar.selected)
            self.send("Use this window")
            self.assertEqual(self.bar.selected, self.target)
            self.assertIsNone(self.bar.review)
            self.assertIsNone(self.bar.foreground_ref)

    def test_initial_questions_keep_the_request_after_selection(self):
        self.items.append(
            dict(id="dark", name="Dark mode", kind="toggle", checked=False)
        )
        for text, target in (
            ("Where do I turn on dark mode?", "dark"),
            ("Where is the Settings tab?", "settings"),
            ("Show me the Note field", "editor"),
        ):
            self.bar.cancel_current()
            self.send(text)
            self.assertIsNotNone(self.bar.picker)
            choice = self.bar.picker.actions()[0]
            self.bar.picker.close()
            choice.trigger()
            self.wait()
            self.assertEqual(self.bar.pointed.item["id"], target)
            self.assertIsNone(self.bar.review)

    def test_late_picker_signal_after_stop(self):
        self.send("Control a window")
        action = self.bar.picker.actions()[0]
        self.bar.cancel_current()
        action.trigger()
        self.wait()
        self.assertIsNone(self.bar.selected)

    def test_long_review_is_visible_and_exact(self):
        value = "Q" * 105
        self.send("In Garden notes, type in Note: " + value)
        self.assertEqual(self.bar.review.text, value)
        self.assertIn(value, self.bar.note.text())
        self.assertGreater(
            self.bar.note.height(), self.bar.note.fontMetrics().height() * 2
        )
        self.assertTrue(self.bar.info.rect().contains(self.bar.act.geometry()))
        self.assertFalse(self.bar.grab().isNull())

    def test_handoff_is_bounded_and_reviewed_again(self):
        dest = dict(title="Garden review", pid=22)
        with (
            patch.object(
                access, "request", return_value={"result": "verified"}
            ) as writes,
            patch.object(
                access, "windows_list", return_value=[self.target, dest]
            ) as windows,
        ):
            self.send(
                'In Garden notes, type in Note: "Tulips" then in Garden review, open Settings'
            )
            self.confirm()
            self.assertIsNone(self.bar.last_write)
            self.assertIsNone(self.bar.selected)
            self.assertTrue(self.bar.handoff)
            self.assertEqual(windows.call_count, 1)
            self.confirm()
            self.assertEqual(self.bar.review.window, dest)
            self.assertEqual(writes.call_count, 1)
            self.confirm()
            self.assertEqual(writes.call_count, 2)
            self.assertEqual(writes.call_args.args[0]["window"], dest)
            self.assertEqual(writes.call_args.args[0]["text"], "")

    def test_handoff_rejects_stop_and_missing_destination(self):
        for stop in (True, False):
            with patch.object(
                access, "request", return_value={"result": "verified"}
            ) as writes:
                self.send(
                    'In Garden notes, type in Note: "Tulips" then in Missing, open Settings'
                )
                self.confirm()
                if stop:
                    late = self.bar.action
                    self.bar.stop.click()
                    late()
                else:
                    self.confirm()
                    self.bar.act.click()
                    self.wait()
                    self.assertIsNone(self.bar.picker)
                self.assertIsNone(self.bar.review)
                self.assertIsNone(self.bar.selected)
                self.assertEqual(writes.call_count, 1)

    def test_numbering_is_guidance_and_clears(self):
        self.send("Use Garden notes")
        with patch.object(access, "request") as native:
            self.send("What can I do here?")
            self.assertIn("Settings", self.bar.rows[0].accessibleName())
            self.bar.rows[0].click()
            self.wait()
            self.assertEqual(self.bar.pointed.item["name"], "Settings")
            self.assertIsNone(self.bar.review)
            self.send("Clear marks")
            self.assertIsNone(self.bar.catalog)
            self.assertIsNone(self.bar.pointed)
            self.send("Open it")
            self.assertIsNone(self.bar.review)
            native.assert_not_called()

    def test_numbering_rechecks_identity(self):
        self.send("Use Garden notes")
        self.send("Show controls")
        self.items[1] = dict(self.items[1], position="90,95")
        self.send("Show 1")
        self.assertIsNone(self.bar.pointed)
        self.assertIsNone(self.bar.review)

    def test_short_screen_pages_show_each_control_once(self):
        from PyQt5.QtCore import QRect

        many = [
            dict(id=i, name=f"Page {i}", kind="tab", position=f"{i * 20},40")
            for i in range(12)
        ]
        with (
            patch.object(
                self.bar, "geometry_available", return_value=QRect(0, 0, 400, 300)
            ),
            patch.object(access, "inspect", return_value=many),
        ):
            self.send("Use Garden notes")
            displayed = []
            while len(displayed) < len(many):
                self.assertLessEqual(self.bar.height(), 300)
                self.assertLessEqual(self.bar.width(), 400)
                self.assertTrue(self.bar.act.isVisible())
                displayed.extend(self.bar.catalog[1])
                self.bar.act.click()
                self.wait()
            self.assertEqual(displayed, many)
            self.assertEqual(self.bar.catalog[3], 0)

    def test_suggestion_only_shows_options(self):
        self.send("Use Garden notes")
        with patch.object(access, "request") as native:
            self.send("Guide me to the program preferences")
            self.assertIsNone(self.bar.review)
            self.assertIsNone(self.bar.pointed)
            self.assertEqual(self.bar.catalog[1], [self.items[1]])
            self.bar.back.click()
            self.assertIsNone(self.bar.catalog)
            self.send("Open it")
            self.assertIsNone(self.bar.review)
            native.assert_not_called()

    def test_button_guidance_and_review(self):
        self.items.append(dict(kind="click", id="next", name="Next", position="300,55"))
        self.send("Use Garden notes")
        self.send("Point to the Next button")
        self.assertEqual(self.bar.pointed.item["id"], "next")
        self.send("Click it")
        self.assertEqual(self.bar.review.item["kind"], "click")
        self.assertFalse(self.bar.review.used)

    def test_display_option_requires_same_state(self):
        self.items.append(
            dict(id="setting", name="Dark mode", kind="toggle", checked=False)
        )
        self.send("Use Garden notes")
        self.send("Where do I turn on dark mode?")
        self.assertIsNotNone(self.bar.pointed)
        self.assertIsNone(self.bar.review)
        self.items[-1] = dict(self.items[-1], checked=True)
        self.send("Turn it on")
        self.assertIsNone(self.bar.review)
        self.send("Use Garden notes")
        self.send("Where is dark mode?")
        self.send("Turn it off")
        self.assertEqual(self.bar.review.direction, -1)
        self.assertFalse(self.bar.review.used)

    def test_multiple_matches_require_choice(self):
        self.items.append(
            dict(kind="tab", id="other", name="New settings", position="72,60")
        )
        self.items[1] = dict(self.items[1], name="App settings")
        self.send("Use Garden notes")
        self.send("Where is Settings?")
        self.assertIsNone(self.bar.pointed)
        self.assertEqual(
            [row["name"] for row in self.bar.catalog[4]],
            ["New settings", "App settings"],
        )
        if len(self.bar.catalog[1]) == 1:
            self.assertEqual(self.bar.act.text(), "More controls")
            self.bar.act.click()
            self.wait()
            self.assertEqual(
                [row["name"] for row in self.bar.catalog[1]], ["App settings"]
            )
            self.send("Show me one")
        else:
            self.send("Show me two")
        self.assertEqual(self.bar.pointed.item["name"], "App settings")
        self.assertIsNone(self.bar.review)

    def test_exact_name_and_explicit_confirmation(self):
        self.send("In Garden notes, type in Note: Keep This Case.")
        p = self.bar
        self.assertTrue(p.review)
        self.assertEqual(p.review.text, "Keep This Case.")
        with patch.object(access.Review, "execute", return_value="verified") as execute:
            self.assertFalse(p.review.used)
            p.activateWindow()
            QTest.qWait(30)
            self.send("")
            self.assertEqual(execute.call_count, 1)

    def test_never_choose_ambiguous_or_missing_window(self):
        for catalog in ([self.target, dict(self.target, pid=11)], []):
            with patch.object(access, "windows_list", return_value=catalog):
                self.send("In Garden notes, type hello")
                self.assertIsNone(self.bar.selected)
                self.assertIsNone(self.bar.review)
                self.bar.cancel_current()

    def test_reselect_tab_after_pointer_expires(self):
        self.send("Use Garden notes")
        self.send("Highlight the Settings tab")
        self.assertTrue(self.bar.pointed)
        self.bar.pointed.expires = 0
        self.bar.expire()
        self.assertIsNone(self.bar.pointed)
        self.assertFalse(self.bar.marker.isVisible())

    def test_edit_cancels_review_and_stop_cancels_all(self):
        self.send("Use Garden notes")
        self.send("Type Hello")
        self.assertTrue(self.bar.review)
        self.bar.edited("Type hi")
        self.assertIsNone(self.bar.review)
        self.send("Stop")
        self.assertIsNone(self.bar.selected)

    def test_no_unsupported_action_in_a_named_request(self):
        with patch.object(access, "windows_list") as windows:
            self.send("In Garden notes, send the email")
            self.assertIsNone(self.bar.review)
            windows.assert_not_called()

    def test_window_punctuation_is_part_of_the_title(self):
        exact = dict(self.target, title="Garden notes!", pid=10)
        with patch.object(access, "windows_list", return_value=[self.target, exact]):
            self.send("Use Garden notes!")
            self.assertEqual(self.bar.selected, exact)

    def test_question_and_follow_up_keep_the_same_target(self):
        self.send("Use Garden notes")
        self.send("Where is the Settings tab?")
        pointed = self.bar.pointed
        self.assertIsNotNone(pointed)
        self.assertIsNone(self.bar.review)
        self.send("Do it.")
        self.assertIs(self.bar.review, pointed)
        self.assertFalse(pointed.used)

    def test_unverified_actions_are_named_correctly(self):
        from types import SimpleNamespace

        for kind, label in (
            ("type", "Text"),
            ("scroll", "Scroll"),
            ("click", "Click"),
            ("tab", "Tab"),
        ):
            with self.subTest(kind=kind):
                review = SimpleNamespace(item={"kind": kind}, window=self.target)
                self.bar.done(review, "requested")
                self.assertTrue(self.bar.note.text().startswith(label))
                self.assertNotIn(" verified.", self.bar.note.text())

    def test_named_tab_in_window_with_comma(self):
        target = dict(self.target, title="Garden, notes")
        with patch.object(access, "windows_list", return_value=[target]):
            self.send("In Garden, notes, highlight the Settings tab")
            self.assertIsNotNone(self.bar.pointed)
            self.assertEqual(self.bar.pointed.window, target)

    def confirm(self):
        self.bar.activateWindow()
        QTest.qWait(30)
        self.send("")

    def begin_countdown(self, pace="balanced"):
        p = self.bar
        p.preferences = control.Preferences(pace=pace)
        self.send("In Garden notes, type in Note: Tulips")
        p.activateWindow()
        self.app.processEvents()
        review = p.review
        p.act.click()
        self.assertTrue(p.busy())
        self.assertTrue(p.countdown.isActive())
        self.assertTrue(p.stop.isVisible())
        self.assertFalse(p.act.isVisible())
        self.assertIn("Tulips", p.note.text())
        return review

    def test_pace_delays_exactly_one_reviewed_action(self):
        p = self.bar
        for pace, delay in (("balanced", 1), ("deliberate", 3)):
            with (
                self.subTest(pace=pace),
                patch.object(
                    access, "request", return_value={"result": "verified"}
                ) as native,
            ):
                review = self.begin_countdown(pace)
                self.assertEqual(p.countdown.interval(), 1000)
                for remaining in range(delay, 0, -1):
                    self.assertIn(f"Starting in {remaining} s", p.note.text())
                    native.assert_not_called()
                    p.countdown.timeout.emit()
                self.wait()
                p.countdown.timeout.emit()
                self.assertTrue(review.used)
                self.assertFalse(p.countdown.isActive())
                self.assertEqual(native.call_count, 1)
                self.assertEqual(native.call_args.args[0]["text"], "Tulips")
                self.assertIn("Text verified", p.note.text())

    def test_countdown_interruptions_never_dispatch(self):
        p = self.bar
        for reason, interrupt in (
            ("stop", p.stop.click),
            ("dismiss", p.back.click),
            ("escape", lambda: QTest.keyClick(p.field, QtCore.Qt.Key_Escape)),
            ("focus", lambda: p.focus_changed(QtCore.Qt.ApplicationInactive)),
            ("edit", lambda: QTest.keyClicks(p.field, "New draft")),
        ):
            with (
                self.subTest(reason=reason),
                patch.object(access.Review, "execute") as execute,
            ):
                review = self.begin_countdown()
                interrupt()
                self.assertFalse(p.countdown.isActive())
                self.assertFalse(p.busy())
                self.assertIsNone(p.review)
                p.countdown.timeout.emit()
                p.apply_review(review)
                execute.assert_not_called()
                self.assertFalse(p.busy())
                if reason == "edit":
                    self.assertEqual(p.field.text(), "New draft")

    def test_countdown_rechecks_before_dispatch(self):
        p = self.bar
        for reason in ("selection", "expiry", "target", "focus", "guidance"):
            with (
                self.subTest(reason=reason),
                patch.object(access.Review, "execute") as execute,
            ):
                review = self.begin_countdown()
                if reason == "selection":
                    p.until = 0
                elif reason == "expiry":
                    review.expires = 0
                elif reason == "target":
                    p.selected = dict(self.target, pid=10)
                elif reason == "guidance":
                    p.preferences = control.Preferences(guidance_only=True)
                with patch.object(p, "isActiveWindow", return_value=reason != "focus"):
                    p.countdown.timeout.emit()
                self.wait()
                self.assertIsNone(p.review)
                execute.assert_not_called()

    def test_redirect_after_verified_write(self):
        self.items.append(
            dict(name="Preview", kind="tab", id="preview", position="120,140")
        )
        with patch.object(
            access, "request", return_value={"result": "verified"}
        ) as native:
            self.send("Use Garden notes")
            self.send("Where do I write the note?")
            self.assertIn("Note", self.bar.heading.text())
            self.assertIsNone(self.bar.review)
            self.send("Put ‘Tulips’ there, then open Settings.")
            self.assertEqual(self.bar.review.text, "Tulips")
            self.assertTrue(self.bar.stop.isVisible())
            native.assert_not_called()
            self.confirm()
            old = self.bar.review
            self.assertEqual(old.item["name"], "Settings")
            self.bar.edited("Actually")
            self.send("Actually, open Preview instead.")
            self.assertEqual(self.bar.review.item["name"], "Preview")
            self.confirm()
            self.assertFalse(old.used)
            self.assertEqual(
                [c.args[0]["item"]["id"] for c in native.call_args_list],
                ["editor", "preview"],
            )

    def test_ambiguous_suffix_never_becomes_field_text(self):
        self.send(
            "In Garden notes, type in Note: Tulips and then open the Settings tab"
        )
        self.assertIsNone(self.bar.review)
        self.assertIn("quote", self.bar.note.text().lower())
        self.send(
            'In Garden notes, type in Note: "Tulips and then open the Settings tab"'
        )
        self.assertEqual(self.bar.review.text, "Tulips and then open the Settings tab")

    def test_unverified_step_blocks_continuation(self):
        self.items.append(dict(kind="scroll", name="Page", id="page", position=0))
        self.send("In Garden notes, open the Settings tab and scroll down")
        self.assertEqual(self.bar.review.item["kind"], "tab")
        with patch.object(access.Review, "execute", return_value="requested"):
            self.confirm()
        self.assertIsNone(self.bar.review)
        self.assertIn("Check", self.bar.note.text())

    def test_field_followup_rejects_replacement(self):
        self.send("Use Garden notes")
        self.send("Show me the Note field")
        self.items[0] = dict(self.items[0], id="replacement")
        self.send("Put ‘Tulips’ there")
        self.assertIsNone(self.bar.review)

    def test_stop_drops_second_step(self):
        with patch.object(access.Review, "execute", return_value="verified") as action:
            self.send('In Garden notes, type in Note: "Tulips" then open Settings')
            self.confirm()
            self.assertEqual(self.bar.review.item["kind"], "tab")
            self.bar.stop.click()
            self.assertIsNone(self.bar.review)
            self.assertIsNone(self.bar.selected)
            self.assertEqual(action.call_count, 1)

    def test_replace_and_undo_only_last_verified_text(self):
        def respond(req, event):
            if req["op"] == "inspect":
                return {"items": self.items}
            return {"result": "verified"}

        with patch.object(access, "request", side_effect=respond) as native:
            self.send("In Garden notes, type in Note: Tulips")
            self.confirm()
            self.send('Replace that with "Roses"')
            self.assertEqual(self.bar.review.expected, "Tulips")
            self.assertEqual(self.bar.review.text, "Roses")
            self.confirm()
            self.send("Undo that")
            self.assertEqual(self.bar.review.expected, "Roses")
            self.assertEqual(self.bar.review.text, "Tulips")
            self.confirm()
            self.send("Undo that")
            self.assertIsNone(self.bar.review)
            writes = [
                c.args[0] for c in native.call_args_list if c.args[0]["op"] == "apply"
            ]
            self.assertEqual(
                [(w["expected"], w["text"]) for w in writes],
                [("", "Tulips"), ("Tulips", "Roses"), ("Roses", "Tulips")],
            )

    def test_revision_rejects_manual_change_and_disconnection(self):
        with patch.object(
            access, "request", return_value={"result": "verified"}
        ) as native:
            self.send("In Garden notes, type in Note: Tulips")
            self.confirm()
            native.return_value = {"items": []}
            self.send('Change that to "Roses"')
            self.assertIsNone(self.bar.review)
            self.assertIsNone(self.bar.last_write)
            self.send("Stop")
            self.send("Undo that")
            self.assertIsNone(self.bar.review)
            self.assertEqual(native.call_count, 2)

    def test_no_undo_of_unverified_input(self):
        with patch.object(
            access, "request", return_value={"result": "requested"}
        ) as native:
            self.send("In Garden notes, type in Note: Tulips")
            self.confirm()
            self.send("Undo that")
            self.assertIsNone(self.bar.review)
            self.assertEqual(native.call_count, 1)

    def test_restart_offers_only_the_remaining_navigation_once(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(
                access, "request", return_value={"result": "verified"}
            ) as native,
        ):
            path = Path(folder) / "navigation.json"
            self.bar.checkpoint = tasks.Checkpoint(path)
            self.send('In Garden notes, type in Note: "Tulips" then open Settings')
            self.confirm()
            self.bar.stop.click()
            self.bar.close()
            self.assertNotIn("Tulips", path.read_text())
            self.bar = control.Desktop(checkpoint=tasks.Checkpoint(path))
            self.bar.show()
            self.addCleanup(self.bar.close)
            self.send("Use Garden notes")
            self.send("Resume")
            self.assertEqual(self.bar.review.item["name"], "Settings")
            self.assertEqual(native.call_count, 1)
            self.confirm()
            self.send("Resume")
            self.assertIsNone(self.bar.review)
            self.assertFalse(self.bar.field.text())
            self.assertEqual(
                [c.args[0]["item"]["id"] for c in native.call_args_list],
                ["editor", "settings"],
            )
