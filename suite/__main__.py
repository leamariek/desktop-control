"""Command line: list the tasks, check the environment, or run an agent."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import apps, runner
from .tasks import BY_ID, TASKS


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m suite", description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="list the tasks")
    mode.add_argument("--env", action="store_true", help="show the desktop and applications found")
    mode.add_argument("--run", action="store_true", help="run an agent over the tasks")
    parser.add_argument("--agent", default="none",
                        help='agent command, or "none" for an agent that does nothing')
    parser.add_argument("--task", action="append", default=[], help="task id, repeatable")
    parser.add_argument("--timeout", type=float, default=180.0, help="seconds per task")
    parser.add_argument("--keep", action="store_true", help="keep each task's working folder")
    parser.add_argument("--json", type=Path, help="write the report here")
    args = parser.parse_args(argv)

    unknown = [t for t in args.task if t not in BY_ID]
    if unknown:
        parser.error("unknown task: " + ", ".join(unknown))
    tasks = [BY_ID[t] for t in args.task] if args.task else list(TASKS)

    if args.list:
        for task in tasks:
            tags = ",".join(sorted(task.tags)) or "-"
            print(f"{task.id:24} {'+'.join(task.apps):20} {tags:10} {task.request}")
        print(f"{len(tasks)} tasks")
        return 0

    if args.env:
        absent = runner.load_desk().missing()
        print("desktop: " + ("ready" if not absent else "missing " + ", ".join(absent)))
        for app in sorted(apps.KNOWN):
            print(f"{app}: {apps.resolve(app) or 'missing'}")
        return 0

    report = runner.run(tasks, args.agent, timeout=args.timeout, keep=args.keep)
    if args.json:
        args.json.write_text(json.dumps(report.to_json(), indent=2))
    return 0 if report.failed == 0 and report.not_run == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
