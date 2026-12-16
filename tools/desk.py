"""Start and stop the private X test desktop: Xvfb plus openbox on a free display.

Tests never send input to DISPLAY=:0. The desktop accepts only local Unix-socket
connections that hold its own cookie, so nothing outside the run can reach it.
It brings its own D-Bus session bus with an accessibility bus: the agent and the
applications share it, and the user's session bus is never handed on, so the agent
reads the accessibility tree of this desktop and of no other.

    python3 tools/desk.py check          what is missing, exit 0 when ready
    python3 tools/desk.py start          start and print the display; state in --state
    python3 tools/desk.py status
    python3 tools/desk.py stop
"""

from __future__ import annotations

import argparse
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

REQUIRED = ("Xvfb", "openbox", "xauth")
SIZE = "1440x900x24"
LAUNCHERS = ("/usr/libexec/at-spi-bus-launcher", "/usr/lib/at-spi2-core/at-spi-bus-launcher")
FIRST_DISPLAY = 90
LAST_DISPLAY = 199
DEFAULT_STATE = Path(tempfile.gettempdir()) / f"desk-{os.getuid()}" / "desk.json"


class DeskUnavailable(RuntimeError):
    """A program the desktop needs is missing; the reason names it."""


def missing() -> list[str]:
    return [name for name in REQUIRED if shutil.which(name) is None]


def launcher() -> str | None:
    """The accessibility bus launcher, or None where at-spi2-core is missing."""
    return next((path for path in LAUNCHERS if os.path.exists(path)), None)


def _display_taken(number: int) -> bool:
    # Xvfb writes no lock file when it is given -displayfd, and where /tmp/.X11-unix is
    # not writable (WSLg mounts it read-only) it listens on the abstract socket only.
    path = f"/tmp/.X11-unix/X{number}"
    if Path(f"/tmp/.X{number}-lock").exists() or Path(path).exists():
        return True
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        return probe.connect_ex("\0" + path) == 0


def free_display() -> int:
    for number in range(FIRST_DISPLAY, LAST_DISPLAY + 1):
        if not _display_taken(number):
            return number
    raise RuntimeError("no free X display between :90 and :199")


@dataclass
class Desk:
    """One private display. Use as a context manager or call start and stop."""

    size: str = SIZE
    root: Path | None = None
    display: str = ""
    pids: list[int] = field(default_factory=list)
    authority: str = ""
    bus: str = ""  # the private session bus; "" where dbus-daemon is missing

    def env(self, base: dict[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ if base is None else base)
        for name in ("WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS"):
            env.pop(name, None)
        if self.bus:
            env["DBUS_SESSION_BUS_ADDRESS"] = self.bus
            env["ACCESSIBILITY_ENABLED"] = "1"
        env["DISPLAY"] = self.display
        env["XAUTHORITY"] = self.authority
        env["XDG_SESSION_TYPE"] = "x11"
        env["GDK_BACKEND"] = "x11"
        env["QT_QPA_PLATFORM"] = "xcb"
        return env

    def start(self, timeout: float = 10.0) -> "Desk":
        absent = missing()
        if absent:
            raise DeskUnavailable("missing: " + ", ".join(absent))
        self.root = Path(self.root or tempfile.mkdtemp(prefix="desk-"))
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        number = free_display()
        self.display = f":{number}"
        if self.display in (":0", ":0.0"):
            raise RuntimeError("refusing the user's display :0")
        self.authority = str(self.root / "Xauthority")
        cookie = os.urandom(16).hex()
        Path(self.authority).touch(mode=0o600)
        subprocess.run(
            ["xauth", "-f", self.authority, "add", self.display, ".", cookie],
            check=True,
            capture_output=True,
        )
        # -displayfd: Xvfb writes the display number once it accepts connections,
        # on whichever socket it could create (a file, or only the abstract one).
        ready, signal_fd = os.pipe()
        try:
            server = subprocess.Popen(
                [
                    "Xvfb", self.display, "-screen", "0", self.size,
                    "-nolisten", "tcp", "-auth", self.authority, "-noreset",
                    "-displayfd", str(signal_fd),
                ],
                pass_fds=(signal_fd,),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        finally:
            os.close(signal_fd)
        self.pids.append(server.pid)
        try:
            served = _read_line(ready, timeout, server)
        finally:
            os.close(ready)
        if served != str(number):
            self.stop()
            raise RuntimeError(f"Xvfb did not start on {self.display}")
        self._start_bus(timeout)
        manager = subprocess.Popen(
            ["openbox", "--sm-disable"],
            env=self.env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.pids.append(manager.pid)
        time.sleep(0.3)
        if manager.poll() is not None:
            self.stop()
            raise RuntimeError("openbox exited at start")
        return self

    def _start_bus(self, timeout: float) -> None:
        """A session bus for this desktop alone, and its accessibility bus."""
        daemon = shutil.which("dbus-daemon")
        if daemon is None:
            return
        # Services the bus activates inherit its environment: this desktop's, never :0.
        bus = subprocess.Popen(
            [daemon, "--session", "--nofork", "--print-address=1"],
            env=self.env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.pids.append(bus.pid)
        address = bus.stdout.readline().decode().strip()
        bus.stdout.close()
        if not address:
            self.stop()
            raise RuntimeError("the private session bus did not start")
        self.bus = address
        path = launcher()
        if path is None:
            return
        a11y = subprocess.Popen(
            [path, "--launch-immediately"],
            env=self.env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.pids.append(a11y.pid)
        deadline = time.monotonic() + timeout
        while not _a11y_ready(self.env()):
            if a11y.poll() is not None or time.monotonic() > deadline:
                self.stop()
                raise RuntimeError("the accessibility bus did not start")
            time.sleep(0.1)

    def stop(self) -> None:
        for pid in reversed(self.pids):
            _end(pid)
        self.pids.clear()

    def __enter__(self) -> "Desk":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    def to_json(self) -> dict:
        return {
            "display": self.display,
            "pids": self.pids,
            "authority": self.authority,
            "bus": self.bus,
            "root": str(self.root),
        }


def _a11y_ready(env: dict[str, str]) -> bool:
    """The private session bus answers for org.a11y.Bus."""
    if shutil.which("dbus-send") is None:
        time.sleep(0.5)
        return True
    probe = subprocess.run(
        ["dbus-send", "--session", "--print-reply", "--dest=org.a11y.Bus",
         "/org/a11y/bus", "org.a11y.Bus.GetAddress"],
        env=env,
        capture_output=True,
        timeout=5,
    )
    return probe.returncode == 0


def _read_line(fd: int, timeout: float, process: subprocess.Popen) -> str:
    """One line from a pipe, or what arrived before the timeout or the writer's exit."""
    got, deadline = b"", time.monotonic() + timeout
    while not got.endswith(b"\n") and time.monotonic() < deadline:
        if select.select([fd], [], [], 0.1)[0]:
            chunk = os.read(fd, 32)
            if not chunk:
                break
            got += chunk
        elif process.poll() is not None:
            break
    return got.decode(errors="replace").strip()


def _end(pid: int, grace: float = 2.0) -> None:
    """End a process this tool started, then its session."""
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        return
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            done = pid if not _alive(pid) else 0
        if done:
            return
        time.sleep(0.05)
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("check", "start", "status", "stop"))
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--size", default=SIZE)
    args = parser.parse_args(argv)

    if args.command == "check":
        absent = missing()
        print("ready" if not absent else "missing: " + ", ".join(absent))
        return 0 if not absent else 1

    if args.command == "start":
        if args.state.exists():
            print(f"already running, see {args.state}", file=sys.stderr)
            return 1
        try:
            desk = Desk(size=args.size).start()
        except DeskUnavailable as error:
            print(error, file=sys.stderr)
            return 1
        args.state.parent.mkdir(parents=True, exist_ok=True)
        args.state.write_text(json.dumps(desk.to_json()))
        print(f"DISPLAY={desk.display} XAUTHORITY={desk.authority} DBUS_SESSION_BUS_ADDRESS={desk.bus}")
        return 0

    if not args.state.exists():
        print("not running")
        return 0 if args.command == "stop" else 1
    state = json.loads(args.state.read_text())
    if args.command == "status":
        alive = all(_alive(pid) for pid in state["pids"])
        print(f"{'running' if alive else 'stale'} DISPLAY={state['display']}")
        return 0 if alive else 1
    for pid in reversed(state["pids"]):
        _end(pid)
    args.state.unlink()
    print("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
