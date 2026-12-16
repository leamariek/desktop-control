"""Open the local command bar."""

import argparse
import ctypes
import json
import os
from pathlib import Path
from types import SimpleNamespace
from . import speech, access, identity, __version__
from .tasks import Checkpoint


def state_directory():
    from PyQt5.QtCore import QStandardPaths

    return Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))


def diagnostics():
    from PyQt5.QtCore import QCoreApplication, QLockFile

    app = QCoreApplication.instance() or QCoreApplication(["desktop-control"])
    app.setApplicationName("desktop-control")
    lock = QLockFile(str(state_directory() / "window.lock"))
    ok, pid, _, _ = lock.getLockInfo()
    return {
        **identity(),
        "instance_lock_pid": pid if ok else None,
        "accessibility": "UI Automation" if access.windows else "AT-SPI",
        "live_voice_worker": "WSL"
        if access.windows and os.getenv("DESKTOP_CONTROL_WSL_DISTRO")
        else "local",
        **speech.capability(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="Show build identity, instance lock and speech setup without recording",
    )
    parser.add_argument(
        "--native-input",
        action="store_true",
        help="Allow a separately reviewed pointer action in the screen guide",
    )
    args = parser.parse_args()
    if args.diagnose:
        print(json.dumps(diagnostics(), indent=2))
        return 0
    from PyQt5 import QtCore as Q, QtWidgets as W
    from .glass import application_icon
    from .control import Desktop
    from .guide import Guide
    from .hotkey import register_hotkey

    if access.windows:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "DesktopControl.Standalone"
        )
    Q.QCoreApplication.setAttribute(Q.Qt.AA_EnableHighDpiScaling)
    Q.QCoreApplication.setAttribute(Q.Qt.AA_UseHighDpiPixmaps)
    app = W.QApplication(["desktop-control"])
    app.setApplicationName("desktop-control")
    app.setWindowIcon(application_icon())
    state = state_directory()
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = Q.QLockFile(str(state / "window.lock"))
    if not lock.tryLock(0):
        if lock.error() != Q.QLockFile.LockFailedError:
            raise RuntimeError("Could not open the local state folder")
        (state / "show").touch()
        return 0
    try:
        hints = SimpleNamespace(
            examples=("Control a window",),
            mic_hint="Dictate (Ctrl+D) · Live voice (Ctrl+Shift+D)",
        )
        bar = Desktop(
            checkpoint=Checkpoint(state / "navigation.json"),
            speech=speech,
            guide_factory=lambda: Guide(access.snapshot, args.native_input, bar),
            commands=hints,
        )
        bar.binding = register_hotkey(app, "Ctrl+Space", bar.summon)
        if bar.binding is None:
            bar.shortcut = W.QShortcut("Ctrl+Space", bar)
            bar.shortcut.activated.connect(bar.summon)

        def check():
            marker = state / "show"
            if marker.is_file() and not marker.is_symlink():
                try:
                    marker.unlink()
                except OSError:
                    return
                bar.summon()

        timer = Q.QTimer(app)
        timer.timeout.connect(check)
        timer.start(300)
        bar.summon()
        bar.display(
            "Choose a window or type a request.\nCtrl+Shift+D starts live voice. Ctrl+G opens the guide.",
            "Choose window",
            bar.choose,
        )
        return app.exec_()
    finally:
        lock.unlock()


if __name__ == "__main__":
    raise SystemExit(main())
