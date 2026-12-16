import json
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtWidgets import QApplication

from desktop_control.instance import Instance


class Instances(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.owner = Instance(self.path)
        self.assertTrue(self.owner.claim())
        self.addCleanup(self.owner.release)

    def test_one_owner_and_second_launch(self):
        other = Instance(self.path)
        self.assertFalse(other.claim())
        self.assertTrue(other.status()["same_build"])
        self.assertEqual(other.status()["instance_lock_pid"], os.getpid())
        self.assertTrue(self.owner.requested())
        self.assertFalse(self.owner.requested())
        other.release()
        self.assertTrue(self.owner.record.exists())
        self.owner.release()
        self.assertFalse(self.owner.record.exists())
        self.assertIsNone(other.status()["instance_lock_pid"])
        self.assertTrue(other.claim())
        other.release()

    def test_different_or_unreadable_identity_cannot_summon(self):
        other = Instance(self.path)
        data = json.loads(self.owner.record.read_text("utf-8"))
        data["build"]["commit"] = "other"
        for invalid in (json.dumps(data), "not json", "{}"):
            self.owner.record.write_text(invalid, encoding="utf-8")
            with self.assertRaises(RuntimeError):
                other.claim()
            self.assertFalse(self.owner.requested())
