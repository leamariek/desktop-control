"""Offline English dictation. Live voice sends bounded PCM over anonymous pipes.

Set DESKTOP_CONTROL_SPEECH_PYTHON to a trusted interpreter with faster-whisper installed,
DESKTOP_CONTROL_SPEECH_MODEL to a local CTranslate2 English model directory and DESKTOP_CONTROL_FFMPEG
to a local ffmpeg binary to override discovery. Windows capture additionally
needs DESKTOP_CONTROL_MICROPHONE set to a DirectShow input name. No recordings are saved.
"""

from __future__ import annotations

import os
from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
import re
import shutil
import subprocess
import sys
from threading import Event
from time import monotonic


_RATE = 16000
_MAX_SECONDS = 30 * 60  # Limit the in-memory PCM buffer to roughly 55 MiB.
_CANCEL_POLL_SECONDS = 0.025
_OFFLINE = {
    "HF_HUB_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "TOKENIZERS_PARALLELISM": "false",
}


def _local(value: str) -> Path:
    if not value or "://" in value or value.startswith(("//", "\\\\")):
        raise ValueError("Choose a local file or directory.")
    return Path(value).expanduser()


def _model() -> Path | None:
    if configured := os.getenv("DESKTOP_CONTROL_SPEECH_MODEL"):
        folders = [_local(configured)]
    else:
        cache = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache")
        home = _local(os.getenv("HF_HOME") or str(cache / "huggingface"))
        hub = _local(os.getenv("HF_HUB_CACHE") or str(home / "hub"))
        snapshots = hub / "models--Systran--faster-whisper-small.en/snapshots"
        folders = sorted(snapshots.glob("*"))
    required = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")
    return next(
        (d for d in folders if all((d / name).is_file() for name in required)), None
    )


def _check_canceled(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise CancelledError("Dictation canceled.")


class ProcessTimeout(RuntimeError):
    """The subprocess exceeded the caller's deadline."""


def _run(
    command: list[str],
    timeout: float,
    message: str,
    *,
    pcm=None,
    source=None,
    cancel: Event | None = None,
) -> bytes:
    _check_canceled(cancel)
    env = {**os.environ, **_OFFLINE}
    env.pop("FFREPORT", None)
    creation_flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        with (
            subprocess.Popen(
                command,
                stdin=subprocess.PIPE
                if pcm is not None
                else (source or subprocess.DEVNULL),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                creationflags=creation_flags,
            ) as process,
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            try:
                # Pipe I/O can block on Windows while the worker starts. Keep the
                # deadline and cancellation checks independent of that I/O.
                deadline = monotonic() + timeout
                output = pool.submit(process.communicate, input=pcm)
                while True:
                    _check_canceled(cancel)
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise ProcessTimeout(f"{message} The process timed out.")
                    wait = (
                        min(remaining, _CANCEL_POLL_SECONDS)
                        if cancel is not None
                        else remaining
                    )
                    try:
                        stdout, _ = output.result(timeout=wait)
                    except TimeoutError:
                        continue
                    _check_canceled(cancel)
                    if process.returncode:
                        raise RuntimeError(message)
                    return stdout
            finally:
                if process.poll() is None:
                    process.kill()
    except OSError:
        raise RuntimeError(message) from None


def _python(cancel: Event | None = None) -> str | None:
    configured = os.getenv("DESKTOP_CONTROL_SPEECH_PYTHON")
    exe = _local(configured) if configured else Path(sys.executable)
    probe = (
        "from importlib.util import find_spec; "
        "raise SystemExit(not all(find_spec(m) for m in "
        "('faster_whisper','ctranslate2','numpy','onnxruntime')))"
    )
    if not exe.is_file():
        return None
    try:
        _run(
            [str(exe.absolute()), "-IB", "-c", probe],
            5,
            "Missing speech packages.",
            cancel=cancel,
        )
    except RuntimeError:
        return None
    return str(exe.absolute())  # Preserve virtual environment symlinks.


def _ffmpeg() -> str | None:
    exe = os.getenv("DESKTOP_CONTROL_FFMPEG") or shutil.which("ffmpeg")
    if exe and _local(exe).is_file():
        return str(_local(exe).absolute())
    return None


def _capture_args(ffmpeg: str | None, cancel: Event | None = None) -> list[str]:
    """Check only device backend support, never enumerate or open microphones."""
    if not ffmpeg:
        return []
    try:
        drivers = _run(
            [ffmpeg, "-hide_banner", "-devices"],
            5,
            "Missing device list.",
            cancel=cancel,
        )
    except RuntimeError:
        return []
    inputs = set(re.findall(rb"^ D[E ] +(\w+)", drivers, re.MULTILINE))
    if os.name == "nt":
        name = os.getenv("DESKTOP_CONTROL_MICROPHONE", "").strip()
        if b"dshow" in inputs and name and ":" not in name:
            return ["-f", "dshow", "-i", f"audio={name}"]
    elif sys.platform.startswith("linux"):
        if b"pulse" in inputs:
            for socket in [
                Path(f"/run/user/{os.getuid()}/pulse/native"),
                Path("/mnt/wslg/PulseServer"),
            ]:
                if socket.is_socket():
                    return ["-f", "pulse", "-server", f"unix:{socket}", "-i", "default"]
        if b"alsa" in inputs and Path("/dev/snd").is_dir():
            return ["-f", "alsa", "-i", "default"]
    return []


def capability() -> dict:
    """Report local prerequisites. A microphone candidate is not a capture test."""
    model, python, ffmpeg = _model(), _python(), _ffmpeg()
    capture = _capture_args(ffmpeg)
    limits = []
    if not model:
        limits.append(
            "No complete local speech model was found. Downloads are disabled."
        )
    if not python:
        limits.append("No local Python runtime with faster-whisper was found.")
    if not ffmpeg:
        limits.append("FFmpeg is unavailable.")
    if not capture:
        limits.append("No local microphone backend configured. Use a local audio file.")
    else:
        limits.append("Microphone permission and signal remain untested.")
    return {
        "available": bool(model and python and ffmpeg),
        "model": bool(model),
        "runtime": bool(python),
        "ffmpeg": bool(ffmpeg),
        "microphone": bool(capture),
        "backend": capture[1] if capture else None,
        "limitations": limits,
    }


def _decode(
    capture: list[str] | None, seconds: int, *, source=None, cancel: Event | None = None
) -> str:
    _check_canceled(cancel)
    model, python, ffmpeg = _model(), _python(cancel), _ffmpeg()
    if not (model and python and ffmpeg):
        raise RuntimeError(
            "Offline dictation requires a cached model, faster-whisper and FFmpeg."
        )
    if capture is None:
        # No URL protocols or playlists. Only the caller's open file reaches FFmpeg.
        args = [
            "-protocol_whitelist",
            "pipe",
            "-format_whitelist",
            "wav,mp3,flac,ogg,mov,matroska,aac,aiff,webm,mp4,m4a,3gp,3g2,mj2",
            "-i",
            "pipe:0",
        ]
        timeout = 60
        message = "Unable to decode that local audio file. Try a PCM WAV file."
    else:
        args = capture
        timeout = seconds + 8
        message = (
            "Microphone capture failed. Check the local audio device and permission."
        )
    pcm = _run(
        [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-v",
            "error",
            "-xerror",
            *args,
            "-map",
            "0:a:0",
            "-t",
            str(seconds),
            "-ar",
            str(_RATE),
            "-ac",
            "1",
            "-f",
            "s16le",
            "pipe:1",
        ],
        timeout,
        message,
        source=source,
        cancel=cancel,
    )
    if not pcm:
        raise RuntimeError("No audio samples were received.")
    if len(pcm) > 2 * _RATE * _MAX_SECONDS:
        raise ValueError("Use audio clips of 30 minutes or less.")
    result = _run(
        [python, "-IB", str(Path(__file__).resolve()), str(model.absolute())],
        120 + len(pcm) // (2 * _RATE),
        "Local transcription failed.",
        pcm=pcm,
        cancel=cancel,
    )
    return result.decode("utf-8").strip()


def transcribe(audio_path: str) -> str:
    """Transcribe a local recording without writing an intermediate file."""
    path = _local(audio_path)
    if not path.is_file():
        raise FileNotFoundError("Local audio file unavailable.")
    with path.open("rb") as source:
        return _decode(None, _MAX_SECONDS + 1, source=source)


def listen(seconds: int = 5, cancel: Event | None = None) -> str:
    """Record once on request. A set cancellation event raises CancelledError."""
    if type(seconds) is not int or not 1 <= seconds <= 60:
        raise ValueError("Choose a recording duration of 1 to 60 seconds.")
    _check_canceled(cancel)
    args = _capture_args(_ffmpeg(), cancel)
    if not args:
        raise RuntimeError(
            "A local microphone backend is unavailable. Use an audio file."
        )
    return _decode(args, seconds, cancel=cancel)


def _load_model(directory: str):
    # Isolated virtual environment. Ignore remote model names even if launched directly.
    os.environ.update(_OFFLINE)
    if not _local(directory).is_dir():
        raise ValueError("A local model directory is required.")
    from faster_whisper import WhisperModel

    return WhisperModel(
        directory,
        device="cpu",
        compute_type="int8",
        cpu_threads=min(4, os.cpu_count() or 1),
        local_files_only=True,
    )


def _recognize(model, pcm, interim=False):
    import numpy as np

    samples = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
    parts, _ = model.transcribe(
        samples,
        language="en",
        beam_size=1 if interim else 3,
        vad_filter=not interim,
        condition_on_previous_text=False,
    )
    text = " ".join(part.text.strip() for part in parts)
    return " ".join(text.split())


def _stream(directory: str):
    """Keep the recognizer warm only while the user has live voice enabled."""
    import json
    import struct

    model = _load_model(directory)
    print(json.dumps({"ready": True}), flush=True)
    stream = sys.stdin.buffer
    while header := stream.read(9):
        seq, interim, size = struct.unpack("<IBI", header)
        if not 0 < size <= 16 * _RATE * 2 or size % 2:
            raise ValueError("Invalid voice sample size.")
        pcm = stream.read(size)
        if len(pcm) != size:
            return
        text = _recognize(model, pcm, bool(interim))
        print(json.dumps({"seq": seq, "text": text}), flush=True)
        del pcm, text


if __name__ == "__main__":
    if sys.argv[1] == "--probe":
        from importlib.util import find_spec

        directory = _local(sys.argv[2]) if len(sys.argv) == 3 else _model()
        if (
            directory
            and directory.is_dir()
            and all(
                find_spec(name)
                for name in ("faster_whisper", "ctranslate2", "numpy", "onnxruntime")
            )
        ):
            print("ready")
        raise SystemExit(0)
    if sys.argv[1] == "--stream":
        directory = sys.argv[2] if len(sys.argv) == 3 else _model()
        if not directory:
            raise SystemExit("Missing local model")
        _stream(str(directory))
    else:
        model = _load_model(sys.argv[1])
        text = _recognize(model, sys.stdin.buffer.read())
        sys.stdout.buffer.write(text.encode("utf-8"))
