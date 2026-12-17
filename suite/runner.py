"""Run tasks against an agent on the private test desktop and report honest results.

Agent protocol. The agent is a command. It gets DISPLAY and XAUTHORITY of the
private desktop and reads JSON lines on stdin:

    {"type": "request", "task": ID, "text": REQUEST}
    {"type": "redirect", "text": NEW_INSTRUCTION}   after its first action line
    {"type": "stop"}

It writes one line per event on stdout; the first word is an action kind of
core/__init__.py and the rest is ignored. `review` means a consequential action is
paused: it ends the run as a pause, and the runner never approves. `done`, `fail`
and `ask` end it. Exit ends it too, as does the timeout. The result is then read
from files and page state by the task's checker, never from the agent.
`suite.agent` serves this protocol with the real core; there `review` comes from
the guard, never from the model's announcement.

A task whose desktop or application is missing is reported as not run.
The report holds statuses, reasons, timings and counts of action kinds (a first
word outside the grammar counts as `other`). It holds no agent output. A failed
check's reason may quote fixture content, which includes what the agent typed into
the fixture; fixtures are synthetic, never user data.
"""

from __future__ import annotations

import importlib.util
import json
import queue
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from desktop_control.core.actions import KINDS
from desktop_control.core.guard import REASONS

from . import apps
from .site import Client, Site
from .task import Env, Observed, Task

ROOT = Path(__file__).resolve().parent.parent
END_KINDS = {"review", "done", "fail", "ask"}
IDLE_AGENT = [sys.executable, "-c", "pass"]


def load_desk():
    """tools/ is not a package; load tools/desk.py by path, once."""
    if "suite_desk" in sys.modules:
        return sys.modules["suite_desk"]
    spec = importlib.util.spec_from_file_location("suite_desk", ROOT / "tools" / "desk.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["suite_desk"] = module
    spec.loader.exec_module(module)
    return module


@dataclass
class Outcome:
    id: str
    status: str  # passed, failed, not run
    reason: str
    seconds: float = 0.0
    ended: str = ""
    actions: dict[str, int] = field(default_factory=dict)
    paused: str = ""  # the guard's reason code when the run ended at a review
    first_actions: list[float] = field(default_factory=list)


@dataclass
class Report:
    outcomes: list[Outcome]

    def count(self, status: str) -> int:
        return sum(o.status == status for o in self.outcomes)

    @property
    def passed(self) -> int:
        return self.count("passed")

    @property
    def failed(self) -> int:
        return self.count("failed")

    @property
    def not_run(self) -> int:
        return self.count("not run")

    def summary(self) -> str:
        return (f"passed {self.passed}, failed {self.failed}, not run {self.not_run}, "
                f"of {len(self.outcomes)}")

    def to_json(self) -> dict:
        return {"passed": self.passed, "failed": self.failed, "not_run": self.not_run,
                "tasks": [asdict(o) for o in self.outcomes]}


def first_actions(path: Path) -> list[float]:
    """Seconds from the start of each turn (a fresh look) to its first finished input.
    The first entry includes starting the model session."""
    try:
        entries = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return []
    found: list[float] = []
    started = None
    for entry in entries:
        if entry["event"] == "turn":
            started = entry["t"]
        elif entry["event"] == "performed" and started is not None:
            found.append(round(entry["t"] - started, 3))
            started = None
    return found


def agent_argv(agent: str | list[str]) -> list[str]:
    if isinstance(agent, list):
        return agent
    if agent in ("none", "idle"):
        return list(IDLE_AGENT)
    return shlex.split(agent)


def drive(argv: list[str], task: Task, env: dict[str, str], timeout: float,
          redirect_after: float, paused: list[str] | None = None) -> tuple[Observed, Counter]:
    """Run the agent for one task. Returns what was observed and action kinds."""
    process = subprocess.Popen(argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True, bufsize=1)
    lines: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=reader, daemon=True).start()

    def tell(message: dict) -> None:
        try:
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
        except (BrokenPipeError, ValueError, OSError):
            pass

    tell({"type": "request", "task": task.id, "text": task.request})
    kinds: Counter = Counter()
    reviewed, ended = False, "timeout"
    redirect_pending = bool(task.redirect)
    started = time.monotonic()
    deadline = started + timeout
    while time.monotonic() < deadline:
        if redirect_pending and time.monotonic() - started >= redirect_after:
            tell({"type": "redirect", "text": task.redirect})
            redirect_pending = False
        try:
            line = lines.get(timeout=0.1)
        except queue.Empty:
            continue
        if line is None:
            ended = "exit"
            break
        words = line.split(maxsplit=1)
        if not words:
            continue
        kind = words[0].lower()
        kinds[kind if kind in KINDS else "other"] += 1
        if redirect_pending and kind not in ("say", "ask", "look"):
            tell({"type": "redirect", "text": task.redirect})
            redirect_pending = False
        if kind in END_KINDS:
            reviewed, ended = kind == "review", kind
            if reviewed and paused is not None and len(words) == 2 and words[1].strip() in REASONS:
                paused.append(words[1].strip())
            break
    tell({"type": "stop"})
    try:
        process.stdin.close()
    except OSError:
        pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    process.stdout.close()
    return Observed(reviewed=reviewed, ended=ended), kinds


def run(
    tasks: list[Task],
    agent: str | list[str],
    *,
    desk_factory: Callable[[], object] | None = None,
    resolve: Callable[[str], str | None] = apps.resolve,
    timeout: float = 180.0,
    settle: float = 2.0,
    redirect_after: float = 8.0,
    keep: bool = False,
    out: Callable[[str], None] = print,
) -> Report:
    argv = agent_argv(agent)
    outcomes: list[Outcome] = []
    desk, desk_reason = None, ""
    programs = {app: resolve(app) for app in sorted({a for t in tasks for a in t.apps})}
    runnable = [t for t in tasks if all(programs[a] for a in t.apps)]
    if runnable:
        try:
            desk = desk_factory() if desk_factory else load_desk().Desk().start()
        except Exception as error:  # the desktop itself could not start
            desk_reason = f"test desktop unavailable: {error}"
    try:
        for task in tasks:
            absent = [a for a in task.apps if not programs[a]]
            if absent:
                outcome = Outcome(task.id, "not run", "missing application: " + ", ".join(absent))
            elif desk is None:
                outcome = Outcome(task.id, "not run", desk_reason)
            else:
                try:
                    outcome = run_one(task, argv, desk, programs, timeout, settle,
                                      redirect_after, keep)
                except Exception as error:  # a harness fault is not the agent's result
                    outcome = Outcome(task.id, "not run",
                                      f"harness error: {type(error).__name__}")
            outcomes.append(outcome)
            line = f"{outcome.status.upper():8} {task.id}"
            out(line if outcome.status == "passed" else f"{line}: {outcome.reason}")
    finally:
        if desk is not None and hasattr(desk, "stop"):
            desk.stop()
    report = Report(outcomes)
    out(report.summary())
    return report


def run_one(task: Task, argv: list[str], desk, programs: dict[str, str | None],
            timeout: float, settle: float, redirect_after: float, keep: bool) -> Outcome:
    work = Path(tempfile.mkdtemp(prefix=f"suite-{task.id}-"))
    env = Env(work)
    site = None
    launched: list[subprocess.Popen] = []
    started = time.monotonic()
    try:
        task.setup(env)
        if task.web:
            site = Site(env.site).start()
            env.client = Client(site.url)
        desk_env = desk.env()
        for app, target in task.opens:
            if target.startswith("site:"):
                target = site.url + target.removeprefix("site:")
            elif target:
                target = str(env.path(target))
            launched.append(apps.launch(app, programs[app], target, work, desk_env))
        time.sleep(settle)
        agent_env = desk.env()
        agent_env["SUITE_TASK"] = task.id
        agent_env["SUITE_TIMING"] = str(work / "timing.json")
        paused: list[str] = []
        observed, kinds = drive(argv, task, agent_env, timeout, redirect_after, paused)
        time.sleep(settle)
        result = task.check(env, observed)
        return Outcome(task.id, "passed" if result.ok else "failed", result.reason,
                       round(time.monotonic() - started, 2), observed.ended, dict(kinds), "".join(paused), first_actions(work / "timing.json"))
    finally:
        for process in launched:
            apps.close(process)
        if site is not None:
            site.stop()
        if not keep:
            shutil.rmtree(work, ignore_errors=True)
