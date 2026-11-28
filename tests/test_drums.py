"""Drum track: rendering, and playback locked to the loop's timeline.

Most tests use an "impulse kit" (every instrument is a single sample of 1.0), so
each hit shows up as one sample whose value is its velocity.
"""

import time

import numpy as np
import pytest

from looper.drums import presets, render
from looper.drums.kit import INSTRUMENTS, make_kit
from looper.drums.pattern import fit_to_meter, make_pattern
from looper.drums.render import build_drumset, render_groove, render_locked
from looper.engine import Engine, State

SR = 8000
BEAT = 4000                 # 120 BPM at 8 kHz
BAR = 16000
IMPULSES = {name: np.ones(1, dtype=np.float32) for name in INSTRUMENTS}

# Two bars, a hit on every beat; bar 1 starts loud (1.0), bar 2 soft (0.45).
TWO_BARS = make_pattern("test2", "Test", {"kick": "X...x...x...x... | o...x...x...x..."},
                        {"snare": "X.X.X.X.X.X.X.X."})
EIGHTHS = make_pattern("test8", "Eighths", {"hat": "o.o.o.o.o.o.o.o."})


def make(bpm=120.0, **kwargs):
    kwargs.setdefault("count_in_bars", 1)
    kwargs.setdefault("click_while_recording", False)
    engine = Engine(samplerate=SR, max_loop_seconds=30.0, bpm=bpm, drum_volume_db=0.0, **kwargs)
    engine._drum_fade_out = engine._drum_fade_in = 1     # no fades: hits stay exact samples
    return engine


def drums_for(engine, pattern=TWO_BARS):
    return build_drumset(pattern, SR, engine.bpm, engine.beats_per_bar,
                         engine.loop_length, engine.loop_beats or None, kit=IMPULSES)


class Runner:
    """Feeds silence (or input impulses) and collects output hits by grid time."""

    def __init__(self, engine, block=64):
        self.engine, self.block = engine, block
        self.clock = 0                              # samples since the runner started
        self.hits: list[tuple[int, float]] = []    # (grid time, value)
        self.heard: list[int] = []                  # clock time of every hit

    def run(self, n, inputs=None):
        e = self.engine
        done = 0
        while done < n:
            m = min(self.block, n - done)
            indata = np.zeros((m, 1), dtype=np.float32)
            for t, v in (inputs or {}).items():
                if e.grid <= t < e.grid + m:
                    indata[t - e.grid, 0] = v
            outdata = np.zeros((m, 1), dtype=np.float32)
            e._apply_commands()                 # so the grid below is the block's real start
            g0 = e.grid
            e.process(indata, outdata)
            out = outdata[:, 0]
            for i in np.flatnonzero(np.abs(out) > 1e-4):
                self.hits.append((g0 + int(i), round(float(out[i]), 3)))
                self.heard.append(self.clock + int(i))
            self.clock += m
            done += m
        return self

    def until(self, grid_time):
        return self.run(grid_time - self.engine.grid)

    def times(self, lo=-10**12, hi=10**12):
        return [t for t, _ in self.hits if lo <= t < hi]

    def value_at(self, t):
        return dict(self.hits).get(t, 0.0)


def start_jam(engine, pattern=TWO_BARS):
    engine.set_drums(drums_for(engine, pattern), "now")
    engine.set_drums_on(True)
    return Runner(engine)


# ---- patterns and rendering --------------------------------------------------------

def test_every_preset_parses_and_fits_every_meter():
    assert len(presets.PRESETS) >= 12
    for p in presets.PRESETS:
        assert p.fill, p.key
        for bpb in (2, 3, 4, 5, 6, 7):
            fitted = fit_to_meter(p, bpb)
            assert all(len(v) == fitted.bars * fitted.steps_per_bar for v in fitted.rows.values())
            assert all(len(v) == fitted.steps_per_bar for v in fitted.fill.values())


def test_bad_pattern_strings_are_rejected():
    with pytest.raises(ValueError):
        make_pattern("bad", "Bad", {"kick": "x..q"})
    with pytest.raises(ValueError):
        make_pattern("bad", "Bad", {"kick": "x.."})                   # not a whole bar
    with pytest.raises(ValueError):
        make_pattern("bad", "Bad", {"cowbel": "x..............."})


def test_groove_hits_land_on_the_beat_grid():
    track = render_groove(TWO_BARS, IMPULSES, SR, 120.0)
    assert len(track.audio) == 2 * BAR
    assert list(np.flatnonzero(track.audio)) == [k * BEAT for k in range(8)]
    assert track.audio[0] == 1.0 and track.audio[BAR] == pytest.approx(0.45)


def test_groove_at_an_uneven_tempo_rounds_each_hit_not_the_beat():
    track = render_groove(TWO_BARS, IMPULSES, SR, 97.0)
    n = round(8 * SR * 60 / 97.0)                    # the cycle is a whole number of samples...
    assert len(track.audio) == n
    assert list(np.flatnonzero(track.audio)) == [round(k * n / 8) for k in range(8)]   # ...hits are spread over it


def test_swing_delays_the_offbeats():
    swung = make_pattern("s", "S", {"hat": "x.x.x.x.x.x.x.x."}, swing=0.5)   # 8ths on a 16th grid
    plain = make_pattern("p", "P", {"hat": "xxxxxxxxxxxxxxxx"})
    assert swung.step_beat(2) == 0.5                 # even steps stay put
    assert plain.step_beat(1) == 0.25
    swung16 = make_pattern("s", "S", {"hat": "xxxxxxxxxxxxxxxx"}, swing=0.5)
    assert swung16.step_beat(1) == pytest.approx(0.25 + 0.125)


def test_locked_track_covers_whole_loops_and_whole_grooves():
    # 3-bar loop with a 2-bar groove: 6 bars, so it lines up on every pass.
    track = render_locked(TWO_BARS, IMPULSES, SR, 3 * BAR, 12)
    assert len(track.audio) == 6 * BAR and track.beats == 24
    assert [round(float(track.audio[b * BAR]), 2) for b in range(6)] == [1.0, 0.45] * 3


def test_locked_track_restarts_the_groove_each_loop_when_too_long(monkeypatch):
    monkeypatch.setattr(render, "MAX_LOCKED_SECONDS", 1.0)
    track = render_locked(TWO_BARS, IMPULSES, SR, 3 * BAR, 12)
    assert len(track.audio) == 3 * BAR
    assert [round(float(track.audio[b * BAR]), 2) for b in range(3)] == [1.0, 0.45, 1.0]
    assert track.to_next_bar(2 * BAR + 5) == BAR - 5


def test_next_bar_line():
    track = render_groove(TWO_BARS, IMPULSES, SR, 120.0)
    assert track.to_next_bar(0) == 0
    assert track.to_next_bar(1) == BAR - 1
    assert track.to_next_bar(BAR + 100) == BAR - 100
    assert track.to_next_bar(2 * BAR - 1) == 1


def test_meter_fit_keeps_the_groove_and_ends_with_the_fill():
    three = fit_to_meter(TWO_BARS, 3)
    assert three.rows["kick"][:12] == (1.0, 0, 0, 0, .75, 0, 0, 0, .75, 0, 0, 0)
    waltz = fit_to_meter(presets.get("waltz"), 4)
    assert waltz.steps_per_bar == 16
    five = fit_to_meter(TWO_BARS, 5)
    assert len(five.fill["snare"]) == 20


def test_fill_rendering_adds_a_crash_on_the_next_downbeat():
    ds = build_drumset(TWO_BARS, SR, 120.0, 4, kit=IMPULSES)
    assert ds.fill_bar == BAR
    assert list(np.flatnonzero(ds.fill)) == [k * BEAT // 2 for k in range(8)] + [BAR]
    assert ds.fill[BAR] == pytest.approx(render.FILL_CRASH_VELOCITY)


def test_real_kit_renders_fast_enough():
    make_kit(48000)                                  # built once, then cached
    t = time.perf_counter()
    ds = build_drumset(presets.get("bossa"), 48000, 87.0, 4, loop_length=round(7 * 4 * 48000 * 60 / 87),
                       loop_beats=28)
    assert time.perf_counter() - t < 0.5
    assert np.max(np.abs(ds.locked.audio)) < 2.0


# ---- engine: jamming before recording ---------------------------------------------------

def test_drums_play_while_ready_and_the_clock_runs():
    engine = make()
    r = start_jam(engine).run(2 * BAR)
    assert engine.state is State.IDLE
    assert r.times() == [k * BEAT for k in range(8)]
    assert engine.drums_playing


def test_space_while_jamming_records_from_the_next_bar_line():
    engine = make()
    r = start_jam(engine).run(4800)
    engine.press()
    r.run(64)
    assert engine.state is State.COUNT_IN
    assert engine.grid == 4864 - BAR                 # downbeat at jam time 16000
    assert engine.count_in_length == BAR - 4800
    r.run(BAR - 4864)
    assert engine.state is State.RECORDING and engine.grid == 0
    r.run(2 * BAR)
    # The beat never stops or doubles up across the press...
    assert r.heard == [k * BEAT for k in range(12)]
    # ...and the groove restarts from its top (loud bar) on the recording downbeat.
    assert [v for _, v in r.hits[4:]][::4] == [1.0, 0.45]


def test_drums_replace_the_count_in_click():
    engine = make(click_while_recording=True)
    r = start_jam(engine).run(4800)
    engine.press()
    r.run(BAR)
    assert all(t % BEAT == 0 for t in r.times())     # impulses only: no 25 ms click tones


def test_cancelling_the_count_in_keeps_the_jam_going():
    engine = make()
    r = start_jam(engine).run(4800)
    engine.press()
    r.run(4800)                                      # jam time 9600 = grid -6400
    engine.press()                                   # cancel
    r.run(64)
    assert engine.state is State.IDLE
    r.run(BAR)
    assert set(np.diff(r.heard)) == {BEAT}


def test_drums_force_snapping_to_the_bar():
    engine = make(snap="off")
    assert engine.snapped_length(int(1.2 * BAR)) == int(1.2 * BAR)
    engine.set_drums_on(True)
    engine._apply_commands()
    assert engine.effective_snap == "bar"
    assert engine.snapped_length(int(1.2 * BAR)) == BAR


# ---- engine: locked to the loop -------------------------------------------------------

def record_loop(engine, bars, runner, press_at=None):
    """From a jam: record ``bars`` bars, press Space a little early, play on."""
    engine.press()
    runner.run(64)
    runner.until(0)
    runner.until(press_at if press_at is not None else bars * round(engine.bar_samples) - 300)
    engine.press()
    runner.run(64)
    assert engine.loop_length
    runner.until(engine.loop_length + 64)
    assert engine.state is State.PLAYING


def test_drums_stay_locked_to_the_loop_for_1000_passes():
    engine = make(bpm=97.0)                          # a beat is 4948.45 samples
    r = start_jam(engine)
    r.run(3000)
    record_loop(engine, 3, r)
    L = engine.loop_length
    assert engine.loop_beats == 12
    engine.set_drums(drums_for(engine), "now")       # what the window does once the loop closes
    r.block = 8192
    r.hits = []
    start = engine.grid
    r.run(1000 * L)
    cycle = 2 * L                                    # 3-bar loop x 2-bar groove
    expected = sorted(np.flatnonzero(engine.drum_set.locked.audio))
    assert len(expected) == 24
    by_pass = {}
    for t, _ in r.hits:
        by_pass.setdefault(t // cycle, []).append(t % cycle)
    full = [p for p in by_pass if start // cycle < p < (start + 1000 * L) // cycle]
    assert len(full) >= 498
    assert all(by_pass[p] == expected for p in full)
    # ...and every bar line sits where the loop's bar is, within a sample.
    bar = L / 3
    assert all(abs(expected[4 * b] - b * bar) <= 1 for b in range(6))


def test_locking_mid_loop_is_seamless():
    engine = make()
    r = start_jam(engine)
    r.run(3000)
    record_loop(engine, 3, r)
    r.run(BAR + 123)
    engine.set_drums(drums_for(engine), "now")
    r.run(4 * BAR)
    assert set(np.diff(r.heard)) == {BEAT}


def test_undo_never_touches_the_drums():
    engine = make()
    r = start_jam(engine)
    r.run(3000)
    record_loop(engine, 1, r)
    ds = drums_for(engine)
    engine.set_drums(ds, "now")
    engine.press()                                   # overdub
    r.run(BAR, inputs={engine.grid + 100: 0.3})
    engine.press()
    r.run(64)
    assert engine.layer_count == 1
    engine.undo()
    r.run(64)
    assert engine.layer_count == 0 and engine.drum_set is ds
    r.hits = []
    r.run(2 * BAR)
    assert len(r.times()) == 8


def test_drum_volume_and_switching_off():
    engine = make()
    engine.drum_volume_db = -6.0
    r = start_jam(engine).run(BEAT + 1)
    assert r.value_at(0) == pytest.approx(0.501, abs=0.002)
    engine.set_drums_on(False)
    r.run(64)
    r.hits = []
    r.run(2 * BAR)
    assert r.hits == [] and not engine.drums_playing
    engine.set_drums_on(True)                        # while READY: starts from the top again
    r.run(64)
    assert engine.grid == 64 and r.hits == [(0, 0.501)]


def test_fill_plays_in_the_next_bar_then_the_groove_returns():
    engine = make()
    engine.drum_volume_db = -6.0                     # room for groove + crash below the limiter
    r = start_jam(engine).run(BAR // 2)
    engine.fill()
    r.run(64)
    assert engine.fill_pending
    r.until(3 * BAR)
    assert r.times(0, BAR) == [0, BEAT, 2 * BEAT, 3 * BEAT]
    assert r.times(BAR, 2 * BAR) == [BAR + k * BEAT // 2 for k in range(8)]   # the fill: 8ths
    assert r.value_at(2 * BAR) == pytest.approx((1.0 + 0.9) * 0.501, abs=0.003)  # groove + crash
    assert r.times(2 * BAR + 1, 3 * BAR) == [2 * BAR + k * BEAT for k in (1, 2, 3)]
    assert not engine.fill_pending


def test_groove_change_waits_for_the_bar_line():
    engine = make()
    r = start_jam(engine).run(BAR // 2)
    engine.set_drums(drums_for(engine, EIGHTHS), "bar")
    r.run(64)
    assert engine.drum_set.pattern.key == "test8"
    r.until(2 * BAR)
    assert r.times(0, BAR) == [0, BEAT, 2 * BEAT, 3 * BEAT]
    assert r.times(BAR, 2 * BAR) == [BAR + k * BEAT // 2 for k in range(8)]


def test_clear_keeps_the_drums_going_without_a_jump():
    engine = make()
    r = start_jam(engine)
    r.run(3000)
    record_loop(engine, 3, r)
    engine.set_drums(drums_for(engine), "now")
    r.run(BAR + 500)
    engine.clear()
    r.run(64)
    assert engine.state is State.IDLE and engine.loop_length == 0
    r.run(2 * BAR)
    assert set(np.diff(r.heard)) == {BEAT}            # not a beat lost or added
    # Space now records from the next bar line of the groove that kept going.
    engine.press()
    r.run(64)
    assert engine.state is State.COUNT_IN


def test_stop_silences_the_drums_and_play_starts_them_from_the_top():
    engine = make()
    r = start_jam(engine)
    r.run(3000)
    record_loop(engine, 3, r)
    engine.set_drums(drums_for(engine), "now")
    r.run(BAR)
    engine.stop_play()
    r.run(64)
    r.hits = []
    r.run(BAR)
    assert r.hits == [] and engine.state is State.STOPPED
    engine.stop_play()
    r.run(64)
    top = 6 * BAR                                    # one whole drum cycle (2 loops)
    assert r.hits[0] == (top, 1.0)


def test_metronome_is_silent_while_the_drums_play():
    engine = make(click_while_playing=True)
    r = start_jam(engine)
    r.run(3000)
    record_loop(engine, 1, r)
    r.hits = []
    r.run(BAR)
    assert all(t % BEAT == 0 for t in r.times())


def test_no_drums_without_a_drum_set():
    engine = make()
    engine.set_drums_on(True)
    r = Runner(engine).run(BAR)
    assert r.hits == [] and engine.grid == 0 and not engine.drums_playing
