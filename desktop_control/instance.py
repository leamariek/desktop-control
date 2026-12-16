"""Identify the one active bar without sharing command or window contents."""

import json
import os
from pathlib import Path

from PyQt5.QtCore import QLockFile, QSaveFile, QIODevice

from . import identity


class Instance:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.lock = QLockFile(str(self.folder / "window.lock"))
        self.record = self.folder / "active.json"
        self.marker = self.folder / "show"

    def status(self):
        ok, pid, _, _ = self.lock.getLockInfo()
        result = {
            "instance_lock_pid": pid if ok else None,
            "active_build": None,
            "same_build": None,
        }
        if not ok or self.record.is_symlink():
            return result
        try:
            if self.record.stat().st_size > 8192:
                return result
            row = json.loads(self.record.read_text("utf-8"))
            if isinstance(row, dict) and row.get("pid") == pid:
                result["active_build"] = row.get("build")
                result["same_build"] = row.get("build") == identity()
        except (ValueError, OSError):
            pass
        return result

    def claim(self):
        """Return True for a new owner, False for a same-build focus request."""
        if self.lock.tryLock(0):
            try:
                self.marker.unlink(missing_ok=True)
                data = json.dumps({"pid": os.getpid(), "build": identity()}).encode(
                    "utf-8"
                )
                file = QSaveFile(str(self.record))
                if (
                    not file.open(QIODevice.WriteOnly)
                    or file.write(data) != len(data)
                    or not file.commit()
                ):
                    raise OSError("Cannot record the active build.")
            except BaseException:
                self.lock.unlock()
                raise
            return True
        if self.lock.error() != QLockFile.LockFailedError:
            raise RuntimeError("Could not open the local state folder.")
        if self.status()["same_build"] is not True:
            raise RuntimeError(
                "A different or unidentified build is already open. Finish any pending work and quit it first."
            )
        if self.marker.is_symlink():
            raise RuntimeError("Unexpected activation marker.")
        self.marker.touch()
        return False

    def requested(self):
        if self.marker.is_symlink() or not self.marker.is_file():
            return False
        try:
            self.marker.unlink()
        except OSError:
            return False
        return True

    def release(self):
        if self.lock.isLocked():
            try:
                self.record.unlink(missing_ok=True)
            finally:
                self.lock.unlock()
