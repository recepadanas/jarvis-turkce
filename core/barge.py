"""core/barge.py - hearing the user while the assistant is talking.

The microphone hears two voices then: the user's and, through the speakers, the
assistant's own. A filter learns how the speakers sound at the microphone and
takes that out (a frequency-domain Kalman filter, which leaves the user's voice
alone); what remains counts as a person when a speech detector says so AND it is
clearly more than this room's usual leftovers.

All the work is on this module's own thread; the audio threads only push."""
from __future__ import annotations

import queue
import threading
import time
from collections import deque

import numpy as np

RATE = 16000
M, P = 256, 40                  # 16 ms steps, 640 ms of speaker-to-microphone path
SURE = 0.50                     # speech probability that counts
NEED = 10                       # 16 ms steps out of the last 25 (0.4 s)
LEARN = 1.0                     # s of playback the filter hears before it may cut in


def available() -> bool:
    from importlib.util import find_spec
    try:
        return find_spec("faster_whisper") is not None
    except Exception:
        return False


class EchoFilter:
    def __init__(self):
        self.X = np.zeros((P, M + 1), complex)
        self.W = np.zeros((P, M + 1), complex)
        self.C = np.exp(-np.arange(P) / 12.0)[:, None] * np.ones((P, M + 1)) * 10.0
        self.psi = np.full(M + 1, 1e-2)
        self.old = np.zeros(M)

    def step(self, ref, mic):
        """(what is left of the microphone, the echo that was taken out)"""
        self.X = np.roll(self.X, 1, 0)
        self.X[0] = np.fft.rfft(np.concatenate([self.old, ref]))
        self.old = ref
        px = np.abs(self.X) ** 2
        echo = np.fft.irfft((self.X * self.W).sum(0))[M:]
        left = mic - echo
        E = np.fft.rfft(np.concatenate([np.zeros(M), left]))
        doubt = 0.5 * (self.C * px).sum(0)
        power = np.abs(E) ** 2
        self.psi = 0.8 * self.psi + 0.2 * np.maximum(power - doubt, 0.02 * power)
        gain = self.C / (doubt + self.psi + 1e-9)
        g = np.fft.irfft(gain * np.conj(self.X) * E, axis=1)
        g[:, M:] = 0
        self.W += np.fft.rfft(g, axis=1)
        self.C = 0.998 * np.maximum(1 - 0.5 * gain * px, 0) * self.C + 0.002 * np.abs(self.W) ** 2 + 1e-10
        return left, echo


class EchoPair:
    """The delay between playing and hearing moves a little from one reply to the
    next, and then what was learned no longer fits. So each reply is met by the
    filter from last time and a fresh one, and the one that leaves less is used."""

    def __init__(self):
        self.a, self.b = EchoFilter(), None
        self.ea = self.eb = 0.0

    def new_reply(self):
        if self.b is not None and self.eb < self.ea:
            self.a = self.b
        self.b, self.ea, self.eb = EchoFilter(), 0.0, 0.0
        self.a.C = np.maximum(self.a.C, EchoFilter().C * 0.01)

    def step(self, ref, mic):
        la, ya = self.a.step(ref, mic)
        if self.b is None:
            return la, ya
        lb, yb = self.b.step(ref, mic)
        self.ea = 0.97 * self.ea + 0.03 * float(np.sum(la ** 2))
        self.eb = 0.97 * self.eb + 0.03 * float(np.sum(lb ** 2))
        return (la, ya) if self.ea <= self.eb else (lb, yb)


class Judge:
    """Decides, 16 ms at a time, whether the leftovers hold a person."""

    def __init__(self, vad):
        self.vad = vad
        self.leak: deque = deque(maxlen=400)       # leftover / echo, in this room
        self.left = np.zeros(RATE, np.float32)
        self.over: deque = deque(maxlen=25)
        self.n = 0
        self.prob = np.zeros(31)
        self.best = {"prob": 0.0, "steps": 0, "level": 0.0, "echo": 0.0}

    def clear(self):
        self.left[:] = 0
        self.over.clear()
        self.prob[:] = 0
        self.n = 0

    def new_reply(self):
        self.clear()
        self.leak.clear()

    def step(self, left, echo) -> bool:
        self.left = np.concatenate([self.left[M:], left.astype(np.float32)])
        a = float(np.sqrt(np.mean(left ** 2))) * 32768
        b = float(np.sqrt(np.mean(echo ** 2))) * 32768
        usual = float(np.percentile(self.leak, 80)) if len(self.leak) > 40 else 1.2
        above = a > max(110.0, 1.6 * usual * b)
        self.over.append(above)
        if b > 80:
            # learned from quiet moments and, slowly, from everything: a person
            # talking must not teach it that this much is normal
            if not above or self.n % 8 == 0:
                self.leak.append(min(a / b, 2.0))
        self.n += 1
        if self.n % 4 == 0:
            x = self.left[-31 * 512:]
            self.prob = np.asarray(self.vad(x)).reshape(-1)
        said = np.repeat(self.prob[-13:] > SURE, 2)[-len(self.over):]
        steps = int(np.sum(said & np.array(self.over)[-len(said):]))
        k = self.best
        k["prob"], k["steps"] = max(k["prob"], float(self.prob[-6:].max())), max(k["steps"], steps)
        k["level"], k["echo"] = max(k["level"], a), max(k["echo"], b)
        return steps >= NEED


class BargeIn:
    def __init__(self, on_voice, logger=print, on_clean=None):
        self._on_voice, self._log = on_voice, logger
        self._on_clean = on_clean                   # the microphone without the echo, for the name detector
        self._lock = threading.Lock()
        self._played = np.zeros(0, np.float32)      # played, still to be heard back
        self._in: queue.Queue = queue.Queue(maxsize=400)
        self._seen = 0                              # steps of playback the filter has heard
        self.ready = False

    def start(self) -> bool:
        if self.ready:
            return True
        try:
            from faster_whisper.vad import get_vad_model
            vad = get_vad_model()
            vad(np.zeros(31 * 512, np.float32))
        except Exception as e:
            self._log(f"Interrupting by voice: not available - {e}")
            return False
        self._filter, self._judge = EchoPair(), Judge(vad)
        self.ready = True
        threading.Thread(target=self._loop, daemon=True, name="BargeInThread").start()
        self._log("Interrupting by voice: ready.")
        return True

    # -- from the audio threads ----------------------------------------------
    def note_output(self, pcm, sr: int = 24000) -> None:
        if not self.ready:
            return
        x = np.asarray(pcm, np.float32).reshape(-1) / 32768.0
        n = int(len(x) * RATE / sr)
        if n:
            x = np.convolve(x, (0.25, 0.5, 0.25), "same")       # 24 kHz to 16 kHz without folding
            y = np.interp(np.arange(n) * sr / RATE, np.arange(len(x)), x).astype(np.float32)
            with self._lock:
                self._played = np.concatenate([self._played, y])[-20 * RATE:]

    def feed(self, block) -> None:
        if self.ready:
            try:
                self._in.put_nowait(np.array(block, np.int16).reshape(-1))
            except queue.Full:
                pass

    def silence(self) -> None:
        """The reply has ended or was cut: forget what will not be played."""
        if not self.ready:
            return
        with self._lock:
            self._played = np.zeros(0, np.float32)
        try:
            self._in.put_nowait(None)
        except queue.Full:
            pass

    # -- the worker -----------------------------------------------------------
    def new_reply(self) -> None:
        self._filter.new_reply()
        self._judge.new_reply()
        self._seen = 0

    def work(self, mic) -> bool:
        """One 16 ms step; True when the user is talking."""
        with self._lock:
            ref, self._played = self._played[:M], self._played[M:]
        if len(ref):
            self._seen += 1
        ref = np.pad(ref, (0, M - len(ref))).astype(float)
        left, echo = self._filter.step(ref, mic / 32768.0)
        if self._on_clean is not None:
            self._on_clean(np.clip(left * 32768, -32768, 32767).astype(np.int16))
        hit = self._judge.step(left, echo)
        return hit and self._seen * M >= LEARN * RATE

    def _loop(self) -> None:
        rest = np.zeros(0, np.int16)
        while True:
            block = self._in.get()
            if block is None:
                k = self._judge.best
                if k["level"]:
                    self._log("While it spoke: speech score {prob:.2f}, {steps}/{need} steps, leftover {level:.0f}, "
                              "echo {echo:.0f}".format(need=NEED, **k))
                self._judge.best = dict.fromkeys(k, 0.0)
                self.new_reply()
                rest = np.zeros(0, np.int16)
                continue
            try:
                rest = np.concatenate([rest, block])
                while len(rest) >= M:
                    mic, rest = rest[:M], rest[M:]
                    if self.work(mic):
                        said = np.clip(self._judge.left[-int(0.8 * RATE):] * 32768, -32768, 32767)
                        self._judge.clear()
                        self._on_voice([said.astype(np.int16).tobytes()])
            except Exception as e:
                self._log(f"Interrupting by voice: {e}")
                time.sleep(0.2)
