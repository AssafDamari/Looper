"""Synthesized metronome clicks (no sample files needed)."""

from __future__ import annotations

import numpy as np

CLICK_SECONDS = 0.025


def make_click(samplerate: int, freq: float, seconds: float = CLICK_SECONDS) -> np.ndarray:
    """A short sine 'tick' with a fast attack and exponential decay, peak 1.0."""
    n = max(1, int(samplerate * seconds))
    t = np.arange(n) / samplerate
    envelope = np.exp(-t * (6.0 / seconds))           # ~-52 dB by the end
    attack = min(n, max(1, int(samplerate * 0.0005)))  # 0.5 ms ramp so it doesn't pop
    envelope[:attack] *= np.linspace(0.0, 1.0, attack, endpoint=False)
    return (np.sin(2 * np.pi * freq * t) * envelope).astype(np.float32)


def make_clicks(samplerate: int) -> tuple[np.ndarray, np.ndarray]:
    """(accent, normal): higher pitch on beat 1 of each bar."""
    return make_click(samplerate, 1760.0), make_click(samplerate, 1175.0)
