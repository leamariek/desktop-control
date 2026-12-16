"""Read-only observations with synthetic controls and no native providers."""

from concurrent.futures import CancelledError
import os
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5 import QtCore, QtWidgets
from PyQt5.QtTest import QTest

from desktop_control import access, control, watch
from desktop_control.worker import TargetUnavailable


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.bar = control.Desktop()
        self.bar.show()
        self.bar.activateWindow()
        self.addCleanup(self.bar.close)
        QTest.qWait(20)
        self.bar.selected = {"title": "Notes", "pid": 1}
        self.bar.until = time.monotonic() + 120
        self.note = dict(name="Note", kind="type", id="one")
        self.tab = dict(name="Settings", kind="tab", id="two", position="40,60")

    def wait(self):
        deadline = time.monotonic() + 2
        while (
            self.bar.watching
            and self.bar.watching.pending
            and time.monotonic() < deadline
        ):
            QTest.qWait(10)
        self.assertFalse(self.bar.watching and self.bar.watching.pending)

    def test_watch_updates_and_stops(self):
        with (
            patch.object(access, "inspect", side_effect=[[self.note], [self.tab]]),
            patch.object(access, "request") as action,
        ):
            self.bar.dispatch("Watch this window")
            self.wait()
            self.assertTrue(self.bar.stop.isVisible())
            self.assertEqual(self.bar.catalog[1], [self.note])
            self.bar.watching.poll()
            self.wait()
            self.assertIn("1 no longer available", self.bar.note.text())
            self.assertEqual(self.bar.catalog[1], [self.tab])
            self.bar.stop.click()
            self.assertIsNone(self.bar.watching)
            self.assertIsNone(self.bar.catalog)
            action.assert_not_called()

    def test_expiry_and_late_observation(self):
        with patch.object(access, "inspect", return_value=[]):
            self.bar.dispatch("Watch controls")
            self.wait()
            observer = self.bar.watching
            observer.expires = 0
            observer.poll()
            observer.accept([self.note])
            self.assertIsNone(self.bar.watching)
            self.assertIsNone(self.bar.catalog)
            self.assertTrue(observer.cancel.is_set())

    def test_stop_on_edit_or_focus_loss(self):
        for interrupt in (
            lambda: self.bar.edited("t"),
            lambda: self.bar.focus_changed(QtCore.Qt.ApplicationInactive),
        ):
            with patch.object(access, "inspect", return_value=[self.note]):
                self.bar.dispatch("Watch this window")
                self.wait()
                interrupt()
                self.assertIsNone(self.bar.watching)

    def test_watch_failures_disarm_without_disclosing_details(self):
        for error, message in (
            (TargetUnavailable, "Window unavailable"),
            (TimeoutError, "timed out"),
            (CancelledError, "cancelled"),
            (ValueError, "Accessibility check failed"),
        ):
            with self.subTest(error=error), patch.object(
                access, "inspect", side_effect=[[self.note], error("private details")]
            ):
                self.bar.selected = {"title": "Notes", "pid": 1}
                self.bar.dispatch("Watch this window")
                self.wait()
                self.bar.watching.poll()
                self.wait()
                self.assertIsNone(self.bar.watching)
                self.assertIsNone(self.bar.selected)
                self.assertIsNone(self.bar.catalog)
                self.assertIn(message, self.bar.note.text())
                self.assertNotIn("private details", self.bar.note.text())

    def test_focus_loss_cancels_pending_review_lookup(self):
        self.bar.launch_job(lambda event: event.wait(1), self.fail)
        event = self.bar.request_cancel
        self.bar.focus_changed(QtCore.Qt.ApplicationInactive)
        self.assertTrue(event.is_set())
        self.assertIsNone(self.bar.selected)
        self.assertIsNone(self.bar.pending)

    def test_changed_position_is_reported(self):
        self.assertIn(
            "Layout", watch.difference([self.tab], [dict(self.tab, position="40,95")])
        )
        self.assertFalse(watch.difference([self.tab], [self.tab]))
