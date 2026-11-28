"""Count-in, clicks, beat snapping and latency alignment of the first loop."""

import numpy as np
import pytest

from looper.engine import Engine, State
from test_engine import BLOCK, SR, run_blocks

BPM = 120.0                 # at 8 kHz: beat = 4000 samples, bar = 16000
BEAT = 4000
BAR = 16000


def make(latency=0, **kwargs):
    kwargs.setdefault("samplerate", SR)
    kwargs.setdefault("max_loop_seconds", 20.0)
    kwargs.setdefault("bpm", BPM)
    kwargs.setdefault("click_while_recording", False)
    engine = Engine(**kwargs)
    engine.latency_samples = latency
    return engine


def feed(engine, n, events=None):
    """Advance ``n`` samples. ``events`` maps grid time -> input value at that time."""
    signal = np.zeros(n, dtype=np.float32)
    for grid_time, value in (events or {}).items():
        index = grid_time - engine.grid
        if 0 <= index < n:
            signal[index] = value
    return run_blocks(engine, signal)


def feed_until(engine, grid_time, events=None):
    return feed(engine, grid_time - engine.grid, events)


def start_recording(engine):
    engine.press()
    feed(engine, BLOCK)          # the press takes effect at the next block
    feed_until(engine, 0)
    assert engine.state is State.RECORDING


# ---- count-in ---------------------------------------------------------------

def test_count_in_lasts_one_bar_then_records():
    engine = make()
    engine.press()
    feed(engine, BLOCK)
    assert engine.state is State.COUNT_IN
    assert engine.count_in_beats_left == 4
    feed_until(engine, -BEAT + 10)
    assert engine.count_in_beats_left == 1
    feed_until(engine, 0)
    assert engine.state is State.RECORDING
    assert engine.grid == 0


def test_count_in_clicks_land_on_each_beat_with_accent_first():
    engine = make(click_volume=1.0)
    engine.press()
    out = feed(engine, BAR)                       # the whole count-in
    accent, tick = engine._accent, engine._tick
    n = len(accent)
    np.testing.assert_allclose(out[0:n], accent, atol=1e-6)
    for beat in (1, 2, 3):
        np.testing.assert_allclose(out[beat * BEAT:beat * BEAT + n], tick, atol=1e-6)
    assert not out[n:BEAT].any()                  # silence between clicks


def test_click_continues_on_downbeat_while_recording_when_enabled():
    engine = make(click_while_recording=True, click_volume=1.0)
    engine.press()
    feed_until(engine, 0)
    out = feed(engine, BEAT)
    np.testing.assert_allclose(out[:len(engine._accent)], engine._accent, atol=1e-6)


def test_no_count_in_records_immediately():
    engine = make(count_in_bars=0)
    engine.press()
    feed(engine, BLOCK)
    assert engine.state is State.RECORDING


def test_press_during_count_in_cancels():
    engine = make()
    engine.press()
    feed(engine, BEAT)
    engine.press()
    feed(engine, BLOCK)
    assert engine.state is State.IDLE


# ---- recording is aligned to the beat grid ----------------------------------------

def test_first_take_is_aligned_by_latency():
    engine = make(latency=300)
    start_recording(engine)
    # Played on beat 2 as heard: reaches the engine `latency` samples after grid 4000.
    feed(engine, BAR, events={BEAT + 300: 0.5})
    assert engine.buffer[BEAT] == np.float32(0.5)


# ---- snapping -----------------------------------------------------------------

@pytest.mark.parametrize(
    "press_at, expected_bars",
    [(int(1.8 * BAR), 2), (int(2.3 * BAR), 2), (int(2.6 * BAR), 3), (int(0.2 * BAR), 1)],
)
def test_loop_length_snaps_to_nearest_bar(press_at, expected_bars):
    assert make().snapped_length(press_at) == expected_bars * BAR


def test_beat_and_off_snap_modes():
    assert make(snap="beat").snapped_length(int(5.4 * BEAT)) == 5 * BEAT
    assert make(snap="off").snapped_length(12345) == 12345


def test_early_press_keeps_recording_until_the_bar_line():
    engine = make()
    start_recording(engine)
    feed_until(engine, int(1.75 * BAR))
    engine.press()
    feed(engine, BLOCK)
    assert engine.loop_length == 2 * BAR
    assert engine.state is State.RECORDING
    assert engine.closing_in_samples > 0

    # Still recorded after the press, right up to the end of the loop.
    feed_until(engine, 2 * BAR - 100, events={2 * BAR - 500: 0.4})
    assert engine.buffer[2 * BAR - 500] == np.float32(0.4)
    feed_until(engine, 2 * BAR)
    assert engine.state is State.PLAYING


def test_playback_starts_exactly_on_the_bar_line():
    engine = make()
    start_recording(engine)
    feed(engine, 1000, events={500: 0.3})          # a note at loop index 500
    engine.press()                                  # pressed far too early: 1 bar loop
    out = feed_until(engine, BAR + 1000)
    played = out[BAR - 1000:]                       # output from grid BAR onwards
    assert played[500] == np.float32(0.3)
    assert not out[:BAR - 1000].any()               # nothing played before the bar line


def test_late_press_plays_on_in_time():
    engine = make()
    start_recording(engine)
    feed(engine, 2 * BAR, events={700: 0.25})
    feed_until(engine, int(2.2 * BAR))
    engine.press()
    out = feed(engine, 2 * BAR)                     # carry on through the next loop start
    assert engine.loop_length == 2 * BAR
    assert engine.state is State.PLAYING
    # Grid keeps running, so loop index 700 plays at grid 4*BAR + 700.
    offset = 4 * BAR + 700 - int(2.2 * BAR)
    assert out[offset] == np.float32(0.25)


def test_audio_just_past_the_end_crossfades_into_the_start():
    engine = make()
    xf = engine._xfade
    start_recording(engine)
    tail = {BAR + i: 0.2 for i in range(xf + 50)}   # constant signal past the bar line
    feed_until(engine, int(1.3 * BAR), events=tail)
    engine.press()                                  # late press: 1 bar
    feed(engine, BLOCK)
    head = engine.mix[:xf + 50]
    # Start fades in (silent input there) + the tail fades out: tail * fade_out.
    np.testing.assert_allclose(head[:xf], 0.2 * engine._fade_out, atol=1e-6)
    assert not head[xf:].any()                      # beyond the crossfade: dropped


def test_crossfade_tail_is_captured_after_an_early_press_too():
    engine = make()
    xf = engine._xfade
    start_recording(engine)
    feed_until(engine, int(0.9 * BAR))
    engine.press()
    tail = {BAR + i: 0.2 for i in range(xf)}
    feed_until(engine, BAR + 2 * xf, events=tail)
    np.testing.assert_allclose(engine.mix[:xf], 0.2 * engine._fade_out, atol=1e-6)
    assert not engine.capturing


def test_end_of_loop_is_captured_during_the_latency_window():
    engine = make(latency=300)
    start_recording(engine)
    feed_until(engine, int(0.9 * BAR))
    engine.press()
    # Played just before the bar line as heard; arrives after playback has started.
    feed_until(engine, BAR + 1000, events={BAR - 50 + 300: 0.6})
    assert engine.state is State.PLAYING
    assert engine.mix[BAR - 50] == np.float32(0.6)


# ---- the metronome stays locked to the loop ---------------------------------------

def test_playback_clicks_never_drift_from_the_loop():
    engine = make(bpm=97.0, click_while_playing=True, click_volume=1.0)  # beat = 4948.45 samples
    start_recording(engine)
    feed_until(engine, int(1.9 * engine.bar_samples))
    engine.press()
    feed(engine, BLOCK)
    feed_until(engine, engine.loop_length)
    length = engine.loop_length
    assert length == round(2 * engine.bar_samples)
    out = feed(engine, 6 * length)                  # six passes of silence + clicks
    passes = out.reshape(6, length)
    for p in passes[1:]:
        np.testing.assert_array_equal(p, passes[0])
    onsets = [round(k * engine.beat_samples) for k in range(8)]
    for t in onsets:
        assert passes[0][t + 5] != 0                # a click starts at every beat


def test_no_playback_clicks_when_unsnapped():
    engine = make(snap="off", click_while_playing=True)
    start_recording(engine)
    feed_until(engine, 12345)
    engine.press()
    out = feed(engine, 3 * 12345)
    assert not out.any()


# ---- tempo ----------------------------------------------------------------------------

def test_tempo_changes_only_while_idle():
    engine = make()
    engine.set_tempo(90, 3)
    feed(engine, BLOCK)
    assert (engine.bpm, engine.beats_per_bar) == (90.0, 3)
    engine.press()
    feed(engine, BLOCK)
    engine.set_tempo(150)
    feed(engine, BLOCK)
    assert engine.bpm == 90.0


def test_resume_after_stop_starts_at_the_top():
    engine = make()
    start_recording(engine)
    feed(engine, 1000, events={10 + 0: 0.0})
    feed_until(engine, int(0.9 * BAR))
    engine.press()
    feed_until(engine, int(1.5 * BAR))
    engine.stop_play()
    feed(engine, BLOCK)
    engine.stop_play()
    feed(engine, BLOCK)
    assert engine.state is State.PLAYING
    assert engine.position == BLOCK
