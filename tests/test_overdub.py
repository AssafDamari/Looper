import numpy as np
import pytest

from looper import engine as engine_module
from looper.engine import State
from test_engine import BLOCK, make_engine, ramp, run_blocks

LOOP = BLOCK * 32   # 2048 samples


def silence(n):
    return np.zeros(n, dtype=np.float32)


def engine_with_loop(latency=0):
    """An engine playing a base loop, positioned at the top of the loop."""
    engine = make_engine()
    engine.latency_samples = latency
    engine.press()
    run_blocks(engine, ramp(LOOP))
    engine.press()
    # The closing block plays the first BLOCK samples; finish the pass.
    run_blocks(engine, silence(LOOP))
    assert engine.state is State.PLAYING and engine.position == 0
    return engine


def pulse_at(index, n=LOOP, value=0.5):
    signal = silence(n)
    signal[index] = value
    return signal


def test_press_while_playing_starts_overdub_and_press_again_commits():
    engine = engine_with_loop()
    base = engine.mix.copy()
    engine.press()
    run_blocks(engine, silence(BLOCK))
    assert engine.state is State.OVERDUBBING

    run_blocks(engine, pulse_at(500 - BLOCK, LOOP - BLOCK))  # rest of this pass
    engine.press()
    run_blocks(engine, silence(BLOCK))
    assert engine.state is State.PLAYING
    assert engine.layer_count == 1
    expected = base.copy()
    expected[500] += 0.5
    np.testing.assert_allclose(engine.mix, expected, atol=1e-6)


def test_overdub_is_heard_on_the_next_pass():
    engine = engine_with_loop()
    base = engine.mix.copy()
    engine.press()
    run_blocks(engine, pulse_at(700, value=0.2))   # one full pass while overdubbing
    out = run_blocks(engine, silence(LOOP))        # second pass, still overdubbing
    expected = base.copy()
    expected[700] += 0.2                           # 0.7 + 0.2: stays under the clip limit
    np.testing.assert_allclose(out, expected, atol=1e-6)


def test_overdub_passes_sum_into_one_layer():
    engine = engine_with_loop()
    base = engine.mix.copy()
    engine.press()
    run_blocks(engine, pulse_at(300, value=0.25))
    run_blocks(engine, pulse_at(300, value=0.25))
    engine.press()
    run_blocks(engine, silence(BLOCK))
    assert engine.layer_count == 1
    assert engine.mix[300] - base[300] == np.float32(0.5)


def test_latency_compensation_moves_overdub_earlier():
    engine = engine_with_loop(latency=100)
    base = engine.mix.copy()
    engine.press()
    run_blocks(engine, pulse_at(1000))
    engine.press()
    run_blocks(engine, silence(BLOCK))
    diff = engine.mix - base
    assert np.argmax(np.abs(diff)) == 900


def test_latency_compensation_wraps_around_loop_start():
    engine = engine_with_loop(latency=100)
    base = engine.mix.copy()
    engine.press()
    run_blocks(engine, pulse_at(30))
    engine.press()
    run_blocks(engine, silence(BLOCK))
    assert np.argmax(np.abs(engine.mix - base)) == LOOP - 70


def add_layer(engine, index, value=0.5):
    engine.press()
    run_blocks(engine, pulse_at(index, value=value))
    engine.press()
    run_blocks(engine, silence(LOOP))   # commit and return to the top


def test_undo_and_redo_layers():
    engine = engine_with_loop()
    base = engine.mix.copy()
    add_layer(engine, 100)
    after_one = engine.mix.copy()
    add_layer(engine, 200)
    assert engine.layer_count == 2

    engine.undo()
    run_blocks(engine, silence(BLOCK))
    np.testing.assert_allclose(engine.mix, after_one, atol=1e-6)
    assert (engine.layer_count, engine.redo_count) == (1, 1)

    engine.undo()
    run_blocks(engine, silence(BLOCK))
    np.testing.assert_allclose(engine.mix, base, atol=1e-6)

    engine.undo()   # nothing left to undo: the base loop stays
    run_blocks(engine, silence(BLOCK))
    np.testing.assert_allclose(engine.mix, base, atol=1e-6)
    assert engine.loop_length == LOOP

    engine.redo()
    run_blocks(engine, silence(BLOCK))
    np.testing.assert_allclose(engine.mix, after_one, atol=1e-6)
    assert (engine.layer_count, engine.redo_count) == (1, 1)


def test_new_overdub_clears_redo():
    engine = engine_with_loop()
    add_layer(engine, 100)
    engine.undo()
    run_blocks(engine, silence(BLOCK))
    assert engine.redo_count == 1
    add_layer(engine, 200)
    assert engine.redo_count == 0
    assert engine.layer_count == 1


def test_undo_during_overdub_discards_it():
    engine = engine_with_loop()
    base = engine.mix.copy()
    engine.press()
    run_blocks(engine, pulse_at(400))
    engine.undo()
    run_blocks(engine, silence(BLOCK))
    assert engine.state is State.PLAYING
    assert engine.layer_count == 0
    np.testing.assert_allclose(engine.mix, base, atol=1e-6)   # added while recording, then taken out


def test_silent_overdub_is_not_a_layer():
    engine = engine_with_loop()
    base = engine.mix.copy()
    engine.press()
    hum = np.full(LOOP, 0.001, dtype=np.float32)    # interface noise, under SILENT_LAYER_PEAK
    run_blocks(engine, hum)
    engine.press()
    run_blocks(engine, silence(BLOCK))
    assert engine.layer_count == 0
    assert not engine.mix_pending
    np.testing.assert_allclose(engine.mix, base, atol=1e-6)


def test_keeping_an_overdub_leaves_no_work_for_the_audio_thread():
    engine = engine_with_loop()
    engine.press()
    run_blocks(engine, pulse_at(400))
    engine.press()
    run_blocks(engine, silence(BLOCK))
    assert engine.layer_count == 1
    assert not engine.mix_pending         # the overdub went into the mix while it was recorded


def test_undo_is_spread_over_blocks_starting_at_the_playhead(monkeypatch):
    monkeypatch.setattr(engine_module, "MIX_UPDATE_SAMPLES", 512)   # a quarter of the loop per block
    engine = engine_with_loop()
    base = engine.mix.copy()
    layer = silence(LOOP)
    layer[100] = layer[1500] = 0.3
    engine.press()
    run_blocks(engine, layer)
    engine.press()
    run_blocks(engine, silence(LOOP))     # kept; back at the top of the loop
    assert engine.layer_count == 1 and engine.position == 0

    engine.undo()
    first = run_blocks(engine, silence(BLOCK))
    assert engine.mix_pending
    assert engine.mix[100] == pytest.approx(base[100])          # near the playhead: already out
    assert engine.mix[1500] == pytest.approx(base[1500] + 0.3)  # further on: not yet
    rest = run_blocks(engine, silence(LOOP - BLOCK))
    assert not engine.mix_pending
    # What you hear never has the undone layer in it: the update stays ahead of the playhead.
    np.testing.assert_allclose(np.concatenate([first, rest]), base, atol=1e-6)
    np.testing.assert_allclose(engine.mix, base, atol=1e-6)

    engine.redo()
    run_blocks(engine, silence(LOOP))
    np.testing.assert_allclose(engine.mix[[100, 1500]], base[[100, 1500]] + 0.3, atol=1e-6)


def test_clear_drops_pending_layer_changes(monkeypatch):
    monkeypatch.setattr(engine_module, "MIX_UPDATE_SAMPLES", 64)
    engine = engine_with_loop()
    add_layer(engine, 100)
    engine.undo()
    run_blocks(engine, silence(BLOCK))
    assert engine.mix_pending
    engine.clear()
    run_blocks(engine, silence(BLOCK))
    assert engine.state is State.IDLE and not engine.mix_pending


def test_stop_during_overdub_commits_and_stops():
    engine = engine_with_loop()
    engine.press()
    run_blocks(engine, pulse_at(400))
    engine.stop_play()
    out = run_blocks(engine, silence(BLOCK * 4))
    assert engine.state is State.STOPPED
    assert engine.layer_count == 1
    assert not out.any()


def test_space_while_stopped_resumes():
    engine = engine_with_loop()
    engine.stop_play()
    run_blocks(engine, silence(BLOCK))
    engine.press()
    run_blocks(engine, silence(BLOCK))
    assert engine.state is State.PLAYING


def test_output_clipping_is_limited_and_flagged():
    engine = engine_with_loop()
    add_layer(engine, 100, value=0.9)
    add_layer(engine, 100, value=0.9)
    out = run_blocks(engine, silence(LOOP))
    assert engine.output_clipped
    assert np.max(np.abs(out)) <= 1.0


def test_clear_drops_layers():
    engine = engine_with_loop()
    add_layer(engine, 100)
    engine.clear()
    run_blocks(engine, silence(BLOCK))
    assert engine.state is State.IDLE
    assert engine.layer_count == 0 and engine.redo_count == 0


def test_undo_then_stop_and_play_never_plays_the_undone_layer(monkeypatch):
    """Play restarts from the top, which a slice-by-slice undo started mid-loop reaches last."""
    monkeypatch.setattr(engine_module, "MIX_UPDATE_SAMPLES", 256)
    engine = engine_with_loop()
    base = engine.mix.copy()
    add_layer(engine, 100, value=0.3)
    run_blocks(engine, silence(LOOP // 2))          # playhead mid-loop
    engine.undo()
    run_blocks(engine, silence(BLOCK))              # the undo starts there...
    assert engine.mix_pending
    engine.stop_play()
    engine.stop_play()                              # ...then Stop and Play in the same block
    out = run_blocks(engine, silence(LOOP))
    assert not engine.mix_pending
    np.testing.assert_allclose(out, base, atol=1e-6)


def test_undo_while_stopped_is_done_at_once(monkeypatch):
    monkeypatch.setattr(engine_module, "MIX_UPDATE_SAMPLES", 64)
    engine = engine_with_loop()
    add_layer(engine, 100)
    engine.stop_play()
    run_blocks(engine, silence(BLOCK))
    engine.undo()
    run_blocks(engine, silence(BLOCK))
    assert not engine.mix_pending                   # silent output: no need to spread it out


def test_settled_mix_includes_pending_undo(monkeypatch):
    monkeypatch.setattr(engine_module, "MIX_UPDATE_SAMPLES", 512)
    engine = engine_with_loop()
    base = engine.mix.copy()
    add_layer(engine, 100)
    add_layer(engine, 1500)
    engine.undo()
    engine.undo()
    run_blocks(engine, silence(BLOCK))
    assert engine.mix_pending                       # e.g. the stream stalled right here
    np.testing.assert_allclose(engine.settled_mix(), base, atol=1e-6)
    run_blocks(engine, silence(LOOP))
    np.testing.assert_allclose(engine.mix, base, atol=1e-6)
