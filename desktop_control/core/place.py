"""Where Claude Code, Codex and Grok are found, and how they are started.

On Linux they run next to us. On Windows they may be installed there, or inside WSL, where they are
started through `wsl.exe` with the sign-in they have there.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

WINDOWS = sys.platform == "win32"
QUIET = {"creationflags": 0x08000000} if WINDOWS else {}      # no console window for a child

# Runs inside WSL: finds the program, drops what must not reach it, and becomes it.
INSIDE = """
import sys,os,json,base64,shutil,subprocess
job=json.loads(base64.b64decode(sys.argv[2]))
home=os.path.expanduser('~')
try: path=subprocess.run(['bash','-lc','printf %s "$PATH"'],capture_output=True,text=True,timeout=5).stdout
except Exception: path=''
os.environ['PATH']=':'.join([home+'/.local/bin',path or os.environ.get('PATH','')])
found=shutil.which(job['name'])
if not found: sys.exit(127)
if job.get('look'): sys.exit(0)
for k in list(os.environ):
    if k.startswith(tuple(job['drop'])): del os.environ[k]
os.makedirs(job['folder'],mode=0o700,exist_ok=True); os.chdir(job['folder'])
for n,text in job['files'].items(): open(n,'w',encoding='utf-8').write(text)
os.environ.update(job['env'])
os.execv(found,[found,*job['args']])
"""


def _inside(job: dict) -> list[str]:
    pack = lambda text: base64.b64encode(text.encode()).decode()      # no quoting between two systems
    return ["wsl.exe", "-e", "python3", "-c", "import sys,base64;exec(base64.b64decode(sys.argv[1]))",
            pack(INSIDE), pack(json.dumps(job))]


class NoAnswer(Exception):
    """WSL did not answer: it may still be waking up. Ask again later."""


_known: dict[str, bool] = {}      # only what WSL itself answered
_failed: dict[str, float] = {}    # when a look last failed: it is not repeated for AGAIN seconds
_looks: dict[str, threading.Lock] = {}
_guard = threading.Lock()
AGAIN = 5.0


def _in_wsl(name: str) -> bool:
    if not WINDOWS or shutil.which("wsl.exe") is None:
        return False
    if name in _known:
        return _known[name]
    with _guard:
        look = _looks.setdefault(name, threading.Lock())
    with look:      # one look for each program: whoever asks meanwhile waits for its answer
        if name not in _known:
            if time.monotonic() - _failed.get(name, -AGAIN) < AGAIN:
                raise NoAnswer(name)
            try:
                code = subprocess.run(_inside({"name": name, "look": True}), stdin=subprocess.DEVNULL,
                                      capture_output=True, timeout=30, **QUIET).returncode
            except (OSError, subprocess.TimeoutExpired) as error:
                _failed[name] = time.monotonic()
                raise NoAnswer(name) from error
            if code not in (0, 127):      # 127: looked and not found. Anything else is WSL itself failing
                _failed[name] = time.monotonic()
                raise NoAnswer(f"{name}: {code}")
            _known[name] = code == 0
    return _known[name]


def present(name: str) -> bool:
    """Whether the program is here. Raises NoAnswer when WSL did not answer."""
    return shutil.which(name) is not None or _in_wsl(name)


def installed(name: str) -> bool:
    """Whether the program is here. Without an answer, it is not, for now."""
    try:
        return present(name)
    except NoAnswer:
        return False


class Place:
    """A folder of its own for one program, and the command line that starts it there."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.local = shutil.which(name)
        self.here = tempfile.mkdtemp(prefix="dc-brain-")
        # what the program itself calls its folder
        self.folder = self.here if self.local or not WINDOWS else "/tmp/" + os.path.basename(self.here)

    def command(self, args: list[str], files: dict[str, str] | None = None, env: dict[str, str] | None = None,
                drop: tuple[str, ...] = ()) -> list[str]:
        if not self.local and installed(self.name):
            return _inside({"name": self.name, "args": args, "files": files or {}, "env": env or {}, "drop": drop,
                            "folder": self.folder})
        for name, text in (files or {}).items():
            with open(os.path.join(self.here, name), "w", encoding="utf-8") as out:
                out.write(text)
        return [self.local or self.name, *args]

    def clear(self) -> None:
        shutil.rmtree(self.here, ignore_errors=True)
