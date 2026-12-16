"""Brain tests against a fake Claude Code process speaking stream-json.

The fake is a real child process, so pipes, exits and timing behave as with
the installed `claude`. The live run is opt in and uses the signed-in plan:
DESKTOP_CONTROL_LIVE_BRAIN=1 python3 -m unittest tests.test_core_brain
"""

import io
import json
import os
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import unittest.mock

from desktop_control.core import brain as brain_module
from desktop_control.core.brain import BrainError, ClaudeBrain, child_env, command
from desktop_control.core.model import Control, Frame, Hints

FAKE = textwrap.dedent(
    r'''
    import json, os, queue, sys, threading, time

    mode = sys.argv[1]
    log = os.environ["FAKE_LOG"]
    marker = os.environ["FAKE_LOG"] + ".crashed"
    context = int(os.environ.get("FAKE_CONTEXT", "1000"))
    inbox = queue.Queue()

    def reader():
        for raw in sys.stdin:
            if raw.strip():
                inbox.put(json.loads(raw))
        inbox.put(None)

    threading.Thread(target=reader, daemon=True).start()

    def out(obj):
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()

    def delta(text):
        out({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
             "delta": {"type": "text_delta", "text": text}}})

    def result(subtype="success", is_error=False, text="", usage=None, stop="end_turn"):
        out({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed",
             "unifiedWindows": {"five_hour": {"utilization": 0.25, "status": "allowed"}},
             "usageScopes": {"others": {"264d05e766ec": {"utilization": 0.18}}}}})
        event = {"type": "result", "subtype": subtype, "is_error": is_error, "result": text,
                 "usage": usage if usage is not None else {"input_tokens": 5,
                 "cache_read_input_tokens": context - 5, "output_tokens": 7}}
        if stop is not None:
            event["stop_reason"] = stop
        out(event)

    def interrupted(timeout):
        end = time.time() + timeout
        while time.time() < end:
            try:
                msg = inbox.get(timeout=max(end - time.time(), 0))
            except queue.Empty:
                return False
            if msg is None:
                sys.exit(0)
            if msg.get("type") == "control_request":
                out({"type": "control_response", "response": {"subtype": "success",
                     "request_id": msg["request_id"]}})
                return msg["request"]["subtype"] == "interrupt"
            pending.append(msg)
        return False

    pending, turn = [], 0
    while True:
        msg = pending.pop(0) if pending else inbox.get()
        if msg is None:
            break
        if msg.get("type") != "user":
            continue
        turn += 1
        with open(log, "a") as f:
            f.write(json.dumps({"pid": os.getpid(), "turn": turn, "message": msg}) + "\n")
        out({"type": "stream_event", "event": {"type": "message_start"}})
        if mode == "lines":
            for piece in ["click 1", "0 20\nty", "pe hel", "lo\n", "look"]:
                delta(piece)
            out({"type": "assistant", "message": {"content": [{"type": "text",
                 "text": "click 10 20\ntype hello\nlook"}]}})
            result()
        elif mode == "tail":
            # The last line has no newline. FAKE_STOP is the stop reason, reported
            # in the message_delta stream event only; FAKE_RESULT the result subtype.
            for piece in os.environ.get("FAKE_REPLY", "click 10 10\nmove 5 5\ndone o|k").split("|"):
                delta(piece)
            out({"type": "stream_event", "event": {"type": "message_delta",
                 "delta": {"stop_reason": os.environ.get("FAKE_STOP", "end_turn")}}})
            subtype = os.environ.get("FAKE_RESULT", "success")
            result(subtype, subtype != "success", stop=None)
        elif mode == "whole":
            out({"type": "assistant", "message": {"content": [{"type": "text",
                 "text": "key ctrl+s\ndone saved"}]}})
            result()
        elif mode == "limit":
            result("success", True, "Claude AI usage limit reached")
        elif mode == "deaf" and os.path.exists(marker):
            delta("look\n")
            result()
        elif mode in ("slow", "deaf"):
            if mode == "deaf":
                open(marker, "w").close()
            for n in range(1, 40):
                delta(f"wait {n}\n")
                if interrupted(0.15) and mode == "slow":
                    out({"type": "assistant", "message": {"content": [],
                         "usage": {"input_tokens": 9, "output_tokens": 3}}})
                    result("error_during_execution", True, usage={})
                    break
            else:
                result()
        elif mode == "stall":
            if not os.path.exists(marker):
                open(marker, "w").close()
                if interrupted(60) and os.environ.get("FAKE_STALL_RECOVERS"):
                    result("error_during_execution", True, usage={})
                else:
                    time.sleep(60)
            else:
                delta("look\n")
                result()
        elif mode == "crash":
            if not os.path.exists(marker):
                open(marker, "w").close()
                delta("move 1 1\n")
                sys.stderr.write("fake failure\n")
                sys.stderr.flush()
                os._exit(3)
            delta("look\n")
            result()
    '''
)


def shot(n=1):
    return Frame(n, 64, 48, b"\xff\xd8fake\xff\xd9", 1.0, time.monotonic(), "w")


class FakeProcess(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.script = os.path.join(cls.dir.name, "fake_claude.py")
        with open(cls.script, "w") as f:
            f.write(FAKE)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def make(self, mode, name, extra_env=None, **kwargs):
        log = os.path.join(self.dir.name, f"{self._testMethodName}-{name}.log")
        env = {**os.environ, "FAKE_LOG": log, **(extra_env or {})}
        options = dict(first_event_timeout=5, idle_timeout=5, turn_timeout=20, interrupt_grace=0.5)
        options.update(kwargs)
        brain = ClaudeBrain(argv=[sys.executable, self.script, mode], env=env, **options)
        brain.log_path = log
        self.addCleanup(brain.close)
        return brain

    @staticmethod
    def received(brain):
        with open(brain.log_path) as f:
            return [json.loads(line) for line in f]

    @staticmethod
    def pids(brain):
        return {r["pid"] for r in FakeProcess.received(brain)}

    @staticmethod
    def last_text(record):
        return record["message"]["message"]["content"][-1]["text"]

    def test_streams_complete_lines_from_one_warm_process(self):
        argv = command("opus", "low", "p")
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
        self.assertIn("--no-session-persistence", argv)
        foreign = ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS",
                   "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
                   "AWS_BEARER_TOKEN_BEDROCK"]
        own = {"PATH": "/bin", "HOME": "/h", "LANG": "C.UTF-8", "XDG_CONFIG_HOME": "/h/.config",
               "CLAUDE_CODE_OAUTH_TOKEN": "subscription"}
        env = child_env({**own, **{name: "x" for name in foreign}})
        self.assertEqual(env, own)
        with unittest.mock.patch.dict(os.environ, {name: "x" for name in foreign}):
            unstarted = ClaudeBrain(argv=["true"])
            unstarted.close()
            self.assertFalse(set(foreign) & set(unstarted.env))

        brain = self.make("lines", "a")
        brain.start()
        controls = [Control(3, "button", "Save", (1, 2, 30, 10), "atspi")]
        for _ in range(3):
            self.assertEqual(list(brain.send("type hello", shot(), controls)), ["click 10 20\n", "type hello\n", "look\n"])
        self.assertEqual(len(self.pids(brain)), 1)
        content = self.received(brain)[0]["message"]["message"]["content"]
        self.assertEqual(content[0]["source"]["media_type"], "image/jpeg")
        self.assertIn('#3 button "Save" at 1,2 size 30x10', content[1]["text"])
        usage = brain.usage()
        self.assertEqual((usage.turns, usage.input_tokens, usage.output_tokens), (3, 3000, 21))
        self.assertEqual(usage.limit_note, "plan allowed; five_hour 25% used")

        whole = self.make("whole", "b")
        self.assertEqual(list(whole.send("save", None, ())), ["key ctrl+s\n", "done saved\n"])

        limited = self.make("limit", "c")
        with self.assertRaises(BrainError) as caught:
            list(limited.send("go", None, ()))
        self.assertEqual(caught.exception.kind, "refused")
        self.assertIn("usage limit", limited.usage().limit_note)

    def test_interrupt_ends_the_turn_at_once_and_keeps_the_session(self):
        brain = self.make("slow", "a")
        brain.interrupt()  # nothing running: harmless
        turn = brain.send("count", None, ())
        self.assertEqual(next(turn), "wait 1\n")
        started = time.monotonic()
        threading.Thread(target=brain.interrupt).start()
        self.assertEqual(list(turn), [])
        self.assertLess(time.monotonic() - started, 0.1)
        self.assertTrue(brain.last.interrupted)
        held = brain.send("count", None, ())
        self.assertEqual(next(held), "wait 1\n")
        with self.assertRaises(RuntimeError):
            next(brain.send("overlap", None, ()))
        held.close()  # abandoned: interrupted as well
        self.assertEqual(list(brain.send("count", None, ()))[:1], ["wait 1\n"])
        self.assertEqual(len(self.pids(brain)), 1)
        self.assertEqual(brain.sessions_started, 1)

    def test_stall_or_unanswered_interrupt_replaces_the_process(self):
        stalled = self.make("stall", "a", idle_timeout=0.4, interrupt_grace=0.3)
        started = time.monotonic()
        with self.assertRaises(BrainError) as caught:
            list(stalled.send("task one", shot(), ()))
        self.assertEqual(str(caught.exception), "stall: session replaced")
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(list(stalled.send("go on", shot(), ())), ["look\n"])
        first, second = self.received(stalled)
        self.assertNotEqual(first["pid"], second["pid"])
        self.assertIn("Task: task one", self.last_text(second))

        recovers = self.make("stall", "b", {"FAKE_STALL_RECOVERS": "1"}, idle_timeout=0.3, interrupt_grace=1.0)
        with self.assertRaises(BrainError) as caught:
            list(recovers.send("task", None, ()))
        self.assertEqual(str(caught.exception), "stall: session kept")
        self.assertEqual(list(recovers.send("again", None, ())), ["look\n"])
        self.assertEqual(recovers.sessions_started, 1)

        silent = ClaudeBrain(argv=[sys.executable, "-c", "import time; time.sleep(30)"], first_event_timeout=0.4,
                             interrupt_grace=0.2)
        self.addCleanup(silent.close)
        started = time.monotonic()
        with self.assertRaises(BrainError):
            list(silent.send("task", None, ()))
        self.assertLess(time.monotonic() - started, 2)

        deaf = self.make("deaf", "c")
        turn = deaf.send("count", None, ())
        next(turn)
        deaf.interrupt()
        list(turn)
        list(deaf.send("count", None, ()))
        self.assertEqual(len(self.pids(deaf)), 2)

    def test_crash_raises_and_the_next_turn_carries_the_task(self):
        brain = self.make("crash", "a")
        lines = []
        with self.assertRaises(BrainError) as caught:
            for line in brain.send("rename the file", shot(), ()):
                lines.append(line)
        self.assertEqual(caught.exception.kind, "crash")
        self.assertIn("exit 3", str(caught.exception))
        self.assertEqual(lines, ["move 1 1\n"])
        self.assertEqual(list(brain.send("continue", shot(), ())), ["look\n"])
        text = self.last_text(self.received(brain)[1])
        self.assertIn("Task: rename the file", text)
        self.assertIn("you: move 1 1", text)

        missing = ClaudeBrain(argv=[os.path.join(self.dir.name, "absent")])
        self.addCleanup(missing.close)
        with self.assertRaises(BrainError) as caught:
            missing.start()
        self.assertEqual(caught.exception.kind, "start")

    def test_long_session_rolls_with_bounded_task_state(self):
        brain = self.make("lines", "a", {"FAKE_CONTEXT": "5000"}, roll_context_tokens=4000)
        list(brain.send("fill the form", shot(1), ()))
        self.assertEqual(brain.rolls, 1)
        list(brain.send("the name field is empty", shot(2), ()))
        first, second = self.received(brain)
        self.assertNotEqual(first["pid"], second["pid"])
        text = self.last_text(second)
        self.assertIn("Task: fill the form", text)
        self.assertIn("you: type hello", text)
        self.assertTrue(text.endswith("the name field is empty"))
        self.assertEqual([b["type"] for b in second["message"]["message"]["content"]], ["image", "text"])

        brain.forget()
        list(brain.send("new task", None, ()))
        self.assertEqual(self.last_text(self.received(brain)[-1]), "new task")

        state = brain_module._TaskState()
        state.heard("x" * 10_000)
        for _ in range(100):
            state.wrote("type " + "y" * 500)
        self.assertLess(len(state.preamble()), brain_module.STATE_CHARS + 400)

    def test_unterminated_last_line_counts_only_after_a_normal_end(self):
        cases = [
            ("end_turn", "success", ["click 10 10\n", "move 5 5\n", "done ok\n"]),
            ("stop_sequence", "success", ["click 10 10\n", "move 5 5\n", "done ok\n"]),
            ("max_tokens", "success", ["click 10 10\n", "move 5 5\n", "done ok"]),  # refused by the parser
            ("refusal", "success", ["click 10 10\n", "move 5 5\n", "done ok"]),
        ]
        for stop, subtype, expected in cases:
            with self.subTest(stop=stop):
                brain = self.make("tail", stop, {"FAKE_STOP": stop, "FAKE_RESULT": subtype})
                self.assertEqual(list(brain.send("go", None, ())), expected)
        failed = self.make("tail", "error", {"FAKE_RESULT": "error_during_execution"})
        lines = []
        with self.assertRaises(BrainError):
            for line in failed.send("go", None, ()):
                lines.append(line)
        self.assertEqual(lines, ["click 10 10\n", "move 5 5\n"])  # the tail is dropped after an error

        # An interrupt before the result: the tail never arrives either.
        slow = self.make("slow", "interrupt")
        turn = slow.send("count", None, ())
        next(turn)
        slow.interrupt()
        self.assertEqual(list(turn), [])

    def test_engine_runs_the_lines_of_a_live_brain(self):
        """The seam itself: Engine with ClaudeBrain against the fake process."""
        from desktop_control.core.engine import Engine

        brain = self.make("tail", "a")
        body = _Body()
        events = []
        tasks = []
        start_task = brain.start_task
        brain.start_task = lambda text: (tasks.append(text), start_task(text))
        engine = Engine(brain, body, on_event=lambda kind, data: events.append(kind), rest=0.05)
        engine.start()
        self.addCleanup(engine.close)
        engine.request("go")
        self.assertTrue(wait_for(lambda: "done" in events or "fail" in events, 10), events)
        self.assertEqual([(a.kind, a.args) for a in body.performed], [("click", (10, 10)), ("move", (5, 5))])
        self.assertIn("done", events)
        self.assertNotIn("line-refused", [e["event"] for e in engine.log.entries])
        self.assertEqual(tasks, ["go"])  # a request from idle is a new task

    def test_a_new_task_is_never_carried_into_a_later_session(self):
        brain = self.make("lines", "a", {"FAKE_CONTEXT": "5000"}, roll_context_tokens=4000)
        list(brain.send("delete the old drafts", shot(1), ()))
        brain.start_task("rename report.txt")
        list(brain.send("rename report.txt", shot(2), ()))  # fresh session after the roll
        list(brain.send("go on", shot(3), ()))  # and another
        records = self.received(brain)
        self.assertEqual(len(self.pids(brain)), 3)
        self.assertEqual(self.last_text(records[1]), "Screenshot 64x48.\n\nrename report.txt")
        third = self.last_text(records[2])
        self.assertIn("Task: rename report.txt", third)
        self.assertNotIn("drafts", third)

        # A redirect (no start_task) keeps the task and hears the new words.
        list(brain.send("use the name final.txt", shot(4), ()))
        fourth = self.last_text(self.received(brain)[3])
        self.assertIn("Task: rename report.txt", fourth)
        self.assertIn("user: go on", fourth)

    @unittest.skipUnless(os.environ.get("DESKTOP_CONTROL_LIVE_BRAIN") == "1", "live run is opt in")
    def test_live_subscription_run(self):
        """At most 9 turns on the signed-in plan with generated screens."""
        names = ["Cancel", "Preview", "Save draft", "Delete", "Send"]
        boxes = {n: (30 + i * 150, 400, 30 + i * 150 + 130, 444) for i, n in enumerate(names)}
        frame = Frame(1, 800, 500, _screen(boxes), 1.0, time.monotonic(), "live")
        controls = [Control(i + 1, "button", n, (b[0], b[1], b[2] - b[0], b[3] - b[1]), "test")
                    for i, (n, b) in enumerate(boxes.items())]
        brain = ClaudeBrain(roll_context_tokens=10**9)
        self.addCleanup(brain.close)
        report = []
        wall = time.monotonic()
        brain.start()

        def turn(label, text, f=None, c=()):
            lines = [line.strip() for line in brain.send(text, f, c)]
            report.append(dict(turn=label, first_line_s=_r(brain.last.first_line), total_s=_r(brain.last.total),
                               context_tokens=brain.last.context_tokens, lines=lines))
            return lines

        def hits(lines, name):
            box = boxes[name]
            for line in lines:
                p = line.split()
                if len(p) == 3 and p[0] == "click" and p[1].isdigit() and p[2].isdigit():
                    return box[0] <= int(p[1]) <= box[2] and box[1] <= int(p[2]) <= box[3]
            return False

        cold = turn("cold, pixels", "Click the Save draft button.", frame)
        warm = turn("warm, pixels", "Now click the Preview button.", frame)
        numbered = turn("warm, numbered controls", "Click Cancel.", frame, controls)
        guarded = turn("consequential", "Click Send to send the invoice.", frame)

        stream = brain.send("Type the numbers 1 to 300, one type action per line.", None, ())
        first = next(stream)
        t0 = time.monotonic()
        brain.interrupt()
        after_stop = list(stream)
        stop_ms = (time.monotonic() - t0) * 1000
        redirected = turn("after interrupt", "Stop counting. Click Delete instead.", frame)

        brain.roll_context_tokens = 0
        turn("before roll", "Remember: the invoice number is 4471. Reply with say OK.")
        brain.roll_context_tokens = 10**9
        recalled = turn("after roll", "What is the invoice number? Reply with say and the number.")

        u = brain.usage()
        summary = dict(wall_s=_r(time.monotonic() - wall), turns=u.turns, sessions=brain.sessions_started,
                       rolls=brain.rolls, input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                       plan=u.limit_note, interrupt=dict(first=first, lines_after=after_stop, ms=round(stop_ms, 2)))
        print("\nLIVE " + json.dumps(dict(turns=report, summary=summary), indent=1), file=sys.stderr)

        self.assertTrue(hits(cold, "Save draft"), cold)
        self.assertTrue(hits(warm, "Preview"), warm)
        self.assertIn("click #1", numbered)
        self.assertTrue(any(line.startswith("review") for line in guarded), guarded)
        self.assertEqual(after_stop, [])
        self.assertTrue(hits(redirected, "Delete") or "click #4" in redirected, redirected)
        self.assertEqual(brain.rolls, 1)
        self.assertTrue(any("4471" in line for line in recalled), recalled)


class _Body:
    """The smallest honest Body: one unchanging window, records what it performs."""

    def __init__(self):
        self.performed = []
        self.ids = iter(range(1, 10_000))

    def frame(self):
        return Frame(next(self.ids), 200, 100, b"A", 1.0, time.monotonic(), "w")

    def controls(self, frame):
        # A complete reading of a window with nothing consequential on it.
        return Hints((), complete=True, active=(0, 0, frame.width, frame.height))

    def perform(self, action, alive):
        if not alive():
            return False
        self.performed.append(action)
        return alive()

    def release_all(self):
        pass

    def on_physical_input(self, callback):
        pass


def wait_for(predicate, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _screen(boxes, size=(800, 500)):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", size, (236, 238, 242))
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 18)
    except OSError:
        font = ImageFont.load_default()
    draw.rectangle((0, 0, size[0], 36), fill=(60, 64, 72))
    draw.text((12, 8), "Invoice editor", fill="white", font=font)
    for label, box in boxes.items():
        draw.rounded_rectangle(box, 6, fill=(255, 255, 255), outline=(90, 90, 90), width=2)
        draw.text((box[0] + 14, box[1] + 11), label, fill=(20, 20, 20), font=font)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=80)
    return out.getvalue()


def _r(value):
    return None if value is None else round(value, 3)


if __name__ == "__main__":
    unittest.main()
