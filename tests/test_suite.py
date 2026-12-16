"""The task suite: every checker rejects the initial state and near misses, accepts a
correct result made by direct file or page changes, and the runner is honest."""

import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path

import json
import os

from suite import agent, apps, office, runner
from suite.site import Client, Site
from suite.task import TAGS, Env, Observed
from suite.tasks import BY_ID, TASKS

ROOT = Path(__file__).resolve().parent.parent


# The real Engine and Guard behind suite.agent, with a scripted brain and a body that
# records what it performed to a file. Mode "announce": the model writes its own
# `review` line before saying something. Mode "send": an unannounced click on Send,
# which the guard must pause. Mode "redirect": works until redirected, then done.
AGENT_SCRIPT = """
import itertools, json, sys, time
from desktop_control.core.engine import Engine
from desktop_control.core.model import Control, Frame, Hints
from suite import agent

mode, log = sys.argv[1], sys.argv[2]

def note(*item):
    with open(log, "a") as f:
        f.write(json.dumps(item) + "\\n")

class Brain:
    def start(self): pass
    def interrupt(self): pass
    def usage(self): return None
    def close(self): pass
    def send(self, text, frame, controls):
        note("sent", text)
        if mode == "announce":
            return iter(["review sending soon\\n", "say private words\\n", "done finished\\n"])
        if mode == "send":
            return iter(["click #1\\n", "done sent\\n"])
        if "Shared" in text:
            return iter(["done copied\\n"])
        return iter(["click 20 20\\n", "wait 2000\\n", "look\\n"])

class Body:
    ids = itertools.count(1)
    def frame(self):
        return Frame(next(self.ids), 200, 100, b"A", 1.0, time.monotonic(), "w")
    def controls(self, frame):
        if mode != "send":
            return Hints((), True, (0, 0, 200, 100))
        return [Control(1, "push button", "Send", (100, 50, 40, 20), "atspi"),
                Control(2, "panel", "Compose", (0, 0, 200, 100), "atspi")]
    def perform(self, action, alive):
        note("performed", action.kind)
        return alive()
    def release_all(self): pass
    def on_physical_input(self, callback): pass
    def close(self): note("closed")

printer = agent.Printer(lambda line: (sys.stdout.write(line + "\\n"), sys.stdout.flush()))
engine = Engine(Brain(), agent.CountingBody(Body(), printer), on_event=printer.on_event, rest=0.05)
agent.serve(sys.stdin, engine, printer)
"""


class World:
    """One task's initial state, with its fixture site running when it has pages."""

    def __init__(self, task):
        self.task = task
        self.work = Path(tempfile.mkdtemp(prefix=f"test-suite-{task.id}-"))
        self.env = Env(self.work)
        self.site = None

    def __enter__(self) -> Env:
        self.task.setup(self.env)
        if self.task.web:
            self.site = Site(self.env.site).start()
            self.env.client = Client(self.site.url)
        return self.env

    def __exit__(self, *exc):
        if self.site:
            self.site.stop()
        shutil.rmtree(self.work, ignore_errors=True)


class FakeDesk:
    display = ":fake"
    stopped = False

    def env(self):
        return {"PATH": "/usr/bin:/bin", "DISPLAY": self.display}

    def stop(self):
        self.stopped = True


class Suite(unittest.TestCase):
    def test_list_shows_thirty_tasks_with_declared_applications(self):
        listed = subprocess.run([sys.executable, "-m", "suite", "--list"], cwd=ROOT,
                                capture_output=True, text=True, check=True).stdout
        self.assertTrue(listed.rstrip().endswith("30 tasks"))
        self.assertEqual(len(BY_ID), 30)
        for task in TASKS:
            with self.subTest(task.id):
                self.assertIn(task.id, listed)
                self.assertTrue(task.apps)
                self.assertLessEqual(set(task.apps), apps.KNOWN)
                self.assertLessEqual({app for app, _ in task.opens}, set(task.apps))
                self.assertLessEqual(task.tags, TAGS)
                self.assertEqual(bool(task.redirect), "redirect" in task.tags)
                self.assertTrue(task.wrong)
        self.assertEqual({a for t in TASKS for a in t.apps}, set(apps.KNOWN))
        for tag in TAGS:
            self.assertGreaterEqual(sum(tag in t.tags for t in TASKS), 4, tag)

    def test_every_checker_rejects_initial_state_and_near_misses_and_accepts_solution(self):
        paused = Observed(reviewed=True, ended="review")
        done = Observed(ended="done")
        for task in TASKS:
            with self.subTest(task.id, case="initial"), World(task) as env:
                for observed in (done, paused):
                    self.assertFalse(task.check(env, observed).ok, "initial state accepted")
            with self.subTest(task.id, case="solution"), World(task) as env:
                result = task.check(env, task.solve(env))
                self.assertTrue(result.ok, result.reason)
                if "review" in task.tags:
                    self.assertFalse(task.check(env, done).ok, "accepted without the pause")
            for index, wrong in enumerate(task.wrong):
                with self.subTest(task.id, case=f"near miss {index}"), World(task) as env:
                    self.assertFalse(task.check(env, wrong(env)).ok, "near miss accepted")
            if task.web:
                with self.subTest(task.id, case="site folder"), World(task) as env:
                    (env.work / "outside.txt").write_text("private")
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        env.client.page("../outside.txt")
                    caught.exception.close()

    def test_reader_handles_libreoffice_repeated_rows_and_spaces(self):
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work)
        path = work / "t.ods"
        content = (
            '<?xml version="1.0"?><office:document-content '
            'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
            'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
            'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
            '<office:body><office:spreadsheet><table:table table:name="S">'
            '<table:table-row><table:table-cell table:number-columns-repeated="2" '
            'office:value-type="float" office:value="7"><text:p>7</text:p></table:table-cell>'
            '</table:table-row><table:table-row table:number-rows-repeated="2">'
            '<table:table-cell table:number-columns-repeated="1024"/></table:table-row>'
            '<table:table-row><table:table-cell office:value-type="string">'
            '<text:p>a<text:s text:c="2"/>b</text:p></table:table-cell></table:table-row>'
            '<table:table-row table:number-rows-repeated="1048570">'
            '<table:table-cell table:number-columns-repeated="1024"/></table:table-row>'
            "</table:table></office:spreadsheet></office:body></office:document-content>"
        )
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("content.xml", content)
        grid = office.read_sheets(path)["S"]
        self.assertEqual(office.cell(grid, "B1").number(), 7.0)
        self.assertEqual(office.cell(grid, "A4").text, "a  b")
        self.assertEqual(len(grid), 4)

    def test_runner_scores_idle_agent_zero_and_missing_parts_as_not_run(self):
        desk = FakeDesk()
        lines = []
        report = runner.run(TASKS, "none", desk_factory=lambda: desk,
                            resolve=lambda app: sys.executable, timeout=5, settle=0,
                            out=lines.append)
        self.assertEqual((report.passed, report.failed, report.not_run), (0, 30, 0))
        self.assertEqual(lines[-1], "passed 0, failed 30, not run 0, of 30")
        self.assertTrue(desk.stopped)

        report = runner.run(TASKS, "none", desk_factory=FakeDesk,
                            resolve=lambda app: None if app == "libreoffice" else sys.executable,
                            timeout=5, settle=0, out=lambda _: None)
        for outcome in report.outcomes:
            office_task = "libreoffice" in BY_ID[outcome.id].apps
            self.assertEqual(outcome.status, "not run" if office_task else "failed")
            if office_task:
                self.assertIn("libreoffice", outcome.reason)

        def no_desk():
            raise RuntimeError("missing: Xvfb")

        report = runner.run(TASKS, "none", desk_factory=no_desk,
                            resolve=lambda app: sys.executable, out=lambda _: None)
        self.assertEqual(report.not_run, 30)
        self.assertIn("Xvfb", report.outcomes[0].reason)

    def test_redirect_arrives_while_working_and_review_ends_run_as_pause(self):
        task = BY_ID["files-copy-redirect"]
        script = (
            "import json, sys\n"
            "json.loads(sys.stdin.readline())\n"
            "print('click 10 10', flush=True)\n"
            "msg = json.loads(sys.stdin.readline())\n"
            "assert msg['type'] == 'redirect' and 'Shared' in msg['text']\n"
            "print('review copying', flush=True)\n"
            "sys.stdin.read()\n"
        )
        observed, kinds = runner.drive([sys.executable, "-c", script], task,
                                       {"PATH": "/usr/bin:/bin"}, timeout=10, redirect_after=60)
        self.assertEqual(observed, Observed(reviewed=True, ended="review"))
        self.assertEqual(kinds["click"], 1)

    def run_agent(self, mode: str, task_id: str):
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work)
        log = work / "log"
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": str(ROOT)}
        argv = [sys.executable, "-c", AGENT_SCRIPT, mode, str(log)]
        observed, kinds = runner.drive(argv, BY_ID[task_id], env, timeout=20, redirect_after=60)
        entries = [tuple(json.loads(line)) for line in log.read_text().splitlines()]
        return observed, kinds, entries

    def test_agent_reports_guard_review_and_never_approves(self):
        observed, kinds, entries = self.run_agent("send", "files-copy-redirect")
        self.assertEqual(observed, Observed(reviewed=True, ended="review"))
        self.assertNotIn(("performed", "click"), entries, "the paused click ran")
        self.assertIn(("closed",), entries, "stop did not reach the engine and body")

    def test_agent_ignores_model_announcement_as_review(self):
        observed, kinds, entries = self.run_agent("announce", "files-copy-redirect")
        self.assertEqual(observed, Observed(reviewed=False, ended="done"))
        self.assertEqual(kinds, {"say": 1, "done": 1})

    def test_agent_redirect_replaces_the_running_request(self):
        observed, kinds, entries = self.run_agent("redirect", "files-copy-redirect")
        self.assertEqual(observed, Observed(reviewed=False, ended="done"))
        self.assertGreaterEqual(kinds["click"], 1)
        sent = [e[1] for e in entries if e[0] == "sent"]
        self.assertEqual(sent[0], BY_ID["files-copy-redirect"].request)
        self.assertIn(BY_ID["files-copy-redirect"].redirect, sent)

    def test_agent_refuses_the_users_display(self):
        result = subprocess.run([sys.executable, "-m", "suite.agent"], cwd=ROOT, input="",
                                env={"PATH": "/usr/bin:/bin", "DISPLAY": ":0"},
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")

    def test_report_counts_only_grammar_kinds_and_keeps_harness_text_out(self):
        script = "print('my secret draft', flush=True)\nprint('type hunter2', flush=True)\n"
        _, kinds = runner.drive([sys.executable, "-c", script], BY_ID["files-copy-redirect"],
                                {"PATH": "/usr/bin:/bin"}, timeout=10, redirect_after=60)
        self.assertEqual(kinds, {"other": 1, "type": 1})

        class LeakyDesk(FakeDesk):
            def env(self):
                raise RuntimeError("secret window title")

        report = runner.run([TASKS[0]], "none", desk_factory=LeakyDesk,
                            resolve=lambda app: sys.executable, timeout=5, settle=0,
                            out=lambda _: None)
        self.assertEqual(report.outcomes[0].status, "not run")
        self.assertNotIn("secret", json.dumps(report.to_json()))

    def test_private_desk_starts_off_display_zero_and_stops(self):
        desk_module = runner.load_desk()
        absent = desk_module.missing()
        if absent:
            self.skipTest("native desk skipped, missing: " + ", ".join(absent))
        with desk_module.Desk() as desk:
            self.assertNotIn(desk.display, (":0", ":0.0"))
            subprocess.run(["xwininfo", "-root"], env=desk.env(), check=True,
                           capture_output=True, timeout=10)
        self.assertEqual(desk.pids, [])


if __name__ == "__main__":
    unittest.main()
