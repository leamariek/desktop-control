"""Read-only monitoring of eligible controls in a single, user-chosen window."""

from collections import Counter
from concurrent.futures import CancelledError
import threading
import time

from PyQt5 import QtCore as Q

from . import access, speech
from .worker import TargetUnavailable


def difference(old, new):
    def ids(items):
        return Counter((i["id"], i["kind"], i["name"]) for i in items)

    before, after = ids(old), ids(new)
    appeared, gone = sum((after - before).values()), sum((before - after).values())
    if appeared or gone:
        return f"{appeared} newly available · {gone} no longer available"
    if any(i.get("checked") != j.get("checked") for i, j in zip(old, new)):
        return "A display setting changed"
    if old != new:
        return "Layout or scroll position changed"
    return ""


class Watch(Q.QObject):
    """At most one probe at a time. Late probes are discarded on Stop."""

    updated = Q.pyqtSignal(object, str)
    stopped = Q.pyqtSignal(str)
    observed = Q.pyqtSignal(object, str)

    def __init__(self, parent, target):
        super().__init__(parent)
        self.window = dict(target)
        self.cancel = threading.Event()
        self.previous = None
        self.pending = False
        self.expires = time.monotonic() + 60
        self.timer = Q.QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.observed.connect(self.accept)

    def start(self):
        self.timer.start(900)
        self.poll()

    def poll(self):
        if self.cancel.is_set():
            return
        if time.monotonic() >= self.expires:
            self.stop("One minute elapsed. Ask to watch again.")
            return
        if self.pending:
            return
        self.pending = True

        def read():
            items, reason = None, ""
            try:
                items = access.inspect(self.window, self.cancel)
            except TargetUnavailable:
                reason = "Window unavailable or changed."
            except (TimeoutError, speech.ProcessTimeout):
                reason = "Window check timed out."
            except CancelledError:
                reason = "Window check cancelled."
            except Exception:
                reason = "Accessibility check failed."
            if not self.cancel.is_set():
                try:
                    self.observed.emit(items, reason)
                except RuntimeError:
                    pass  # Window closed while the callback was queued.

        threading.Thread(target=read, daemon=True).start()

    def accept(self, items, reason=""):
        self.pending = False
        if self.cancel.is_set():
            return
        if time.monotonic() >= self.expires:
            self.stop("One minute elapsed. Ask to watch again.")
            return
        if items is None:
            self.stop(f"{reason} Choose the window again.")
            return
        if self.previous is None:
            summary = "Watching available controls for one minute."
        else:
            summary = difference(self.previous, items)
        self.previous = items
        if summary:
            self.updated.emit(items, summary)

    def stop(self, message=""):
        if not self.cancel.is_set():
            self.cancel.set()
            self.timer.stop()
            self.previous = None
            self.stopped.emit(message)
