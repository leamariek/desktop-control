"""Guidance tests use synthetic labels and a fake local server response."""

import json
import os
import unittest
from threading import Event
from unittest.mock import patch

from desktop_control import suggest, speech


class Suggestions(unittest.TestCase):
    def setUp(self):
        self.items = [
            dict(name="Settings", kind="tab", id="s"),
            dict(name="Note", kind="type", id="n"),
            dict(name="Preview", kind="tab", id="p"),
        ]

    def test_offline_by_default(self):
        with (
            patch.dict(os.environ, {"DESKTOP_CONTROL_LOCAL_GUIDE": ""}),
            patch.object(speech, "_run") as run,
        ):
            for question, name in (
                ("How can I adjust preferences?", "Settings"),
                ("Where do I jot down my ideas?", "Note"),
                ("See this before printing", "Preview"),
            ):
                self.assertEqual(
                    suggest.suggest(question, self.items, Event())[0]["name"], name
                )
            self.assertEqual(suggest.suggest("Play music", self.items, Event()), [])
            run.assert_not_called()

    def test_payload_excludes_values_and_identity(self):
        rows = [
            dict(**self.items[1], value="unsent text", path="private ID"),
            dict(name="Password", kind="type"),
        ]
        with (
            patch.dict(os.environ, {"DESKTOP_CONTROL_LOCAL_GUIDE": "1"}),
            patch.object(speech, "_run", return_value=b"0") as model,
        ):
            self.assertEqual(
                suggest.suggest("How do I proceed?", rows, Event()), rows[:1]
            )
            data = model.call_args.kwargs["pcm"].decode()
            for excluded in ("unsent text", "private ID", "Password"):
                self.assertNotIn(excluded, data)

    def test_no_untrusted_output_or_failed_model_can_choose(self):
        for invalid in (
            b"-1",
            b"true",
            b"42",
            b"Click Next",
            json.dumps({"command": "click"}).encode(),
        ):
            with (
                patch.dict(os.environ, {"DESKTOP_CONTROL_LOCAL_GUIDE": "1"}),
                patch.object(speech, "_run", return_value=invalid),
            ):
                self.assertEqual(suggest.suggest("where now?", self.items, Event()), [])

    def test_weak_close_or_invalid_vectors_abstain(self):
        for values in (
            [[1], [0.2]],
            [[1], [0.7], [0.73]],
            [[1], [float("nan")]],
            [[1], [1, 2]],
            [[1], [5]],
        ):
            self.assertIsNone(suggest.rank(values))
        self.assertEqual(suggest.rank([[1], [0.4], [0.8]]), 1)

    def test_remote_and_unknown_models_rejected(self):
        for model in (
            {
                "remote_host": "example.test",
                "capabilities": ["embedding"],
                "details": {"family": "nomic-bert"},
            },
            {"capabilities": ["completion"]},
        ):
            with patch.object(suggest, "local", return_value=model) as local:
                self.assertIsNone(suggest.embed("Address", ["Document"]))
                self.assertEqual(local.call_count, 1)
