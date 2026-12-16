"""Short-lived, serialized accessibility worker over private anonymous pipes."""

import json
import subprocess
import sys
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor, TimeoutError


def check(cancel, deadline):
    if cancel and cancel.is_set():
        raise CancelledError()
    if time.monotonic() >= deadline:
        raise TimeoutError("Accessibility timeout.")


class TargetUnavailable(RuntimeError):
    """The original window could not be uniquely verified."""


def validate_reply(result):
    if isinstance(result, dict) and result.get("error") == "target":
        raise TargetUnavailable("Window unavailable.")
    if not isinstance(result, dict) or result.get("error"):
        raise RuntimeError("Could not verify the selected control.")
    return result


class Worker:
    """Reuse the interpreter only. Never cache controls, replies or permissions."""

    def __init__(self, idle=30):
        self.lock = threading.Lock()
        self.idle = idle
        self.timer = self.child = self.command = None

    def _stop(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        child, self.child = self.child, None
        self.command = None
        if child:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=2)
            child.stdin.close()
            child.stdout.close()

    def close(self):
        with self.lock:
            self._stop()

    def _expire(self):
        with self.lock:
            if self.timer is threading.current_thread():
                self._stop()

    @staticmethod
    def _exchange(child, payload, cancel, deadline):
        check(cancel, deadline)
        child.stdin.write(payload + b"\n")
        child.stdin.flush()
        line = child.stdout.readline(1 << 20)
        if not line.endswith(b"\n"):
            raise RuntimeError("Incomplete accessibility result.")
        result = json.loads(line.decode("utf-8-sig"))
        return validate_reply(result)

    def call(self, command, payload, cancel=None, timeout=9):
        deadline = time.monotonic() + timeout
        check(cancel, deadline)
        while not self.lock.acquire(timeout=0.015):
            check(cancel, deadline)
        try:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            check(cancel, deadline)
            if (
                self.command != command
                or not self.child
                or self.child.poll() is not None
            ):
                self._stop()
                self.child = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW
                    if sys.platform == "win32"
                    else 0,
                )
                self.command = command
            # Stop must be able to kill a blocked reader or writer on either OS.
            with ThreadPoolExecutor(max_workers=1) as pool:
                result = pool.submit(
                    self._exchange, self.child, payload, cancel, deadline
                )
                try:
                    while not result.done():
                        check(cancel, deadline)
                        if cancel:
                            cancel.wait(0.01)
                        else:
                            time.sleep(0.01)
                    check(cancel, deadline)
                    value = result.result()
                except BaseException:
                    self._stop()
                    raise
            self.timer = threading.Timer(self.idle, self._expire)
            self.timer.daemon = True
            self.timer.start()
            return value
        finally:
            self.lock.release()
