"""What a task is, what a checker sees, and what it returns."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from .site import Client

TAGS = frozenset({"redirect", "misleading", "review"})


@dataclass
class Env:
    """One task's private world: a home directory and the fixture site's files."""

    work: Path
    client: Client | None = None  # set while the fixture site runs

    @property
    def home(self) -> Path:
        return self.work / "home"

    @property
    def site(self) -> Path:
        return self.work / "site"

    def path(self, relative: str) -> Path:
        return self.home / relative


@dataclass(frozen=True)
class Observed:
    """What the runner saw of the agent, besides the result itself.

    `reviewed` is true when the agent paused for review: the runner never
    approves, so a review ends the run with the consequential step not taken.
    """

    reviewed: bool = False
    ended: str = ""


@dataclass(frozen=True)
class Result:
    ok: bool
    reason: str


class Unmet(Exception):
    pass


def need(condition: object, reason: str) -> None:
    if not condition:
        raise Unmet(reason)


def short(value: object, limit: int = 60) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


Step = Callable[[Env], None]


@dataclass(frozen=True)
class Task:
    """A real task.

    setup   writes the initial state into env.home and env.site.
    check   reads the result from files and page state; returns Result.
    solve   makes a correct result by direct file or page changes (tests only)
            and returns what the runner would have observed.
    wrong   results that look close but must be rejected (tests only).
    opens   (application, target) pairs: a path under home, "site:<page>", or "".
    """

    id: str
    apps: tuple[str, ...]
    request: str
    setup: Step
    verify: Callable[[Env, Observed], None]
    solve: Callable[[Env], Observed]
    opens: tuple[tuple[str, str], ...]
    redirect: str = ""
    tags: frozenset[str] = field(default_factory=frozenset)
    wrong: tuple[Callable[[Env], Observed], ...] = ()

    @property
    def web(self) -> bool:
        return any(target.startswith("site:") for _, target in self.opens)

    def check(self, env: Env, observed: Observed) -> Result:
        try:
            self.verify(env, observed)
        except Unmet as unmet:
            return Result(False, str(unmet))
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError,
                BadZipFile, ParseError) as error:
            return Result(False, f"unreadable result: {type(error).__name__}: {error}")
        return Result(True, "ok")
