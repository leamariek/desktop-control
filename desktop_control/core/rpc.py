"""Codex and Grok behind the `Brain` protocol: one warm child process each, spoken to in JSON-RPC.

Both are the user's own installed programs with the user's own sign-in. Every API key is taken out
of their environment, they get no tools, and whatever they ask to be allowed is declined: all they
do here is look at a picture and answer in action lines, exactly like the Claude brain.
"""
from __future__ import annotations

import base64
import itertools
import json
import os
import queue
import subprocess
import threading
import time
from collections.abc import Iterator, Sequence
from typing import Any

from .brain import SYSTEM_PROMPT, BrainError, _TaskState, user_message
from .place import QUIET, Place, installed
from .model import Control, Frame, Usage

# Anything that would bill an API account instead of the subscription.
KEYS = ("OPENAI_", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "XAI_", "GROK_API_KEY", "GROK_CODE_XAI_API_KEY", "AZURE_OPENAI_")


def subscription_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(KEYS)}


class Child:
    """A JSON-RPC process on stdin and stdout, one message per line."""

    def __init__(self, argv: list[str], cwd: str, jsonrpc: bool, env: dict[str, str] | None = None) -> None:
        self.extra = {"jsonrpc": "2.0"} if jsonrpc else {}
        self.process = subprocess.Popen(argv, cwd=cwd, env=subscription_env() | (env or {}), encoding="utf-8", stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1, **QUIET)
        self.ids = itertools.count(1)
        self.waiting: dict[int, queue.Queue] = {}
        self.heard: queue.Queue = queue.Queue()      # notifications, and answers nobody waits for
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if "method" in message and "id" in message:
                # It wants to run or read something. Not here.
                self._write({"id": message["id"], "error": {"code": -32000, "message": "declined"}})
            elif "method" not in message and message.get("id") in self.waiting:
                self.waiting.pop(message["id"]).put(message)
            else:
                self.heard.put(message)
        self.heard.put(None)
        for waiting in list(self.waiting.values()):
            waiting.put({"error": {"message": "ended"}})

    def _write(self, message: dict) -> None:
        with self.lock:
            try:
                self.process.stdin.write(json.dumps(self.extra | message) + "\n")
                self.process.stdin.flush()
            except (BrokenPipeError, ValueError, OSError):
                pass

    def tell(self, method: str, params: dict | None = None) -> None:
        self._write({"method": method} | ({} if params is None else {"params": params}))

    def send(self, method: str, params: dict) -> int:
        """A request whose answer arrives in `heard`."""
        number = next(self.ids)
        self._write({"id": number, "method": method, "params": params})
        return number

    def call(self, method: str, params: dict, timeout: float = 20.0) -> dict:
        number, answer = next(self.ids), queue.Queue()
        self.waiting[number] = answer
        self._write({"id": number, "method": method, "params": params})
        try:
            message = answer.get(timeout=timeout)
        except queue.Empty:
            self.waiting.pop(number, None)
            raise BrainError("start", f"{method} did not answer") from None
        if "error" in message:
            raise BrainError("start", str(message["error"].get("message", ""))[:200])
        return message.get("result") or {}

    @property
    def alive(self) -> bool:
        return self.process.poll() is None

    def close(self) -> None:
        if self.alive:
            self.process.terminate()
            try:
                self.process.wait(2)
            except subprocess.TimeoutExpired:
                self.process.kill()


class RpcBrain:
    """What both have in common: one turn at a time, lines as they stream, a clean cut on interrupt."""

    program = ""
    silence = 45.0        # seconds without a word before the turn counts as stalled

    def __init__(self, system_prompt: str = SYSTEM_PROMPT) -> None:
        self.system_prompt = system_prompt
        self.child: Child | None = None
        self.session = ""
        self.spare = ""          # the next task's session, opened ahead: a new one is slow to its first word
        self.state = _TaskState()
        self.place = Place(self.program)
        self.cwd = self.place.here
        self._stop = threading.Event()
        self._fresh = True
        self._lock = threading.RLock()
        self._turns = 0
        self._closed = False

    # -- the protocol

    def start(self) -> None:
        with self._lock:
            if self._closed:
                raise BrainError("start", "closed")
            if self.child is None or not self.child.alive:
                if not installed(self.program):
                    raise BrainError("start", f"{self.program} is not installed")
                child = self._open()
                if self._closed:      # closed while it started: nothing may be left running
                    child.close()
                    raise BrainError("start", "closed")
                self.child = child
                self.session = self.spare = ""
            if not self.session:
                self.session, self.spare = self.spare or self._new_session(), ""
                self._begin()

    def start_task(self, text: str) -> None:
        self._fresh = True

    def _lay_out(self) -> None:
        try:
            with self._lock:
                if not self.spare and not self._closed and self.child and self.child.alive:
                    self.spare = self._new_session()
        except BrainError:
            pass      # then the next task opens its own

    def send(self, text: str, frame: Frame | None, controls: Sequence[Control] = ()) -> Iterator[str]:
        self._stop.clear()
        if self._fresh:
            self._fresh, self.state = False, _TaskState()
            if self._turns:
                self.session = ""
        carried = bool(self.state.task) and not self.session
        self.start()
        self.state.heard(text)
        words = user_message(text, frame, controls)["message"]["content"][-1]["text"]
        if carried:
            words = self.state.preamble() + "\n\n" + words
        child = self.child
        self._turns += 1
        self._prompt(words, base64.b64encode(self._picture(frame)).decode("ascii") if frame else None)
        buffer, last = "", time.monotonic()
        while not self._stop.is_set():
            try:
                message = child.heard.get(timeout=0.05)
            except queue.Empty:
                if time.monotonic() - last > self.silence:
                    self._cut()
                    raise BrainError("stall")
                continue
            if message is None:
                self.session = ""
                raise BrainError("crash")
            last = time.monotonic()
            chunk, end = self._hear(message)
            buffer += chunk
            while "\n" in buffer and not self._stop.is_set():
                line, buffer = buffer.split("\n", 1)
                if line.strip():
                    self.state.wrote(line)
                    yield line.strip("\r") + "\n"
            if end:
                if not self.spare:
                    threading.Thread(target=self._lay_out, daemon=True).start()
                if buffer.strip() and not self._stop.is_set():
                    yield buffer.strip("\r") + ("\n" if end == "done" else "")
                if end not in ("done", "cut", "long"):
                    raise BrainError("refused", end)
                return

    def interrupt(self) -> None:
        if not self._stop.is_set():
            self._stop.set()
            self._cut()

    def usage(self) -> Usage:
        return Usage(self._turns, 0, 0, "")

    def close(self) -> None:
        self._closed = True
        self._stop.set()
        if self.child is not None:
            self.child.close()
        self.place.clear()

    # -- what differs

    def _picture(self, frame: Frame) -> bytes:
        return frame.jpeg

    def _open(self) -> Child: ...
    def _new_session(self) -> str: ...
    def _begin(self) -> None: ...
    def _prompt(self, words: str, picture: str | None) -> None: ...
    def _hear(self, message: dict[str, Any]) -> tuple[str, str]: ...      # words, and how it ended or ""
    def _cut(self) -> None: ...


class CodexBrain(RpcBrain):
    """Codex through its app server, on the ChatGPT plan it is signed in with."""

    program = "codex"
    model, effort = "gpt-6.1-terra", "low"      # made for seeing and using a computer
    # the person's own hooks and additions belong to their coding, not to this
    without = ("apps", "plugins", "hooks", "goals", "multi_agent", "shell_snapshot")

    def _open(self) -> Child:
        child = Child(self.place.command(["app-server", *(x for f in self.without for x in ("--disable", f)),
                                          "-c", "mcp_servers={}", "-c", "project_doc_max_bytes=0"], drop=KEYS), self.cwd, False)
        try:
            child.call("initialize", {"clientInfo": {"name": "desktop-control", "version": "1"},
                                      "capabilities": {"experimentalApi": True}})
            child.tell("initialized")
            account = child.call("account/read", {}).get("account") or {}
            if account.get("type") != "chatgpt":
                raise BrainError("start", "Codex is not signed in with a ChatGPT plan")
        except BrainError:
            child.close()      # a start that failed leaves nothing running
            raise
        return child

    def _begin(self) -> None:
        self.turn = ""

    def _new_session(self) -> str:
        made = self.child.call("thread/start", {
            "ephemeral": True, "cwd": self.place.folder, "sandbox": "read-only", "approvalPolicy": "never", "environments": [],
            "model": self.model, "baseInstructions": self.system_prompt, "config": {"web_search": "disabled"}})
        return made["thread"]["id"]

    def _prompt(self, words: str, picture: str | None) -> None:
        content: list[dict] = [{"type": "text", "text": words}]
        if picture:
            content.append({"type": "image", "url": "data:image/jpeg;base64," + picture, "detail": "original"})
        self.turn = ""
        self.asked = self.child.send("turn/start", {"threadId": self.session, "input": content, "model": self.model,
                                                    "effort": self.effort, "serviceTierForTurn": "priority"})

    def _hear(self, message: dict[str, Any]) -> tuple[str, str]:
        if message.get("id") == self.asked:
            if "error" in message:
                return "", str(message["error"].get("message", "refused"))[:200]
            self.turn = message["result"]["turn"]["id"]
            return "", ""
        method, params = message.get("method", ""), message.get("params") or {}
        if params.get("threadId") not in (None, self.session):
            return "", ""
        if not self.turn or self.turn not in (params.get("turnId"), (params.get("turn") or {}).get("id")):
            return "", ""      # what an earlier turn left behind
        if method == "item/agentMessage/delta":
            return params["delta"], ""
        elif method == "item/completed" and (params.get("item") or {}).get("type") == "agentMessage":
            return "\n", ""      # each message stands on lines of its own
        elif method == "turn/completed":
            turn = params["turn"]
            if turn.get("status") == "interrupted":
                return "", "cut"
            error = turn.get("error")
            return "", str(error.get("message", "refused"))[:200] if error else "done"
        return "", ""

    def _cut(self) -> None:
        if self.child and self.session and self.turn:
            self.child.send("turn/interrupt", {"threadId": self.session, "turnId": self.turn})
        else:
            self.session = ""      # cut before it had a name: the next turn gets a clean thread


RULER = """
The thin lines over the screenshot are a ruler only you see: red numbers are x, blue numbers are y, in
pixels. Read every position off it, and never mention it. Do not deliberate over positions: take the nearest
values and answer at once. Where a numbered control is what you want, always write
click #N and no position: the number cannot miss. You have no tools: answer in action lines only."""


def ruled(jpeg: bytes) -> bytes:
    """The picture with a faint line every 50 pixels and its value at every 100."""
    try:
        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QColor, QImage, QPainter
    except ImportError:
        return jpeg
    picture = QImage.fromData(jpeg).convertToFormat(QImage.Format.Format_RGB32)
    wide, high = picture.width(), picture.height()
    p = QPainter(picture)
    for x in range(50, wide, 50):
        p.fillRect(x, 0, 1, high, QColor(220, 0, 0, 50))
    for y in range(50, high, 50):
        p.fillRect(0, y, wide, 1, QColor(0, 0, 220, 50))
    for x in range(0, wide, 100):
        for y in range(0, high, 100):
            _digits(p, x + 2, y + 2, x, QColor(200, 0, 0, 200))
            _digits(p, x + 2, y - 8, y, QColor(0, 0, 200, 200))
    p.end()
    out = QBuffer()
    out.open(QIODevice.OpenModeFlag.WriteOnly)
    picture.save(out, "JPEG", 88)
    return bytes(out.data())


# 3 by 5 dots each, so that no font and no window system is needed
SHAPES = ("75557", "26227", "71747", "71717", "55711", "74717", "74757", "71122", "75757", "75717")


def _digits(p, x: int, y: int, value: int, color) -> None:
    for d in str(value) if value else "":
        for row, bits in enumerate(SHAPES[int(d)]):
            for column in range(3):
                if int(bits) >> (2 - column) & 1:
                    p.fillRect(x + column, y + row, 1, 1, color)
        x += 4


class GrokBrain(RpcBrain):
    """Grok through its agent mode (Agent Client Protocol), on the plan it is signed in with.

    It reads a picture well and places things in it badly, 50 pixels off and more. With a ruler drawn
    over its copy of the picture that shrinks to a few.
    """

    program = "grok"
    model, effort = "grok-4.6", "low"
    asked = 0
    owed = 0      # a turn that was cut and has not ended yet

    def _open(self) -> Child:
        # The person's own Grok may be set to approve everything and to bring its servers along. Not here:
        # no tool in view, every one denied, the searches xAI runs on its own side switched off (they ask
        # nobody), and the kernel keeps it in its empty folder. It has to be given one tool to take the rest
        # away, and that one is taken away again. With a tool in view it thinks ten times as long.
        profile = ("---\nname: ink\ndescription: Answers a picture in action lines\ntools: ask_user_question\n"
                   "disallowedTools: ask_user_question, search_tool, use_tool\nmcpInheritance: none\n---\n"
                   f"{self.system_prompt}\n{RULER}\n")
        # The flags for the model and the thinking level are not heard in this mode; the configuration is.
        # Without it a session ran on the person's own default model. It reads its list of models from
        # what it keeps: inside the sandbox its fetch of a list older than five minutes never gets
        # through, and it waited 5 s for it at start and 5 s more for the first session.
        quiet = {"GROK_BACKEND_SEARCH": "0", "GROK_CONFIG": json.dumps({
            "features": {"backend_tools": False, "remote_fetch": False},
            "models": {"default": self.model, "default_reasoning_effort": self.effort}})}
        argv = self.place.command(
            ["--deny", "*", "--permission-mode", "dontAsk", "--no-subagents", "--disable-web-search", "--sandbox", "strict",
             "agent", "--no-leader", "--model", self.model, "--reasoning-effort", self.effort,
             "--agent-profile", f"{self.place.folder}/ink.md", "stdio"], {"ink.md": profile}, quiet, KEYS)
        child = Child(argv, self.cwd, True, quiet)
        try:
            child.call("initialize", {"protocolVersion": 1, "clientCapabilities": {
                "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}})
        except BrainError:
            child.close()      # a start that failed leaves nothing running
            raise
        return child

    def _begin(self) -> None:
        self.ended = True

    def _new_session(self) -> str:
        made = self.child.call("session/new", {"cwd": self.place.folder, "mcpServers": [],
                                               "_meta": {"systemPromptOverride": f"{self.system_prompt}\n{RULER}"}})
        return made["sessionId"]

    def _picture(self, frame: Frame) -> bytes:
        return ruled(frame.jpeg)

    def _prompt(self, words: str, picture: str | None) -> None:
        content: list[dict] = [{"type": "text", "text": words}]
        if picture:
            content.append({"type": "image", "data": picture, "mimeType": "image/jpeg"})
        self.owed = 0 if self.ended else self.asked
        self.ended = False
        self.asked = self.child.send("session/prompt", {"sessionId": self.session, "prompt": content})

    def _hear(self, message: dict[str, Any]) -> tuple[str, str]:
        if self.owed and message.get("id") == self.owed:
            self.owed = 0
        if self.owed:
            return "", ""
        if message.get("id") == self.asked:
            self.ended = True
            if "error" in message:
                return "", str(message["error"].get("message", "refused"))[:200]
            reason = (message.get("result") or {}).get("stopReason", "")
            return "", {"end_turn": "done", "cancelled": "cut", "max_tokens": "long"}.get(reason, reason or "refused")
        params = message.get("params") or {}
        if params.get("sessionId") != self.session:
            return "", ""
        update = params.get("update") or {}
        if update.get("sessionUpdate") == "agent_message_chunk":
            return (update.get("content") or {}).get("text", ""), ""
        if update.get("sessionUpdate") == "tool_call":
            self.child.close()      # it has none here: it answers in lines or not at all
            return "", "reached for a tool"
        return "", ""

    def _cut(self) -> None:
        if self.child and self.session:
            self.child.tell("session/cancel", {"sessionId": self.session})
