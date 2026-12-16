"""Create a local candidate from a clean Git commit. Never upload an artifact."""

import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import tomllib
from importlib.metadata import version
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
FILES = {
    ".gitignore",
    "README.md",
    "ROADMAP.md",
    "pyproject.toml",
    "tools/build.py",
    "tools/build-requirements.txt",
    "tools/check_native.py",
    "tools/check_install.py",
    "tools/stage.py",
    "Start.cmd",
    "start.sh",
    "desktop_control/access_windows.ps1",
    "desktop_control/ocr_windows.ps1",
    *(
        f"desktop_control/{name}.py"
        for name in (
            "__init__",
            "__main__",
            "access",
            "access_linux",
            "badges",
            "capsule",
            "control",
            "controls",
            "glass",
            "guide",
            "hotkey",
            "instance",
            "preferences",
            "speech",
            "suggest",
            "tasks",
            "voice",
            "watch",
            "worker",
        )
    ),
    *(
        f"tests/test_{name}.py"
        for name in (
            "access",
            "commands",
            "controls",
            "guide",
            "hotkey",
            "speech",
            "suggest",
            "tasks",
            "identity",
            "instance",
            "preferences",
            "voice",
            "watch",
            "worker",
        )
    ),
}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def require(test, message):
    if not test:
        raise SystemExit(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build():
    require(
        not git("status", "--porcelain", "--untracked-files=all"),
        "Commit reviewed changes before building.",
    )
    commit = git("rev-parse", "HEAD").decode().strip()
    names = set(git("ls-tree", "-r", "--name-only", commit).decode().splitlines())
    require(names == FILES, f"Review the build file list: {names ^ FILES}")
    tools = {}
    for line in (ROOT / "tools/build-requirements.txt").read_text().splitlines():
        name, pinned = line.split("==")
        tools[name] = version(name)
        require(tools[name] == pinned, f"Install {line} in the build environment.")
    project = tomllib.loads(git("show", f"{commit}:pyproject.toml").decode())["project"]
    release = project["version"]
    stamp = f"desktop-control-{release}-{commit[:12]}"
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dist) as scratch:
        work = Path(scratch)
        output = work / "out"
        output.mkdir()
        source = output / f"{stamp}.zip"
        source.write_bytes(
            git("archive", "--format=zip", "--prefix=desktop-control/", commit)
        )
        with ZipFile(source) as archive:
            require(archive.comment.decode() == commit, "Wrong source revision")
            for name in names:
                data = archive.read(f"desktop-control/{name}")
                file = ROOT / name
                require(
                    not file.is_symlink() and data == file.read_bytes(),
                    f"Review source bytes for {name}",
                )
            archive.extractall(work)
        checkout = work / "desktop-control"
        package = checkout / "desktop_control"
        (package / "commit.txt").write_text(commit, encoding="ascii")
        epoch = git("show", "-s", "--format=%ct", commit).decode().strip()
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "pip",
                "--isolated",
                "wheel",
                "--no-index",
                "--no-deps",
                "--no-build-isolation",
                "--no-cache-dir",
                "-w",
                str(output),
                ".",
            ],
            cwd=checkout,
            env=dict(os.environ, SOURCE_DATE_EPOCH=epoch),
            check=True,
        )
        (wheel,) = output.glob("*.whl")
        with ZipFile(wheel) as archive:
            expected = {f for f in names if f.startswith("desktop_control/")}
            expected.add("desktop_control/commit.txt")
            info = f"desktop_control-{release}.dist-info/"
            require(
                {n for n in archive.namelist() if not n.startswith(info)} == expected,
                "Unexpected wheel files",
            )
            for name in expected:
                require(
                    archive.read(name) == (checkout / name).read_bytes(),
                    f"Mismatch: {name}",
                )
            require(
                b"desktop-control = desktop_control.__main__:main"
                in archive.read(info + "entry_points.txt"),
                "Missing GUI entry point",
            )
        manifest = {
            "commit": commit,
            "version": release,
            "python": platform.python_version(),
            "build_tools": tools,
            "platform": "py3-none-any",
            "sha256": {path.name: digest(path) for path in (source, wheel)},
        }
        (output / "manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", "utf-8"
        )
        target = dist / stamp
        if target.exists():
            require(
                {f.name: digest(f) for f in output.iterdir()}
                == {f.name: digest(f) for f in target.iterdir()},
                "Existing candidate differs. Inspect the build environment.",
            )
        else:
            output.rename(target)
        print(target)


if __name__ == "__main__":
    build()
