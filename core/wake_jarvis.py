"""core/wake_jarvis.py - wakes on the bare name "Jarvis".

The bundled detector only knows the phrase "Hey Jarvis". This one cuts what the
microphone hears into short utterances and lets the Whisper model already on
this computer read them; the name wakes the assistant. Nothing leaves the
machine. The utterance itself is handed over on waking, so "Jarvis, open the
calculator" said in one breath is not lost.

Same interface as core.wake_word.WakeWordDetector."""
from __future__ import annotations

import queue
import re
import threading
from collections import deque
from difflib import SequenceMatcher
from importlib.util import find_spec

import numpy as np

RATE = 16000
MODEL = "base"
QUIET_END = 0.28        # seconds of quiet that end an utterance
FIRST_LOOK = 0.75       # seconds of speech before the first reading, while it goes on
LOOK_EVERY = 0.6
LOOK_BACK = 2.2
LONGEST = 6.0           # seconds; longer speech is read in pieces
SHORTEST = 0.25
PRE_ROLL = 0.35

# How Whisper writes the name when it is heard in Turkish or English.
_NAME = re.compile(r"\b(?:dj|j|ch|c|\u00e7|y|g)[ae\u00e2]r+[vw][\u0131iue]+[sz]\w*", re.IGNORECASE)


def heard_name(text: str) -> bool:
    text = (text or "").replace("\u0130", "i").replace("I", "\u0131").lower()
    if _NAME.search(text):
        return True
    # Called on its own, a near miss is still a call: "Javis", "Jarvi", "Çavis".
    words = re.findall(r"\w+", text)
    if not words or len(words) > 3:
        return False
    plain = [w.translate(str.maketrans("çış", "jis")) for w in words] + ["".join(words)]
    return any(w[0] in "jcyg" and w not in _NOT and SequenceMatcher(None, w, "jarvis").ratio() >= 0.72
               for w in plain)


# Said over the assistant while it talks.
_STOP = re.compile(r"\b(?:dur|durun|dursana|sus|sussana|susar|yeter|kes|bekle|stop|kapat çeneni)\b")


def heard_stop(text: str) -> bool:
    """The name, or a short "dur" / "sus": enough to cut the assistant off."""
    low = (text or "").replace("İ", "i").replace("I", "ı").lower()
    return heard_name(low) or (len(low.split()) <= 4 and bool(_STOP.search(low)))


_NOT = {"jartiyer", "carsi", "jarsi", "yarisi", "jarsis", "yarim", "gari", "carmi"}


def available() -> bool:
    try:
        return find_spec("faster_whisper") is not None
    except Exception:
        return False


class JarvisNameDetector:
    def __init__(self, on_detect, threshold: float = 0.5, logger=print, notify=None):
        self._on_detect, self._logger = on_detect, logger
        self._notify = notify or (lambda _m: None)
        self._queue: queue.Queue = queue.Queue(maxsize=400)
        self._model = None
        self._running = self._ready = False
        self._reset_pending = False
        self._noise = 120.0
        self.last_utterance: list[bytes] = []
        self.over_speech = False    # True: listening for "Jarvis" / "dur" while it talks
        self.last_text = ""

    @property
    def ready(self) -> bool:
        return self._ready

    def _load(self):
        from faster_whisper import WhisperModel
        kw = dict(device="cpu", compute_type="int8", cpu_threads=4)
        try:
            return WhisperModel(MODEL, local_files_only=True, **kw)
        except Exception:
            self._logger("Wake word: downloading the speech model (once)...")
            return WhisperModel(MODEL, **kw)

    def start(self) -> bool:
        if self._running:
            return True
        try:
            self._model = self._load()
        except Exception as e:
            self._logger(f"Wake word: could not load the speech model - {e}")
            return False
        self._running = self._ready = True
        threading.Thread(target=self._loop, daemon=True, name="JarvisNameThread").start()
        self._logger("Wake word: listening for 'Jarvis'.")
        return True

    def stop(self) -> None:
        self._running = self._ready = False
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass

    def reset(self) -> None:
        self._reset_pending = True

    def feed(self, frame, over_speech: bool = False) -> None:
        """Microphone callback: copy and leave."""
        if not self._running:
            return
        if over_speech != self.over_speech:
            self.over_speech = over_speech
            self._reset_pending = True
        try:
            self._queue.put_nowait(np.array(frame, dtype=np.int16).reshape(-1))
        except Exception:
            pass

    # -- the detector's own thread -------------------------------------------
    def _is_voice(self, frame) -> bool:
        level = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
        loud = level > max(90.0, self._noise * 2.0)
        if not loud:
            self._noise = 0.95 * self._noise + 0.05 * level
        else:
            self._noise = min(self._noise * 1.002, 400.0)        # a room that got louder stops counting as speech
        return loud

    def _read(self, samples) -> str:
        audio = samples.astype(np.float32) / 32768.0
        peak = float(np.max(np.abs(audio))) or 1.0
        audio = audio * min(8.0, 0.6 / peak)
        segments, _info = self._model.transcribe(
            audio, language="tr", beam_size=1, vad_filter=True,
            condition_on_previous_text=False, without_timestamps=True)
        return " ".join(s.text for s in segments
                        if getattr(s, "no_speech_prob", 0.0) < 0.8).strip()

    def _loop(self) -> None:
        before: deque = deque()
        spoken: list = []
        before_len = quiet = voiced = looked = 0
        while self._running:
            frame = self._queue.get()
            if frame is None:
                break
            if self._reset_pending:
                self._reset_pending = False
                before.clear()
                spoken = []
                before_len = quiet = voiced = looked = 0
                continue
            voice = self._is_voice(frame)
            if not spoken:
                before.append(frame)
                before_len += len(frame)
                while before_len > PRE_ROLL * RATE and len(before) > 1:
                    before_len -= len(before.popleft())
                if not voice:
                    continue
                spoken, quiet, voiced, looked = list(before), 0, len(frame), 0
                before.clear()
                before_len = 0
                continue
            spoken.append(frame)
            quiet = 0 if voice else quiet + len(frame)
            voiced += len(frame) if voice else 0
            total = sum(len(f) for f in spoken)
            longest = 1.6 if self.over_speech else LONGEST
            going_on = quiet < QUIET_END * RATE and total < longest * RATE
            if going_on:
                # Do not wait for the sentence (or a video in the room) to end:
                # read the last couple of seconds every so often.
                if self.over_speech or total - looked < (LOOK_EVERY if looked else FIRST_LOOK) * RATE:
                    continue
                looked = total
                n = int(LOOK_BACK * RATE / max(1, len(frame)))
                try:
                    text = self._read(np.concatenate(spoken[-n:]))
                except Exception as e:
                    self._logger(f"Wake word: reading error - {e}")
                    continue
                if not heard_name(text):
                    continue
                spoken = self._found(text, spoken[-n:])
                continue
            piece = spoken
            looked = 0
            # a piece cut in mid-speech keeps its tail, so a name on the seam is whole
            tail = 0 if quiet >= QUIET_END * RATE else int(0.8 * RATE / max(1, len(frame)))
            spoken = piece[-tail:] if tail else []
            enough, voiced, quiet = voiced >= SHORTEST * RATE, 0, 0
            if not enough:
                continue
            try:
                text = self._read(np.concatenate(piece))
            except Exception as e:
                self._logger(f"Wake word: reading error - {e}")
                continue
            if not (heard_stop(text) if self.over_speech else heard_name(text)):
                if text and not self.over_speech and len(text.split()) <= 2:
                    self._logger(f"Wake word: heard '{text}', not my name")
                continue
            spoken = self._found(text, piece)

    def _found(self, text, piece) -> list:
        self.last_text = text
        # what was said while reading belongs to the same request
        rest = []
        try:
            while True:
                f = self._queue.get_nowait()
                if f is not None:
                    rest.append(f)
        except queue.Empty:
            pass
        self.last_utterance = [f.tobytes() for f in piece + rest]
        try:
            self._on_detect()
        except Exception as e:
            self._logger(f"Wake word: on_detect error - {e}")
        return []
