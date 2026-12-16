"""Open the local command bar."""

import argparse
import ctypes
import json
from pathlib import Path
from types import SimpleNamespace
from . import speech, access


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="Check speech dependencies without recording",
    )
    parser.add_argument(
        "--native-input",
        action="store_true",
        help="Allow a separately reviewed pointer action in the screen guide",
    )
    args = parser.parse_args()
    if args.diagnose:
        print(json.dumps(speech.capability(), indent=2))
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
    state = Path(
        Q.QStandardPaths.writableLocation(Q.QStandardPaths.AppLocalDataLocation)
    )
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = Q.QLockFile(str(state / "window.lock"))
    if not lock.tryLock(0):
        if lock.error() != Q.QLockFile.LockFailedError:
            raise RuntimeError("Could not open the local state folder")
        (state / "show").touch()
        return 0
    try:
        hints = SimpleNamespace(
            examples=("Control a window",), mic_hint="Dictate for five seconds (Ctrl+D)"
        )
        bar = Desktop(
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
            "Select an app to get started. Ctrl+G opens the screen guide.",
            "Choose window",
            bar.choose,
        )
        return app.exec_()
    finally:
        lock.unlock()


if __name__ == "__main__":
    raise SystemExit(main())
