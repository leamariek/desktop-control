"""The suite's agent: the app's core (Engine, linux.Body, MANNERS and Claude, Codex or Grok) behind the runner protocol.

    python3 -m suite --run --agent "python3 -m suite.agent"

It drives the display in DISPLAY (the runner's private desktop) and refuses :0.

In (JSON lines on stdin):
    request   Engine.request(text)
    redirect  Engine.request(text), which replaces the running request
    stop      Engine.stop(), then close and exit; end of input does the same

Out (one line per event, the first word is the kind, nothing else of the event):
    an input or overlay kind     once the body performed it or the HUD would draw it
    say                          the model said something
    review REASON                the guard paused a consequential action (REASON is
                                 the guard's code). Never approved here: the action
                                 is not taken. The model's own `review` line is an
                                 announcement and is not printed.
    done, fail, ask              the request ended; `fail` also when the engine ended
                                 it without a terminal line (fault, turn limit)

No typed text, said text, control names or window titles reach stdout.
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
from collections.abc import Callable, Iterable
from typing import Any

PRIVATE_REFUSED = (":0", ":0.0")


class Printer:
    """Turns engine events into runner lines. `on_event` returns at once; a writer
    thread does the output, so the engine lock never waits on the pipe."""

    def __init__(self, write: Callable[[str], None]):
        self._write = write
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.Lock()
        self._active = False
        self._stopping = False
        self._thread = threading.Thread(target=self._drain, name="suite-agent-out", daemon=True)
        self._thread.start()

    def begin(self) -> None:
        with self._lock:
            self._active = True

    def stopping(self) -> None:
        with self._lock:
            self._stopping = True

    def performed(self, kind: str) -> None:
        self._put(kind)

    def on_event(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "review":
            self._put(f"review {data.get('reason', '')}".rstrip())
        elif kind in ("done", "fail", "ask"):
            self._end(kind)
        elif kind == "say":
            self._put("say")
        elif kind == "overlay":
            self._put(str(data.get("kind", "overlay")))
        elif kind == "state" and data.get("state") == "idle":
            self._end("fail")  # ended with no terminal event: a fault or a limit

    def close(self, timeout: float = 2.0) -> None:
        self._lines.put(None)
        self._thread.join(timeout)

    def _end(self, kind: str) -> None:
        with self._lock:
            if not self._active or self._stopping:
                return
            self._active = False
        self._lines.put(kind)

    def _put(self, line: str) -> None:
        with self._lock:
            if self._stopping:
                return
        self._lines.put(line)

    def _drain(self) -> None:
        while (line := self._lines.get()) is not None:
            try:
                self._write(line)
            except (BrokenPipeError, ValueError, OSError):
                return


class CountingBody:
    """The body, reporting each performed action's kind (never its arguments)."""

    def __init__(self, body, printer: Printer):
        self._body = body
        self._printer = printer

    def perform(self, action, alive) -> bool:
        ok = self._body.perform(action, alive)
        if ok:
            self._printer.performed(action.kind)
        return ok

    def __getattr__(self, name: str):
        return getattr(self._body, name)


def serve(lines: Iterable[str], engine, printer: Printer) -> None:
    """Map runner messages to the engine until stop or end of input. Never approves."""
    engine.start()
    try:
        for raw in lines:
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            kind = message.get("type") if isinstance(message, dict) else None
            if kind in ("request", "redirect"):
                printer.begin()
                engine.request(str(message.get("text", "")))
            elif kind == "stop":
                break
    finally:
        printer.stopping()
        engine.stop()
        engine.close()
        target = os.environ.get("SUITE_TIMING")
        if target and hasattr(engine, "log"):  # kinds, codes and times only (rule 6)
            with open(target, "w", encoding="utf-8") as out:
                json.dump(engine.log.entries, out)
        close = getattr(engine.body, "close", None)
        if close is not None:
            close()
        printer.close()


def build(display: str, printer: Printer):
    """The app's brain and body without the ink: its MANNERS and linux.Body, which
    asks the window under the pointer. Imported here, so that refusing :0 needs no Qt."""
    from types import SimpleNamespace

    from desktop_control import linux
    from desktop_control.app import MANNERS
    from desktop_control.core.brain import ClaudeBrain
    from desktop_control.core.rpc import CodexBrain, GrokBrain
    from desktop_control.core.engine import Engine

    os.environ["DISPLAY"] = display  # linux.Body reads it from the environment
    body = CountingBody(linux.Body(SimpleNamespace(covered=(), own=set())), printer)
    brains = {"claude": ClaudeBrain, "codex": CodexBrain, "grok": GrokBrain}
    brain = brains[(sys.argv[1:] or ["claude"])[0]](system_prompt=MANNERS)
    return Engine(brain, body, on_event=printer.on_event)


def _write(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def main() -> int:
    display = os.environ.get("DISPLAY", "")
    if not display or display in PRIVATE_REFUSED:
        print("suite agent: needs the private test display, not " + (display or "none"),
              file=sys.stderr)
        return 2
    printer = Printer(_write)
    try:
        engine = build(display, printer)
    except Exception as error:  # no X11 library, no XTEST, no display
        print(f"suite agent: cannot start: {type(error).__name__}", file=sys.stderr)
        printer.close()
        return 2
    serve(sys.stdin, engine, printer)
    return 0


if __name__ == "__main__":
    sys.exit(main())
