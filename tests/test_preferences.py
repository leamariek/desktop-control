import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5 import QtCore, QtWidgets
from desktop_control.control import Desktop
from desktop_control.preferences import Preferences, PreferencesDialog


class Settings(unittest.TestCase):
    def setUp(self):
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "prefs.json"

    def test_file_roundtrip_and_corruption(self):
        self.assertEqual(Preferences.load(self.path), Preferences())
        expected = Preferences(
            shortcut="Ctrl+Alt+D", silence=5, opacity=True, labels=False
        )
        expected.save(self.path)
        self.assertEqual(Preferences.load(self.path), expected)
        for bad in (
            '{"silence": 7}',
            '{"guidance_only": 0}',
            "[]",
            "{",
            '{"shortcut":"Ctrl+Q"}',
        ):
            self.path.write_text(bad)
            self.assertTrue(Preferences.load(self.path).guidance_only)

    def test_dialog_save_and_reopen(self):
        bar = Desktop(settings_path=self.path)
        self.addCleanup(bar.close)
        bar.show()

        def change():
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, PreferencesDialog):
                dialog.fields["guidance_only"].setCurrentIndex(1)
                dialog.fields["silence"].setCurrentIndex(2)
                dialog.accept()

        QtCore.QTimer.singleShot(15, change)
        QtCore.QTimer.singleShot(
            1500,
            lambda: (
                self.app.activeModalWidget() and self.app.activeModalWidget().reject()
            ),
        )
        bar.settings()
        self.assertTrue(bar.preferences.guidance_only)
        self.assertEqual(bar.preferences.silence, 20)
        self.assertEqual(bar.preferences, Preferences.load(self.path))

    def test_guidance_only_never_arms_or_executes(self):
        from types import SimpleNamespace

        Preferences(guidance_only=True).save(self.path)
        bar = Desktop(settings_path=self.path)
        self.addCleanup(bar.close)
        bar.selected = dict(pid=4, title="Notebook")
        review = SimpleNamespace(
            window=bar.selected, item=dict(name="Note", kind="type")
        )
        bar.show_review(review)
        self.assertIsNone(bar.review)
        self.assertIn("Guidance only", bar.note.text())
        with patch.object(bar, "launch_job") as job:
            bar.apply_review(review)
            job.assert_not_called()
