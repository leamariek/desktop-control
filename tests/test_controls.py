"""Check guidance without reading a desktop."""

from unittest import TestCase

from desktop_control import controls


class Guidance(TestCase):
    def test_numeric_questions(self):
        for request in [
            "show 2",
            "highlight two",
            "point to number 2",
            "show me number two",
        ]:
            self.assertEqual(controls.index(request), 1)
        for request in ["click 2", "show 0", "highlight hello", "open 3"]:
            self.assertIsNone(controls.index(request))

    def test_exact_match_wins_and_partial_can_be_ambiguous(self):
        items = [
            {"name": name, "kind": "tab"}
            for name in ("General", "General settings", "User settings")
        ]
        self.assertEqual(controls.resolve(items, "General"), items[:1])
        self.assertEqual(controls.resolve(items, "settings"), items[1:])
        self.assertFalse(controls.resolve(items, "settings", "type"))

    def test_position_sort_and_nonvisual_fallback(self):
        items = [
            dict(name="More", kind="scroll", position=3.5),
            dict(name="Note", kind="type", position="110,120"),
            dict(name="First", kind="tab", position="70,80"),
        ]
        self.assertIsNone(controls.center(items[0]))
        self.assertEqual(controls.ordered(items), items[::-1])

    def test_questions(self):
        self.assertEqual(
            controls.question("How do I get to the Settings tab?"), ("Settings", "tab")
        )
        self.assertEqual(controls.question("Point to Next"), ("Next", None))
        self.assertIsNone(controls.question("Press Next"))
