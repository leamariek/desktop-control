"""All audio here is synthesized or injected. Never open an input device."""

import os
import subprocess
import struct
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5 import QtCore, QtWidgets
from PyQt5.QtTest import QTest

from desktop_control import access, control, speech, voice

LOUD = struct.pack("<h", 1000) * 320
QUIET = bytes(640)


class Segments(unittest.TestCase):
    def test_split_frames_and_two_phrases(self):
        stream = voice.Segmenter()
        pcm = QUIET * 30 + LOUD * 95 + QUIET * 32 + LOUD * 8 + QUIET * 30
        events = []
        for pos in range(0, len(pcm), 1013):
            events.extend(stream.feed(pcm[pos : pos + 1013]))
        self.assertEqual(
            [k for k, _ in events], ["start", "partial", "final", "start", "final"]
        )
        self.assertEqual(len(events[-1][1]) % 640, 0)

    def test_silence_and_overlong_never_submit(self):
        for data, message in [(QUIET * 500, "idle"), (LOUD * 760, "limit")]:
            events = [key for key, _ in voice.Segmenter().feed(data)]
            self.assertEqual(events[-1], message)
            self.assertNotIn("final", events)

    def test_windows_path_requires_selected_distro(self):
        self.assertEqual(
            voice.linux_worker(r"C:\Test Folder\speech.py", "MyOS"),
            "/mnt/c/Test Folder/speech.py",
        )
        self.assertEqual(
            voice.linux_worker(r"\\wsl.localhost\MyOS\tmp\speech.py", "MyOS"),
            "/tmp/speech.py",
        )
        with self.assertRaises(ValueError):
            voice.linux_worker(r"\\wsl.localhost\Other\tmp\speech.py", "MyOS")


class Voice(unittest.TestCase):
    def setUp(self):
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.bar = control.Desktop()
        self.bar.show()
        self.bar.activateWindow()
        QTest.qWait(20)
        self.addCleanup(self.bar.close)

    def session(self):
        with patch.object(voice.LiveVoice, "start"):
            self.bar.toggle_live()
        self.assertTrue(self.bar.stop.isVisible())
        return self.bar.live

    def wait(self, ready, timeout=4):
        deadline = time.monotonic() + timeout
        while not ready() and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertTrue(ready())

    def test_stop_silence_and_muting(self):
        session = self.session()
        with patch.object(self.bar, "dispatch") as dispatch:
            session.status.emit("Open Settings…")
            session.final.emit("  ")
            dispatch.assert_not_called()
            session.final.emit("Mute.")
            self.assertIsNone(self.bar.live)
            session.final.emit("Scroll down")
            dispatch.assert_not_called()
        self.bar.selected = {"title": "Test"}
        session = self.session()
        session.final.emit("Stop.")
        self.assertIsNone(self.bar.live)
        self.assertIsNone(self.bar.selected)

    def test_visible_mic_toggles_live_mode(self):
        with patch.object(voice.LiveVoice, "start") as start:
            self.bar.mic.click()
            start.assert_called_once()
            self.assertTrue(self.bar.mic.recording)
            self.bar.mic.click()
            self.assertIsNone(self.bar.live)
            self.assertFalse(self.bar.mic.recording)

    def test_bridge_dictation_is_one_clip_and_never_submits(self):
        with (
            patch.object(voice, "uses_wsl", return_value=True),
            patch.object(voice.LiveVoice, "start"),
            patch.object(self.bar, "dispatch") as dispatch,
        ):
            self.bar.listen()
            session = self.bar.live
            self.assertTrue(session.once)
            session.final.emit("Open Settings tab")
            self.assertIsNone(self.bar.live)
            self.assertEqual(self.bar.field.text(), "Open Settings tab")
            dispatch.assert_not_called()
            self.assertIsNone(self.bar.review)

    def test_bridge_clip_closes_capture_at_five_seconds(self):
        from unittest.mock import Mock

        session = voice.LiveVoice(once=True)
        session.process = Mock()
        audio = session.audio = Mock()
        with patch.object(session, "send") as send:
            session.feed(LOUD * 249)
            send.assert_not_called()
            session.feed(LOUD * 50)
            send.assert_called_once_with(LOUD * 250, False)
            audio.stop.assert_called_once()
            self.assertFalse(session.clip)
            self.assertIsNone(session.device)

    def test_voice_probe_never_starts_capture(self):
        with (
            patch.object(voice, "worker_command", return_value=["python", "--stream"]),
            patch.object(speech, "_run", return_value=b"ready") as probe,
            patch.object(voice.LiveVoice, "open_device") as microphone,
        ):
            self.assertTrue(voice.capability()["recognizer_configured"])
            self.assertIn("--probe", probe.call_args.args[0])
            microphone.assert_not_called()

    def test_new_speech_supersedes_inspection_without_closing_voice(self):
        from threading import Event

        session = self.session()
        old = self.bar.request_cancel = Event()
        generation = self.bar.generation
        session.began.emit()
        self.assertTrue(old.is_set())
        self.assertIs(session, self.bar.live)
        self.assertGreater(self.bar.generation, generation)
        session.final.emit("Stop")
        self.assertIsNone(self.bar.live)

    def test_typing_and_focus_stop_voice(self):
        session = self.session()
        QTest.keyClicks(self.bar.field, "Draft")
        self.assertIsNone(self.bar.live)
        session.final.emit("Stop.")
        self.assertEqual(self.bar.field.text(), "Draft")
        self.bar.field.clear()
        self.session()
        self.bar.focus_changed(QtCore.Qt.ApplicationInactive)
        self.assertIsNone(self.bar.live)

    def test_no_automatic_confirmation_even_on_followup(self):
        self.bar.selected = {"title": "Garden notes", "pid": 9}
        self.bar.until = time.monotonic() + 120
        item = dict(name="Settings", kind="tab", id="settings", position="80,120")
        with (
            patch.object(access, "inspect", return_value=[item]),
            patch.object(access, "request") as native,
        ):
            session = self.session()
            session.began.emit()
            session.final.emit("Where is the Settings tab?")
            self.wait(lambda: bool(self.bar.pointed))
            session.began.emit()
            session.final.emit("Open it.")
            self.assertIsNotNone(self.bar.review)
            session.began.emit()
            self.assertIsNone(self.bar.review)
            session.final.emit("Confirm.")
            native.assert_not_called()

    def test_discard_delayed_transcript(self):
        session = voice.LiveVoice()
        process = session.process = QtCore.QBuffer(session)
        process.open(QtCore.QIODevice.ReadWrite)
        process.write(b'{"seq":1,"text":"Old phrase"}\n')
        process.seek(0)
        session.sequence = 2
        session.inflight = 1, False
        result = []
        session.final.connect(result.append)
        session.read_result()
        self.assertEqual(result, [])
        self.assertIsNone(session.inflight)
        process.close()

    def test_offline_worker_two_synthetic_commands(self):
        if not speech.capability()["available"]:
            self.skipTest("Optional local speech runtime unavailable.")
        state, results, errors = [], [], []
        session = voice.LiveVoice()
        session.status.connect(state.append)
        session.final.connect(results.append)
        session.ended.connect(errors.append)
        with patch.object(
            session, "open_device", side_effect=lambda: state.append("ready")
        ):
            session.start()
            try:
                self.wait(lambda: "ready" in state or errors, 30)
                self.assertFalse(errors)
                for i, phrase in enumerate(("Highlight the Teams tab.", "Open it."), 1):
                    data = subprocess.check_output(
                        [
                            speech._ffmpeg(),
                            "-v",
                            "error",
                            "-f",
                            "lavfi",
                            "-i",
                            f"flite=text={phrase}:voice=slt",
                            "-ar",
                            "16000",
                            "-ac",
                            "1",
                            "-f",
                            "s16le",
                            "pipe:1",
                        ],
                        timeout=8,
                    )
                    session.feed(data + QUIET * 35)
                    self.wait(lambda: len(results) == i or errors, 20)
                    self.assertFalse(errors)
                    self.assertEqual(
                        results[-1].casefold().rstrip(".!?"),
                        phrase.casefold().rstrip("."),
                    )
            finally:
                session.end()
                QTest.qWait(20)

    def test_live_directed_text_requires_final_confirmation(self):
        self.bar.selected = {"title": "Garden notes", "pid": 9}
        self.bar.until = time.monotonic() + 120
        note = dict(name="Note", kind="type", id="editor", position="130,120")
        with (
            patch.object(access, "inspect", return_value=[note]),
            patch.object(access, "request") as native,
        ):
            session = self.session()
            session.began.emit()
            session.final.emit("Where do I write the note?")
            self.wait(lambda: bool(self.bar.pointed))
            session.began.emit()
            session.status.emit("Put tulips…")
            self.assertIsNone(self.bar.review)
            session.final.emit("Put tulips there, then open Settings.")
            self.wait(lambda: self.bar.review is not None)
            self.assertEqual(self.bar.review.text, "tulips")
            session.began.emit()
            self.assertIsNone(self.bar.review)
            session.final.emit("Stop.")
            native.assert_not_called()
