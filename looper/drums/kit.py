"""A synthesized drum kit: every sound is made from sine sweeps and filtered noise.

No sample files, so nothing to license and the same sound on every machine.
Sounds are mono float32, peak about 1.0 at full velocity, and built once per
sample rate (``make_kit`` is cached).
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

INSTRUMENTS = ("kick", "snare", "rim", "clap", "hat", "open_hat", "ride", "crash",
               "tom_hi", "tom_mid", "tom_lo", "cowbell")

# Hats and cymbals sit lower than kick and snare, as in a real mix.
LEVELS = {"kick": 1.0, "snare": 0.85, "rim": 0.6, "clap": 0.75, "hat": 0.38, "open_hat": 0.38,
          "ride": 0.3, "crash": 0.42, "tom_hi": 0.8, "tom_mid": 0.8, "tom_lo": 0.85, "cowbell": 0.4}


def _t(sr: int, seconds: float) -> np.ndarray:
    return np.arange(int(sr * seconds)) / sr


def _decay(t: np.ndarray, seconds: float) -> np.ndarray:
    """Exponential decay reaching about -60 dB after ``seconds``."""
    return np.exp(-t * (6.9 / seconds))


def _band(x: np.ndarray, sr: int, lo: float = 0.0, hi: float | None = None) -> np.ndarray:
    """Band-pass by FFT with soft (half-octave) edges."""
    spectrum = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1.0 / sr)
    gain = np.ones_like(f)
    if lo > 0:
        gain *= np.clip(np.log2(np.maximum(f, 1e-9) / lo) * 2 + 1, 0.0, 1.0)
    if hi:
        gain *= np.clip(1 - np.log2(np.maximum(f, 1e-9) / hi) * 2, 0.0, 1.0)
    return np.fft.irfft(spectrum * gain, len(x))


def _sweep(sr: int, seconds: float, f_start: float, f_end: float, sweep_time: float) -> np.ndarray:
    """A sine whose pitch falls from f_start to f_end (exponentially, over ~sweep_time)."""
    t = _t(sr, seconds)
    freq = f_end + (f_start - f_end) * np.exp(-t / sweep_time)
    return np.sin(2 * np.pi * np.cumsum(freq) / sr)


def _metal(sr: int, seconds: float) -> np.ndarray:
    """Six inharmonic square waves, the classic drum-machine cymbal source."""
    t = _t(sr, seconds)
    return sum(np.sign(np.sin(2 * np.pi * f * t)) for f in (205.3, 304.4, 369.6, 522.7, 540.0, 800.0))


def _finish(x: np.ndarray, sr: int, level: float) -> np.ndarray:
    attack = min(len(x), max(1, int(sr * 0.0005)))
    x = x.copy()
    x[:attack] *= np.linspace(0.0, 1.0, attack, endpoint=False)
    peak = float(np.max(np.abs(x))) or 1.0
    return (x / peak * level).astype(np.float32)


def _sounds(sr: int) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(7)
    noise = lambda seconds: rng.uniform(-1, 1, int(sr * seconds))  # noqa: E731
    s = {}

    t = _t(sr, 0.45)
    click = np.zeros_like(t)
    n = int(sr * 0.003)
    click[:n] = _band(noise(0.003), sr, 1500)[:n] * np.linspace(1, 0, n)
    s["kick"] = _sweep(sr, 0.45, 160, 48, 0.035) * _decay(t, 0.45) + click * 0.5

    t = _t(sr, 0.25)
    body = (np.sin(2 * np.pi * 185 * t) + 0.6 * np.sin(2 * np.pi * 330 * t)) * _decay(t, 0.09)
    s["snare"] = body * 0.7 + _band(noise(0.25), sr, 1800, 9000) * _decay(t, 0.22)

    t = _t(sr, 0.06)
    s["rim"] = (np.sin(2 * np.pi * 1650 * t) + 0.7 * np.sin(2 * np.pi * 820 * t)) * _decay(t, 0.035) \
        + _band(noise(0.06), sr, 2000) * _decay(t, 0.01)

    t = _t(sr, 0.3)
    burst_env = np.zeros_like(t)
    for start in (0.0, 0.011, 0.022):
        i = int(sr * start)
        burst_env[i:] += _decay(t[:len(t) - i], 0.012)
    i = int(sr * 0.03)
    burst_env[i:] += 0.6 * _decay(t[:len(t) - i], 0.2)
    s["clap"] = _band(noise(0.3), sr, 900, 2600) * burst_env

    t = _t(sr, 0.09)
    s["hat"] = _band(_metal(sr, 0.09) + noise(0.09) * 0.8, sr, 7000) * _decay(t, 0.06)
    t = _t(sr, 0.5)
    s["open_hat"] = _band(_metal(sr, 0.5) + noise(0.5) * 0.8, sr, 6500) * _decay(t, 0.45)

    t = _t(sr, 1.4)
    ride_tone = sum(np.sin(2 * np.pi * f * t) for f in (3150, 4290, 5020, 6230)) * 0.25
    s["ride"] = (_band(_metal(sr, 1.4), sr, 5000) * 0.4 + ride_tone) * _decay(t, 1.3)
    t = _t(sr, 1.8)
    s["crash"] = _band(_metal(sr, 1.8) * 0.5 + noise(1.8), sr, 4000) * _decay(t, 1.7)

    for name, f0, f1 in (("tom_hi", 260, 190), ("tom_mid", 190, 135), ("tom_lo", 140, 95)):
        t = _t(sr, 0.5)
        s[name] = _sweep(sr, 0.5, f0, f1, 0.08) * _decay(t, 0.45) \
            + _band(noise(0.5), sr, 300, 3000) * _decay(t, 0.03) * 0.25

    t = _t(sr, 0.3)
    s["cowbell"] = _band(np.sign(np.sin(2 * np.pi * 562 * t)) + np.sign(np.sin(2 * np.pi * 845 * t)),
                         sr, 400, 5000) * _decay(t, 0.25)

    return {name: _finish(x, sr, LEVELS[name]) for name, x in s.items()}


@lru_cache(maxsize=4)
def make_kit(samplerate: int) -> dict[str, np.ndarray]:
    """{instrument: sound} for every name in INSTRUMENTS."""
    kit = _sounds(samplerate)
    assert set(kit) == set(INSTRUMENTS)
    for sound in kit.values():
        sound.flags.writeable = False     # shared through the cache
    return kit
