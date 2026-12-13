"""Recognise "Hey Beepo" by how a particular person says it, from a few recorded examples.

Speech-to-text guesses words ("Heavy bow"), so it can't be trusted with a made-up name in a kid's voice.
This compares the sound itself instead: each example becomes a sequence of sound fingerprints (MFCCs), and new
speech is lined up against them with dynamic time warping. A small score means it sounds the same.
"""
import json
import wave
from pathlib import Path

import numpy as np
from scipy.fft import dct

RATE = 16000
SAMPLES = Path.home() / "jansky-v2" / "models" / "beepo" / "wake_samples"


def _mel_filters(n_filters=26, n_fft=512):
    def hz_to_mel(h):
        return 2595 * np.log10(1 + h / 700)

    def mel_to_hz(m):
        return 700 * (10 ** (m / 2595) - 1)

    mels = np.linspace(hz_to_mel(80), hz_to_mel(7600), n_filters + 2)
    bins = np.floor((n_fft + 1) * mel_to_hz(mels) / RATE).astype(int)
    fb = np.zeros((n_filters, n_fft // 2 + 1))
    for i in range(1, n_filters + 1):
        left, mid, right = bins[i - 1], bins[i], bins[i + 1]
        fb[i - 1, left:mid] = (np.arange(left, mid) - left) / max(mid - left, 1)
        fb[i - 1, mid:right] = (right - np.arange(mid, right)) / max(right - mid, 1)
    return fb


FILTERS = _mel_filters()


def features(audio):
    """Sound fingerprints, one per 20 ms, normalised so loudness and mic don't matter."""
    audio = np.asarray(audio, dtype=np.float32)
    audio = np.append(audio[0], audio[1:] - 0.97 * audio[:-1])
    win, hop = 400, 320  # 25 ms windows every 20 ms
    if len(audio) < win:
        audio = np.pad(audio, (0, win - len(audio)))
    n = 1 + (len(audio) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    frames = audio[idx] * np.hamming(win)
    power = np.abs(np.fft.rfft(frames, 512)) ** 2 / 512
    mfcc = dct(np.log(power @ FILTERS.T + 1e-10), type=2, axis=1, norm="ortho")[:, 1:14]
    # keep only frames with sound in them (drops silence at the edges)
    energy = np.log(power.sum(axis=1) + 1e-10)
    keep = energy > energy.max() - 9
    if keep.sum() >= 5:
        first, last = np.argmax(keep), len(keep) - np.argmax(keep[::-1])
        mfcc = mfcc[first:last]
    return (mfcc - mfcc.mean(axis=0)) / (mfcc.std(axis=0) + 1e-6)


def dtw(template, speech, open_end=True):
    """How different speech is from the template (lower = more alike). With open_end, the template only
    has to match the start of the speech, so "Hey Beepo, what's a comet?" still matches."""
    n, m = len(template), len(speech)
    cost = np.sqrt(((template[:, None, :] - speech[None, :, :]) ** 2).sum(axis=2))
    d = np.full((n + 1, m + 1), np.inf)
    d[0, 0] = 0.0
    for i in range(1, n + 1):
        prev, row, c = d[i - 1], d[i], cost[i - 1]
        for j in range(max(1, i // 3), min(m, i * 3) + 1):  # no more than 3x faster or slower
            row[j] = c[j - 1] + min(prev[j - 1], prev[j], row[j - 1])
    ends = d[n, 1:] / (n + np.arange(1, m + 1)) if open_end else np.array([d[n, m] / (n + m)])
    return float(np.min(ends))


class VoiceMatch:
    def __init__(self, folder=SAMPLES):
        self.folder = Path(folder)
        self.templates, self.threshold = [], None
        self.load()

    def load(self):
        wavs = sorted(self.folder.glob("*.wav"))
        self.templates = [features(read_wav(p)) for p in wavs]
        meta = self.folder / "threshold.json"
        self.threshold = json.loads(meta.read_text())["threshold"] if meta.exists() else None

    @property
    def ready(self):
        return len(self.templates) >= 3 and self.threshold is not None

    def score(self, audio):
        """Best (lowest) distance to any recorded example."""
        f = features(audio)
        if len(f) < 10:
            return float("inf")
        return min(dtw(t, f) for t in self.templates)

    def matches(self, audio, threshold=None):
        return self.ready and self.score(audio) <= (threshold or self.threshold)

    def calibrate(self, margin=1.15):
        """Threshold: how far each example is from its nearest other example, plus a margin."""
        nearest = []
        for i, t in enumerate(self.templates):
            nearest.append(min(dtw(t, u, open_end=False) for j, u in enumerate(self.templates) if j != i))
        self.threshold = round(float(max(nearest)) * margin, 3)
        (self.folder / "threshold.json").write_text(json.dumps({"threshold": self.threshold,
                                                                "nearest": [round(x, 3) for x in nearest]}))
        return nearest


def read_wav(path):
    with wave.open(str(path)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def write_wav(path, audio):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
