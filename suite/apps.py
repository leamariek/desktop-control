"""Applications the tasks need: where they are and how each is opened in its initial state."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

CANDIDATES: dict[str, tuple[str, ...]] = {
    "chrome": ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"),
    "editor": ("gedit", "gnome-text-editor", "mousepad", "xed", "pluma", "kate",
               "featherpad", "leafpad"),
    "files": ("nautilus", "thunar", "pcmanfm", "nemo", "caja", "dolphin"),
    "libreoffice": ("libreoffice", "soffice"),
}
KNOWN = frozenset(CANDIDATES)


def resolve(app: str) -> str | None:
    """Path of the first installed program for an application, or None."""
    override = os.environ.get(f"SUITE_{app.upper()}")
    names = (override,) if override else CANDIDATES[app]
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def app_env(base: dict[str, str], work: Path) -> dict[str, str]:
    """A fresh home and fresh settings, so no user profile is read or changed.

    The session bus stays the one `base` names: the desk's private bus, which the
    agent shares, so the agent reads these applications' accessibility tree.
    """
    env = dict(base)
    env.update({
        "HOME": str(work / "home"),
        "XDG_CONFIG_HOME": str(work / "config"),
        "XDG_DATA_HOME": str(work / "data"),
        "XDG_CACHE_HOME": str(work / "cache"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    })
    env.pop("SESSION_MANAGER", None)
    return env


def command(app: str, program: str, target: str, work: Path) -> list[str]:
    if app == "chrome":
        argv = [
            program, f"--user-data-dir={work / 'chrome'}", "--no-first-run",
            "--no-default-browser-check", "--disable-sync", "--password-store=basic",
            "--disable-features=Translate,OutdatedBuildDetector", "--new-window", target,
        ]
    elif app == "libreoffice":
        argv = [program, "--norestore", "--nologo",
                f"-env:UserInstallation={(work / 'libreoffice').as_uri()}"]
        argv += [target] if target else ["--writer"]
    else:
        argv = [program] + ([target] if target else [])
    return argv


def launch(app: str, program: str, target: str, work: Path, env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(
        command(app, program, target, work),
        env=app_env(env, work),
        cwd=work / "home",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def close(process: subprocess.Popen, grace: float = 3.0) -> None:
    """End an application this runner started, with everything it spawned."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            time.sleep(0.05)
        if process.poll() is not None:
            # The group may outlive its leader (an application's own children).
            try:
                os.killpg(process.pid, 0)
            except (ProcessLookupError, PermissionError):
                return
