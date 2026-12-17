"""Hear the person through Codex, on the ChatGPT plan it is signed in with.

The microphone is open only while the edge is open. Its sound goes to Codex in a live call, and the
words come back while they are still being spoken. The voice model on the other end would also like
to answer: its sound is dropped, and the thread it belongs to can do nothing.
"""
from __future__ import annotations

import asyncio
import ctypes
import fractions
import logging
import queue
import sys
import threading
import time
from collections import deque

import numpy as np
from PySide6.QtCore import QObject, Signal

from .core.brain import BrainError
from .core.rpc import CodexBrain

RATE, STEP = 48000, 960            # 20 ms
WARM = 180.0                       # how long the line stays open after the last word
QUIET, LOUD = 1.1, 0.012           # seconds of silence that end a sentence, and what counts as sound
log = logging.getLogger(__name__)


class PulseMicrophone:
    """PulseAudio's default source, 20 ms at a time."""

    def __init__(self) -> None:
        class Spec(ctypes.Structure):
            _fields_ = [("format", ctypes.c_int), ("rate", ctypes.c_uint32), ("channels", ctypes.c_uint8)]

        class Buffer(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint32) for n in ("maxlength", "tlength", "prebuf", "minreq", "fragsize")]

        self.pulse = ctypes.CDLL("libpulse-simple.so.0")
        self.pulse.pa_simple_new.restype = ctypes.c_void_p
        self.pulse.pa_simple_read.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
        self.pulse.pa_simple_free.argtypes = [ctypes.c_void_p]
        small = Buffer(0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, STEP * 2)
        self.stream = self.pulse.pa_simple_new(None, b"Desktop Control", 2, None, b"listening",
                                               ctypes.byref(Spec(3, RATE, 1)), None, ctypes.byref(small), None)
        if not self.stream:
            raise OSError("no microphone")

    def read(self) -> np.ndarray:
        data = np.empty(STEP, "<i2")
        if self.pulse.pa_simple_read(self.stream, data.ctypes.data, data.nbytes, None) < 0:
            raise OSError("the microphone went away")
        return data

    def close(self) -> None:
        self.pulse.pa_simple_free(self.stream)


class WindowsMicrophone:
    """The default recording device, 20 ms at a time."""

    def __init__(self) -> None:
        class Format(ctypes.Structure):
            _pack_ = 1
            _layout_ = "ms"
            _fields_ = [("tag", ctypes.c_ushort), ("channels", ctypes.c_ushort), ("rate", ctypes.c_uint), ("bytes", ctypes.c_uint),
                        ("align", ctypes.c_ushort), ("bits", ctypes.c_ushort), ("extra", ctypes.c_ushort)]

        class Header(ctypes.Structure):
            _fields_ = [("data", ctypes.c_void_p), ("length", ctypes.c_uint), ("recorded", ctypes.c_uint), ("user", ctypes.c_size_t),
                        ("flags", ctypes.c_uint), ("loops", ctypes.c_uint), ("next", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]

        self.wave, self.size = ctypes.WinDLL("winmm"), ctypes.sizeof(Header)
        kernel = ctypes.WinDLL("kernel32")
        kernel.CreateEventW.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        self.kernel, self.event = kernel, kernel.CreateEventW(None, False, False, None)
        self.handle = ctypes.c_void_p()
        form = Format(1, 1, RATE, RATE * 2, 2, 16, 0)
        if self.wave.waveInOpen(ctypes.byref(self.handle), ctypes.c_uint(0xFFFFFFFF), ctypes.byref(form),
                                ctypes.c_void_p(self.event), None, 0x50000):
            raise OSError("no microphone")
        self.parts = []
        for _ in range(12):
            data = (ctypes.c_char * (STEP * 2))()
            header = Header(ctypes.addressof(data), STEP * 2)
            self.wave.waveInPrepareHeader(self.handle, ctypes.byref(header), self.size)
            self.wave.waveInAddBuffer(self.handle, ctypes.byref(header), self.size)
            self.parts.append((header, data))
        self.wave.waveInStart(self.handle)

    def read(self) -> np.ndarray:
        header, data = self.parts[0]
        for _ in range(50):
            if header.flags & 1:
                break
            self.kernel.WaitForSingleObject(self.event, 20)
        else:
            raise OSError("the microphone went away")
        sound = np.frombuffer(bytes(data), "<i2").copy()
        header.flags &= ~1
        self.wave.waveInAddBuffer(self.handle, ctypes.byref(header), self.size)
        self.parts.append(self.parts.pop(0))
        return sound

    def close(self) -> None:
        self.wave.waveInReset(self.handle)
        for header, _ in self.parts:
            self.wave.waveInUnprepareHeader(self.handle, ctypes.byref(header), self.size)
        self.wave.waveInClose(self.handle)
        self.kernel.CloseHandle(self.event)


Microphone = WindowsMicrophone if sys.platform == "win32" else PulseMicrophone


class Ear(QObject):
    words = Signal(str)          # everything heard in this sentence so far
    level = Signal(float)
    finished = Signal(str)       # the sentence is over
    late = Signal(str)           # it was not: what Codex still understood from the sound it already had
    failed = Signal(str)

    def __init__(self, source=Microphone) -> None:
        super().__init__()
        self.source = source
        self.sound: deque[np.ndarray] = deque()
        self.listening = False
        self.turn = 0
        self.text = ""
        self.used = self.tail = 0.0
        self.spoken = 0.0            # when Codex was last sent something loud
        self.mind: CodexBrain | None = None
        self.loop = asyncio.new_event_loop()
        self.wanted = asyncio.Event()
        threading.Thread(target=self._run, name="ear", daemon=True).start()

    def warm(self) -> None:
        """Open the line ahead of the first word. Nothing is recorded yet."""
        self.used = time.monotonic()
        self.loop.call_soon_threadsafe(self.wanted.set)

    def listen(self) -> None:
        self.text, self.listening, self.tail = "", True, 0.0
        self.turn += 1
        self.sound.clear()
        self.warm()
        threading.Thread(target=self._record, args=(self.turn,), daemon=True).start()

    def rest(self) -> None:
        self.listening = False
        self.level.emit(0.0)

    def close(self) -> None:
        self.listening = False
        if self.mind is not None:
            self.mind.close()

    # -- the microphone

    def _record(self, turn: int) -> None:
        try:
            microphone = self.source()
        except OSError as error:
            return self.failed.emit(str(error))
        self.spoken = changed = time.monotonic()
        before = ""
        try:
            while self.listening and self.turn == turn:
                data = microphone.read()
                self.sound.append(data)
                now, loud = time.monotonic(), float(np.sqrt(np.mean((data / 32768.0) ** 2)))
                self.level.emit(min(1.0, loud * 9))
                if self.text != before:
                    before, changed = self.text, now
                if self.text and now - self.spoken > QUIET and now - changed > 0.8 and len(self.sound) < 10:
                    self.rest()
                    self.tail = now + 1.8
                    self.finished.emit(self.text)
        except OSError as error:
            self.failed.emit(str(error))
        finally:
            microphone.close()

    # -- the line to Codex

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.mind = CodexBrain("You only listen. Never speak, never answer, never call anything.")
        try:
            self.mind.start()        # its process waits, so that only the line itself is left to open
        except BrainError:
            pass                     # said when someone speaks
        self.loop.run_until_complete(self._serve())

    async def _serve(self) -> None:
        while True:
            await self.wanted.wait()
            self.wanted.clear()
            try:
                await self._call()
            except (BrainError, OSError, ValueError, KeyError, asyncio.TimeoutError) as error:
                log.warning("ear: %s", type(error).__name__)
                if self.listening:
                    self.rest()
                    self.failed.emit(str(error) or "Codex could not listen")

    async def _call(self) -> None:
        import av
        from aiortc import MediaStreamTrack, RTCConfiguration, RTCPeerConnection, RTCSessionDescription

        ear = self

        class Voice(MediaStreamTrack):
            kind = "audio"

            def __init__(self) -> None:
                super().__init__()
                self.count, self.next = 0, None

            async def recv(self):
                now = time.monotonic()
                self.next = now if self.next is None else self.next
                if self.next > now:
                    await asyncio.sleep(self.next - now)
                # behind: what was said while the line was opening goes out a little faster
                self.next = max(self.next, now - 0.1) + (0.0125 if len(ear.sound) > 3 else 0.02)
                while len(ear.sound) > 3 and np.abs(ear.sound[0]).max() < 200:
                    ear.sound.popleft()      # nobody was speaking yet
                data = ear.sound.popleft() if ear.sound else np.zeros(STEP, "<i2")
                if np.sqrt(np.mean((data / 32768.0) ** 2)) > LOUD:
                    ear.spoken = now
                frame = av.AudioFrame.from_ndarray(data[None], format="s16", layout="mono")
                frame.sample_rate, frame.pts = RATE, self.count * STEP
                frame.time_base = fractions.Fraction(1, RATE)
                self.count += 1
                return frame

        mind = self.mind
        mind.session = ""            # each call has a thread of its own
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))      # Codex has a public address; ours is not needed
        try:
            began = time.monotonic()
            await self.loop.run_in_executor(None, mind.start)
            log.info("ear: codex ready after %.2f s", time.monotonic() - began)
            peer.addTrack(Voice())
            channel = peer.createDataChannel("oai-events")

            @peer.on("track")
            def drop(track) -> None:
                async def swallow() -> None:
                    try:
                        while True:
                            await track.recv()
                    except Exception:
                        pass
                asyncio.ensure_future(swallow())

            await peer.setLocalDescription(await peer.createOffer())
            log.info("ear: offer after %.2f s", time.monotonic() - began)
            mind.child.send("thread/realtime/start", {
                "threadId": mind.session, "outputModality": "audio", "version": "v3", "includeStartupContext": False,
                "clientManagedHandoffs": True, "prompt": "Stay silent. You only listen. Never speak.",
                "transport": {"type": "webrtc", "sdp": peer.localDescription.sdp}})
            while True:
                try:
                    message = mind.child.heard.get_nowait()
                except queue.Empty:
                    if self.listening:
                        self.used = time.monotonic()
                    elif time.monotonic() - self.used > WARM:
                        return
                    await asyncio.sleep(0.015)
                    continue
                if message is None:
                    raise BrainError("crash", "Codex ended")
                method, params = message.get("method", ""), message.get("params") or {}
                if params.get("threadId") not in (None, mind.session):
                    continue
                if method == "turn/started":      # the voice wanted to hand work on: not from here
                    mind.child.send("turn/interrupt", {"threadId": mind.session, "turnId": params["turn"]["id"]})
                    log.info("ear: cut a turn the voice started")
                if method == "thread/realtime/sdp":
                    await peer.setRemoteDescription(RTCSessionDescription(params["sdp"], "answer"))
                    log.info("ear: line open after %.2f s", time.monotonic() - began)
                elif method == "thread/realtime/error":
                    raise BrainError("refused", str(params.get("message", ""))[:160])
                elif method == "thread/realtime/closed":
                    if self.listening:
                        self.wanted.set()
                    return
                elif method == "thread/realtime/transcript/delta" and params.get("role") == "user":
                    if self.listening or time.monotonic() < self.tail:
                        self.text = (self.text + params["delta"]).lstrip()
                        (self.words if self.listening else self.late).emit(self.text)
        finally:
            if mind.child is not None and mind.session:
                mind.child.send("thread/realtime/stop", {"threadId": mind.session})
            await peer.close()
            del channel
