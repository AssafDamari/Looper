"""Looper audio engine.

``Engine.process`` is the heart of the app: it runs once per audio block on the
audio thread and does all recording, playback and clicks. It never touches the
sound card itself, so tests can drive it with plain numpy arrays. ``AudioIO``
connects it to a real device through sounddevice.

Real-time rules for ``process``: no locks, no I/O, no logging. The UI thread
talks to the engine only through the command queue and reads plain attributes
(``state``, ``position``...) for display.

One timeline
------------
Everything is placed on ``grid``: samples since the first loop's downbeat, in
the engine's own clock (what is being sent to the speakers right now). The
count-in runs at negative grid values, so the downbeat is exactly grid 0.

* Clicks and loop playback are emitted at their grid time.
* You hear them ``output latency`` later, play along, and your playing reaches
  the engine another ``input latency`` later. So input arriving at grid ``g``
  belongs at loop index ``g - latency_samples``. The first take and every
  overdub are written there, which keeps all layers and the click aligned.

The first loop
--------------
Space starts the count-in; recording starts on the downbeat. The second Space
picks the loop length ``L``: the press time rounded to the nearest whole bar
(or beat, or no rounding, per ``snap``). Pressed early: recording continues up
to ``L``. Pressed late: playback starts at once, mid-loop, on the grid, so you
stay in time. Audio from just past ``L`` is crossfaded into the loop start
(``XFADE_SECONDS``) so the seam doesn't click; anything later is dropped.

Storage: the first take is recorded into ``buffer``; ``mix`` is the view
``buffer[:L]`` holding the base loop plus all active overdub layers. An overdub
is written into ``mix`` as it is recorded (so keeping it costs nothing) and,
for undo, also summed into ``current``, which becomes its layer.

Undo, redo and discarding an overdub add or subtract a whole layer. That is too
much work for one audio block on a slow machine, so it is done in slices
(``MIX_UPDATE_SAMPLES`` per block), starting at the playhead: the part about to
be heard is always already updated. While stopped (output silent), and when
playback restarts from the top, the rest is done at once.

Drums
-----
A separate track, never part of ``mix`` (undo doesn't touch it). The UI
renders a ``drums.render.DrumSet`` and hands it over with ``set_drums``; this
thread only copies samples out of it, at ``grid mod track length``, so the
drums sit on the same timeline as everything else:

* While READY with drums on, ``grid`` runs as a free clock ("jam"). Space then
  starts recording on the next bar line; the drums are the count-in.
* The groove restarts from its top on the recording downbeat (grid 0).
* Once the loop is closed the UI renders a track locked to a whole number of
  loops, so the drums can't drift from the loop.
* Groove changes and fills start on bar lines. Short ramps (``DRUM_RAMP_SECONDS``)
  around every jump keep ringing cymbals from clicking.
"""

from __future__ import annotations

import enum
import math
import queue

import numpy as np

from .click import make_clicks

XFADE_SECONDS = 0.010       # crossfade at the loop seam
MIN_LOOP_SECONDS = 0.25     # unsnapped loops shorter than this are treated as a double press
FALLBACK_AFTER_RESTARTS = 1 # stalled restarts before switching the stream to high latency
SILENT_LAYER_PEAK = 0.003   # ~-50 dBFS: overdubs with only interface noise are dropped, not committed
SNAP_MODES = ("bar", "beat", "off")
LOOP_VOLUME_RANGE_DB = (-12.0, 12.0)
LIMITER_ATTACK_SECONDS = 0.001    # how fast the limiter turns down (ramp at the start of a block)
LIMITER_RELEASE_SECONDS = 0.25    # how fast it recovers once the loud part has passed
DRUM_VOLUME_RANGE_DB = (-30.0, 6.0)
DRUM_FADE_OUT_SECONDS = 0.003     # fade before a drum jump (groove change, fill, restart)...
DRUM_FADE_IN_SECONDS = 0.001      # ...and after it (short, to keep the next hit's attack)
MIX_UPDATE_SAMPLES = 1 << 15      # per block, when undo/redo add or remove a layer (~0.7 s at 48 kHz)


def db_to_gain(db: float) -> float:
    return 10.0 ** (db / 20.0)


class State(enum.Enum):
    IDLE = "idle"
    COUNT_IN = "count_in"
    RECORDING = "recording"
    PLAYING = "playing"
    OVERDUBBING = "overdubbing"
    STOPPED = "stopped"


class Command(enum.Enum):
    PRESS = "press"          # the main footswitch (Space)
    STOP_PLAY = "stop_play"
    UNDO = "undo"
    REDO = "redo"
    CLEAR = "clear"
    SET_TEMPO = "set_tempo"  # arg: (bpm, beats_per_bar); only while idle
    DRUMS = "drums"          # arg: on (bool)
    SET_DRUMS = "set_drums"  # arg: (DrumSet, "now" | "bar" | "restart")
    FILL = "fill"


def ring_segments(start: int, count: int, length: int):
    """Split ``count`` samples starting at ``start`` in a ring of ``length``.

    Yields (offset_in_block, ring_position, n) for each contiguous piece.
    """
    done = 0
    pos = start
    while done < count:
        n = min(count - done, length - pos)
        yield done, pos, n
        done += n
        pos += n
        if pos >= length:
            pos = 0


class Engine:
    def __init__(
        self,
        samplerate: int = 48000,
        max_loop_seconds: float = 300.0,
        input_channel: int = 0,
        monitor: bool = False,
        bpm: float = 100.0,
        beats_per_bar: int = 4,
        count_in_bars: int = 1,
        snap: str = "bar",
        click_volume: float = 0.5,
        click_while_recording: bool = True,
        click_while_playing: bool = False,
        loop_volume_db: float = 0.0,
        drum_volume_db: float = -10.0,
    ) -> None:
        if snap not in SNAP_MODES:
            raise ValueError(f"snap must be one of {SNAP_MODES}")
        self.samplerate = samplerate
        self.input_channel = input_channel   # 0-based index into the input block
        self.monitor = monitor
        self.latency_samples = 0             # round-trip delay; see "One timeline" above
        self.count_in_bars = count_in_bars
        self.snap = snap
        self.click_volume = click_volume
        self.click_while_recording = click_while_recording
        self.click_while_playing = click_while_playing
        self.loop_volume_db = loop_volume_db     # playback level of the loop (not the click)
        self.drum_volume_db = drum_volume_db
        self._limiter_gain = 1.0
        self._apply_tempo(bpm, beats_per_bar)

        self.buffer = np.zeros(int(samplerate * max_loop_seconds), dtype=np.float32)
        self.mix = self.buffer[:0]
        self.current: np.ndarray | None = None   # overdub being recorded
        self.layers: list[np.ndarray] = []       # committed overdubs, oldest first
        self.redo_layers: list[np.ndarray] = []  # undone overdubs, most recent last
        self._overdub_peak = 0.0                 # loudest input written into ``current``
        self._block_peak = 0.0                   # loudest input sample of the block being processed
        self._mix_jobs: list[list] = []          # [layer, sign, start, done]: layers being added/removed

        self._scratch = np.zeros(8192, dtype=np.float32)
        self._xfade = max(1, int(samplerate * XFADE_SECONDS))
        self._fade_in = np.linspace(0.0, 1.0, self._xfade, endpoint=False, dtype=np.float32)
        self._fade_out = self._fade_in[::-1].copy()
        self._min_loop = int(samplerate * MIN_LOOP_SECONDS)
        self._accent, self._tick = make_clicks(samplerate)
        self._commands: queue.SimpleQueue = queue.SimpleQueue()

        # Read by the UI thread; written only by the audio thread.
        self.state = State.IDLE
        self.grid = 0               # see "One timeline"
        self.loop_length = 0        # 0 until the first loop's length is chosen
        self.loop_beats = 0         # the loop's length in whole beats (0: not on the beat grid)
        self.count_in_length = 0    # samples of the current count-in, for the display
        self.capturing = False      # first take still being written
        self._capture_end = 0       # ...up to this loop index (L + crossfade) once L is known
        self.input_peak = 0.0       # max |input| since the UI last called take_input_peak()
        self.output_peak = 0.0      # max |output| (after the limiter) since take_output_peak()
        self.input_clipped = False
        self.output_clipped = False
        self.status_errors = 0      # xruns and other PortAudio status flags
        self.blocks_processed = 0   # lets the UI detect a stalled stream
        # Set (while idle) to a calibrate.Calibrator to run a latency measurement
        # instead of looping. The UI clears it when the Calibrator is done.
        self.calibrator = None

        # Drums (see "Drums" above). drums_on is the user's switch; _drums is what plays.
        self.drums_on = False
        self._drums = None               # DrumSet
        self._drums_next = None          # DrumSet waiting for _swap_at
        self._swap_at = 0
        self._drums_stop_at = None       # switched off: fade out, silent from here
        self._count_in_phase = 0         # groove index at grid 0 - (negative grid only)
        self._fill_at = None             # grid where the fill starts
        self._fill = None                # (audio, bar) of the fill playing
        self._cuts: list[int] = []       # grid times of drum jumps, to ramp around
        self._drum_fade_out = max(1, int(samplerate * DRUM_FADE_OUT_SECONDS))
        self._drum_fade_in = max(1, int(samplerate * DRUM_FADE_IN_SECONDS))
        self._drum_buf = np.zeros(8192, dtype=np.float32)

    # ---- tempo -----------------------------------------------------------

    @property
    def loop_volume_db(self) -> float:
        return self._loop_volume_db

    @loop_volume_db.setter
    def loop_volume_db(self, db: float) -> None:
        lo, hi = LOOP_VOLUME_RANGE_DB
        self._loop_volume_db = float(min(hi, max(lo, db)))
        self.loop_gain = db_to_gain(self._loop_volume_db)

    @property
    def drum_volume_db(self) -> float:
        return self._drum_volume_db

    @drum_volume_db.setter
    def drum_volume_db(self, db: float) -> None:
        lo, hi = DRUM_VOLUME_RANGE_DB
        self._drum_volume_db = float(min(hi, max(lo, db)))
        self.drum_gain = db_to_gain(self._drum_volume_db)

    @property
    def effective_snap(self) -> str:
        """Snap mode used to close the loop. Drums need a loop on the beat grid."""
        return "bar" if self.snap == "off" and self.drums_on else self.snap

    def _apply_tempo(self, bpm: float, beats_per_bar: int) -> None:
        self.bpm = float(bpm)
        self.beats_per_bar = int(beats_per_bar)
        self.beat_samples = self.samplerate * 60.0 / self.bpm
        self.bar_samples = self.beat_samples * self.beats_per_bar

    # ---- commands (any thread) -------------------------------------------

    def send(self, command: Command, arg=None) -> None:
        self._commands.put((command, arg))

    def press(self) -> None:
        self.send(Command.PRESS)

    def stop_play(self) -> None:
        self.send(Command.STOP_PLAY)

    def undo(self) -> None:
        self.send(Command.UNDO)

    def redo(self) -> None:
        self.send(Command.REDO)

    def clear(self) -> None:
        self.send(Command.CLEAR)

    def set_tempo(self, bpm: float, beats_per_bar: int | None = None) -> None:
        """Change tempo. Ignored unless idle (the loop length depends on it)."""
        self.send(Command.SET_TEMPO, (bpm, beats_per_bar or self.beats_per_bar))

    def set_drums_on(self, on: bool) -> None:
        """Drums on or off. Turned on while READY, they start a jam from the top."""
        self.send(Command.DRUMS, bool(on))

    def set_drums(self, drums, when: str = "bar") -> None:
        """Play this DrumSet: "now", at the next "bar" line, or "restart" (from the top; READY only)."""
        self.send(Command.SET_DRUMS, (drums, when))

    def fill(self) -> None:
        """Play the groove's fill in the next bar."""
        self.send(Command.FILL)

    def take_clips(self) -> tuple[bool, bool]:
        """(input, output) clipped since the last call. Clears both."""
        clipped_in, clipped_out = self.input_clipped, self.output_clipped
        if clipped_in:
            self.input_clipped = False
        if clipped_out:
            self.output_clipped = False
        return clipped_in, clipped_out

    def take_input_peak(self) -> float:
        peak, self.input_peak = self.input_peak, 0.0
        return peak

    def take_output_peak(self) -> float:
        peak, self.output_peak = self.output_peak, 0.0
        return peak

    # ---- read-only views for the UI ---------------------------------------

    @property
    def max_loop_samples(self) -> int:
        return len(self.buffer)

    @property
    def layer_count(self) -> int:
        return len(self.layers)

    @property
    def redo_count(self) -> int:
        return len(self.redo_layers)

    @property
    def position(self) -> int:
        """Samples into the take (count-in: negative) or into the loop."""
        if self.state in (State.COUNT_IN, State.RECORDING):
            return self.grid
        if self.loop_length and self.state in (State.PLAYING, State.OVERDUBBING):
            return self.grid % self.loop_length
        return 0

    @property
    def beat_position(self) -> tuple[int, int]:
        """(bar, beat), both 1-based, of the current position. Count-in bars are negative."""
        beat_index = math.floor(self.position / self.beat_samples)
        bar, beat = divmod(beat_index, self.beats_per_bar)
        return (bar + 1 if bar >= 0 else bar), beat + 1

    @property
    def count_in_beats_left(self) -> int:
        if self.state is not State.COUNT_IN:
            return 0
        return max(1, math.ceil(-self.grid / self.beat_samples))

    @property
    def drum_set(self):
        """The DrumSet playing (or ready to play), or None."""
        return self._drums_next or self._drums

    @property
    def drums_playing(self) -> bool:
        return (self.drums_on and self._drums is not None and self.calibrator is None
                and self.state is not State.STOPPED)

    @property
    def fill_pending(self) -> bool:
        return self._fill_at is not None

    @property
    def jam_position(self) -> tuple[float, int]:
        """While READY with drums: (fraction of the bar played, beat index in the bar)."""
        ds = self._drums
        if ds is None or not self.drums_playing:
            return 0.0, -1
        track = ds.groove
        bar = track.beat_length * track.beats_per_bar
        in_bar = (self._drum_index(ds, track, self.grid) % bar)
        return in_bar / bar, int(in_bar // track.beat_length)

    @property
    def closing_in_samples(self) -> int:
        """While recording past the press, samples left until the loop closes."""
        if self.state is State.RECORDING and self.loop_length:
            return max(0, self.loop_length - self.grid)
        return 0

    # ---- audio thread ----------------------------------------------------

    def callback(self, indata, outdata, frames, time, status) -> None:
        """sounddevice stream callback."""
        if status:
            self.status_errors += 1
        self.process(indata, outdata)

    def process(self, indata: np.ndarray, outdata: np.ndarray) -> None:
        """Handle one block. ``indata``/``outdata`` have shape (frames, channels)."""
        frames = len(indata)
        self.blocks_processed += 1
        self._apply_commands()
        if self._mix_jobs:
            # Stopped (and not monitoring): the output is silent, so finish at once.
            quiet = self.state is State.STOPPED and not self.monitor
            self._run_mix_jobs(budget=None if quiet else MIX_UPDATE_SAMPLES)

        guitar = indata[:, self.input_channel]
        peak = float(np.max(np.abs(guitar))) if frames else 0.0
        self._block_peak = peak
        if peak > self.input_peak:
            self.input_peak = peak
        if peak >= 0.999:
            self.input_clipped = True

        if frames > len(self._scratch):
            self._scratch = np.zeros(frames, dtype=np.float32)
        out = self._scratch[:frames]
        out.fill(0.0)

        calibrator = self.calibrator
        if calibrator is not None and self.state is State.IDLE:
            calibrator.process(guitar, out)     # no monitoring: a loopback cable would feed back
            np.clip(out, -1.0, 1.0, out=out)
            outdata[:] = out[:, np.newaxis]
            return

        if self.state in (State.COUNT_IN, State.RECORDING, State.PLAYING, State.OVERDUBBING):
            g0 = self.grid
            if self.capturing:
                self._capture_first_take(guitar, g0)
            length = self.loop_length
            if length and g0 + frames > length:
                skip = max(0, length - g0)          # playback may start mid-block
                self._play(out, guitar, g0 + skip, skip)
            if self._clicks_on():
                self._add_clicks(out, g0)
            if self._drums_audible():
                self._add_drums(out, g0)
            self.grid = g0 + frames
            if self.state is State.COUNT_IN and self.grid >= 0:
                self.state = State.RECORDING
            if self.state is State.RECORDING and length and self.grid >= length:
                self.state = State.PLAYING
        elif self.state is State.IDLE and self._drums_audible():
            self._add_drums(out, self.grid)     # jamming before recording: grid is a free clock
            self.grid += frames

        if self.monitor:
            out += guitar
        if frames:
            self._limit(out)
        outdata[:] = out[:, np.newaxis]

    def _limit(self, out: np.ndarray) -> None:
        """Peak limiter: untouched below full scale; above it, turn down smoothly.

        Per block: if the peak would exceed 1.0, the gain ramps down (within ~1 ms)
        to exactly what fits, and later recovers over ~0.25 s. This keeps loud
        stacked layers clean instead of chopping their peaks off. A final clip
        catches anything inside the short attack ramp.
        """
        frames = len(out)
        peak = float(np.max(np.abs(out)))
        if peak > self.output_peak:
            self.output_peak = min(peak, 1.0)     # what leaves the limiter never exceeds full scale
        target = 1.0
        if peak > 1.0:
            target = 1.0 / peak
            self.output_clipped = True
        g0 = self._limiter_gain
        if target < g0:
            n = min(frames, max(1, int(self.samplerate * LIMITER_ATTACK_SECONDS)))
            gains = np.full(frames, target, dtype=np.float32)
            gains[:n] = np.linspace(g0, target, n, dtype=np.float32)
            out *= gains
            self._limiter_gain = target
        elif g0 < 1.0:
            step = 1.0 - math.exp(-frames / (self.samplerate * LIMITER_RELEASE_SECONDS))
            g1 = min(target, g0 + (1.0 - g0) * step)
            if g1 > 0.9999:
                g1 = 1.0
            out *= np.linspace(g0, g1, frames, dtype=np.float32)
            self._limiter_gain = g1
        np.clip(out, -1.0, 1.0, out=out)

    def _capture_first_take(self, guitar: np.ndarray, g0: int) -> None:
        frames = len(guitar)
        i0 = g0 - self.latency_samples            # loop index of guitar[0]
        length = self.loop_length
        end = self._capture_end if length else self.max_loop_samples
        lo, hi = max(i0, 0), min(i0 + frames, end)
        if hi > lo:
            if not length:
                self.buffer[lo:hi] = guitar[lo - i0:hi - i0]
            else:
                a, b = lo, min(hi, length)
                if b > a:
                    self.buffer[a:b] = guitar[a - i0:b - i0]
                    if a < self._xfade:          # loop start fades in
                        c = min(b, self._xfade)
                        self.buffer[a:c] *= self._fade_in[a:c]
                a, b = max(lo, length), hi
                if b > a:                        # just past the end: crossfade into the start
                    self.buffer[a - length:b - length] += (
                        guitar[a - i0:b - i0] * self._fade_out[a - length:b - length]
                    )
        if i0 + frames >= end:
            if length:
                self.capturing = False
            else:
                self._choose_loop_length(g0 + frames)   # buffer full: close it now

    def _play(self, out: np.ndarray, guitar: np.ndarray, g_start: int, offset: int) -> None:
        length = self.loop_length
        frames = len(out) - offset
        start = g_start % length

        for off, pos, n in ring_segments(start, frames, length):
            out[offset + off:offset + off + n] = self.mix[pos:pos + n]

        if self.state is State.OVERDUBBING:
            # Record this pass where it lines up with what was heard: into the
            # mix (heard on the next pass) and into the layer kept for undo.
            current, mix = self.current, self.mix
            write_start = (g_start - self.latency_samples) % length
            for off, pos, n in ring_segments(write_start, frames, length):
                played = guitar[offset + off:offset + off + n]
                mix[pos:pos + n] += played
                current[pos:pos + n] += played
            if self._block_peak > self._overdub_peak:
                self._overdub_peak = self._block_peak

        if self.loop_gain != 1.0:
            out[offset:] *= self.loop_gain

    def _clicks_on(self) -> bool:
        if self.drums_on and self._drums is not None:
            return False                        # the drums keep time instead
        if self.state is State.COUNT_IN:
            return True
        if self.state is State.RECORDING:
            return self.click_while_recording
        # During playback the click only makes sense if the loop is on the grid.
        return self.click_while_playing and self.loop_beats > 0

    def _add_clicks(self, out: np.ndarray, g0: int) -> None:
        length = self.loop_length
        if length and g0 >= 0:
            # Lock clicks to the loop position so they can never drift from it.
            for off, pos, n in ring_segments(g0 % length, len(out), length):
                self._clicks_in(out, off, pos, n)
        else:
            self._clicks_in(out, 0, g0, len(out))

    def _clicks_in(self, out: np.ndarray, offset: int, start: int, n: int) -> None:
        """Add clicks for timeline samples [start, start + n) into out[offset:]."""
        beat = self.beat_samples
        click_len = len(self._accent)
        k_lo = math.ceil((start - click_len - 1) / beat)
        k_hi = math.floor((start + n) / beat)
        for k in range(k_lo, k_hi + 1):
            t = round(k * beat)
            a, b = max(t, start), min(t + click_len, start + n)
            if b <= a:
                continue
            click = self._accent if k % self.beats_per_bar == 0 else self._tick
            out[offset + a - start:offset + b - start] += click[a - t:b - t] * self.click_volume

    # ---- drums (audio thread) ---------------------------------------------

    def _drums_audible(self) -> bool:
        if self._drums is None:
            return False
        if self.drums_on:
            return True
        return self._drums_stop_at is not None and self.grid < self._drums_stop_at

    def _drum_index(self, ds, track, g: int) -> int:
        n = len(track.audio)
        if g < 0 and track is ds.groove:
            return (g + self._count_in_phase) % n
        return g % n

    def _next_bar_line(self) -> int:
        """Grid time of the next bar line of the drums playing (now, if on one)."""
        ds = self._drums
        track = ds.track_for(self.loop_length)
        return self.grid + track.to_next_bar(self._drum_index(ds, track, self.grid))

    def _read_drums(self, ds, dst: np.ndarray, g: int) -> None:
        n = len(dst)
        if g < 0 < g + n:                       # the recording downbeat is inside this block
            self._read_drums(ds, dst[:-g], g)
            self._read_drums(ds, dst[-g:], 0)
            return
        track = ds.track_for(self.loop_length)
        audio = track.audio
        start = self._drum_index(ds, track, g)
        for off, pos, m in ring_segments(start, n, len(audio)):
            dst[off:off + m] = audio[pos:pos + m]

    def _add_drums(self, out: np.ndarray, g0: int) -> None:
        n = len(out)
        if n > len(self._drum_buf):
            self._drum_buf = np.zeros(n, dtype=np.float32)
        buf = self._drum_buf[:n]

        if self._drums_next is not None and self._swap_at <= g0:
            self._drums, self._drums_next = self._drums_next, None
        split = n
        if self._drums_next is not None and self._swap_at < g0 + n:
            split = self._swap_at - g0
        self._read_drums(self._drums, buf[:split], g0)
        if split < n:
            self._drums, self._drums_next = self._drums_next, None
            self._read_drums(self._drums, buf[split:], g0 + split)

        # Fades around jumps, then the fill replaces the groove for one bar.
        fade_out, fade_in = self._drum_fade_out, self._drum_fade_in
        live = []
        for c in self._cuts:
            if c + fade_in <= g0:
                continue
            live.append(c)
            a, b = max(g0, c - fade_out), min(g0 + n, c)
            if b > a:
                buf[a - g0:b - g0] *= (c - np.arange(a, b)) / fade_out
            a, b = max(g0, c), min(g0 + n, c + fade_in)
            if b > a:
                buf[a - g0:b - g0] *= (np.arange(a, b) - c + 1) / fade_in
        self._cuts = live

        if self._fill_at is not None:
            audio, bar = self._fill
            f0 = self._fill_at
            a, b = max(g0, f0), min(g0 + n, f0 + bar)
            if b > a:
                buf[a - g0:b - g0] = 0.0
            a, b = max(g0, f0), min(g0 + n, f0 + len(audio))
            if b > a:
                buf[a - g0:b - g0] += audio[a - f0:b - f0]
            if g0 + n >= f0 + len(audio):
                self._fill_at = self._fill = None

        stop = self._drums_stop_at
        if stop is not None and not self.drums_on:
            if stop < g0 + n:
                buf[max(0, stop - g0):] = 0.0
                self._drums_stop_at = None
        out += buf * self.drum_gain

    def _shift_drum_times(self, delta: int) -> None:
        """The grid is about to move by ``delta``: keep scheduled drum events where they were."""
        self._swap_at += delta
        self._cuts = [c + delta for c in self._cuts]
        if self._fill_at is not None:
            self._fill_at += delta
        if self._drums_stop_at is not None:
            self._drums_stop_at += delta

    def _on_drums(self, on: bool) -> None:
        if on == self.drums_on:
            return
        self.drums_on = on
        if on:
            self._drums_stop_at = None
            if self.state is State.IDLE:        # start a jam from the top
                self.grid = 0
                self._count_in_phase = 0
                self._cuts = []
                self._fill_at = self._fill = None
            else:
                self._cuts.append(self.grid)    # fade in (the buffer may be mid-cymbal)
        elif self._drums_audible() and self.state is not State.STOPPED:
            self._drums_stop_at = self.grid + self._drum_fade_out
            self._cuts.append(self._drums_stop_at)
            self._fill_at = self._fill = None

    def _on_set_drums(self, ds, when: str) -> None:
        if self._drums is None or not self._drums_audible():
            when = "now" if when != "restart" else when
        if when == "restart" and self.state is State.IDLE:
            self._drums, self._drums_next = ds, None
            if self._drums_audible():
                self.grid = 0
                self._count_in_phase = 0
                self._fill_at = self._fill = None
                self._cuts = [0]
            return
        if when == "bar" and self._drums_next is None:
            self._swap_at = self._next_bar_line()
            self._drums_next = ds
            self._cuts.append(self._swap_at)
        elif self._drums_next is not None:
            self._drums_next = ds               # replaces the one waiting; same bar line
        else:
            self._drums = ds                    # same groove re-rendered (e.g. locked): seamless

    def _on_fill(self) -> None:
        if not self._drums_audible() or not self.drums_on or self._fill_at is not None:
            return
        t = self._next_bar_line()
        ds = self._drums_next if self._drums_next is not None and self._swap_at <= t else self._drums
        if ds.fill is None:
            return
        self._fill_at, self._fill = t, (ds.fill, ds.fill_bar)
        self._cuts += [t, t + ds.fill_bar]

    def _jam_grid(self) -> int:
        """Grid for READY that keeps the drums going without a jump."""
        ds = self._drums
        track = ds.track_for(self.loop_length)
        beat = track.pattern_beat(self._drum_index(ds, track, self.grid))
        return round(beat * ds.groove.beat_length) % len(ds.groove.audio)

    # ---- state changes (audio thread, at block start) ----------------------

    def _apply_commands(self) -> None:
        while True:
            try:
                command, arg = self._commands.get_nowait()
            except queue.Empty:
                return
            if command is Command.PRESS:
                self._on_press()
            elif command is Command.STOP_PLAY:
                self._on_stop_play()
            elif command is Command.UNDO:
                self._on_undo()
            elif command is Command.REDO:
                self._on_redo()
            elif command is Command.CLEAR:
                self._reset()
            elif command is Command.SET_TEMPO and self.state is State.IDLE:
                self._apply_tempo(*arg)
            elif command is Command.DRUMS:
                self._on_drums(arg)
            elif command is Command.SET_DRUMS:
                self._on_set_drums(*arg)
            elif command is Command.FILL:
                self._on_fill()

    def _on_press(self) -> None:
        state = self.state
        if state is State.IDLE and self.calibrator is not None:
            return                            # busy measuring latency
        if state is State.IDLE:
            if self.drums_on and self._drums is not None:
                # Jamming: record from the next bar line; the drums are the count-in.
                if self._drums_next is not None:
                    self._drums, self._drums_next = self._drums_next, None
                ds = self._drums
                t = self._next_bar_line()
                count_in = t - self.grid
                self._count_in_phase = self._drum_index(ds, ds.groove, t)
                self._shift_drum_times(-t)
                if self._count_in_phase:
                    self._cuts.append(0)        # the groove restarts from its top on the downbeat
            else:
                count_in = round(self.count_in_bars * self.bar_samples)
                self._count_in_phase = 0
            self.grid = -count_in
            self.count_in_length = count_in
            self.capturing = True
            self.state = State.COUNT_IN if count_in else State.RECORDING
        elif state is State.COUNT_IN:
            self._reset()                     # press during count-in cancels
        elif state is State.RECORDING:
            if not self.loop_length:          # (a second press while closing is ignored)
                self._choose_loop_length(self.grid)
        elif state is State.PLAYING:
            self.current = np.zeros(self.loop_length, dtype=np.float32)
            self._overdub_peak = 0.0
            self.state = State.OVERDUBBING
        elif state is State.OVERDUBBING:
            self._commit_overdub()
            self.state = State.PLAYING
        elif state is State.STOPPED:
            self._resume()

    def snapped_length(self, press_grid: int) -> int:
        """Loop length for a second press at ``press_grid`` (samples after the downbeat)."""
        snap = self.effective_snap
        if snap == "off":
            return min(press_grid, self.max_loop_samples)
        unit = self.bar_samples if snap == "bar" else self.beat_samples
        max_units = max(1, int((self.max_loop_samples - self._xfade) // unit))
        units = min(max_units, max(1, round(press_grid / unit)))
        return round(units * unit)

    def _choose_loop_length(self, press_grid: int) -> None:
        length = self.snapped_length(press_grid)
        if length < self._min_loop:
            self._reset()
            return
        recorded = max(0, min(press_grid - self.latency_samples, self.max_loop_samples))
        xf = self._xfade

        # Loop start fades in; audio already recorded past the end crossfades into it.
        head = min(recorded, xf)
        self.buffer[:head] *= self._fade_in[:head]
        if recorded > length:
            k = min(recorded - length, xf)
            self.buffer[:k] += self.buffer[length:length + k] * self._fade_out[:k]

        self.loop_beats = round(length / self.beat_samples) if self.effective_snap != "off" else 0
        self.loop_length = length
        self.mix = self.buffer[:length]
        self._capture_end = length + xf
        self.capturing = recorded < self._capture_end
        if self.grid >= length:
            self.state = State.PLAYING        # pressed late: play on, already in time

    def _on_stop_play(self) -> None:
        if self.state is State.IDLE and self.drums_on:
            self._on_drums(False)             # Stop while jamming stops the drums
            return
        if self.state is State.OVERDUBBING:
            self._commit_overdub()
            self.state = State.PLAYING
        if self.state is State.PLAYING:
            self.state = State.STOPPED
            self.capturing = False
        elif self.state is State.STOPPED:
            self._resume()

    def _resume(self) -> None:
        if self._mix_jobs:
            self._run_mix_jobs(budget=None)   # playback restarts from the top, not where they started
        top = self.loop_length                # top of the loop...
        if self._drums is not None:
            track = self._drums.track_for(self.loop_length)
            if track.loop_length == self.loop_length:
                top = len(track.audio)        # ...and of the drum cycle
            self._cuts = [top]
            self._fill_at = self._fill = None
            self._drums_stop_at = None
        self.grid = top
        self.state = State.PLAYING

    def _on_undo(self) -> None:
        if self.state is State.OVERDUBBING:
            # Undo during an overdub throws away the overdub in progress.
            self._update_mix(self.current, -1)
            self.current = None
            self.state = State.PLAYING
        elif self.state in (State.PLAYING, State.STOPPED) and self.layers:
            layer = self.layers.pop()
            self._update_mix(layer, -1)
            self.redo_layers.append(layer)

    def _on_redo(self) -> None:
        if self.state in (State.PLAYING, State.STOPPED) and self.redo_layers:
            layer = self.redo_layers.pop()
            self._update_mix(layer, +1)
            self.layers.append(layer)

    def _commit_overdub(self) -> None:
        """Keep the overdub. It is already in the mix; this only makes it an undo step."""
        layer, self.current = self.current, None
        if layer is None:
            return
        if self._overdub_peak < SILENT_LAYER_PEAK:
            self._update_mix(layer, -1)   # nothing was played: don't create an empty undo step
            return
        self.layers.append(layer)
        self.redo_layers.clear()

    @property
    def mix_pending(self) -> bool:
        """An undo/redo is still being applied to ``mix`` (a fraction of a second per minute of loop)."""
        return bool(self._mix_jobs)

    def settled_mix(self) -> np.ndarray:
        """A copy of ``mix`` with pending undo/redo already applied.

        Call it from another thread only while the audio thread isn't running
        (or nothing is pending): it reads the jobs the audio thread advances.
        """
        out = self.mix.copy()
        length = self.loop_length
        for layer, sign, start, done in list(self._mix_jobs):
            start = 0 if start is None else start
            for _, pos, n in ring_segments((start + done) % length, length - done, length):
                out[pos:pos + n] += sign * layer[pos:pos + n]
        return out

    def _update_mix(self, layer: np.ndarray, sign: int) -> None:
        """Add (+1) or subtract (-1) a layer, a slice per block (see "Storage" above)."""
        self._mix_jobs.append([layer, sign, None, 0])

    def _run_mix_jobs(self, budget: int | None) -> None:
        """The next ``budget`` samples (None: all) of pending layer changes, from the playhead on."""
        length = self.loop_length
        if budget is None:
            budget = length * len(self._mix_jobs)
        mix = self.mix
        while self._mix_jobs and budget:
            job = self._mix_jobs[0]
            layer, sign, start, done = job
            if start is None:
                playing = self.state in (State.PLAYING, State.OVERDUBBING)
                start = job[2] = self.grid % length if playing else 0
            for _, pos, n in ring_segments((start + done) % length, min(budget, length - done), length):
                if sign > 0:
                    mix[pos:pos + n] += layer[pos:pos + n]
                else:
                    mix[pos:pos + n] -= layer[pos:pos + n]
                done += n
                budget -= n
            job[3] = done
            if done >= length:
                self._mix_jobs.pop(0)

    def _reset(self) -> None:
        grid = 0
        if self._drums is not None:
            if self._drums_next is not None:
                self._drums, self._drums_next = self._drums_next, None
            if self.state is State.STOPPED:
                self.drums_on = False         # cleared while silent: stay silent
            elif self.drums_on and self.state is not State.IDLE:
                grid = self._jam_grid()       # keep the drums going, without a jump
            elif self.state is State.IDLE:
                grid = self.grid
            self._fill_at = self._fill = None
            self._cuts = []
            self._count_in_phase = 0
            self._drums_stop_at = None
        self.state = State.IDLE
        self.grid = grid
        self.loop_length = 0
        self.loop_beats = 0
        self.capturing = False
        self.mix = self.buffer[:0]
        self.current = None
        self.layers = []
        self.redo_layers = []
        self._mix_jobs = []
        self.input_clipped = False
        self.output_clipped = False


class AudioIO:
    """Runs an Engine on a real full-duplex sounddevice stream.

    Sets ``engine.latency_samples`` from the stream's reported input + output
    latency (plus a manual offset) every time the stream opens.

    Duplex streams through a sound-server plugin (the ALSA "pulse"/"default"
    devices) occasionally stall on startup at low latency. ``check_stalled``
    notices when the callback stops running and reopens the stream; the engine
    keeps its state, so the loop survives.
    """

    def __init__(
        self,
        engine: Engine,
        input_device: int,
        output_device: int,
        input_channels: int,
        output_channels: int,
        blocksize: int = 256,
        latency: str | float = "low",
        latency_offset_ms: float = 0.0,
    ) -> None:
        self.engine = engine
        self.latency_offset_ms = latency_offset_ms
        self._params = dict(
            device=(input_device, output_device),
            samplerate=engine.samplerate,
            blocksize=blocksize,
            dtype="float32",
            channels=(input_channels, output_channels),
            latency=latency,
            callback=engine.callback,
        )
        self.restarts = 0
        self._last_blocks = -1
        self.stream = self._open()
        self._update_engine_latency()

    def _open(self):
        import sounddevice as sd

        return sd.Stream(**self._params)

    def _update_engine_latency(self) -> None:
        in_lat, out_lat = self.latency_seconds
        seconds = in_lat + out_lat + self.latency_offset_ms / 1000.0
        self.engine.latency_samples = max(0, round(seconds * self.engine.samplerate))

    def set_latency_offset(self, offset_ms: float) -> None:
        """Adjust overdub timing by ear; affects overdubs recorded from now on."""
        self.latency_offset_ms = offset_ms
        self._update_engine_latency()

    @property
    def latency_seconds(self) -> tuple[float, float]:
        """(input, output) latency reported by PortAudio."""
        return tuple(self.stream.latency)

    def start(self) -> None:
        self.stream.start()

    def stop(self) -> None:
        self.stream.stop()
        self.stream.close()

    def check_stalled(self) -> bool:
        """Call about once a second. Reopens the stream if no audio arrived since the last call."""
        blocks = self.engine.blocks_processed
        stalled = blocks == self._last_blocks
        self._last_blocks = blocks
        if stalled:
            self.stream.abort()
            self.stream.close()
            if self.restarts >= FALLBACK_AFTER_RESTARTS and self._params["latency"] != "high":
                # Low latency keeps stalling on this device: trade latency for stability.
                self._params["latency"] = "high"
            self.stream = self._open()
            self._update_engine_latency()
            self.stream.start()
            self.restarts += 1
            self._last_blocks = -1
        return stalled

    def __enter__(self) -> "AudioIO":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()
