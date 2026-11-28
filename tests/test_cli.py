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
