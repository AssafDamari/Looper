"""Measure the real round-trip delay so overdubs land exactly in time.

The engine plays a series of clicks and records the input at the same time.
Each click is answered either by the click itself (a loopback cable from the
interface's output to its input) or by you hitting muted strings in time with
it. The delay from each click to the answering onset, in the engine's clock,
is exactly what ``Engine.latency_samples`` must be for a note played in time
with what you hear to land on the beat. The median over many clicks is used.

The play-along mode also captures your own feel (if you always play a little
ahead of the click, overdubs are shifted to match), which is arguably what you
want; the cable mode measures only the hardware.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .click import make_clicks

POOL_SECONDS = 0.001        # envelope resolution for onset finding
RISE_LOOKBACK = 10          # pools (ms) to look back when measuring a rise
MIN_HIT_LEVEL = 0.005       # ~-46 dBFS: quieter answers don't count
MIN_HIT_RATIO = 0.6         # fraction of clicks that must be answered
NOISE_WINDOW_SECONDS = 0.5  # part of the lead-in used to measure the noise floor


@dataclass(frozen=True)
class Mode:
    name: str
    clicks: int
    warmup: int             # first clicks not measured (time to find the groove)
    interval: float         # seconds between clicks
    max_spread_ms: float    # more scatter than this means the result can't be trusted
    click_volume: float


PLAY_ALONG = Mode("play", clicks=16, warmup=4, interval=0.6, max_spread_ms=20.0, click_volume=0.5)
LOOPBACK = Mode("cable", clicks=12, warmup=0, interval=0.4, max_spread_ms=1.0, click_volume=0.5)
MODES = {m.name: m for m in (PLAY_ALONG, LOOPBACK)}


@dataclass
class CalibrationResult:
    delay_samples: float | None
    spread_ms: float | None     # median absolute deviation of the delays
    hits: int
    measured: int               # clicks that were measured (excludes warm-up)
    samplerate: int
    message: str

    @property
    def ok(self) -> bool:
        return self.delay_samples is not None

    @property
    def delay_ms(self) -> float | None:
        return None if self.delay_samples is None else self.delay_samples / self.samplerate * 1000


def find_onset(segment: np.ndarray, samplerate: int, noise_level: float) -> int | None:
    """Index of the strongest sudden rise in ``segment``, or None if nothing stands out.

    Works on a 1 ms peak envelope and looks for the biggest jump over the
    previous 10 ms, so a string still ringing from the last hit doesn't count
    as an onset. The exact sample is where the signal first crosses halfway
    between the level before the jump and its peak.
    """
    pool = max(1, int(samplerate * POOL_SECONDS))
    n_pools = len(segment) // pool
    if n_pools < RISE_LOOKBACK + 2:
        return None
    env = np.abs(segment[:n_pools * pool]).reshape(n_pools, pool).max(axis=1)
    rise = np.zeros(n_pools)
    for i in range(1, n_pools):
        lo = max(0, i - RISE_LOOKBACK)
        rise[i] = env[i] - env[lo:i].min()
    best = float(rise.max())
    if best < max(MIN_HIT_LEVEL, noise_level * 4):
        return None
    first = int(np.argmax(rise >= 0.5 * best))
    base = float(env[max(0, first - RISE_LOOKBACK):first].min()) if first else 0.0
    threshold = base + 0.5 * (env[first] - base)
    start = max(0, (first - 1) * pool)
    above = np.nonzero(np.abs(segment[start:(first + 1) * pool]) >= threshold)[0]
    return start + int(above[0]) if len(above) else first * pool


def click_onset_bias(samplerate: int) -> int:
    """Where find_onset places our own click, relative to its first sample."""
    accent, _ = make_clicks(samplerate)
    pad = int(0.05 * samplerate)
    clean = np.concatenate([np.zeros(pad, np.float32), accent * 0.5, np.zeros(pad, np.float32)])
    onset = find_onset(clean, samplerate, 0.0)
    return 0 if onset is None else onset - pad


def analyze(take: np.ndarray, click_times: list[int], samplerate: int, mode: Mode,
            lead_in: int) -> CalibrationResult:
    interval = int(mode.interval * samplerate)
    before = int(interval * 0.25)           # allow answers up to a quarter-interval early
    after = int(interval * 0.7)
    # Noise floor from the start of the lead-in only (someone may strum just before
    # the first click), as a high percentile so a single pop doesn't count.
    quiet = take[:min(lead_in, int(NOISE_WINDOW_SECONDS * samplerate))]
    noise = float(np.percentile(np.abs(quiet), 95)) if len(quiet) else 0.0
    # The onset finder lands a little after a sound's true start (half-way up its
    # attack). With a cable the sound is our own click, so that bias is known exactly.
    bias = click_onset_bias(samplerate) if mode is LOOPBACK else 0

    delays = []
    measured = click_times[mode.warmup:]
    for t in measured:
        lo, hi = max(0, t - before), min(len(take), t + after)
        onset = find_onset(take[lo:hi], samplerate, noise)
        if onset is not None:
            delays.append(lo + onset - t - bias)

    hits = len(delays)
    if hits < max(3, MIN_HIT_RATIO * len(measured)):
        return CalibrationResult(None, None, hits, len(measured), samplerate,
                                 f"Only heard {hits} of {len(measured)} clicks answered. "
                                 + ("Check the cable and that the click reaches the input."
                                    if mode is LOOPBACK else
                                    "Hit the muted strings firmly on every click."))
    arr = np.array(delays, dtype=float)
    median = float(np.median(arr))
    spread_ms = float(np.median(np.abs(arr - median))) / samplerate * 1000
    if spread_ms > mode.max_spread_ms:
        return CalibrationResult(None, spread_ms, hits, len(measured), samplerate,
                                 f"Too uneven (±{spread_ms:.0f} ms). Try again, keeping right on the click.")
    return CalibrationResult(median, spread_ms, hits, len(measured), samplerate,
                             f"Measured {median / samplerate * 1000:.1f} ms "
                             f"(±{spread_ms:.1f} ms, {hits}/{len(measured)} clicks)")


class Calibrator:
    """Plays the clicks and records the answers. ``process`` runs on the audio thread."""

    LEAD_IN_SECONDS = 0.8   # silence first, to measure the noise floor

    def __init__(self, samplerate: int, mode: Mode = PLAY_ALONG, beats_per_bar: int = 4) -> None:
        self.samplerate = samplerate
        self.mode = mode
        self.lead_in = int(self.LEAD_IN_SECONDS * samplerate)
        interval = mode.interval * samplerate
        self.click_times = [self.lead_in + round(k * interval) for k in range(mode.clicks)]
        self.total = self.click_times[-1] + int(interval)
        self.take = np.zeros(self.total, dtype=np.float32)
        accent, tick = make_clicks(samplerate)
        self._clicks = [
            (accent if (mode is PLAY_ALONG and k % beats_per_bar == 0) or mode is LOOPBACK else tick)
            * mode.click_volume
            for k in range(mode.clicks)
        ]
        self.pos = 0
        self.done = False

    @property
    def clicks_played(self) -> int:
        return sum(1 for t in self.click_times if t < self.pos)

    @property
    def in_warmup(self) -> bool:
        return self.clicks_played <= self.mode.warmup

    def process(self, guitar: np.ndarray, out: np.ndarray) -> None:
        if self.done:
            return
        n = len(guitar)
        pos = self.pos
        m = min(n, self.total - pos)
        self.take[pos:pos + m] = guitar[:m]
        for t, click in zip(self.click_times, self._clicks):
            a, b = max(t, pos), min(t + len(click), pos + n)
            if b > a:
                out[a - pos:b - pos] += click[a - t:b - t]
        self.pos = pos + n
        if self.pos >= self.total:
            self.done = True

    def result(self) -> CalibrationResult:
        return analyze(self.take, self.click_times, self.samplerate, self.mode, self.lead_in)


def offset_for(result: CalibrationResult, reported_seconds: float) -> float:
    """The latency offset (ms) that makes the engine use the measured delay."""
    return round(result.delay_ms - reported_seconds * 1000, 1)
