"""One cursor for Claude, Codex or Grok: a drop of ink that works in your real apps."""

from importlib.metadata import version
from pathlib import Path
import tomllib


PACKAGE = Path(__file__).resolve().parent
_project = PACKAGE.parent / "pyproject.toml"
_stamp = PACKAGE / "commit.txt"

if _project.is_file() and not _stamp.is_file():
    __version__ = tomllib.loads(_project.read_text("utf-8"))["project"]["version"]
else:
    __version__ = version("desktop-control")


def identity():
    return {
        "version": __version__,
        "package": str(PACKAGE),
        "commit": _stamp.read_text("ascii").strip() if _stamp.is_file() else None,
        "build": "candidate" if _stamp.is_file() else "development",
    }
