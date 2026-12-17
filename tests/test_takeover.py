"""Taking over, holding and announcing: what the person says is never lost, and the question comes at the send.

The doubles are those of test_core_engine. No display, no model.
"""

from __future__ import annotations

import threading
import time
import unittest

from desktop_control.core import engine as engine_module
from desktop_control.core.engine import Engine
from desktop_control.core.guard import Guard
from desktop_control.core.model import Control, Verdict

from tests.test_core_engine import LATE, FakeBody, ScriptedBrain, wait_until

ENVOYER = Control(1, "push button", "Envoyer", (100, 50, 40, 20), "atspi")


class Announced(Guard):
    """Stand-in for the guard while announced: a click or key asks, a move does not."""

    def check(self, action, context):
        if context.announced and action.kind in ("click", "double", "key"):
            return Verdict("review", "announced")
        return Verdict("allow", "ok")


class Asks(Guard):
    """Stand-in that asks about every input."""

    def check(self, action, context):
        return Verdict("review", "announced") if action.kind in ("click", "key", "type") else Verdict("allow", "ok")


class TakeoverTests(unittest.TestCase):
    def make(self, brain, body=None, **options):
        body = body or FakeBody()
        self.events: list[tuple[str, dict]] = []
        options.setdefault("rest", 0.15)
        eng = Engine(brain, body, on_event=lambda kind, data: self.events.append((kind, data)), **options)
        eng.start()
        self.addCleanup(eng.close)
        return eng, body

    def event(self, kind):
        return [data for k, data in self.events if k == kind]


    def test_hold_waits_until_released_and_stop_ends_it(self):
        brain = ScriptedBrain(["type abcdefghijklmnopqrstuvwxyz\n"], ["done ok\n"])
        eng, body = self.make(brain, FakeBody(step=0.02), rest=0.05)
        eng.request("write it")
        self.assertTrue(body.started.wait(2))
        eng.hold(True)
        held = time.monotonic()
        self.assertEqual(eng.state, "paused")
        time.sleep(0.4)
        self.assertEqual((body.inputs_after(held + LATE), len(brain.sent)), ([], 1))
        eng.hold(False)
        self.assertTrue(wait_until(lambda: len(brain.sent) == 2) and eng.wait_idle())
        self.assertEqual(brain.sent[1][0], engine_module.NOTE_TAKEOVER)
        # Stop during a hold ends everything at once.
        brain.scripts += [["type abcdefghijklmnopqrstuvwxyz\n"], ["done never\n"]]
        body.started.clear()
        eng.request("write it again")
        self.assertTrue(body.started.wait(2))
        eng.hold(True)
        stopped = time.monotonic()
        eng.stop()
        self.assertEqual(eng.state, "idle")
        time.sleep(0.3)
        self.assertEqual((body.inputs_after(stopped), len(brain.sent), eng.state), ([], 3, "idle"))
        # An open question is left alone.
        brain.scripts = [["click 5 5\n"], ["done\n"]]
        eng.guard = Asks()
        eng.request("send it")
        self.assertTrue(wait_until(lambda: eng.state == "review"))
        eng.hold(True)
        self.assertEqual(eng.state, "review")
        self.assertTrue(eng.approve(self.event("review")[0]["token"]))
        self.assertTrue(eng.wait_idle())
        self.assertEqual(body.performed[-1].kind, "click")

    def test_announcement_lasts_until_its_question(self):
        body = FakeBody()
        body.controls_list = [ENVOYER]
        brain = ScriptedBrain(["review Send it\nmove 5 5\nlook\n"], ["click #1\n"], ["click #1\ndone sent\n"])
        eng, _ = self.make(brain, body, guard=Announced())
        eng.request("answer Mara")
        self.assertTrue(wait_until(lambda: eng.state == "review"))
        self.assertTrue(eng.approve(self.event("review")[0]["token"]))
        self.assertTrue(eng.wait_idle())
        self.assertEqual(len(self.event("review")), 1, "asked once, at the click after the look")
        self.assertEqual([a.kind for a in body.performed], ["move", "click", "click"])
        # Stop ends an announcement: a new request starts without one.
        gate = threading.Event()
        brain.scripts += [["review Send it\n", ("gate", gate)], ["click #1\ndone\n"]]
        eng.request("answer Mara")
        self.assertTrue(wait_until(lambda: self.event("announce")[1:]))
        eng.stop()
        eng.request("open it")
        self.assertTrue(eng.wait_idle())
        self.assertEqual(len(self.event("review")), 1)
        self.assertEqual(len(body.performed), 4)

    def test_key_asked_with_unknown_focus_is_dropped_when_focus_appears(self):
        body = FakeBody()
        body.focus = lambda frame: None
        brain = ScriptedBrain(["type hunter2\n"], ["done\n"])
        eng, _ = self.make(brain, body, guard=Asks())
        eng.request("type it")
        self.assertTrue(wait_until(lambda: eng.state == "review"))
        body.focus = lambda frame: Control(3, "password text", "Password", (10, 10, 80, 20), "atspi")
        self.assertTrue(eng.approve(self.event("review")[0]["token"]))
        self.assertTrue(eng.wait_idle())
        self.assertEqual(body.performed, [])
        self.assertEqual(brain.sent[1][0], engine_module.NOTE_APPROVED_STALE.format(kind="type"))
