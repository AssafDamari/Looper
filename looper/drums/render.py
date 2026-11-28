"""Render drum patterns to audio the engine can loop.

All rendering happens on the UI thread. The audio thread only copies samples
out of the finished buffers (see ``Engine._add_drums``).

Two kinds of track:

* **groove**: one cycle of the pattern at the current tempo. Plays while you
  jam before recording and during the first take.
* **locked**: once the loop length is known, the pattern is rendered over a
  whole number of loops: ``k`` loops, where ``k`` loops hold a whole number of
  pattern cycles (3-bar loop, 2-bar groove: 6 bars). The engine plays it at
  ``grid mod (k * loop_length)``, so the drums can never drift from the loop.
  If that would be very long, the groove instead restarts with every loop.

Both put the pattern's first beat at grid 0, the loop's downbeat.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .kit import make_kit
from .pattern import Pattern, fit_to_meter

MAX_LOCKED_SECONDS = 120.0   # longer than this: restart the groove with every loop instead
FILL_CRASH_VELOCITY = 0.9


@dataclass(frozen=True, eq=False)
class DrumTrack:
    audio: np.ndarray          # one cycle; loops
    beats: int                 # beats in one cycle
    pattern_beats: int         # beats in the groove
    restart_beats: int         # the groove starts again from its top every this many beats
    beats_per_bar: int
    loop_length: int = 0       # 0: free-running groove; else locked to a loop this many samples long

    @property
    def beat_length(self) -> float:
        return len(self.audio) / self.beats

    def pattern_beat(self, index: int) -> float:
        """Where in the groove (in beats) sample ``index`` of this track is."""
        b = index / self.beat_length
        return (b % self.restart_beats) % self.pattern_beats

    def to_next_bar(self, index: int) -> int:
        """Samples from ``index`` to the next bar line (0 if it is on one)."""
        bl = self.beat_length
        bpb = self.beats_per_bar
        b = index / bl
        period = math.floor(b / self.restart_beats + 1e-9) * self.restart_beats
        r = b - period
        tolerance = 0.499 / (bl * bpb)                  # half a sample, in bars
        nxt = min(math.ceil(r / bpb - tolerance) * bpb, self.restart_beats)
        return max(0, round((period + nxt) * bl) - index)


@dataclass(frozen=True, eq=False)
class DrumSet:
    """Everything the engine needs to play one groove."""
    pattern: Pattern            # already fitted to the meter
    groove: DrumTrack
    fill: np.ndarray | None     # one bar of fill, then the crash ringing into the next bar
    fill_bar: int               # samples of the fill that replace the groove
    locked: DrumTrack | None = None

    def track_for(self, loop_length: int) -> DrumTrack:
        locked = self.locked
        if loop_length and locked is not None and locked.loop_length == loop_length:
            return locked
        return self.groove


def _place(out: np.ndarray, sound: np.ndarray, pos: int, gain: float) -> None:
    """Add ``sound`` at ``pos``; anything past the end wraps to the start (the buffer loops)."""
    n = len(out)
    pos %= n
    remaining = sound
    while len(remaining):
        take = min(len(remaining), n - pos)
        out[pos:pos + take] += remaining[:take] * gain
        remaining = remaining[take:]
        pos = 0


def beat_samples(samplerate: int, bpm: float) -> float:
    return samplerate * 60.0 / bpm


def render_groove(pattern: Pattern, kit: dict, samplerate: int, bpm: float) -> DrumTrack:
    n = round(pattern.beats * beat_samples(samplerate, bpm))
    audio = np.zeros(n, dtype=np.float32)
    for beat, name, velocity in pattern.hits():
        _place(audio, kit[name], round(beat * n / pattern.beats), velocity)
    return DrumTrack(audio, pattern.beats, pattern.beats, pattern.beats, pattern.beats_per_bar)


def render_locked(pattern: Pattern, kit: dict, samplerate: int, loop_length: int,
                  loop_beats: int) -> DrumTrack:
    """The groove over ``k`` loops, so it lines up with the loop on every pass."""
    p = pattern.beats
    cycle = loop_beats * p // math.gcd(loop_beats, p)
    loops = cycle // loop_beats
    if loops * loop_length > MAX_LOCKED_SECONDS * samplerate:
        loops, cycle = 1, loop_beats
    restart = cycle if cycle % p == 0 else loop_beats
    beat_len = loop_length / loop_beats
    audio = np.zeros(loops * loop_length, dtype=np.float32)
    hits = pattern.hits()
    for period in range(0, cycle, restart):
        for rep in range(period, period + restart, p):
            for beat, name, velocity in hits:
                at = rep + beat
                if at >= period + restart:
                    break                       # (sorted) the rest of this pass doesn't fit
                _place(audio, kit[name], round(at * beat_len), velocity)
    return DrumTrack(audio, cycle, p, restart, pattern.beats_per_bar, loop_length)


def render_fill(pattern: Pattern, kit: dict, beat_len: float) -> tuple[np.ndarray | None, int]:
    """(audio, bar) for the fill: one bar that replaces the groove, plus a crash on the next downbeat."""
    bar = round(pattern.beats_per_bar * beat_len)
    if not pattern.fill:
        return None, bar
    crash = kit["crash"]
    audio = np.zeros(bar + len(crash), dtype=np.float32)
    for beat, name, velocity in pattern.fill_hits():
        pos = round(beat * beat_len)
        sound = kit[name][:len(audio) - pos]
        audio[pos:pos + len(sound)] += sound * velocity
    audio[bar:] += crash * FILL_CRASH_VELOCITY
    return audio, bar


def build_drumset(pattern: Pattern, samplerate: int, bpm: float, beats_per_bar: int,
                  loop_length: int = 0, loop_beats: int | None = None, kit: dict | None = None) -> DrumSet:
    """Render ``pattern`` for the engine. Pass the loop's length (and its length in
    whole beats) once it is known, to get a track locked to it."""
    kit = kit or make_kit(samplerate)
    fitted = fit_to_meter(pattern, beats_per_bar)
    groove = render_groove(fitted, kit, samplerate, bpm)
    locked = None
    if loop_length and loop_beats:
        locked = render_locked(fitted, kit, samplerate, loop_length, loop_beats)
    fill, fill_bar = render_fill(fitted, kit, groove.beat_length)
    return DrumSet(fitted, groove, fill, fill_bar, locked)
