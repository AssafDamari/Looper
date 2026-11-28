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
``buffer[:L]`` holding the base loop plus all active overdub layers. Overdubs
are summed into ``current`` and added to ``mix`` on commit; undo subtracts.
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
        self._limiter_gain = 1.0
        self._apply_tempo(bpm, beats_per_bar)

        self.buffer = np.zeros(int(samplerate * max_loop_seconds), dtype=np.float32)
        self.mix = self.buffer[:0]
        self.current: np.ndarray | None = None   # overdub being recorded
        self.layers: list[np.ndarray] = []       # committed overdubs, oldest first
        self.redo_layers: list[np.ndarray] = []  # undone overdubs, most recent last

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
        self.capturing = False      # first take still being written
        self._capture_end = 0       # ...up to this loop index (L + crossfade) once L is known
        self.input_peak = 0.0       # max |input| since the UI last called take_input_peak()
        self.input_clipped = False
        self.output_clipped = False
        self.status_errors = 0      # xruns and other PortAudio status flags
        self.blocks_processed = 0   # lets the UI detect a stalled stream
        # Set (while idle) to a calibrate.Calibrator to run a latency measurement
        # instead of looping. The UI clears it when the Calibrator is done.
        self.calibrator = None

    # ---- tempo -----------------------------------------------------------

    @property
    def loop_volume_db(self) -> float:
        return self._loop_volume_db

    @loop_volume_db.setter
    def loop_volume_db(self, db: float) -> None:
        lo, hi = LOOP_VOLUME_RANGE_DB
        self._loop_volume_db = float(min(hi, max(lo, db)))
        self.loop_gain = db_to_gain(self._loop_volume_db)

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

        guitar = indata[:, self.input_channel]
        peak = float(np.max(np.abs(guitar))) if frames else 0.0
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
            self.grid = g0 + frames
            if self.state is State.COUNT_IN and self.grid >= 0:
                self.state = State.RECORDING
            if self.state is State.RECORDING and length and self.grid >= length:
                self.state = State.PLAYING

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
            current = self.current
            # Hear earlier passes of this overdub...
            for off, pos, n in ring_segments(start, frames, length):
                out[offset + off:offset + off + n] += current[pos:pos + n]
            # ...and record this pass where it lines up with what was heard.
            write_start = (g_start - self.latency_samples) % length
            for off, pos, n in ring_segments(write_start, frames, length):
                current[pos:pos + n] += guitar[offset + off:offset + off + n]

        if self.loop_gain != 1.0:
            out[offset:] *= self.loop_gain

    def _clicks_on(self) -> bool:
        if self.state is State.COUNT_IN:
            return True
        if self.state is State.RECORDING:
            return self.click_while_recording
        # During playback the click only makes sense if the loop is on the grid.
        return self.click_while_playing and self.snap != "off"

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

    def _on_press(self) -> None:
        state = self.state
        if state is State.IDLE and self.calibrator is not None:
            return                            # busy measuring latency
        if state is State.IDLE:
            count_in = round(self.count_in_bars * self.bar_samples)
            self.grid = -count_in
            self.capturing = True
            self.state = State.COUNT_IN if count_in else State.RECORDING
        elif state is State.COUNT_IN:
            self._reset()                     # press during count-in cancels
        elif state is State.RECORDING:
            if not self.loop_length:          # (a second press while closing is ignored)
                self._choose_loop_length(self.grid)
        elif state is State.PLAYING:
            self.current = np.zeros(self.loop_length, dtype=np.float32)
            self.state = State.OVERDUBBING
        elif state is State.OVERDUBBING:
            self._commit_overdub()
            self.state = State.PLAYING
        elif state is State.STOPPED:
            self._resume()

    def snapped_length(self, press_grid: int) -> int:
        """Loop length for a second press at ``press_grid`` (samples after the downbeat)."""
        if self.snap == "off":
            return min(press_grid, self.max_loop_samples)
        unit = self.bar_samples if self.snap == "bar" else self.beat_samples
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

        self.loop_length = length
        self.mix = self.buffer[:length]
        self._capture_end = length + xf
        self.capturing = recorded < self._capture_end
        if self.grid >= length:
            self.state = State.PLAYING        # pressed late: play on, already in time

    def _on_stop_play(self) -> None:
        if self.state is State.OVERDUBBING:
            self._commit_overdub()
            self.state = State.PLAYING
        if self.state is State.PLAYING:
            self.state = State.STOPPED
            self.capturing = False
        elif self.state is State.STOPPED:
            self._resume()

    def _resume(self) -> None:
        self.grid = self.loop_length          # top of the loop
        self.state = State.PLAYING

    def _on_undo(self) -> None:
        if self.state is State.OVERDUBBING:
            # Undo during an overdub throws away the overdub in progress.
            self.current = None
            self.state = State.PLAYING
        elif self.state in (State.PLAYING, State.STOPPED) and self.layers:
            layer = self.layers.pop()
            self.mix -= layer
            self.redo_layers.append(layer)

    def _on_redo(self) -> None:
        if self.state in (State.PLAYING, State.STOPPED) and self.redo_layers:
            layer = self.redo_layers.pop()
            self.mix += layer
            self.layers.append(layer)

    def _commit_overdub(self) -> None:
        layer, self.current = self.current, None
        if layer is None or float(np.max(np.abs(layer))) < SILENT_LAYER_PEAK:
            return   # nothing was played: don't create an empty undo step
        self.mix += layer
        self.layers.append(layer)
        self.redo_layers.clear()

    def _reset(self) -> None:
        self.state = State.IDLE
        self.grid = 0
        self.loop_length = 0
        self.capturing = False
        self.mix = self.buffer[:0]
        self.current = None
        self.layers = []
        self.redo_layers = []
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
