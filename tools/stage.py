"""Stage one verified build per platform. Never replace a running installation."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import venv

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from check_install import require, verify_artifacts


def default_root():
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "desktop-control" / "runtime"
    return (
        Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share")
        / "desktop-control/runtime"
    )


def slot(root, commit):
    require(
        isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit),
        "Invalid commit",
    )
    folder = root / commit
    require(not folder.is_symlink(), "Unexpected link in runtime directory")
    return folder


def interpreter(root, commit):
    folder = slot(root, commit)
    return folder / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def read_pointer(root):
    path = root / "current.json"
    require(not path.is_symlink(), "Invalid install pointer")
    if not path.exists():
        return {}
    data = json.loads(path.read_text("ascii"))
    slot(root, data["current"])
    if data.get("previous"):
        slot(root, data["previous"])
    return data


def select(root, commit, old):
    require(read_pointer(root) == old, "Another installation changed while testing.")
    path = root / "current.json"
    data = {"current": commit, "previous": old.get("current")}
    if data["previous"] == commit:
        return
    with tempfile.NamedTemporaryFile(
        dir=root, mode="w", delete=False, encoding="ascii"
    ) as out:
        json.dump(data, out)
        out.flush()
        os.fsync(out.fileno())
    try:
        os.replace(out.name, path)
    finally:
        Path(out.name).unlink(missing_ok=True)


def runtime_env(folder):
    env = os.environ.copy()
    libs = folder / "qt-libs"
    if sys.platform == "linux" and libs.is_dir() and not libs.is_symlink():
        paths = [str(libs), env.get("LD_LIBRARY_PATH", "")]
        env["LD_LIBRARY_PATH"] = os.pathsep.join(p for p in paths if p)
    ocr = folder / "ocr"
    if sys.platform == "linux" and (ocr / "tesseract").is_file():
        env["DESKTOP_CONTROL_TESSERACT"] = str(ocr / "tesseract")
        env["TESSDATA_PREFIX"] = str(ocr / "tessdata")
    settings = folder / "speech.json"
    if sys.platform == "win32" and settings.is_file():
        values = json.loads(settings.read_text("utf-8"))
        env.setdefault("DESKTOP_CONTROL_WSL_DISTRO", values["distribution"])
        env.setdefault("DESKTOP_CONTROL_WSL_PYTHON", values["python"])
    return env


def verify(root, commit):
    python = interpreter(root, commit)
    manifest = slot(root, commit) / "candidate"
    env = runtime_env(slot(root, commit))
    subprocess.run(
        [python, "-IB", HERE / "check_install.py", manifest],
        check=True,
        timeout=90,
        env=env,
    )
    info = json.loads(
        subprocess.check_output(
            [python, "-IB", "-m", "desktop_control", "--diagnose"], timeout=30, env=env
        )
    )
    require(info["commit"] == commit, "The installed build differs from its folder.")
    require(
        info["instance_lock_pid"] is None or info["same_build"] is True,
        "Another standalone build is active. Finish your work and quit it before switching.",
    )


def install(
    root,
    directory,
    wheelhouse,
    *,
    voice=False,
    qt_libs=None,
    bridge=None,
    ocr_prefix=None,
):
    import shutil

    require(not root.is_symlink(), "Unexpected link at installation root")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    old = read_pointer(root)
    manifest, wheel = verify_artifacts(directory)
    commit = manifest["commit"]
    folder = slot(root, commit)
    if not folder.exists():
        folder.mkdir(mode=0o700)
        try:
            venv.EnvBuilder(with_pip=True).create(folder)
            if qt_libs:
                require(
                    sys.platform == "linux",
                    "Only Linux uses the additional Qt libraries.",
                )
                libraries = folder / "qt-libs"
                libraries.mkdir()
                for name in (
                    "libxcb-icccm.so.4",
                    "libxcb-image.so.0",
                    "libxcb-keysyms.so.1",
                    "libxcb-render-util.so.0",
                    "libxcb-util.so.1",
                    "libxcb-xinerama.so.0",
                    "libpulse-mainloop-glib.so.0",
                ):
                    if (qt_libs / name).is_file():
                        shutil.copyfile(qt_libs / name, libraries / name)
            if ocr_prefix:
                require(sys.platform == "linux", "Use native Windows OCR on Windows.")
                ocr = folder / "ocr"
                data = ocr / "tessdata"
                (data / "configs").mkdir(parents=True)
                shutil.copy(ocr_prefix / "bin/tesseract", ocr / "tesseract")
                source = ocr_prefix / "share/tesseract-ocr/5/tessdata"
                for name in ("eng.traineddata", "configs/tsv"):
                    shutil.copyfile(source / name, data / name)
                libraries = folder / "qt-libs"
                libraries.mkdir(exist_ok=True)
                for lib in (
                    "libarchive.so.13",
                    "libgif.so.7",
                    "libleptonica.so.6",
                    "libtesseract.so.5",
                ):
                    src = ocr_prefix / "lib/x86_64-linux-gnu" / lib
                    if src.is_file():
                        shutil.copyfile(src, libraries / lib)
                subprocess.run(
                    [ocr / "tesseract", "--version"],
                    env=runtime_env(folder),
                    check=True,
                    timeout=10,
                    stdout=subprocess.DEVNULL,
                )
            if bridge:
                distro, linux_python = bridge
                require(
                    sys.platform == "win32"
                    and linux_python.startswith("/")
                    and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", distro),
                    "Choose a Linux interpreter path and WSL distribution on Windows.",
                )
                (folder / "speech.json").write_text(
                    json.dumps({"distribution": distro, "python": linux_python}),
                    "utf-8",
                )
            saved = folder / "candidate"
            saved.mkdir()
            for name in ["manifest.json", *manifest["sha256"]]:
                shutil.copyfile(directory / name, saved / name)
            _, wheel = verify_artifacts(saved)
            command = [
                interpreter(root, commit),
                "-IB",
                "-m",
                "pip",
                "--isolated",
                "install",
                "--disable-pip-version-check",
                "--only-binary=:all:",
            ]
            if wheelhouse:
                command.extend(["--no-index", "--find-links", wheelhouse.resolve()])
            requirement = str(wheel) + ("[voice]" if voice else "")
            subprocess.run([*command, requirement], check=True)
            verify(root, commit)
        except BaseException:
            # Only the never-activated environment created by this call.
            shutil.rmtree(folder, ignore_errors=True)
            raise
    else:
        saved, _ = verify_artifacts(folder / "candidate")
        require(saved == manifest, "Another artifact already uses this commit.")
        verify(root, commit)
    select(root, commit, old)
    return commit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_root())
    commands = parser.add_subparsers(dest="op", required=True)
    setup = commands.add_parser("install")
    setup.add_argument("candidate", type=Path)
    setup.add_argument("--wheelhouse", type=Path)
    setup.add_argument(
        "--ocr-prefix",
        type=Path,
        help="Trusted local Tesseract 5 prefix (Linux x86-64)",
    )
    setup.add_argument(
        "--qt-libs", type=Path, help="Local Linux Qt client library folder"
    )
    group = setup.add_mutually_exclusive_group()
    group.add_argument(
        "--voice", action="store_true", help="Install the optional speech runtime"
    )
    group.add_argument(
        "--wsl-voice",
        nargs=2,
        metavar=("DISTRO", "LINUX_PYTHON"),
        help="Use an existing speech interpreter on local WSL",
    )
    commands.add_parser("rollback")
    commands.add_parser("status")
    commands.add_parser("start")
    options = parser.parse_args()
    root = options.root.absolute()
    if options.op == "install":
        print(
            "Selected",
            install(
                root,
                options.candidate.resolve(),
                options.wheelhouse,
                voice=options.voice,
                qt_libs=options.qt_libs,
                bridge=options.wsl_voice,
                ocr_prefix=options.ocr_prefix,
            ),
        )
        return 0
    pointer = read_pointer(root)
    require(pointer, "Install a verified desktop-control candidate first.")
    if options.op == "rollback":
        selected = pointer.get("previous")
        require(selected, "No previous candidate is available.")
        verify(root, selected)
        select(root, selected, pointer)
        print("Selected", selected)
        return 0
    selected = pointer["current"]
    python = interpreter(root, selected)
    env = runtime_env(slot(root, selected))
    if options.op == "status":
        print(json.dumps(pointer, indent=2), flush=True)
        return subprocess.call(
            [python, "-IB", "-m", "desktop_control", "--diagnose"], env=env
        )
    if sys.platform == "win32":
        subprocess.Popen(
            [python.with_name("pythonw.exe"), "-IB", "-m", "desktop_control"], env=env
        )
    else:
        os.execve(python, [str(python), "-IB", "-m", "desktop_control"], env)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc))
