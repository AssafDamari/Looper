import numpy as np
import pytest

from looper.cli import status_line
from looper.engine import Engine
from test_overdub import engine_with_loop


@pytest.mark.parametrize("width", [40, 60, 80, 95, 200])
def test_status_line_never_wraps(width):
    engine = engine_with_loop()
    engine.layers = [np.zeros(1)] * 12
    engine.redo_layers = [np.zeros(1)] * 3
    engine.input_clipped = engine.output_clipped = True
    engine.monitor = True
    line = status_line(engine, 0.5, width, note="overdub sync 14ms (+2)")
    assert len(line) <= width - 1


def test_status_line_shows_state_and_meter():
    line = status_line(Engine(samplerate=8000, max_loop_seconds=1), 0.1, 80)
    assert line.startswith("[  READY  ]")
    assert "in #" in line and "-20.0dB" in line


def test_tap_tempo():
    from looper.cli import TapTempo

    tapper = TapTempo()
    assert tapper.tap(10.0) is None
    assert tapper.tap(10.5) == 120.0
    assert tapper.tap(11.0) == 120.0
    assert tapper.tap(20.0) is None         # long pause starts over
    assert tapper.tap(20.6) == 100.0


def test_arrow_keys_are_read_as_one_key(monkeypatch):
    import io
    import os

    from looper import cli

    r, w = os.pipe()
    os.write(w, b"\x1b[A\x1b[Bx\x1b[C")
    os.close(w)
    stream = io.TextIOWrapper(io.FileIO(r, "rb"), encoding="utf-8")
    monkeypatch.setattr(cli.sys, "stdin", stream)
    assert [cli.read_key() for _ in range(4)] == ["UP", "DOWN", "x", ""]


def test_volume_keys_and_unknown_keys(monkeypatch):
    from looper.cli import TapTempo, handle_key

    engine = Engine(samplerate=8000, max_loop_seconds=1)
    assert handle_key("UP", engine, None, TapTempo(), 0.0) == "loop volume +1 dB"
    assert handle_key("DOWN", engine, None, TapTempo(), 0.0) == "loop volume 0 dB"
    assert handle_key("", engine, None, TapTempo(), 0.0) == ""       # unknown escape sequence
    assert engine.bpm == 100.0 and engine.loop_volume_db == 0.0


def test_drum_keys():
    from looper.cli import TapTempo, handle_key
    from looper.drums.driver import DrumDriver

    engine = Engine(samplerate=8000, snap="off")
    drums = DrumDriver(engine)
    assert drums.update() and not drums.update()           # renders once, then only on changes
    assert handle_key("d", engine, None, TapTempo(), 0.0, drums) == "drums on (snap: bar)"
    engine.process(np.zeros((64, 1), np.float32), np.zeros((64, 2), np.float32))
    assert engine.drums_playing
    assert "drums" in status_line(engine, 0.0, 120)
    assert handle_key("y", engine, None, TapTempo(), 0.0, drums) == "groove: Rock 16ths"
    assert drums.update()
    assert handle_key("f", engine, None, TapTempo(), 0.0, drums) == "fill on the next bar"
    assert handle_key("d", engine, None, TapTempo(), 0.0, drums) == "drums off"
