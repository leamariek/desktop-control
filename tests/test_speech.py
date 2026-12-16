"""Use only synthetic samples. These tests never access a recording device."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch
import wave

from desktop_control import speech


class SpeechTests(unittest.TestCase):
    def test_no_audio_from_urls_or_missing_files(self):
        with patch.object(speech, "_run") as run:
            for name in [
                "https://invalid.example/a.mp3",
                "//remote/share",
                r"\\host\clip.wav",
            ]:
                with self.assertRaises(ValueError):
                    speech.transcribe(name)
            with self.assertRaises(FileNotFoundError):
                speech.transcribe("missing-file-for-test.wav")
            run.assert_not_called()

    def test_missing_model_fails_before_decoding(self):
        with (
            patch.object(speech, "_model", return_value=None),
            patch.object(speech, "_python", return_value="python"),
            patch.object(speech, "_ffmpeg", return_value="ffmpeg"),
            patch.object(speech, "_run") as run,
            self.assertRaises(RuntimeError),
        ):
            speech._decode(None, 1)
        run.assert_not_called()

    def test_mock_capture_only(self):
        with (
            patch.object(
                speech, "_capture_args", return_value=["-f", "pulse"]
            ) as probe,
            patch.object(speech, "_decode", return_value="Test.") as decode,
        ):
            for duration in (0, 61, "5", 0.5, True):
                with self.assertRaises(ValueError):
                    speech.listen(duration)
            probe.assert_not_called()
            self.assertEqual(speech.listen(), "Test.")
            decode.assert_called_once_with(["-f", "pulse"], 5, cancel=None)

    def test_already_canceled_never_starts_capture(self):
        cancel = Event()
        cancel.set()
        with patch.object(speech, "_capture_args") as probe:
            with self.assertRaises(CancelledError):
                speech.listen(cancel=cancel)
            probe.assert_not_called()

    def test_candidate_does_not_open_microphone(self):
        with (
            patch.object(
                speech, "_run", return_value=b" D  dshow   DirectShow\n"
            ) as run,
            patch.object(speech.os, "name", "nt"),
            patch.dict(speech.os.environ, {"DESKTOP_CONTROL_MICROPHONE": "Test Input"}),
        ):
            self.assertEqual(
                speech._capture_args("ffmpeg"),
                ["-f", "dshow", "-i", "audio=Test Input"],
            )
            self.assertEqual(
                run.call_args.args[0], ["ffmpeg", "-hide_banner", "-devices"]
            )

    def test_file_decode_offline(self):
        with (
            patch.object(speech, "_model", return_value=Path("fixture")),
            patch.object(speech, "_python", return_value="python"),
            patch.object(speech, "_ffmpeg", return_value="ffmpeg"),
            patch.object(speech, "_run", return_value=b"sample") as run,
        ):
            self.assertEqual(speech._decode(None, 10), "sample")
            decode, inference = run.call_args_list
            args = decode.args[0]
            self.assertEqual(args[args.index("-protocol_whitelist") + 1], "pipe")
            self.assertEqual(inference.kwargs["pcm"], b"sample")
            self.assertIn("-IB", inference.args[0])

    def test_cancel_reaps_active_capture_and_recognition_processes(self):
        # Use genuine pipe I/O with deterministic substitutes for both workers.
        # The recognition substitute deliberately never reads its stdin.
        for stage in ("capture", "recognition"):
            with self.subTest(stage=stage):
                self._cancel_during(stage)

    def _cancel_during(self, stage):
        cancel = Event()
        started = Event()
        children = []
        spawn = subprocess.Popen

        def start_fixture(command, **kwargs):
            is_capture = command[0] == "synthetic-ffmpeg"
            is_target = is_capture == (stage == "capture")
            if is_target:
                code = "import time; time.sleep(20)"
            else:
                code = "import sys; sys.stdout.buffer.write(bytes(320000))"
            self.assertEqual(kwargs["env"]["HF_HUB_OFFLINE"], "1")
            process = spawn([sys.executable, "-IB", "-c", code], **kwargs)
            if is_target:
                children.append(process)
                started.set()
            return process

        with (
            patch.object(speech, "_capture_args", return_value=["-f", "lavfi"]),
            patch.object(speech, "_model", return_value=Path("fixture")),
            patch.object(speech, "_python", return_value=sys.executable),
            patch.object(speech, "_ffmpeg", return_value="synthetic-ffmpeg"),
            patch.object(speech.subprocess, "Popen", side_effect=start_fixture),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            outcome = pool.submit(speech.listen, cancel=cancel)
            try:
                self.assertTrue(started.wait(5))
            finally:
                start = monotonic()
                cancel.set()
            with self.assertRaises(CancelledError):
                outcome.result(timeout=0.3)
            self.assertLess(monotonic() - start, 0.3)
            self.assertIsNotNone(children[0].poll())

    def test_timeout_reaps_audio_process(self):
        spawn = subprocess.Popen
        children = []

        def remember_child(*args, **kwargs):
            process = spawn(*args, **kwargs)
            children.append(process)
            return process

        with patch.object(speech.subprocess, "Popen", side_effect=remember_child):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                speech._run(
                    [sys.executable, "-IB", "-c", "import time; time.sleep(20)"],
                    0.1,
                    "Test audio process failed.",
                    pcm=bytes(320000),
                )
        self.assertIsNotNone(children[0].poll())

    def test_real_silence_when_installed(self):
        if not speech.capability()["available"]:
            self.skipTest("Optional local speech runtime unavailable.")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "silent.wav")
            with wave.open(str(path), "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", ""))
                wav.writeframes(bytes(32000))
            self.assertEqual(speech.transcribe(str(path)), "")
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_real_synthetic_dictation_when_installed(self):
        if not speech.capability()["available"]:
            self.skipTest("Optional local speech runtime unavailable.")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "synthetic.wav")
            generated = subprocess.run(
                [
                    speech._ffmpeg(),
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "flite=text=Highlight the Teams tab.:voice=slt",
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    str(path),
                ],
                capture_output=True,
                timeout=10,
            )
            if generated.returncode:
                self.skipTest("FFmpeg speech synthesis unavailable.")
            transcript = speech.transcribe(str(path))
            self.assertEqual(
                transcript.casefold().rstrip("."), "highlight the teams tab"
            )
            self.assertEqual(list(path.parent.iterdir()), [path])
