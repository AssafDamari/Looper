"""Loop volume and the output peak limiter."""

import numpy as np
import pytest

from looper.engine import State
from test_engine import BLOCK, run_blocks
from test_overdub import LOOP, engine_with_loop, silence


def test_loop_volume_scales_playback():
    engine = engine_with_loop()
    base = engine.mix.copy() * 0.25             # keep well under full scale at +6 dB
    engine.mix[:] = base
    engine.loop_volume_db = 6.0
    out = run_blocks(engine, silence(LOOP))
    np.testing.assert_allclose(out, base * 10 ** (6 / 20), rtol=1e-5, atol=1e-6)


def test_loop_volume_is_clamped():
    engine = engine_with_loop()
    engine.loop_volume_db = 40
    assert engine.loop_volume_db == 12.0
    engine.loop_volume_db = -40
    assert engine.loop_volume_db == -12.0


def test_loop_volume_does_not_change_monitoring():
    engine = engine_with_loop()
    engine.stop_play()
    run_blocks(engine, silence(BLOCK))
    engine.monitor = True
    engine.loop_volume_db = 12.0
    signal = np.full(BLOCK, 0.1, dtype=np.float32)
    out = run_blocks(engine, signal)
    np.testing.assert_allclose(out, signal)      # stopped: only the guitar, at its own level


def test_loop_volume_applies_to_overdub_being_recorded():
    engine = engine_with_loop()
    engine.mix[:] = 0.0
    engine.loop_volume_db = -6.0
    engine.press()
    run_blocks(engine, np.full(LOOP, 0.2, dtype=np.float32))   # first pass of the overdub
    out = run_blocks(engine, silence(LOOP))                    # hear it back on the next pass
    assert engine.state is State.OVERDUBBING
    assert out[LOOP // 2] == pytest.approx(0.2 * 10 ** (-6 / 20), rel=1e-4)
    # ...while what's recorded stays at the real level.
    assert engine.current[LOOP // 2] == pytest.approx(0.2)


def test_limiter_leaves_normal_levels_alone():
    engine = engine_with_loop()
    expected = engine.mix.copy()                 # ramp up to 0.999
    out = run_blocks(engine, silence(LOOP))
    np.testing.assert_array_equal(out, expected)
    assert not engine.output_clipped


def test_limiter_turns_loud_layers_down_smoothly_and_recovers():
    engine = engine_with_loop()
    t = np.arange(LOOP)
    engine.mix[:] = (1.6 * np.sin(2 * np.pi * t / 64)).astype(np.float32)   # far too loud
    out = run_blocks(engine, silence(LOOP))
    assert engine.output_clipped
    assert np.max(np.abs(out)) <= 1.0
    # After the first ~1 ms it's turned down, not chopped: the sine keeps its shape.
    steady = out[BLOCK:]
    assert np.max(np.abs(steady)) == pytest.approx(1.0, abs=0.02)
    hard_clipped = np.sum(np.abs(steady) > 0.999)
    assert hard_clipped < len(steady) * 0.05

    engine.mix[:] *= 0.3                          # now quiet (0.48 peak)
    run_blocks(engine, silence(LOOP))             # ~0.26 s at 8 kHz
    run_blocks(engine, silence(LOOP))
    assert engine._limiter_gain > 0.95            # recovered towards unity
    out = run_blocks(engine, silence(LOOP))
    assert np.max(np.abs(out)) == pytest.approx(0.48, abs=0.03)
