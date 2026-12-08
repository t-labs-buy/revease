"""The AI Video backing track: a calm 38-second loop, synthesized here so there is
no licence to clear and nothing to download. The editor's music controls (gain,
ducking, on/off) apply to it like any other track."""

from __future__ import annotations

import subprocess
import wave
from pathlib import Path

import numpy as np

RATE = 44100
BEAT = 0.6  # 100 bpm
CHORDS = ((57, 60, 64, 67), (53, 57, 60, 64), (48, 55, 60, 64), (55, 59, 62, 67))


def write_loop(out_mp3: Path) -> None:
    beats = 64
    buf = np.zeros(int(beats * BEAT * RATE))
    rng = np.random.default_rng(7)

    def hz(m: float) -> float:
        return 440 * 2 ** ((m - 69) / 12)

    def add(t: float, sound: np.ndarray) -> None:  # wraps, so the loop has no seam
        idx = (int(t * RATE) + np.arange(len(sound))) % len(buf)
        np.add.at(buf, idx, sound)

    def axis(d: float) -> np.ndarray:
        return np.arange(int(d * RATE)) / RATE

    for k in range(beats):
        t, chord = k * BEAT, CHORDS[(k // 8) % 4]
        if k % 8 == 0:
            x = axis(5.2)
            env = np.minimum(1, x / 0.5) * np.minimum(1, (5.2 - x) / 0.5)
            for m in chord:
                add(t, 0.03 * env * (np.sin(2 * np.pi * hz(m) * x) + np.sin(2 * np.pi * hz(m) * 1.004 * x)))
        for j, off in enumerate((0, BEAT / 2)):
            x, m = axis(0.45), chord[(k * 2 + j) % 4] + 12 + (12 if (k // 2) % 2 else 0)
            add(t + off, 0.06 * np.exp(-x * 9) * np.sin(2 * np.pi * hz(m) * x))
        x = axis(0.28)
        add(t, 0.2 * np.exp(-x * 13) * np.sin(2 * np.pi * (46 * x + 3.2 * (1 - np.exp(-x * 32)))))
        x = axis(0.06)
        add(t + BEAT / 2, 0.025 * np.exp(-x * 70) * rng.uniform(-1, 1, len(x)))
        x = axis(0.24)
        add(t + BEAT / 2, 0.1 * np.exp(-x * 7) * np.sin(2 * np.pi * hz(chord[0] - 24) * x))

    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    wav = out_mp3.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.tanh(buf * 1.4) * 30000).astype("<i2").tobytes())
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-b:a", "160k", str(out_mp3)], check=True)
    finally:
        wav.unlink(missing_ok=True)
