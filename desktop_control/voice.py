"""Opt-in local voice session. Audio and captions are never written to disk."""

import array
import json
import os
from pathlib import Path, PureWindowsPath
import re
import struct
import sys

from PyQt5 import QtCore as Q

from . import speech


class Segmenter:
    """20 ms PCM frames with short pre-roll and silence endpoint detection."""

    FRAME = 640  # 16 kHz mono int16

    def __init__(self):
        self.silence_seconds = 10
        self.pending = bytearray()
        self.audio = bytearray()
        self.speaking = False
        self.voiced = self.quiet = self.frames = 0

    def feed(self, raw):
        self.pending.extend(raw)
        while len(self.pending) >= self.FRAME:
            frame = self.pending[: self.FRAME]
            del self.pending[: self.FRAME]
            samples = array.array("h", frame)
            if sys.byteorder == "big":
                samples.byteswap()
            loud = sum(abs(x) for x in samples) > len(samples) * 270
            self.audio.extend(frame)
            self.frames += 1
            if not self.speaking:
                self.voiced = self.voiced + 1 if loud else 0
                if self.voiced >= 3:
                    self.speaking = True
                    self.frames = self.quiet = 0
                    yield "start", b""
                elif self.frames >= 50 * self.silence_seconds:
                    yield "idle", b""
                    return
                else:
                    del self.audio[: -self.FRAME * 14]
                continue
            self.quiet = 0 if loud else self.quiet + 1
            if self.quiet >= 26:
                pcm = bytes(self.audio)
                self.audio.clear()
                self.speaking = False
                self.frames = self.voiced = self.quiet = 0
                yield "final", pcm
            elif self.frames >= 750:
                # Never submit a truncated instruction.
                yield "limit", b""
                return
            elif self.frames % 75 == 0 and self.quiet < 6:
                yield "partial", bytes(self.audio)


def linux_worker(path, distro):
    """Translate only a local drive or a path inside the chosen WSL distribution."""
    file = PureWindowsPath(path)
    if re.fullmatch("[a-zA-Z]:", file.drive):
        root = "/mnt/" + file.drive[0].lower()
    elif file.drive.lower() in {
        "\\\\wsl.localhost\\" + distro.lower(),
        "\\\\wsl$\\" + distro.lower(),
    }:
        root = ""
    else:
        raise ValueError(
            "Install the package on a local drive or in the selected WSL distribution."
        )
    return root + "/" + "/".join(file.parts[1:])


def uses_wsl():
    return sys.platform == "win32" and bool(os.getenv("DESKTOP_CONTROL_WSL_DISTRO"))


def worker_command():
    path = Path(speech.__file__).resolve()
    distro = os.getenv("DESKTOP_CONTROL_WSL_DISTRO")
    if uses_wsl():
        python = os.getenv("DESKTOP_CONTROL_WSL_PYTHON", "")
        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]*", distro
        ) or not python.startswith("/"):
            raise ValueError("Check the WSL distribution and Linux speech Python path.")
        binary = Path(os.environ["SystemRoot"]) / "System32" / "wsl.exe"
        return [
            str(binary),
            "--distribution",
            distro,
            "--exec",
            python,
            "-IB",
            linux_worker(path, distro),
            "--stream",
        ]
    model = speech._model()
    if not model:
        raise ValueError("Choose a local English speech model before using live voice.")
    exe = speech._local(os.getenv("DESKTOP_CONTROL_SPEECH_PYTHON") or sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").is_file():
        exe = exe.with_name("python.exe")
    return [str(exe.absolute()), "-IB", str(path), "--stream", str(model.absolute())]


def capability():
    """Check the configured interpreter without opening an input device."""
    ready = False
    try:
        command = worker_command()
        command[command.index("--stream")] = "--probe"
        ready = (
            speech._run(command, 8, "Voice probe failed.", pcm=b"").strip() == b"ready"
        )
    except (OSError, ValueError, RuntimeError):
        pass
    try:
        from PyQt5.QtMultimedia import QAudioInput

        qt = QAudioInput is not None
    except ImportError:
        qt = False
    return {
        "worker": "WSL" if uses_wsl() else "local",
        "recognizer_configured": ready,
        "audio_library": qt,
        "microphone_tested": False,
    }


class LiveVoice(Q.QObject):
    """Async recognition with one outstanding request and one queued final."""

    status = Q.pyqtSignal(str)
    began = Q.pyqtSignal()
    final = Q.pyqtSignal(str)
    ended = Q.pyqtSignal(str)

    def __init__(self, parent=None, *, once=False):
        super().__init__(parent)
        self.once = once
        self.clip = bytearray()
        self.process = self.audio = self.device = None
        self.segmenter = Segmenter()
        self.sequence = 0
        self.inflight = self.pending = None
        self.deadline = Q.QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(
            lambda: self.end("Live voice timed out. You can still type.")
        )
        self.silence = Q.QTimer(self)
        self.silence.setSingleShot(True)
        self.silence.timeout.connect(
            lambda: self.end("Voice off. No microphone signal.")
        )

    def start(self):
        try:
            command = worker_command()
        except (ValueError, OSError) as error:
            self.end(str(error))
            return
        proc = self.process = Q.QProcess(self)
        proc.finished.connect(proc.deleteLater)
        proc.readyReadStandardOutput.connect(self.read_result)
        proc.readyReadStandardError.connect(proc.readAllStandardError)
        proc.errorOccurred.connect(self.worker_failed)
        proc.finished.connect(self.worker_failed)
        self.status.emit("Loading offline voice…")
        self.deadline.start(30000)
        proc.start(command[0], command[1:])

    def worker_failed(self, *_):
        if self.process:
            self.end("Voice unavailable. Check the local model and speech runtime.")

    def open_device(self):
        # Import lazily so keyboard-only operation also works without multimedia.
        from PyQt5.QtMultimedia import (
            QAudio,
            QAudioDeviceInfo,
            QAudioFormat,
            QAudioInput,
        )

        fmt = QAudioFormat()
        fmt.setSampleRate(16000)
        fmt.setChannelCount(1)
        fmt.setSampleSize(16)
        fmt.setCodec("audio/pcm")
        fmt.setByteOrder(QAudioFormat.LittleEndian)
        fmt.setSampleType(QAudioFormat.SignedInt)
        source = QAudioDeviceInfo.defaultInputDevice()
        if source.isNull() or not source.isFormatSupported(fmt):
            raise RuntimeError("A 16 kHz mono input is required.")
        self.audio = QAudioInput(source, fmt, self)
        self.device = self.audio.start()
        if self.device is None or self.audio.error() != QAudio.NoError:
            raise RuntimeError("Check microphone permission.")
        self.device.readyRead.connect(self.read_audio)
        self.audio.stateChanged.connect(self.audio_state)
        self.silence.start(3000)
        self.status.emit("Listening…")

    def audio_state(self, *_):
        if self.audio and self.audio.error():
            self.end("Voice off. Check microphone permission.")

    def read_audio(self):
        if self.device is None:
            return
        self.silence.start(3000)
        self.feed(bytes(self.device.readAll()))

    def feed(self, raw):
        if self.once:
            if not self.process or self.inflight:
                return
            limit = 5 * 16000 * 2
            self.clip.extend(raw[: limit - len(self.clip)])
            if len(self.clip) == limit:
                self.close_audio()
                self.status.emit("Transcribing…")
                self.sequence += 1
                self.send(bytes(self.clip), False)
                self.clip.clear()
            return
        for kind, pcm in self.segmenter.feed(raw):
            if not self.process:
                return
            if kind == "idle":
                self.end(
                    f"Voice off after {self.segmenter.silence_seconds} seconds of silence."
                )
            elif kind == "limit":
                self.end("Voice off. Try a shorter request.")
            elif kind == "start":
                self.sequence += 1
                self.pending = None
                self.began.emit()
                if self.process:
                    self.status.emit("Listening…")
            elif kind == "partial":
                if not self.inflight:
                    self.send(pcm, True)
            else:
                self.status.emit("Transcribing…")
                if self.inflight:
                    self.pending = pcm
                else:
                    self.send(pcm, False)

    def send(self, pcm, interim):
        self.inflight = self.sequence, interim
        self.deadline.start(15000)
        packet = struct.pack("<IBI", self.sequence, interim, len(pcm)) + pcm
        if self.process.write(packet) != len(packet):
            self.end("Voice connection interrupted.")

    def read_result(self):
        while self.process and self.process.canReadLine():
            try:
                result = json.loads(bytes(self.process.readLine()))
                if not isinstance(result, dict):
                    raise ValueError
                self.deadline.stop()
                if (
                    result.get("ready") is True
                    and not self.audio
                    and self.sequence == 0
                ):
                    self.open_device()
                    continue
                value = result["text"]
                if (
                    not self.inflight
                    or result["seq"] != self.inflight[0]
                    or not isinstance(value, str)
                ):
                    raise ValueError
                seq, partial = self.inflight
                self.inflight = None
                if self.pending is not None:
                    pcm, self.pending = self.pending, None
                    self.send(pcm, False)
                elif seq == self.sequence:
                    if len(value) > 800:
                        self.end("Request too long. No action taken.")
                    elif self.once:
                        if value:
                            self.final.emit(value)
                        if self.process:
                            self.end(
                                ""
                                if value
                                else "No speech recognized. You can still type."
                            )
                    elif partial:
                        if value:
                            self.status.emit(value + "…")
                    elif value:
                        self.status.emit("Listening…")
                        self.final.emit(value)
                    else:
                        self.status.emit("Listening…")
            except (ValueError, KeyError, ImportError, RuntimeError, OSError):
                self.end(
                    "Voice unavailable. Check the microphone and local speech setup."
                )

    def close_audio(self):
        self.silence.stop()
        audio, self.audio = self.audio, None
        self.device = None
        if audio:
            audio.stop()
            audio.deleteLater()

    def end(self, message=""):
        process, self.process = self.process, None
        self.deadline.stop()
        self.close_audio()
        self.clip.clear()
        self.segmenter = Segmenter()
        self.inflight = self.pending = None
        if process:
            process.setParent(Q.QCoreApplication.instance())
            if process.state() == Q.QProcess.NotRunning:
                process.deleteLater()
            else:
                process.kill()
                # Reap the recognizer even when Stop immediately precedes app exit.
                process.waitForFinished(50)
        self.ended.emit(message)
