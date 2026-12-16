"""Open the command bar of the 0.2 preview."""

import argparse
import ctypes
import json
from pathlib import Path
from types import SimpleNamespace
from . import speech, access, identity, __version__
from .tasks import Checkpoint
from . import suggest


def state_directory():
    from PyQt5.QtCore import QStandardPaths

    return Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))


def diagnostics():
    from PyQt5.QtCore import QCoreApplication
    from .instance import Instance
    from . import voice

    app = QCoreApplication.instance() or QCoreApplication(["desktop-control"])
    app.setApplicationName("desktop-control")
    return {
        **identity(),
        **Instance(state_directory()).status(),
        "semantic_guide_enabled": suggest.enabled(),
        "accessibility": "UI Automation" if access.windows else "AT-SPI",
        "live_voice": voice.capability(),
        "dictation": "WSL" if voice.uses_wsl() else "local FFmpeg",
        "native_ffmpeg_speech": speech.capability(),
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
    from .instance import Instance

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
    instance = Instance(state)
    try:
        if not instance.claim():
            return 0
    except (OSError, RuntimeError) as error:
        if app.platformName() == "offscreen":
            raise
        W.QMessageBox.warning(None, "desktop-control", str(error))
        return 1
    try:
        hints = SimpleNamespace(
            examples=("Control a window", "Show controls"),
            mic_hint="Live voice (Ctrl+Shift+D) · Dictate once (Ctrl+D)",
        )
        bar = Desktop(
            settings_path=state / "preferences.json",
            checkpoint=Checkpoint(state / "navigation.json"),
            speech=speech,
            guide_factory=lambda: Guide(
                access.snapshot,
                args.native_input and not bar.preferences.guidance_only,
                bar,
            ),
            commands=hints,
        )
        bar.binding = register_hotkey(
            app, bar.preferences.shortcut, bar.shortcut_summon
        )
        if bar.binding is None:
            bar.shortcut = W.QShortcut(bar.preferences.shortcut, bar)
            bar.shortcut.activated.connect(bar.shortcut_summon)

        def check():
            if instance.requested():
                bar.summon()

        timer = Q.QTimer(app)
        timer.timeout.connect(check)
        timer.start(300)
        bar.summon()
        bar.display(
            (
                "Shortcuts in use. Open this bar from its launcher."
                if access.windows and bar.binding is None and bar.alternate is None
                else "Ctrl+Shift+D for voice   ·   Ctrl+G for guidance"
            ),
            "Choose window",
            bar.choose,
            heading="Choose a window or type a request",
        )
        return app.exec_()
    finally:
        instance.release()


if __name__ == "__main__":
    raise SystemExit(main())
