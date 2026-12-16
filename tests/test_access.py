"""No real screen, process, or input device is required."""

from threading import Event
from unittest import TestCase
from unittest.mock import patch
from desktop_control import access


class ControlTests(TestCase):
    window = {"title": "Example"}
    target = {"id": "example-1", "name": "Settings", "kind": "tab", "position": "55,66"}

    def review(self):
        with patch.object(access, "inspect", return_value=[self.target]):
            return access.Review(self.window, "Highlight the Settings tab.", Event())

    def test_ambiguous_and_missing(self):
        for choices in ([], [self.target, self.target]):
            with self.assertRaises(ValueError):
                access.match(choices, "tab", "Settings")

    def test_foreground_requires_exact_process_and_handle(self):
        match = dict(title="Notes", pid=9, handle=15)
        with patch.object(access, "windows_list", return_value=[match]) as available:
            self.assertEqual(access.resolve_foreground(Event(), (9, 15)), [match])
            self.assertEqual(available.call_args.kwargs["only"], 9)
            for ref in [(9, 17), (11, 15)]:
                self.assertEqual(access.resolve_foreground(Event(), ref), [])
        with patch.object(access, "windows_list", return_value=[match, match]):
            self.assertEqual(access.resolve_foreground(Event(), (9, 15)), [])

    def test_empty_field_label_and_literal_text(self):
        self.assertEqual(
            access.parse("Type in Note: garden plans"),
            ("type", "Note", "garden plans", 0),
        )
        for t in (
            "Type =1+1",
            "Type hello\nworld",
            "Run a command",
            "Submit",
            "Type @example",
        ):
            with self.assertRaises(ValueError):
                access.parse(t)

    def test_expired_or_canceled(self):
        with patch.object(access, "request") as call:
            r = self.review()
            e = Event()
            e.set()
            with self.assertRaises(ValueError):
                r.execute(e)
            r.expires = 0
            with self.assertRaises(ValueError):
                r.execute(Event())
            call.assert_not_called()

    def test_one_use_even_on_error(self):
        r = self.review()
        with patch.object(access, "request", side_effect=RuntimeError) as call:
            with self.assertRaises(RuntimeError):
                r.execute(Event())
            with self.assertRaises(ValueError):
                r.execute(Event())
            self.assertEqual(call.call_count, 1)

    def test_button_allowlist(self):
        rows = [
            dict(kind="click", name=x) for x in ("Next", "Send", "Delete", "Submit")
        ]
        with patch.object(access, "request", return_value={"items": rows}):
            self.assertEqual(access.inspect(self.window, Event()), rows[:1])
            self.assertFalse(access.safe_name("Password"))

    def test_only_unambiguous_display_options(self):
        rows = [
            dict(name="Dark mode", kind="toggle", checked=False),
            dict(name="Dark mode", kind="toggle", checked=None),
            dict(name="Send alerts", kind="toggle", checked=True),
        ]
        with patch.object(access, "request", return_value={"items": rows}):
            self.assertEqual(access.inspect(self.window, Event()), rows[:1])
        with self.assertRaises(ValueError):
            access.parse("Turn on Send alerts")
        self.assertEqual(
            access.parse("Turn off dark mode"), ("toggle", "dark mode", "", -1)
        )
