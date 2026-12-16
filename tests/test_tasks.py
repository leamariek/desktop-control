import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from desktop_control import access, tasks


class Tasks(unittest.TestCase):
    def test_handoff_accepts_only_nonwriting_destination(self):
        for suffix in (
            "in Another, type hello",
            "in A terminal, scroll down",
            "in Other, send email",
        ):
            with self.assertRaises(ValueError):
                tasks.parse('Type "Tulips" then ' + suffix)

    def test_spoken_literal_has_explicit_end(self):
        self.assertEqual(tasks.parse("Where do I write a note?").field, "note")
        self.assertEqual(
            tasks.spoken("Put tulips there, then open Settings."),
            'Put "tulips" there, then open Settings.',
        )
        for request in ('Put "tulips" there', "Type tulips and open Settings"):
            self.assertEqual(tasks.spoken(request), request)

    def test_explicit_text_and_navigation(self):
        plan = tasks.parse(
            'Type in Note: "Tulips and then open Settings", then open Preview'
        )
        self.assertEqual(access.parse(plan.first)[2], "Tulips and then open Settings")
        self.assertEqual(access.parse(plan.following)[:2], ("tab", "Preview"))
        self.assertEqual(
            tasks.parse("Open the Settings tab and scroll down").following,
            "scroll down",
        )

    def test_never_promote_ambiguous_or_unsafe_input(self):
        for text in (
            "Type in Note: Tulips and then open the Settings tab",
            'Type "Tulips" then click Next',
            'Type "Tulips" then open Settings then open Preview',
            'Type "@secret"',
            'Write "=1+1"',
            'Type "hello',
            'Type "in Other: surprise"',
            'Put "Tulips" there',
            'Type "Tulips" then type again',
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                tasks.parse(text)

    def test_checkpoint_is_single_use_and_bound_to_original_control(self):
        window = dict(pid=1, title="Garden notes")
        item = dict(id="one", name="Settings", kind="tab", position="10,30")
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(access, "inspect", return_value=[item]),
        ):
            path = Path(root) / "state.json"
            record = tasks.Checkpoint(path)
            record.save(access.Review(window, "Open Settings tab", Event()))
            self.assertNotIn("Settings", path.read_text())
            self.assertNotIn("Garden notes", path.read_text())
            data = tasks.Checkpoint(path).take()
            self.assertIsNone(record.take())
            review = tasks.resume(window, data, Event())
            self.assertEqual(review.item, item)
            self.assertFalse(review.used)
            with self.assertRaises(ValueError):
                tasks.resume(dict(window, pid=2), data, Event())
            with self.assertRaises(ValueError):
                tasks.resume(window, dict(data, expires=time.time() - 1), Event())

    def test_malformed_state_is_discarded(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "state.json"
            for invalid in ["{", "null", '{"expires":"bad"}', "x" * 513]:
                path.write_text(invalid)
                self.assertIsNone(tasks.Checkpoint(path).take())
                self.assertFalse(path.exists())
