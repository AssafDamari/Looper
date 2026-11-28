import numpy as np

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
    np.testing.assert_array_equal(engine.mix, base)


def test_silent_overdub_is_not_a_layer():
    engine = engine_with_loop()
    engine.press()
    run_blocks(engine, silence(LOOP))
    engine.press()
    run_blocks(engine, silence(BLOCK))
    assert engine.layer_count == 0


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
