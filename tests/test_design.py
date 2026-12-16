"""The interface looks as approved. Skips with its reason where PySide6 is missing."""
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(importlib.util.find_spec("PySide6") and importlib.util.find_spec("numpy"), "PySide6 or numpy missing")
class Design(unittest.TestCase):
    def test_every_scene_matches_its_reference(self):
        result = subprocess.run([sys.executable, str(ROOT / "tools" / "design.py"), "check"],
                                capture_output=True, text=True, timeout=180)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr[-800:])


if __name__ == "__main__":
    unittest.main()
