import numpy as np
import pytest

from looper.engine import Engine, State

SR = 8000
BLOCK = 64


def make_engine(**kwargs):
    """An engine with no count-in, no snapping and no clicks: press/press sets the loop."""
    kwargs.setdefault("samplerate", SR)
    kwargs.setdefault("max_loop_seconds", 4.0)
    kwargs.setdefault("count_in_bars", 0)
    kwargs.setdefault("snap", "off")
    kwargs.setdefault("click_while_recording", False)
    return Engine(**kwargs)


def run_blocks(engine, signal, channels=1, out_channels=2):
    """Feed ``signal`` (mono) through the engine block by block; return mono output."""
    out = []
    for start in range(0, len(signal), BLOCK):
        chunk = signal[start:start + BLOCK]
        indata = np.zeros((len(chunk), channels), dtype=np.float32)
        indata[:, engine.input_channel] = chunk
        outdata = np.zeros((len(chunk), out_channels), dtype=np.float32)
        engine.process(indata, outdata)
        assert np.array_equal(outdata[:, 0], outdata[:, -1])  # same on every output channel
        out.append(outdata[:, 0].copy())
    return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)


def ramp(n, start=0):
    """A recognizable signal: each sample encodes its own index."""
    return ((np.arange(start, start + n) % 1000) / 1000.0).astype(np.float32)


def record_loop(engine, n_samples):
    engine.press()
    take = ramp(n_samples)
    run_blocks(engine, take)
    engine.press()
    return take


def test_idle_outputs_silence():
    engine = make_engine()
    out = run_blocks(engine, ramp(BLOCK * 4))
    assert engine.state is State.IDLE
    assert not out.any()


def test_record_then_play_back_loop():
    engine = make_engine()
    take = record_loop(engine, BLOCK * 32)   # 2048 samples = 0.256 s
    assert engine.state is State.RECORDING   # closes at the next block boundary

    out = run_blocks(engine, np.zeros(BLOCK * 64, dtype=np.float32))
    assert engine.state is State.PLAYING
    assert engine.loop_length == len(take)

    fade = engine._xfade
    first_pass = out[:len(take)]
    second_pass = out[len(take):2 * len(take)]
    np.testing.assert_allclose(first_pass[fade:-fade], take[fade:-fade])
    np.testing.assert_array_equal(first_pass, second_pass)   # loops seamlessly


def test_loop_start_fades_in():
    engine = make_engine()
    record_loop(engine, BLOCK * 32)
    out = run_blocks(engine, np.zeros(BLOCK * 32, dtype=np.float32))
    assert out[0] == 0.0
    assert out[engine._xfade] > 0


def test_loop_wraps_inside_a_block():
    engine = make_engine()
    take = record_loop(engine, BLOCK * 32)
    engine.process(np.zeros((BLOCK, 1), np.float32), np.zeros((BLOCK, 2), np.float32))  # close
    # Odd block size so the wrap lands mid-block.
    odd = 100
    total = []
    for _ in range(70):
        outdata = np.zeros((odd, 2), np.float32)
        engine.process(np.zeros((odd, 1), np.float32), outdata)
        total.append(outdata[:, 0].copy())
    total = np.concatenate(total)                     # 7000 samples, > 3 loop passes
    loop = engine.buffer[:len(take)]
    expected = np.tile(loop, 4)[BLOCK:BLOCK + len(total)]   # the closing block already played BLOCK samples
    np.testing.assert_array_equal(total, expected)


def test_too_short_loop_is_discarded():
    engine = make_engine()
    record_loop(engine, BLOCK)   # far below MIN_LOOP_SECONDS
    run_blocks(engine, np.zeros(BLOCK, dtype=np.float32))
    assert engine.state is State.IDLE
    assert engine.loop_length == 0


def test_max_length_closes_loop_automatically():
    engine = make_engine(max_loop_seconds=0.5)
    engine.press()
    run_blocks(engine, ramp(SR))   # 1 s of input, only 0.5 s fits
    assert engine.state is State.PLAYING
    assert engine.loop_length == SR // 2


def test_stop_and_play():
    engine = make_engine()
    record_loop(engine, BLOCK * 32)
    run_blocks(engine, np.zeros(BLOCK * 10, dtype=np.float32))
    engine.stop_play()
    out = run_blocks(engine, np.zeros(BLOCK * 4, dtype=np.float32))
    assert engine.state is State.STOPPED
    assert not out.any()

    engine.stop_play()
    out = run_blocks(engine, np.zeros(BLOCK * 32, dtype=np.float32))
    assert engine.state is State.PLAYING
    np.testing.assert_array_equal(out, engine.buffer[:engine.loop_length])  # restarts at the top


def test_clear_returns_to_idle():
    engine = make_engine()
    record_loop(engine, BLOCK * 32)
    run_blocks(engine, np.zeros(BLOCK, dtype=np.float32))
    engine.clear()
    out = run_blocks(engine, np.zeros(BLOCK * 4, dtype=np.float32))
    assert engine.state is State.IDLE
    assert engine.loop_length == 0
    assert not out.any()


def test_records_selected_input_channel():
    engine = make_engine(input_channel=1)
    engine.press()
    take = ramp(BLOCK * 32)
    run_blocks(engine, take, channels=2)
    engine.press()
    run_blocks(engine, np.zeros(BLOCK, dtype=np.float32), channels=2)
    fade = engine._xfade
    np.testing.assert_allclose(engine.buffer[fade:len(take) - fade], take[fade:-fade])


def test_monitor_mixes_input_into_output():
    engine = make_engine(monitor=True)
    signal = ramp(BLOCK * 2)
    out = run_blocks(engine, signal)
    np.testing.assert_array_equal(out, signal)


def test_input_peak_and_clip():
    engine = make_engine()
    signal = np.zeros(BLOCK, dtype=np.float32)
    signal[10] = -0.5
    run_blocks(engine, signal)
    assert engine.take_input_peak() == pytest.approx(0.5)
    assert engine.take_input_peak() == 0.0
    assert not engine.input_clipped
    signal[10] = 1.0
    run_blocks(engine, signal)
    assert engine.input_clipped
