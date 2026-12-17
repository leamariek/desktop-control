"""Claude, Codex and Grok as one brain for the engine, each on the person's own subscription.

Whoever is chosen takes the next turn. A change of mind in the middle of a task hands the new one
what was asked and done so far. Signing in is left to each program's own command.
"""
from __future__ import annotations

import logging
import subprocess
import threading
import time
from collections.abc import Iterator, Sequence

from .core.brain import AUTH_PREFIXES, AUTH_VARIABLES, BrainError, ClaudeBrain, _TaskState, child_env
from .core.model import Control, Frame, Usage
from .core.place import QUIET, NoAnswer, Place, installed, present
from .core.rpc import KEYS, CodexBrain, GrokBrain, subscription_env

NAMES = ("Claude", "Codex", "Grok")
MAKE = {"Claude": ClaudeBrain, "Codex": CodexBrain, "Grok": GrokBrain}
# how each program tells whether it is signed in, the words that mean yes, and how it signs in
CHECK = {"Claude": (("claude", "auth", "status"), '"authmethod": "claude.ai"'),
         "Codex": (("codex", "login", "status"), "using chatgpt"),
         "Grok": (("grok", "models"), "logged in with grok.com")}
SIGN_IN = {"Claude": ("claude", "auth", "login"), "Codex": ("codex", "login"), "Grok": ("grok", "login", "--oauth")}
DROP = (*AUTH_PREFIXES, *AUTH_VARIABLES, *KEYS)
AGAIN = 2.0          # seconds before a no is asked again
log = logging.getLogger(__name__)


def _env() -> dict[str, str]:
    return child_env(subscription_env())


def _says_yes(name: str) -> bool | None:
    command, yes = CHECK[name]
    place = Place(command[0])
    try:
        said = subprocess.run(place.command(list(command[1:]), drop=DROP), env=_env(), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, **QUIET)
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        place.clear()
    if yes in (said.stdout + said.stderr).lower():
        return True
    log.info("%s check ended with %s and %d characters", name, said.returncode, len(said.stdout + said.stderr))
    return False


def signed_in(name: str) -> bool | None:
    """Whether the program is here and signed in with a subscription, None when nothing answered in time.
    A no is asked again once, since a program sometimes says something else for a moment.
    Takes up to a few seconds, a minute while WSL wakes up."""
    try:
        if not present(CHECK[name][0][0]):
            return False
    except NoAnswer:
        return None
    said = _says_yes(name)
    if said is False:
        time.sleep(AGAIN)
        said = _says_yes(name)
    return said


def sign_in(name: str) -> bool:
    """Run the program's own sign-in in the browser, and wait for it."""
    if signed_in(name):
        return True
    program, *rest = SIGN_IN[name]
    if not installed(program):
        return False
    place = Place(program)
    try:
        subprocess.run(place.command(rest, drop=DROP), env=_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=300, **QUIET)
    except (OSError, subprocess.TimeoutExpired):
        return False
    finally:
        place.clear()
    return signed_in(name) is True


class Minds:
    """The brain the engine sees."""

    def __init__(self, system_prompt: str, make: dict | None = None) -> None:
        self.system_prompt, self.make = system_prompt, make or MAKE
        self.made: dict[str, object] = {}
        self.name = NAMES[0]
        self.warmed: set[str] = set()
        self.instructions = ""
        self.state = _TaskState()
        self.last = ""               # who took the last turn of this task
        self.at_work = None
        self.sending = None          # the brain whose turn runs now
        self.dropped = None          # dropped while its turn ran
        self.lock = threading.Lock()

    def _get(self, name: str):
        with self.lock:
            if name not in self.made:
                self.made[name] = self.make[name](system_prompt=self.system_prompt)
            return self.made[name]

    def use(self, name: str) -> None:
        """Who takes the next turn. Their session opens now, so the first word finds it ready."""
        self.name = name
        self.ready(name)

    def ready(self, name: str) -> None:
        """Open a session ahead of time, so that a spoken name finds it waiting."""
        if name not in self.warmed:
            self.warmed.add(name)
            threading.Thread(target=self._warm, args=(name,), daemon=True).start()

    def _warm(self, name: str) -> None:
        try:
            self._get(name).start()
        except BrainError as error:
            self.warmed.discard(name)
            with self.lock:      # made while WSL was asleep, it may know no way in: the next one is made afresh
                brain = self.made.pop(name, None)
                if brain is not None and brain is self.sending:
                    self.dropped, brain = brain, None      # closed when its turn ends
            if brain is not None:
                brain.close()
            log.info("%s is not ready: %s", name, error.kind)      # said when it is asked

    def start(self) -> None:
        self.use(self.name)

    def start_task(self, text: str) -> None:
        self.state, self.last = _TaskState(), ""
        self._get(self.name).start_task(text)

    def send(self, text: str, frame: Frame | None, controls: Sequence[Control] = ()) -> Iterator[str]:
        name = self.name
        brain = self.at_work = self._get(name)
        state, asked = self.state, text
        if not self.last and self.instructions.strip():
            text = f"Standing instructions from the user:\n{self.instructions.strip()}\n\nNow: {text}"
        elif self.last and self.last != name:
            brain.start_task(asked)      # whatever it did before belongs to another task
            text = state.preamble() + "\n\n" + text
        self.last = name
        state.heard(asked)
        with self.lock:
            self.sending = brain
        try:
            for line in brain.send(text, frame, controls):
                state.wrote(line.rstrip("\n"))
                yield line
        finally:
            with self.lock:
                self.sending, gone, self.dropped = None, self.dropped, None      # one turn at a time
            if gone is not None:
                gone.close()

    def interrupt(self) -> None:
        if self.at_work is not None:
            self.at_work.interrupt()

    def usage(self) -> Usage:
        return self._get(self.name).usage()

    def close(self) -> None:
        with self.lock:
            brains, self.dropped = [*self.made.values(), self.dropped], None
        for brain in brains:
            if brain is not None:
                brain.close()
