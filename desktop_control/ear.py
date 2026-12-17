"""Hear the person through Codex, on the ChatGPT plan it is signed in with.

The microphone is open only while the edge is open. Its sound goes to Codex in a live call, and the
words come back while they are still being spoken. The voice model on the other end would also like
to answer: its sound arrives but is never decoded, and the thread it belongs to can do nothing.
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
QUIET, LOUD = 1.1, 0.012           # seconds of silence that end a sentence, and the least that counts as sound
SPENT = 2.6                        # no new word for this long ends it too, however loud the room is
AFTER = 3.0                        # silence sent after a sentence, so that Codex notices its end; then nothing
UNHEARD = 2.5                      # while sound goes out, how long Codex may stay without a report on it (it sends one a second)
AGAIN = 8.0                        # a sentence that went with its line comes back on the next one by then, or it is said
MUTE = 250                         # 5 s of frames with not one sample above zero: the microphone is switched off
PROMPT = ("Stay silent. You only listen. Never speak. "
          "The person gives a computer short orders about documents, numbers and mails. Each begins with a name, "
          "Claude, Codex or Grok, and then a verb in the imperative: answer, add, find out, open, reply. "
          "After answer or reply to comes the name of a person. Q1 to Q4 are quarters, as in a Q4 forecast. "
          "Numbers are amounts and percent.")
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
        self.used = self.tail = self.warmed = self.stopped = 0.0
        self.ending = False          # the person said it is complete
        self.bar = LOUD              # what counts as sound in this room
        self.spoken = 0.0            # when Codex was last sent something loud
        self.said: deque[np.ndarray] = deque(maxlen=1500)    # this sentence as sent, for a new line if this one is lost
        self.lost = 0                # lines lost in this sentence
        self.spoke = False           # something loud was recorded in this sentence
        self.reports = False         # Codex has said what it received from us, so its silence means something
        self.mind: CodexBrain | None = None
        self.loop = asyncio.new_event_loop()
        self.wanted = asyncio.Event()
        self.awake = asyncio.Event()
        threading.Thread(target=self._run, name="ear", daemon=True).start()

    def warm(self) -> None:
        """Open the line ahead of the first word. Nothing is recorded yet."""
        self.warmed = time.monotonic()
        self._want()

    def listen(self) -> None:
        self.text, self.listening, self.tail, self.lost, self.spoke = "", True, 0.0, 0, False
        self.ending = False
        self.turn += 1
        self.sound.clear()
        self.said.clear()
        self._want()
        self.loop.call_soon_threadsafe(self.awake.set)
        threading.Thread(target=self._record, args=(self.turn,), daemon=True).start()

    def finish(self) -> None:
        """The person says the sentence is complete. The microphone closes now; `finished` comes with the last word."""
        self.ending = True

    def _settle(self, turn: int) -> None:
        """Codex gives the last word a little after the sound: wait for it, so that no "not" gets lost."""
        began = changed = time.monotonic()
        before = self.text
        while self.listening and self.turn == turn:
            time.sleep(0.02)
            now = time.monotonic()
            if self.text != before:
                before, changed = self.text, now
            quiet = now - max(began + 0.5, changed)
            if self.text and quiet > 0.7 and len(self.sound) < 10 or quiet > 4:
                self._end()
                self.tail = now + 1.8      # a word that comes later still is added by `late`
                self.finished.emit(self.text)

    def rest(self) -> None:
        """Listening ends, by the person's hand. Nothing is said then: the app shows no reason once it stopped listening."""
        self._end()

    def _end(self) -> None:
        if self.listening:
            self.stopped = time.monotonic()
        self.listening = False
        self.level.emit(0.0)

    def _want(self) -> None:
        self.used = time.monotonic()
        self.loop.call_soon_threadsafe(self.wanted.set)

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
        before, mute, due = "", 0, 0.0
        levels: deque[float] = deque(maxlen=150)      # 3 s: the quiet fifth of them is the room itself
        try:
            while self.listening and self.turn == turn and not self.ending:
                data = microphone.read()
                mute = mute + 1 if mute >= 0 and not data.any() else -1      # -1: it gave a sound since it was opened
                if mute > MUTE:
                    self._end()      # Windows gives pure silence when the microphone is switched off for apps
                    return self.failed.emit("no microphone")
                self.sound.append(data)
                now, loud = time.monotonic(), float(np.sqrt(np.mean((data / 32768.0) ** 2)))
                levels.append(loud)
                self.bar = max(LOUD, 2.5 * sorted(levels)[len(levels) // 5]) if len(levels) > 25 else LOUD
                self.spoke = self.spoke or len(levels) > 25 and loud > self.bar      # first it has to know the room
                self.level.emit(min(1.0, loud * 9))
                if self.text != before:
                    before, changed = self.text, now
                if self.lost and self.spoke and not self.text:
                    due = due or now + AGAIN     # said while the person still listens, so that the app shows it
                    if now > due:
                        self._end()
                        return self.failed.emit("Codex lost the line")
                # Codex gives the last word only once it heard about QUIET of silence itself: wait a little beyond
                if self.text and (now - max(self.spoken + QUIET, changed) > 0.35 and len(self.sound) < 10
                                  or now - changed > SPENT and not self.lost):
                    self._end()
                    self.tail = now + 1.8
                    self.finished.emit(self.text)
        except OSError as error:
            self.failed.emit(str(error))
        finally:
            microphone.close()
        if self.ending and self.turn == turn:
            self.level.emit(0.0)
            self._settle(turn)

    # -- the line to Codex

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.mind = CodexBrain("You only listen. Never speak, never answer, never call anything.")
        try:
            self.mind.start()        # its process waits, so that only the line itself is left to open
        except Exception:
            pass                     # said when someone speaks
        self.loop.run_until_complete(self._serve())

    async def _serve(self) -> None:
        opened = 0.0
        while True:
            await self.wanted.wait()
            await asyncio.sleep(max(0.0, opened + 2.0 - time.monotonic()))     # a line that keeps failing is not reopened at once
            self.wanted.clear()
            opened = time.monotonic()
            try:
                await self._call()
            except Exception as error:       # the thread of the ear must never end
                log.warning("ear: %s", type(error).__name__)
                if self.listening:
                    self._end()
                    known = isinstance(error, (BrainError, OSError, ValueError, KeyError, asyncio.TimeoutError))
                    self.failed.emit(known and str(error) or "Codex could not listen")
            if not self.listening and self.warmed < opened:
                self.wanted.clear()          # nobody asked for a line since this one was opened

    def _lost(self, why: str) -> None:
        """The line went away. Someone speaking gets a new one with the whole sentence, but not a third."""
        log.info("ear: line gone (%s)", why)
        if not self.listening:
            return
        self.lost += 1
        if self.lost > 1:
            self._end()
            return self.failed.emit("Codex keeps losing the line")
        self.sound.extendleft(reversed(self.said))
        self.said.clear()
        self.text = ""
        self.wanted.set()

    async def _call(self) -> None:
        import av
        from aiortc import MediaStreamTrack, RTCConfiguration, RTCPeerConnection, RTCSessionDescription

        ear = self

        class Voice(MediaStreamTrack):
            kind = "audio"

            def __init__(self) -> None:
                super().__init__()
                self.count, self.next, self.taken, self.woke = 0, None, 0.0, 0.0

            async def recv(self):
                now = time.monotonic()
                self.woke = self.woke or now     # since when sound goes out
                if not ear.listening and now - ear.stopped > AFTER:
                    self.taken = 0.0             # not taking is right here, it is no sign of a lost line
                    ear.awake.clear()
                    while not ear.listening:
                        await ear.awake.wait()
                        ear.awake.clear()
                    self.woke, self.next = time.monotonic(), None
                    self.count += round((self.woke - now) / 0.02)    # the time passed, as with a phone that sends nothing in a pause
                    now = self.woke
                self.taken = now
                self.next = now if self.next is None else self.next
                if self.next > now:
                    await asyncio.sleep(self.next - now)
                # behind: what was said while the line was opening goes out a little faster
                self.next = max(self.next, now - 0.1) + (0.008 if ear.ending else 0.0125 if len(ear.sound) > 3 else 0.02)
                while len(ear.sound) > 3 and np.abs(ear.sound[0]).max() < 200:
                    ear.sound.popleft()      # nobody was speaking yet
                if ear.sound:
                    data = ear.sound.popleft()
                    if ear.listening:
                        ear.said.append(data)
                else:
                    data = np.zeros(STEP, "<i2")
                if np.sqrt(np.mean((data / 32768.0) ** 2)) > ear.bar:
                    ear.spoken = now
                frame = av.AudioFrame.from_ndarray(data[None], format="s16", layout="mono")
                frame.sample_rate, frame.pts = RATE, self.count * STEP
                frame.time_base = fractions.Fraction(1, RATE)
                self.count += 1
                return frame

        mind, channel, voice, gone = self.mind, None, Voice(), []     # channel is held until the end
        report, reported, looked = None, 0.0, 0.0
        mind.session = ""            # each call has a thread of its own
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))      # Codex has a public address; ours is not needed
        try:
            began = time.monotonic()
            await self.loop.run_in_executor(None, mind.start)
            log.info("ear: codex ready after %.2f s", time.monotonic() - began)
            sender = peer.addTrack(voice)        # Codex takes no line that is send-only: no sound left on one
            channel = peer.createDataChannel("oai-events")

            @peer.on("connectionstatechange")
            def changed() -> None:
                if peer.connectionState in ("failed", "closed"):
                    gone.append(peer.connectionState)

            await peer.setLocalDescription(await peer.createOffer())
            log.info("ear: offer after %.2f s", time.monotonic() - began)
            mind.child.send("thread/realtime/start", {
                "threadId": mind.session, "outputModality": "audio", "version": "v3", "includeStartupContext": False,
                "clientManagedHandoffs": True, "prompt": PROMPT,
                "transport": {"type": "webrtc", "sdp": peer.localDescription.sdp}})
            while True:
                now = time.monotonic()
                if self.listening and voice.taken and now - voice.taken > 1.0:
                    gone.append("silent")        # the sound is no longer taken, without a word from either end
                if self.listening and voice.taken and now - looked > 0.25:
                    looked = now
                    stats = await sender.getStats()
                    last = next((s.timestamp for s in stats.values() if s.type == "remote-inbound-rtp"), None)
                    if last != report:
                        report, reported, self.reports = last, now, True
                    elif self.reports and now - max(reported, voice.woke) > UNHEARD:
                        gone.append("unheard")   # asleep, or another network, and the far end never said goodbye
                if gone:
                    return self._lost(gone[0])
                try:
                    message = mind.child.heard.get_nowait()
                except queue.Empty:
                    if self.listening:
                        self.used = time.monotonic()
                    elif time.monotonic() - self.used > WARM:
                        return
                    await asyncio.sleep(0.015 if voice.taken or self.listening else 0.2)     # quiet when nothing goes out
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
                    for way in peer.getTransceivers():
                        await way.receiver.stop()    # before it starts: its voice is neither taken nor decoded
                    log.info("ear: line open after %.2f s", time.monotonic() - began)
                elif method == "thread/realtime/error":
                    raise BrainError("refused", str(params.get("message", ""))[:160])
                elif method == "thread/realtime/closed":
                    return self._lost("closed by Codex")
                elif method == "thread/realtime/transcript/delta" and params.get("role") == "user":
                    if self.listening or time.monotonic() < self.tail:
                        self.text = (self.text + params["delta"]).lstrip(" .,;:!?")    # a sentence Codex joined to the one before
                        (self.words if self.listening else self.late).emit(self.text)
        finally:
            if mind.child is not None and mind.session:
                mind.child.send("thread/realtime/stop", {"threadId": mind.session})
            await peer.close()
