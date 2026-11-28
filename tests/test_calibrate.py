import numpy as np
import pytest

from looper.calibrate import LOOPBACK, PLAY_ALONG, Calibrator, analyze, offset_for
from looper.config import Config
from looper.devices import Device
from looper.engine import Engine, State
from looper.session import device_offset

SR = 44100
BLOCK = 256


def run_loopback(cal, delay, noise=0.0, gain=0.8, seed=0):
    """Drive the calibrator with its own output arriving back exactly ``delay`` samples later.

    ``delay`` must be at least one block: output can't come back before it's produced.
    """
    assert delay >= BLOCK
    rng = np.random.default_rng(seed)
    emitted = np.zeros(cal.total + BLOCK + delay, dtype=np.float32)
    pos = 0
    while not cal.done:
        guitar = np.zeros(BLOCK, dtype=np.float32)
        if pos >= delay:
            guitar[:] = emitted[pos - delay:pos - delay + BLOCK] * gain
        else:
            k = delay - pos
            if k < BLOCK:
                guitar[k:] = emitted[:BLOCK - k] * gain
        if noise:
            guitar += rng.normal(0, noise, BLOCK).astype(np.float32)
        out = np.zeros(BLOCK, dtype=np.float32)
        cal.process(guitar, out)
        emitted[pos:pos + BLOCK] = out
        pos += BLOCK
    return cal.result()


@pytest.mark.parametrize("delay", [300, 512, 1023, 2000])
def test_loopback_measures_exact_delay(delay):
    result = run_loopback(Calibrator(SR, LOOPBACK), delay, noise=0.0005)
    assert result.ok, result.message
    assert abs(result.delay_samples - delay) <= 2      # well under 0.1 ms
    assert result.spread_ms < 0.1
    assert result.hits == LOOPBACK.clicks


def pluck(n, rng, decay_s=0.8):
    """A guitar-ish hit: sharp attack, decaying noisy tone."""
    t = np.arange(n) / SR
    tone = np.sin(2 * np.pi * 196 * t) + 0.4 * rng.normal(0, 1, n)
    return (0.5 * tone * np.exp(-t / decay_s)).astype(np.float32)


def test_play_along_finds_median_despite_scatter_and_ringing():
    rng = np.random.default_rng(1)
    cal = Calibrator(SR, PLAY_ALONG)
    take = rng.normal(0, 0.001, cal.total).astype(np.float32)   # interface hiss
    latency = int(0.014 * SR)                                     # 14 ms
    for t in cal.click_times:
        jitter = int(rng.normal(0, 0.006) * SR)                   # human: ±6 ms
        start = t + latency + jitter
        hit = pluck(cal.total - start, rng)                       # rings into the next click
        take[start:] += hit
    result = analyze(take, cal.click_times, SR, PLAY_ALONG, cal.lead_in)
    assert result.ok, result.message
    assert abs(result.delay_ms - 14.0) < 3.0
    assert result.hits == PLAY_ALONG.clicks - PLAY_ALONG.warmup


def test_silence_fails_with_a_helpful_message():
    cal = Calibrator(SR, PLAY_ALONG)
    take = np.random.default_rng(2).normal(0, 0.001, cal.total).astype(np.float32)
    result = analyze(take, cal.click_times, SR, PLAY_ALONG, cal.lead_in)
    assert not result.ok
    assert "muted strings" in result.message


def test_wildly_uneven_playing_is_rejected():
    rng = np.random.default_rng(3)
    cal = Calibrator(SR, PLAY_ALONG)
    take = np.zeros(cal.total, dtype=np.float32)
    for i, t in enumerate(cal.click_times):
        start = t + int((0.01 + (0.12 if i % 2 else -0.08)) * SR)
        take[start:start + 4000] += pluck(4000, rng, decay_s=0.02)
    result = analyze(take, cal.click_times, SR, PLAY_ALONG, cal.lead_in)
    assert not result.ok
    assert "uneven" in result.message


def test_offset_turns_measurement_into_a_correction():
    result = run_loopback(Calibrator(SR, LOOPBACK), delay=round(0.0135 * SR))
    assert offset_for(result, 0.0116) == pytest.approx(1.9, abs=0.1)


# ---- engine integration --------------------------------------------------------------

def test_engine_runs_calibrator_only_while_idle_and_blocks_space():
    engine = Engine(samplerate=SR, max_loop_seconds=5, monitor=True)
    cal = Calibrator(SR, LOOPBACK)
    engine.calibrator = cal
    engine.press()
    heard = []
    for _ in range(cal.total // BLOCK + 1):
        out = np.zeros((BLOCK, 2), np.float32)
        engine.process(np.full((BLOCK, 1), 0.01, np.float32), out)
        heard.append(out[:, 0].copy())
    heard = np.concatenate(heard)
    assert engine.state is State.IDLE                  # Space was ignored
    assert cal.done
    t = cal.click_times[0]
    assert np.abs(heard[t:t + 100]).max() > 0.1        # the click is played
    assert np.abs(heard[:t]).max() == 0.0              # and the input is not monitored


def test_offsets_are_kept_per_interface():
    cfg = Config(latency_offset_ms=0.0, latency_offsets={"F15i: USB Audio": 2.5})
    f15i = Device(3, "F15i: USB Audio (hw:3,0)", "ALSA", 2, 2, 44100.0)
    other = Device(1, "MAONO AU-BM10: USB Audio (hw:1,0)", "ALSA", 1, 2, 48000.0)
    assert device_offset(cfg, f15i) == 2.5               # survives a USB port change
    assert device_offset(cfg, other) == 0.0
