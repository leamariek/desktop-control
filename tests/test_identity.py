import json
from pathlib import Path
import subprocess
import sys
import tomllib
import unittest
from importlib.metadata import version

from desktop_control import identity


class Identity(unittest.TestCase):
    def test_package_matches_version_source(self):
        details = identity()
        package = Path(details["package"])
        self.assertTrue((package / "access_windows.ps1").is_file())
        if details["build"] == "candidate":
            self.assertRegex(details["commit"], "^[a-f0-9]{40}$")
            expected = version("desktop-control")
        elif (package.parent / "pyproject.toml").exists():
            project = tomllib.loads(
                (package.parent / "pyproject.toml").read_text("utf-8")
            )
            expected = project["project"]["version"]
            self.assertIsNone(details["commit"])
        else:
            expected = version("desktop-control")
        self.assertEqual(details["version"], expected)

    def test_diagnostics_identify_the_imported_package(self):
        raw = subprocess.check_output(
            [sys.executable, "-m", "desktop_control", "--diagnose"]
        )
        report = json.loads(raw)
        for key, value in identity().items():
            self.assertEqual(report[key], value)
        self.assertIn("instance_lock_pid", report)
        self.assertFalse(report["live_voice"]["microphone_tested"])
        self.assertIn("native_ffmpeg_speech", report)
