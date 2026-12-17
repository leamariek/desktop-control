"""Brain tests against a fake Claude Code process speaking stream-json.

The fake is a real child process, so pipes, exits and timing behave as with
the installed `claude`. The live run is opt in and uses the signed-in plan:
DESKTOP_CONTROL_LIVE_BRAIN=1 python3 -m unittest tests.test_core_brain
"""

import json
import os
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import unittest.mock

from desktop_control.core.brain import ClaudeBrain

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


if __name__ == "__main__":
    unittest.main()
