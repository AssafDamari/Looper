import numpy as np

from looper.cliplight import ClipLight
from looper.engine import Engine


def test_light_holds_then_goes_out():
    light = ClipLight(hold=3.0)
    assert not light.update(False, 0.0)
    assert light.update(True, 10.0)
    assert light.update(False, 12.9)
    assert not light.update(False, 13.1)


def test_repeated_clipping_keeps_it_on():
    light = ClipLight(hold=3.0)
    for t in range(0, 20, 2):            # clipping every 2 s
        assert light.update(True, float(t))
    assert light.update(False, 20.5)     # 2.5 s after the last one
    assert not light.update(False, 21.5)


def test_reset_turns_it_off_now():
    light = ClipLight(hold=3.0)
    light.update(True, 0.0)
    light.reset()
    assert not light.update(False, 0.1)


def test_engine_take_clips_reports_once():
    engine = Engine(samplerate=8000, max_loop_seconds=1)
    engine.process(np.ones((64, 1), np.float32), np.zeros((64, 2), np.float32))
    assert engine.take_clips() == (True, False)
    assert engine.take_clips() == (False, False)
