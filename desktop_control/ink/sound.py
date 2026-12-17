"""Six short sounds, all from one struck, damped body. Played through PulseAudio, or by Windows itself."""
from __future__ import annotations

import ctypes
import queue
import sys
import threading
import time

import numpy as np

RATE = 48000


def _tone(f0: float, f1: float, seconds: float, decay: float, gain: float, overtone: float = 0.12) -> np.ndarray:
    t = np.arange(int(RATE * seconds)) / RATE
    pitch = f1 + (f0 - f1) * np.exp(-t / 0.018)
    phase = 2 * np.pi * np.cumsum(pitch) / RATE
    wave = np.sin(phase) + overtone * np.sin(2.76 * phase) * np.exp(-t / (decay * 0.3))
    attack = np.clip(t / 0.0025, 0, 1)
    tail = np.clip((seconds - t) / 0.02, 0, 1)
    return wave * np.exp(-t / decay) * attack * tail * gain


def _mix(*parts: tuple[float, np.ndarray]) -> np.ndarray:
    out = np.zeros(max(int(at * RATE) + len(p) for at, p in parts))
    for at, p in parts:
        out[int(at * RATE):int(at * RATE) + len(p)] += p
    return out


def _felt() -> np.ndarray:
    rng = np.random.default_rng(7)
    n = int(RATE * 0.03)
    noise = np.convolve(rng.standard_normal(n), np.ones(28) / 28, "same")
    return noise * np.exp(-np.arange(n) / RATE / 0.004) * 0.35


SOUNDS = {
    "open": _tone(250, 392, 0.22, 0.055, 0.16),
    "fall": _tone(520, 784, 0.26, 0.050, 0.17),
    "press": _mix((0, _felt()), (0, _tone(300, 196, 0.07, 0.016, 0.15))),
    "ask": _mix((0, _tone(600, 587.3, 0.55, 0.13, 0.15)), (0.13, _tone(450, 440, 0.6, 0.17, 0.15))),
    "stop": _mix((0, _felt()), (0, _tone(392, 220, 0.2, 0.045, 0.2))),
    "done": _mix((0, _tone(400, 392, 0.5, 0.12, 0.13)), (0.1, _tone(600, 587.3, 0.7, 0.2, 0.13))),
}


class Voice:
    """Plays without ever making the interface wait. `log` keeps what was played and when."""

    def __init__(self, audible: bool = True) -> None:
        self.on = True
        self.log: list[tuple[float, str]] = []
        self._queue: queue.Queue = queue.Queue()
        if audible:
            threading.Thread(target=self._run, daemon=True).start()

    def play(self, name: str) -> None:
        if not self.on:
            return
        self.log.append((time.monotonic(), name))
        self._queue.put(name)

    def _run(self) -> None:
        if sys.platform == "win32":
            import io
            import wave
            import winsound
            ready = {}
            for name, sound in SOUNDS.items():
                file = io.BytesIO()
                with wave.open(file, "wb") as out:
                    out.setnchannels(1)
                    out.setsampwidth(2)
                    out.setframerate(RATE)
                    out.writeframes((np.clip(sound, -1, 1) * 32767).astype("<i2").tobytes())
                ready[name] = file.getvalue()
            while True:
                winsound.PlaySound(ready[self._queue.get()], winsound.SND_MEMORY | winsound.SND_NODEFAULT)

        class Spec(ctypes.Structure):
            _fields_ = [("format", ctypes.c_int), ("rate", ctypes.c_uint32), ("channels", ctypes.c_uint8)]

        try:
            pulse = ctypes.CDLL("libpulse-simple.so.0")
        except OSError:
            return
        pulse.pa_simple_new.restype = ctypes.c_void_p
        pulse.pa_simple_write.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p]
        pulse.pa_simple_drain.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        spec, error = Spec(3, RATE, 1), ctypes.c_int()
        stream = pulse.pa_simple_new(None, b"Desktop Control", 1, None, b"interface", ctypes.byref(spec), None, None,
                                     ctypes.byref(error))
        while stream:
            data = (np.clip(SOUNDS[self._queue.get()], -1, 1) * 32767).astype("<i2").tobytes()
            pulse.pa_simple_write(stream, data, len(data), None)


def render(log: list[tuple[float, str]], start: float, seconds: float) -> np.ndarray:
    """The same sounds as one track, for a recording."""
    track = np.zeros(int((seconds + 1) * RATE))
    for at, name in log:
        i = int((at - start) * RATE)
        if 0 <= i < len(track) - len(SOUNDS[name]):
            track[i:i + len(SOUNDS[name])] += SOUNDS[name]
    return np.clip(track[:int(seconds * RATE)], -1, 1)
