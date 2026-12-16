"""Check an installed standalone candidate against the manifest and test its GUI entry."""

import argparse
import hashlib
from importlib.metadata import distribution
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def verify_artifacts(directory):
    manifest = json.loads((directory / "manifest.json").read_text("utf-8"))
    files = manifest["sha256"]
    require(len(files) == 2, "Expected exactly a wheel and a source archive.")
    for name, expected in files.items():
        require(
            name == Path(name).name and name not in ("", ".", ".."),
            "Unexpected artifact name",
        )
        file = directory / name
        require(
            not file.is_symlink()
            and hashlib.sha256(file.read_bytes()).hexdigest() == expected,
            f"Checksum mismatch for {name}",
        )
    (wheel,) = [directory / n for n in files if n.endswith(".whl")]
    (source,) = [directory / n for n in files if n.endswith(".zip")]
    with ZipFile(source) as archive:
        require(
            archive.comment.decode("ascii") == manifest["commit"],
            "ZIP revision mismatch",
        )
    return manifest, wheel


def verify_install(directory):
    from desktop_control import identity

    manifest, wheel = verify_artifacts(directory)
    info = identity()
    require(
        info["commit"] == manifest["commit"] and info["version"] == manifest["version"],
        "The installed package and candidate differ.",
    )
    package = Path(info["package"])
    dist = distribution("desktop-control")
    require(dist.version == manifest["version"], "Wrong distribution version")
    require(
        Path(dist.locate_file("desktop_control")).resolve() == package,
        "The imported package and installed metadata disagree.",
    )
    with ZipFile(wheel) as archive:
        files = {
            name for name in archive.namelist() if name.startswith("desktop_control/")
        }
        for name in files:
            path = package.parent / name
            require(
                not path.is_symlink() and archive.read(name) == path.read_bytes(),
                "Modified file in the installed package",
            )
        require(
            files
            == {
                f"desktop_control/{file.name}"
                for file in package.iterdir()
                if file.name != "__pycache__"
            },
            "Unexpected installed package files",
        )
    raw = subprocess.check_output(
        [sys.executable, "-IB", "-m", "desktop_control", "--diagnose"], timeout=30
    )
    diagnostics = json.loads(raw)
    require(
        all(diagnostics[key] == value for key, value in info.items()),
        "CLI diagnostic mismatch",
    )
    return info


def entry():
    (match,) = [
        e
        for e in distribution("desktop-control").entry_points
        if e.name == "desktop-control" and e.group == "gui_scripts"
    ]
    require(
        match.value == "desktop_control.__main__:main", "Unexpected GUI entry point"
    )
    return match.load()


def launch(state):
    # Only use private test state. No desktop, clipboard, global keys or live devices.
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from desktop_control import __main__ as app
    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QApplication

    app.state_directory = lambda: state
    original = QApplication.exec_

    def run():
        def check():
            if (state / "quit-test").is_file():
                QApplication.quit()

        timer = QTimer()
        timer.timeout.connect(check)
        timer.start(30)
        QTimer.singleShot(15000, QApplication.quit)
        return original()

    QApplication.exec_ = staticmethod(run)
    sys.argv = ["desktop-control"]
    return entry()()


def probe():
    from desktop_control.instance import Instance

    with tempfile.TemporaryDirectory() as scratch:
        state = Path(scratch)
        instance = Instance(state)
        command = [
            sys.executable,
            "-IB",
            str(Path(__file__).resolve()),
            "--launch",
            scratch,
        ]
        process = subprocess.Popen(command)
        try:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                status = instance.status()
                if status["same_build"]:
                    break
                require(
                    process.poll() is None,
                    "Application closed before acquiring its lock.",
                )
                time.sleep(0.05)
            require(status["same_build"], "The GUI launched a different build.")
            subprocess.run(command, check=True, timeout=6)
            require(
                process.poll() is None and instance.status() == status,
                "Second launch changed the owner.",
            )
            (state / "quit-test").touch()
            require(process.wait(timeout=6) == 0, "GUI shutdown failed")
            require(
                not instance.record.exists()
                and instance.status()["instance_lock_pid"] is None,
                "Stale state after GUI shutdown.",
            )
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--launch", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.launch:
        return launch(args.directory)
    info = verify_install(args.directory.resolve())
    probe()
    print(
        json.dumps(
            {
                "verified": info,
                "checks": [
                    "checksums",
                    "installed bytes",
                    "CLI",
                    "GUI",
                    "second launch",
                    "clean exit",
                ],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
