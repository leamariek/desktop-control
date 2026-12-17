"""What a stopped turn still says must never reach the next one, a new AI must know the task, and an AI
is not thrown out on one wrong word."""
import queue
import unittest

from desktop_control.core.rpc import CodexBrain, GrokBrain


class Child:
    """Answers nothing by itself: the test puts the messages in."""

    alive = True

    def __init__(self):
        self.heard, self.sent = queue.Queue(), []

    def send(self, method, params):
        self.sent.append((method, params))
        return len(self.sent)

    tell = send

    def close(self):
        pass


class Stopped(unittest.TestCase):
    def brain(self, kind):
        brain = kind("")
        brain.child, brain.session, brain.spare = Child(), "s", "next"
        brain._fresh = False
        brain._begin()
        self.addCleanup(brain.close)
        return brain

    def test_codex_drops_the_stopped_turn(self):
        brain = self.brain(CodexBrain)
        hear = brain.child.heard.put
        delta = lambda turn, text: {"method": "item/agentMessage/delta", "params": {"threadId": "s", "turnId": turn, "delta": text}}
        hear({"id": 1, "result": {"turn": {"id": "a"}}})
        hear(delta("a", "click 1 1\n"))
        lines = brain.send("first", None)
        self.assertEqual(next(lines), "click 1 1\n")
        brain.interrupt()
        self.assertEqual(list(lines), [])
        hear(delta("a", "click 2 2\n"))
        hear({"id": 3, "result": {"turn": {"id": "b"}}})
        hear(delta("a", "click 3 3\n"))
        hear({"method": "turn/completed", "params": {"threadId": "s", "turn": {"id": "a", "status": "interrupted"}}})
        hear(delta("b", "done yes\n"))
        hear({"method": "turn/completed", "params": {"threadId": "s", "turn": {"id": "b", "status": "completed"}}})
        self.assertEqual(list(brain.send("second", None)), ["done yes\n"])

    def test_grok_drops_the_stopped_turn(self):
        brain = self.brain(GrokBrain)
        hear = brain.child.heard.put
        chunk = lambda text: {"method": "session/update", "params": {"sessionId": "s", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}}
        hear(chunk("click 1 1\n"))
        lines = brain.send("first", None)
        self.assertEqual(next(lines), "click 1 1\n")
        brain.interrupt()
        self.assertEqual(list(lines), [])
        hear(chunk("click 2 2\n"))
        hear({"id": 1, "result": {"stopReason": "cancelled"}})
        hear(chunk("done yes\n"))
        hear({"id": 3, "result": {"stopReason": "end_turn"}})
        self.assertEqual(list(brain.send("second", None)), ["done yes\n"])


if __name__ == "__main__":
    unittest.main()
