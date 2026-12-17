"""Engine, guard and action lines with in-process doubles for Brain and Body.

No display, no Qt, no model. The doubles keep the Body contract honestly (alive()
before every event, only releases after it turns false), so what is measured is
the engine's part: when alive turns false, what it releases, and which streamed
lines reach the body. One test per risk named in core/__init__.py.
"""

from __future__ import annotations

import itertools
import json
import sys
import threading
import time
import unittest

from desktop_control.core import engine as engine_module
from desktop_control.core.engine import Engine, region_matches
from desktop_control.core.model import Action, Control, Frame, Hints

from desktop_control.core import actions, guard as guard_module, x11
from desktop_control.core.actions import Malformed, parse_line
from desktop_control.core.brain import BrainError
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

    def test_region_matching_decodes_without_pillow(self):
        """Rule 3 must not hang on an optional import: frames decode through gdk-pixbuf."""

        def frame(fid, mark=None, window="window-1"):
            rows = bytearray(b"\xff" * 200 * 100 * 3)
            if mark:
                x0, y0, x1, y1 = mark
                for y in range(y0, y1):
                    rows[(y * 200 + x0) * 3 : (y * 200 + x1) * 3] = b"\x00" * (x1 - x0) * 3
            return Frame(fid, 200, 100, x11.encode_jpeg(bytes(rows), 200, 100, 85), 1.0, 0.0, window)

        base, far, near = frame(1), frame(2, (170, 70, 190, 90)), frame(3, (15, 15, 25, 25))
        noisy = frame(5, (0, 0, 1, 1))  # different bytes, same region around the target
        click = Action("click", (20, 20), 1, 1)
        saved = sys.modules.get("PIL")
        sys.modules["PIL"] = None  # any import of Pillow now fails
        try:
            self.assertNotEqual(base.jpeg, far.jpeg)
            self.assertTrue(region_matches(base, far, click, []), "change elsewhere keeps the action")
            self.assertTrue(region_matches(base, noisy, Action("click", (100, 50), 1, 1), []))
            self.assertFalse(region_matches(base, near, click, []))
            self.assertFalse(region_matches(base, frame(4, window="window-2"), click, []))
            self.assertFalse(region_matches(base, far, Action("drag", (20, 20, 180, 80), 1, 1), []))
            self.assertFalse(region_matches(base, Frame(6, 200, 100, b"not a jpeg", 1.0, 0.0, "window-1"), click, []))
        finally:
            if saved is None:
                del sys.modules["PIL"]
            else:
                sys.modules["PIL"] = saved

    def test_malformed_line_is_refused_and_logged_without_content(self):
        body = FakeBody()
        body.window = "Online Banking - Firefox"
        body.controls_list = [Control(1, "push button", "Marie's Project", (0, 0, 50, 20), "atspi")]
        brain = ScriptedBrain(
            ["say Hello Marie\ntype my diary\n", "clikc 3 4\nclick 5 5\n"],
            ["click 5"],  # never completed by a newline
            ["done Marie\n"],
        )
        eng, _ = self.make(brain, body)
        eng.request("type my diary")
        self.assertTrue(eng.wait_idle())
        self.assertEqual([a.kind for a in body.performed], ["type"], "nothing after the bad line ran")
        self.assertEqual(brain.sent[1][0], engine_module.NOTE_REFUSED.format(line=3, reason="unknown-verb"))
        self.assertEqual(brain.sent[2][0], engine_module.NOTE_REFUSED.format(line=1, reason="incomplete"))
        refused = [e["reason"] for e in eng.log.entries if e["event"] == "line-refused"]
        self.assertEqual(refused, ["unknown-verb", "incomplete"])
        dump = json.dumps(eng.log.entries)
        for private in ("Marie", "diary", "Banking", "Project", "clikc"):
            self.assertNotIn(private, dump)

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

    def test_unknown_hints_fail_closed_in_the_engine(self):
        """A body that says nothing about coverage (a plain list) gets every unidentified click reviewed."""
        body = FakeBody()
        body.controls = lambda frame: []  # AT-SPI unavailable: plain, empty
        brain = ScriptedBrain(["click 110 55\ndone\n"], ["done\n"])
        eng, _ = self.make(brain, body)
        eng.request("send it")
        self.assertTrue(wait_until(lambda: eng.state == "review"))
        self.assertEqual(self.event("review")[0]["reason"], "unidentified-target")
        self.assertEqual(body.performed, [])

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

    def test_brain_stall_retries_once_on_a_fresh_frame(self):
        brain = ScriptedBrain(["move 1 1\n", BrainError("stall", "session replaced")], ["done recovered\n"])
        eng, body = self.make(brain)
        eng.request("go")
        self.assertTrue(eng.wait_idle())
        self.assertEqual(self.event("done"), [{"text": "recovered"}])
        self.assertEqual(brain.sent[1][0], engine_module.NOTE_BRAIN_RETRY, "input ran: not replayed")
        self.assertGreater(brain.sent[1][1], brain.sent[0][1], "fresh frame")
        errors = [e for e in eng.log.entries if e["event"] == "brain-error"]
        self.assertEqual([e["kind"] for e in errors], ["stall"])
        self.assertNotIn("redacted", json.dumps(eng.log.entries))

    def test_brain_crash_twice_fails_with_a_plain_reason(self):
        brain = ScriptedBrain([BrainError("crash", "exit 1 secret stderr")], [BrainError("crash", "exit 1")])
        eng, body = self.make(brain)
        eng.request("open the file")
        self.assertTrue(eng.wait_idle())
        self.assertEqual(brain.sent[1][0], "open the file", "nothing ran: the same request again")
        self.assertEqual(self.event("fail"), [{"text": engine_module.BRAIN_ERRORS["crash"].format(who="Claude")}])
        self.assertEqual(eng.state, "idle")
        dump = json.dumps(eng.log.entries)
        self.assertNotIn("secret", dump)
        self.assertEqual([e["kind"] for e in eng.log.entries if e["event"] == "brain-error"], ["crash", "crash"])

    def test_plan_limit_refusal_reaches_the_hud_without_retry(self):
        limit = "You've hit your usage limit; resets 5pm"
        brain = ScriptedBrain([BrainError("refused", limit)])
        eng, _ = self.make(brain)
        eng.request("go")
        self.assertTrue(eng.wait_idle())
        self.assertEqual(len(brain.sent), 1)
        self.assertEqual(self.event("fail"), [{"text": limit}])
        self.assertEqual([e.get("kind") for e in eng.log.entries if e["event"] == "brain-error"], ["refused"])
        self.assertNotIn("usage", json.dumps(eng.log.entries))
        brain.scripts.append([BrainError("refused", "policy text from the model")])
        eng.request("again")
        self.assertTrue(eng.wait_idle())
        self.assertEqual(self.event("fail")[-1], {"text": engine_module.BRAIN_ERRORS["refused"].format(who="Claude")})


SEND = Control(1, "push button", "Send", (700, 500, 40, 20), "atspi")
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

    def test_key_aliases_and_orderings_fold_to_one_chord(self):
        sends = ["ctrl+enter", "control+enter", "ctrl+return", "Control_L+Return", "ctrl_r+kp_enter",
                 "ctrl+KP_Enter", "ctrl+shift+return", "shift+ctrl+enter", "shift+control+KP_Enter",
                 "alt+ctrl+enter", "CTRL+ENTER"]
        for combo in sends:
            for controls in ([SEND], []):
                with self.subTest(combo=combo, offered=bool(controls)):
                    self.assertVerdict(verdict(f"key {combo}", controls), "review", "consequential-key")
        for combo in ("shift+delete", "shift_r+Delete", "shift+del", "alt+s", "alt+S", "alt_l+s"):
            with self.subTest(combo=combo):
                self.assertVerdict(verdict(f"key {combo}"), "review", "consequential-key")
        for combo in ("enter", "Return", "KP_Enter", "kp_enter", "shift+return", "alt+KP_Enter", "super+enter",
                      "space", "spacebar", "delete", "del", "ctrl+d", "control+D", "Linefeed", "ISO_Enter"):
            with self.subTest(commit=combo):
                self.assertVerdict(verdict(f"key {combo}", [SEND]), "review", "unidentified-target")
        for combo in ("enter", "shift+return", "ctrl+s", "tab"):
            with self.subTest(quiet=combo):
                self.assertVerdict(verdict(f"key {combo}"), "allow", "ok")
        self.assertEqual(guard_module.normal_key("shift+ctrl+KP_Enter"), guard_module.normal_key("ctrl+shift+enter"))

    def test_type_refuses_raw_control_characters(self):
        for text in ("hi\rthere", "a\tb", "a\bb", "a\x1bb", "a\x00b", "a\x7fb", "a\x85b"):
            with self.subTest(text=repr(text)):
                with self.assertRaises(Malformed) as caught:
                    parse_line("type " + text, 1, 1)
                self.assertEqual(caught.exception.reason, "bad-arguments")
        self.assertEqual(parse_line("type a\\nb\r", 1, 1).args, ("a\nb",), "escaped newline and line-end CR stay")
        # The guard treats a CR like a newline even if an Action carries one.
        context = Context(FRAME, [SEND], complete=True, active=WINDOW)
        got = Guard().check(Action("type", ("hi\rthere",), 1, 1), context)
        self.assertVerdict(got, "review", "unidentified-target")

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

    def test_scroll_needs_final_speech(self):
        self.assertNotIn("scroll", actions.REVERSIBLE)
        self.assertVerdict(verdict("scroll 10 10 0 3", final=False), "refuse", "partial-speech")
        self.assertVerdict(verdict("move 10 10", final=False), "allow", "ok")
        self.assertVerdict(verdict("scroll 10 10 0 3"), "allow", "ok")


if __name__ == "__main__":
    unittest.main()
