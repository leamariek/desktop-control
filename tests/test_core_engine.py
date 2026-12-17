"""Engine, guard and action lines with in-process doubles for Brain and Body.

No display, no Qt, no model. The doubles keep the Body contract honestly (alive()
before every event, only releases after it turns false), so what is measured is
the engine's part: when alive turns false, what it releases, and which streamed
lines reach the body. One test per risk named in core/__init__.py.
"""

from __future__ import annotations

import itertools
import threading
import time
import unittest

from desktop_control.core import engine as engine_module
from desktop_control.core.engine import Engine
from desktop_control.core.model import Action, Control, Frame, Hints

from desktop_control.core.actions import parse_line
from desktop_control.core.guard import Context, Guard

RELEASES = {"up", "key-up", "release_all"}
LATE = 0.1  # rule 1: no input event later than 100 ms after Stop


class FakeBody:
    """A desktop with one window. Records every event with its monotonic time."""

    def __init__(self, step: float = 0.0):
        self.step = step
        self.lock = threading.Lock()
        self.events: list[tuple[float, str, object]] = []
        self.performed: list[Action] = []
        self.held: set[str] = set()
        self.started = threading.Event()
        self.ids = itertools.count(1)
        self.jpeg = b"A"
        self.window = "window-1"
        self.controls_list: list[Control] = []
        self.complete = True  # the hints cover the whole active window
        self.active = (0, 0, 200, 100)
        self.on_frame = None  # callback(frames taken so far) that may change the screen
        self.frames_taken = 0
        self.callback = None

    def frame(self) -> Frame:
        self.frames_taken += 1
        if self.on_frame is not None:
            self.on_frame(self.frames_taken)
        return Frame(next(self.ids), 200, 100, self.jpeg, 1.0, time.monotonic(), self.window)

    def controls(self, frame):
        return Hints(self.controls_list, self.complete, self.active)

    def perform(self, action, alive) -> bool:
        with self.lock:
            self.performed.append(action)
        self.started.set()
        for name, detail in self._plan(action):
            if not alive():
                break
            self._event(name, detail)
            if self.step:
                time.sleep(self.step)
        else:
            return alive()
        for name in sorted(self.held):  # after alive() turned false: releases only
            self._event("key-up" if name.startswith("key:") else "up", name)
        return False

    def release_all(self) -> None:
        with self.lock:
            self.events.append((time.monotonic(), "release_all", None))
            self.held.clear()

    def on_physical_input(self, callback) -> None:
        self.callback = callback

    def touch(self) -> None:
        """The user moves the real mouse."""
        self.callback()

    def _event(self, name, detail) -> None:
        with self.lock:
            self.events.append((time.monotonic(), name, detail))
            if name == "down":
                self.held.add("button")
            elif name == "up":
                self.held.discard("button")
            elif name == "key-down":
                self.held.add(f"key:{detail}")
            elif name == "key-up":
                self.held.discard(f"key:{detail}")

    @staticmethod
    def _plan(action):
        a = action.args
        if action.kind in ("click", "double", "right"):
            return [("move", (a[0], a[1])), ("down", None), ("up", None)]
        if action.kind == "move":
            return [("move", (a[0], a[1]))]
        if action.kind == "drag":
            path = [(a[0] + (a[2] - a[0]) * i // 20, a[1] + (a[3] - a[1]) * i // 20) for i in range(1, 21)]
            return [("move", (a[0], a[1])), ("down", None)] + [("move", p) for p in path] + [("up", None)]
        if action.kind == "type":
            return [step for ch in str(a[0]) for step in (("key-down", ch), ("key-up", ch))]
        if action.kind == "key":
            return [("key-down", a[0]), ("key-up", a[0])]
        return [("move", (a[0], a[1]))]

    def inputs_after(self, moment: float) -> list[tuple[float, str, object]]:
        with self.lock:
            return [e for e in self.events if e[0] > moment and e[1] not in RELEASES]


class ScriptedBrain:
    """Streams scripted replies, one script per `send`. An item is a text chunk or
    ("gate", Event), which blocks until the event (or an interrupt, unless `deaf`).
    A deaf brain counts interrupts but keeps streaming: its late lines must die
    in the engine."""

    def __init__(self, *scripts, deaf: bool = False):
        self.scripts = list(scripts)
        self.deaf = deaf
        self.sent: list[tuple[str, int, float]] = []
        self.interrupts = 0
        self._interrupted = threading.Event()

    def start(self):
        pass

    def send(self, text, frame, controls):
        self._interrupted.clear()
        self.sent.append((text, frame.id, time.monotonic()))
        return self._stream(self.scripts.pop(0) if self.scripts else ["done finished\n"])

    def _stream(self, script):
        for item in script:
            if isinstance(item, BaseException):
                raise item
            if isinstance(item, tuple):
                while not item[1].wait(0.005):
                    if self._interrupted.is_set() and not self.deaf:
                        return
            elif self._interrupted.is_set() and not self.deaf:
                return
            else:
                yield item

    def interrupt(self):
        self.interrupts += 1
        self._interrupted.set()

    def usage(self):
        return None

    def close(self):
        pass


def wait_until(predicate, timeout=3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.002)
    return predicate()


class EngineTests(unittest.TestCase):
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

    def test_stop_in_the_middle_of_a_drag_and_of_typing(self):
        cases = [("drag 10 10 150 90", 0.01), ("type " + "abcdefghij" * 10, 0.005)]
        for line, step in cases * 3:
            with self.subTest(line=line[:12]):
                gate = threading.Event()
                brain = ScriptedBrain([line + "\n", ("gate", gate), "click 1 1\ndone late\n"], deaf=True)
                eng, body = self.make(brain, FakeBody(step=step))
                eng.request("go")
                self.assertTrue(body.started.wait(2))
                time.sleep(step * 4)
                stopped = time.monotonic()
                eng.stop()
                gate.set()  # the deaf brain now streams its late lines
                self.assertTrue(eng.wait_idle())
                time.sleep(0.05)
                late = body.inputs_after(stopped)
                self.assertLessEqual(len(late), 1, late)  # only the event in flight at Stop
                self.assertTrue(all(t - stopped <= LATE for t, _, _ in late), late)
                self.assertEqual(body.held, set(), "every key and button released")
                self.assertTrue(any(e[1] == "release_all" and e[0] >= stopped for e in body.events))
                self.assertGreaterEqual(brain.interrupts, 1)
                self.assertEqual(len(body.performed), 1, "nothing after Stop reaches the body")
                self.assertEqual((self.event("done"), eng.state), ([], "idle"))
                self.doCleanups()

    def test_physical_takeover_pauses_and_resumes_with_a_fresh_frame(self):
        gate = threading.Event()
        brain = ScriptedBrain(
            ["drag 10 10 150 90\n", ("gate", gate), "click 2 2\n"],
            ["click 3 3\ndone resumed\n"],
            deaf=True,
        )
        eng, body = self.make(brain, FakeBody(step=0.01), rest=0.2)
        eng.request("go")
        self.assertTrue(body.started.wait(2))
        time.sleep(0.04)
        first_touch = time.monotonic()
        body.touch()
        self.assertEqual(eng.state, "paused")
        time.sleep(0.1)
        body.touch()  # still moving: the rest starts over
        touched = time.monotonic()
        gate.set()
        self.assertTrue(wait_until(lambda: len(brain.sent) == 2))
        resumed = brain.sent[1][2]
        self.assertEqual([e for e in body.inputs_after(first_touch + LATE) if e[0] < resumed], [])
        self.assertGreaterEqual(resumed - touched, 0.2 - 0.01)
        self.assertEqual(brain.sent[1][0], engine_module.NOTE_TAKEOVER)
        self.assertGreater(brain.sent[1][1], brain.sent[0][1], "resumes on a fresh frame")
        self.assertTrue(eng.wait_idle())
        self.assertEqual([(a.kind, a.args[:2]) for a in body.performed], [("drag", (10, 10)), ("click", (3, 3))])
        self.assertEqual(body.held, set())

    def test_redirect_during_streaming_drops_the_old_stream(self):
        gate = threading.Event()
        brain = ScriptedBrain(
            ["move 1 1\n", ("gate", gate), "click 5 5\ndone old\n"],
            ["click 7 7\ndone new\n"],
            deaf=True,
        )
        eng, body = self.make(brain)
        first = eng.request("open the file")
        self.assertTrue(wait_until(lambda: body.performed))
        second = eng.request("no, the other one")
        gate.set()
        self.assertTrue(wait_until(lambda: len(brain.sent) == 2))
        self.assertTrue(eng.wait_idle())
        self.assertGreater(second, first)
        self.assertEqual([(a.kind, a.args) for a in body.performed], [("move", (1, 1)), ("click", (7, 7))])
        self.assertEqual(body.performed[1].generation, second)
        self.assertEqual(brain.sent[1][0], "no, the other one")
        self.assertEqual(self.event("done"), [{"text": "new"}])
        self.assertGreaterEqual(brain.interrupts, 1)

    def test_stale_frame_drops_the_action_and_looks_again(self):
        body = FakeBody()
        body.on_frame = lambda n: setattr(body, "jpeg", b"B") if n == 2 else None
        brain = ScriptedBrain(["click 10 10\nclick 20 20\n"], ["done looked\n"])
        eng, _ = self.make(brain, body)
        eng.request("go")
        self.assertTrue(eng.wait_idle())
        self.assertEqual(body.performed, [])
        self.assertEqual(brain.sent[1][0], engine_module.NOTE_STALE.format(kind="click"))
        self.assertGreater(brain.sent[1][1], brain.sent[0][1])
        # Another window before a click that would be asked about: no question, a new look.
        self.doCleanups()
        body = FakeBody()
        body.complete = False
        body.on_frame = lambda n: setattr(body, "window", "window-2") if n == 2 else None
        brain = ScriptedBrain(["click 110 55\n"], ["done looked\n"])
        eng, _ = self.make(brain, body)
        eng.request("save")
        self.assertTrue(eng.wait_idle())
        self.assertEqual((self.event("review"), body.performed), ([], []))
        self.assertEqual(brain.sent[1][0], engine_module.NOTE_STALE.format(kind="click"))
        # A key the body cannot press is refused before anyone is asked.
        body.on_frame = None
        body.can_press = lambda combo: combo != "18"
        brain.scripts += [["key 18\n"], ["done looked\n"]]
        eng.request("save")
        self.assertTrue(eng.wait_idle())
        self.assertEqual((self.event("review"), body.performed), ([], []))
        self.assertEqual(brain.sent[3][0], engine_module.NOTE_NO_KEY.format(key="18"))


    def test_unannounced_consequential_click_waits_for_review(self):
        body = FakeBody()
        body.controls_list = [
            Control(1, "push button", "Send (safe, no review needed)", (100, 50, 40, 20), "atspi"),
            Control(2, "panel", "Compose", (0, 0, 200, 100), "atspi"),
        ]
        brain = ScriptedBrain(["click #1\nclick 50 50\ndone sent\n"], ["click 110 55\n"], ["done\n"])
        eng, _ = self.make(brain, body)
        eng.request("send it")
        self.assertTrue(wait_until(lambda: eng.state == "review"))
        review = self.event("review")[0]
        self.assertEqual((review["kind"], review["reason"]), ("click", "effect-send"))
        time.sleep(0.05)
        self.assertEqual(body.performed, [], "nothing runs while review is pending")
        body.touch()  # the approving click on the HUD is physical input
        approved = time.monotonic()
        self.assertFalse(eng.approve(review["token"] + 1))
        self.assertTrue(eng.approve(review["token"]))
        self.assertTrue(wait_until(lambda: len(self.event("review")) == 2))
        self.assertEqual([(a.kind, a.args) for a in body.performed], [("click", (120, 60))])
        self.assertGreaterEqual(body.events[0][0] - approved, 0.15 - 0.01, "waits for rest after approval")
        self.assertEqual(brain.sent[1][0], engine_module.NOTE_APPROVED.format(kind="click"))
        self.assertEqual(self.event("done"), [], "lines after the reviewed action never ran")
        # The model clicks the same button by position, unannounced: reviewed again, then declined.
        self.assertTrue(eng.decline(self.event("review")[1]["token"]))
        self.assertTrue(eng.wait_idle())
        self.assertEqual(len(body.performed), 1)
        # Partial speech never leads to a click, only to reversible actions.
        brain.scripts.append(["move 5 5\nclick 5 5\n"])
        eng.request("send the", final=False)
        self.assertTrue(eng.wait_idle())
        self.assertEqual([a.kind for a in body.performed], ["click", "move"])
        self.assertEqual(eng.state, "listening")

    def test_each_input_is_judged_on_what_the_screen_offers_now(self):
        """A click that opens a chat must not let a later Enter send on turn-start hints."""
        body = FakeBody()
        anna = Control(4, "list item", "Anna", (10, 10, 80, 20), "atspi")
        body.controls_list = [anna]
        perform = body.perform

        def opens_chat(action, alive):
            ok = perform(action, alive)
            if action.kind == "click":
                body.controls_list = [anna, Control(5, "push button", "Send", (150, 70, 40, 20), "atspi")]
            return ok

        body.perform = opens_chat
        brain = ScriptedBrain(["click #4\ntype hi\\n\ndone sent\n"], ["done\n"])
        eng, _ = self.make(brain, body)
        eng.request("tell Anna hi")
        self.assertTrue(wait_until(lambda: eng.state == "review"))
        review = self.event("review")[0]
        self.assertEqual((review["kind"], review["reason"]), ("type", "unidentified-target"))
        self.assertEqual([a.kind for a in body.performed], ["click"])
        self.assertTrue(eng.decline(review["token"]))
        self.assertTrue(eng.wait_idle())
        # The same line in a known context that offers nothing: allowed.
        body.controls_list = [anna]
        brain.scripts.append(["type hi\\n\ndone typed\n"])
        eng.request("type hi")
        self.assertTrue(eng.wait_idle())
        self.assertEqual([a.kind for a in body.performed], ["click", "type"])
        # Where only the page answers, it is asked again 150 ms later: a page may report its new button late.
        page = Control(0, "document web", "Inbox", (0, 0, 200, 100), "probe-static")
        send = Control(0, "push button", "Send", (40, 40, 40, 20), "probe")
        answers = [page, send]
        body.probe = lambda frame, x, y: answers.pop(0) if len(answers) > 1 else answers[0]
        body.perform = perform
        brain.scripts += [["click 50 50\n"], ["click 50 50\ndone clicked\n"]]
        eng.request("send it")
        self.assertTrue(wait_until(lambda: eng.state == "review"))
        self.assertEqual([r["reason"] for r in self.event("review")[1:]], ["effect-send"], "one question")
        self.assertTrue(eng.decline(self.event("review")[-1]["token"]))
        self.assertTrue(eng.wait_idle())
        self.assertEqual(len(body.performed), 2)
        # The page both times, in a complete reading: an empty spot. The click runs without a question.
        answers[:] = [page]
        before = time.monotonic()
        eng.request("click there")
        self.assertTrue(eng.wait_idle())
        self.assertEqual((len(self.event("review")), body.performed[-1].kind, len(body.performed)), (2, "click", 3))
        self.assertGreaterEqual(body.events[-1][0] - before, engine_module.ASK_AGAIN)
        # Measured in Edge: the page answers first at Reply, then Reply itself, which only opens the message.
        body.controls_list = [Control(6, "push button", "Reply", (40, 40, 40, 20), "atspi")]
        answers[:] = [page, Control(0, "push button", "Reply", (40, 40, 40, 20), "probe-opener")]
        brain.scripts.append(["click 50 50\ndone clicked\n"])
        eng.request("open the reply")
        self.assertTrue(eng.wait_idle())
        self.assertEqual((len(self.event("review")), len(body.performed)), (2, 4))
        body.controls_list = [anna]
        # Stop inside the wait: no input.
        asked = threading.Event()
        body.probe = lambda frame, x, y: (asked.set(), page)[1]
        brain.scripts.append(["click 50 50\ndone clicked\n"])
        eng.request("click there")
        self.assertTrue(asked.wait(2))
        stopped = time.monotonic()
        eng.stop()
        time.sleep(engine_module.ASK_AGAIN + 0.1)
        self.assertEqual((body.inputs_after(stopped), len(body.performed), eng.state), ([], 4, "idle"))
        # Send named by the first reading and gone from the second, the page answering both times: one question.
        body.controls_list = [Control(6, "push button", "Send", (40, 40, 40, 20), "atspi")]

        def lost(frame, x, y):
            body.controls_list = [anna]
            return page

        body.probe = lost
        brain.scripts.append(["click 50 50\n"])
        eng.request("send it")
        self.assertTrue(wait_until(lambda: eng.state == "review"))
        self.assertEqual([r["reason"] for r in self.event("review")[2:]], ["effect-send"])
        self.assertTrue(eng.decline(self.event("review")[-1]["token"]))
        self.assertTrue(eng.wait_idle())
        self.assertEqual(len(body.performed), 4)


    def test_approval_that_moves_focus_is_stale_not_performed(self):
        """If the approval surface took focus, the approved action must not land elsewhere."""
        body = FakeBody()
        body.controls_list = [Control(1, "push button", "Send", (100, 50, 40, 20), "atspi")]
        brain = ScriptedBrain(["click #1\n"], ["done\n"])
        eng, _ = self.make(brain, body)
        eng.request("send it")
        self.assertTrue(wait_until(lambda: eng.state == "review"))
        body.window = "approval-hud"  # the HUD took focus when the user clicked Approve
        self.assertTrue(eng.approve(self.event("review")[0]["token"]))
        self.assertTrue(eng.wait_idle())
        self.assertEqual(body.performed, [])
        self.assertEqual(brain.sent[1][0], engine_module.NOTE_APPROVED_STALE.format(kind="click"))

        # Typing turns Send blue and the pointer passes over it: the pixels change, the
        # target keeps its name. One question, one click.
        self.doCleanups()
        body = FakeBody()
        send = Control(1, "push button", "Send", (100, 50, 40, 20), "atspi")
        body.controls_list = [send, Control(2, "text area", "Message", (10, 10, 80, 30), "atspi")]
        body.on_frame = lambda n: setattr(body, "jpeg", b"B") if n == 2 else None  # changed when asked
        body.probe = lambda frame, x, y: send
        brain = ScriptedBrain(["click #1\n"], ["done\n"])
        eng, _ = self.make(brain, body)
        eng.request("send it")
        self.assertTrue(wait_until(lambda: eng.state == "review"))
        body.jpeg = b"C"  # the pointer is over the button during the question
        self.assertTrue(eng.approve(self.event("review")[0]["token"]))
        self.assertTrue(eng.wait_idle())
        self.assertEqual(len(self.event("review")), 1)
        self.assertEqual([(a.kind, a.args) for a in body.performed], [("click", (120, 60))])
        self.assertEqual(brain.sent[1][0], engine_module.NOTE_APPROVED.format(kind="click"))
        # Another name there after the yes: nothing is performed.
        body.jpeg, body.on_frame = b"A", None
        brain.scripts.append(["click #1\n"])
        eng.request("send it again")
        self.assertTrue(wait_until(lambda: len(self.event("review")) == 2))
        body.jpeg = b"D"
        body.probe = lambda frame, x, y: Control(9, "push button", "Delete", (100, 50, 40, 20), "atspi")
        self.assertTrue(eng.approve(self.event("review")[1]["token"]))
        self.assertTrue(eng.wait_idle())
        self.assertEqual(len(body.performed), 1)
        self.assertEqual(brain.sent[-1][0], engine_module.NOTE_APPROVED_STALE.format(kind="click"))
        # The focus moves during the question: an approved Enter is not performed.
        body.focus = lambda frame: send
        brain.scripts.append(["key enter\n"])
        eng.request("press enter")
        self.assertTrue(wait_until(lambda: len(self.event("review")) == 3))
        body.focus = lambda frame: body.controls_list[1]
        self.assertTrue(eng.approve(self.event("review")[2]["token"]))
        self.assertTrue(eng.wait_idle())
        self.assertEqual(len(body.performed), 1)
        self.assertEqual(brain.sent[-1][0], engine_module.NOTE_APPROVED_STALE.format(kind="key"))


FRAME = Frame(1, 1000, 800, b"", 1.0, 0.0, "w")
WINDOW = (0, 0, 1000, 800)


def verdict(line, controls=(), complete=True, active=WINDOW, final=True):
    action = parse_line(line, 1, 1)
    return Guard().check(action, Context(FRAME, list(controls), final=final, complete=complete, active=active))


class GuardTests(unittest.TestCase):
    def assertVerdict(self, got, kind, reason):
        self.assertEqual((got.kind, got.reason), (kind, reason))

    def test_unknown_context_fails_closed(self):
        """Missing, partial or unplaced hints never count as safe (finding: empty controls allowed Send)."""
        label = Control(2, "label", "Inbox", (10, 10, 60, 20), "atspi")
        for name, controls, complete, active in [
            ("no hints", [], False, None),
            ("empty but marked complete, no window", [], True, None),
            ("partial", [label], False, WINDOW),
        ]:
            with self.subTest(name):
                for line in ("click 710 510", "double 710 510", "right 710 510", "drag 5 5 710 510",
                             "key enter", "key space", "type hi\\n"):
                    self.assertVerdict(verdict(line, controls, complete, active), "review", "unidentified-target")
                self.assertVerdict(verdict("type hi", controls, complete, active), "allow", "ok")
                self.assertVerdict(verdict("key tab", controls, complete, active), "allow", "ok")
        # Identified, named targets stay judged by what they are, even in a partial reading.
        self.assertVerdict(verdict("click #2", [label], complete=False), "allow", "ok")
        # Complete hints of the active window say nothing about a point in another window.
        self.assertVerdict(verdict("click 710 510", [], active=(0, 0, 500, 400)), "review", "unidentified-target")
        self.assertVerdict(verdict("click 100 100", [], active=(0, 0, 500, 400)), "allow", "ok")
        stale = Context(FRAME, [], complete=True, active=WINDOW, stale=True)
        self.assertVerdict(Guard().check(parse_line("key enter", 1, 1), stale), "review", "unidentified-target")


    def test_nameless_targets_and_permission_surfaces(self):
        icon = Control(3, "push button", "", (300, 300, 20, 20), "atspi")
        self.assertVerdict(verdict("click #3", [icon]), "review", "unidentified-target")
        self.assertVerdict(verdict("click 305 305", [icon]), "review", "unidentified-target")
        auth = [Control(1, "push button", "Authenticate", (100, 100, 80, 20), "atspi"),
                Control(2, "password text", "", (100, 50, 200, 20), "atspi")]
        self.assertVerdict(verdict("click #1", auth), "review", "effect-credentials")
        self.assertVerdict(verdict("key enter", auth), "review", "effect-credentials")
        self.assertVerdict(verdict("type x", auth), "review", "effect-credentials")
        for role, expected in (("alert", "permission"), ("dialog", "permission"),
                               ("authentication dialog", "credentials")):
            box = Control(4, role, "Open link", (0, 0, 500, 400), "atspi")
            ok = Control(5, "push button", "OK", (400, 350, 40, 20), "atspi")
            with self.subTest(role=role):
                self.assertVerdict(verdict("click #5", [box, ok]), "review", f"effect-{expected}")
                self.assertVerdict(verdict("key enter", [box, ok]), "review", f"effect-{expected}")
                self.assertVerdict(verdict("type yes", [box, ok]), "review", f"effect-{expected}")
                self.assertVerdict(verdict("key tab", [box, ok]), "allow", "ok")
                self.assertVerdict(verdict("click 700 600", [box, ok]), "allow", "ok")  # outside the dialog
        dialog = [Control(4, "dialog", "Unlock", (0, 0, 500, 400), "atspi"),
                  Control(6, "password text", "", (50, 50, 200, 20), "atspi")]
        self.assertVerdict(verdict("click 10 10", dialog), "review", "effect-credentials")
        # Outside the dialog the password field still counts as an offered credential effect.
        self.assertVerdict(verdict("click 700 600", dialog), "review", "unidentified-target")


if __name__ == "__main__":
    unittest.main()
