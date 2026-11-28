"""Window tests, run offscreen with a fake audio device."""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from looper.config import Config  # noqa: E402
from looper.devices import Device  # noqa: E402
from looper.engine import Engine, State  # noqa: E402
from looper.session import Session  # noqa: E402
from looper.ui import LooperWindow, ring_info  # noqa: E402

SR = 8000
BLOCK = 256


class FakeAudio:
    def __init__(self, engine):
        self.engine = engine
        self.latency_offset_ms = 0.0
        self._params = {"blocksize": BLOCK}
        self.stopped = False

    def set_latency_offset(self, ms):
        self.latency_offset_ms = ms
        self.engine.latency_samples = max(0, round((0.01 + ms / 1000) * self.engine.samplerate))

    @property
    def latency_seconds(self):
        return (0.005, 0.005)

    def check_stalled(self):
        return False

    def start(self):
        pass

    def stop(self):
        self.stopped = True


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    engine = Engine(samplerate=SR, max_loop_seconds=30, bpm=120)
    device = Device(2, "F15i: USB Audio (hw:2,0)", "ALSA", 2, 2, 44100.0)
    session = Session(engine, FakeAudio(engine), device, device, "pulseaudio", 1, [])
    w = LooperWindow(Config(), "pulseaudio", [device], session)
    yield w
    w.close()


def run(engine, samples, value=0.0):
    for _ in range(0, samples, BLOCK):
        out = np.zeros((BLOCK, 2), np.float32)
        engine.process(np.full((BLOCK, 1), value, np.float32), out)


def key(window, k, text="", release=False, auto=False):
    kind = QEvent.KeyRelease if release else QEvent.KeyPress
    event = QKeyEvent(kind, k, Qt.NoModifier, text, auto)
    return (window.handle_key_release if release else window.handle_key_press)(event)


def test_space_drives_the_loop(window):
    e = window.engine
    assert key(window, Qt.Key_Space, " ")
    run(e, BLOCK)
    assert e.state is State.COUNT_IN
    run(e, 16000)                     # 1 bar count-in at 120 BPM, 8 kHz
    assert e.state is State.RECORDING
    run(e, 30000, 0.1)
    key(window, Qt.Key_Space, " ")
    run(e, 4000)
    assert e.state is State.PLAYING and e.loop_length == 32000
    key(window, Qt.Key_Space, " ")
    run(e, 40000, 0.05)
    key(window, Qt.Key_Space, " ")
    run(e, BLOCK)
    assert e.layer_count == 1
    key(window, Qt.Key_U, "u")
    run(e, BLOCK)
    assert e.layer_count == 0 and e.redo_count == 1


def test_held_space_does_not_retrigger(window):
    e = window.engine
    key(window, Qt.Key_Space, " ")
    run(e, BLOCK)
    assert key(window, Qt.Key_Space, " ", auto=True)    # consumed, ignored
    run(e, BLOCK)
    assert e.state is State.COUNT_IN


def test_esc_must_be_held_to_clear(window):
    e = window.engine
    key(window, Qt.Key_Space, " ")
    run(e, BLOCK)
    key(window, Qt.Key_Escape)
    assert window.clear_timer.isActive()
    key(window, Qt.Key_Escape, release=True)
    assert not window.clear_timer.isActive()
    run(e, BLOCK)
    assert e.state is State.COUNT_IN
    key(window, Qt.Key_Escape)
    window.clear_timer.timeout.emit()                   # held long enough
    run(e, BLOCK)
    assert e.state is State.IDLE


def test_tempo_keys_only_while_idle(window):
    e = window.engine
    key(window, Qt.Key_Plus, "+")
    run(e, BLOCK)
    assert e.bpm == 121
    key(window, Qt.Key_Space, " ")
    run(e, BLOCK)
    key(window, Qt.Key_Minus, "-")
    run(e, BLOCK)
    assert e.bpm == 121


def test_controls_reach_the_engine(window):
    e = window.engine
    window.snap_box.setCurrentIndex(window.snap_box.findData("beat"))
    window.click_play_box.setChecked(True)
    window.sync_box.setValue(3)
    assert e.snap == "beat" and e.click_while_playing
    assert window.session.audio.latency_offset_ms == 3


def test_refresh_in_every_state(window):
    e = window.engine
    for action, samples in ((None, 0), ("press", 4000), (None, 16000), ("press", 20000),
                            ("press", 4000), ("stop", 100)):
        if action == "press":
            e.press()
        elif action == "stop":
            e.stop_play()
        run(e, samples or BLOCK, 0.2)
        window.refresh()
        info = ring_info(e)
        assert 0.0 <= info.fraction <= 1.0
        assert window.banner.text()


def test_close_saves_settings(window, tmp_path):
    window.sync_box.setValue(-4)
    window.close()
    assert window.session is None
    saved = (tmp_path / "guitar-looper" / "config.json").read_text()
    assert '"latency_offset_ms": -4.0' in saved


def test_redraw_does_not_leak_none(window):
    """PySide6 6.12 on Python < 3.12 dropped a reference to None on every call,
    killing the app within seconds. Fail loudly if that ever comes back."""
    import gc
    import sys

    window.engine.press()
    run(window.engine, BLOCK)
    gc.collect()
    before = sys.getrefcount(None)
    for _ in range(200):
        window.refresh()
        window.ring.grab()
        window.meter.grab()
    gc.collect()
    assert sys.getrefcount(None) >= before - 5


def test_calibration_dialog_measures_and_applies(window, app):
    from looper.ui import CalibrationDialog

    e = window.engine
    dialog = CalibrationDialog(window)
    dialog.cable_radio.setChecked(True)
    dialog.start()
    assert e.calibrator is dialog.calibrator
    delay = 400                                        # 50 ms at 8 kHz (a real round trip is > 1 block)
    emitted = np.zeros(dialog.calibrator.total + 2 * BLOCK, np.float32)
    pos = 0
    while not dialog.calibrator.done:
        guitar = np.zeros((BLOCK, 1), np.float32)
        lo = pos - delay
        for j in range(BLOCK):
            if 0 <= lo + j:
                guitar[j, 0] = emitted[lo + j]
        out = np.zeros((BLOCK, 2), np.float32)
        e.process(guitar, out)
        emitted[pos:pos + BLOCK] = out[:, 0]
        pos += BLOCK
    dialog._poll()
    assert e.calibrator is None
    assert dialog.result.ok, dialog.result.message
    assert dialog.apply_button.isEnabled()
    dialog.apply()
    # FakeAudio reports 10 ms; the measured 50 ms becomes a +40 ms offset.
    assert window.sync_box.value() == pytest.approx(40, abs=1)
    assert e.latency_samples == pytest.approx(delay, abs=4)


def test_whole_session_with_the_mouse(window):
    """Every step of a session works by clicking the transport buttons alone."""
    e = window.engine

    def click(button):
        window.refresh()
        assert button.isEnabled(), button.text()
        button.click()
        run(e, BLOCK)
        window.refresh()

    window.refresh()
    assert "Record" in window.main_button.text()
    assert not window.undo_button.isEnabled() and not window.stop_button.isEnabled()
    click(window.main_button)                          # record (count-in)
    assert e.state is State.COUNT_IN and "Cancel" in window.main_button.text()
    run(e, 16000)
    window.refresh()
    assert "Close loop" in window.main_button.text()
    run(e, 30000, 0.1)
    click(window.main_button)                          # close
    run(e, 4000)
    window.refresh()
    assert e.state is State.PLAYING and "Overdub" in window.main_button.text()
    click(window.main_button)                          # overdub
    assert "Keep" in window.main_button.text() and "Discard" in window.undo_button.text()
    run(e, 40000, 0.05)
    click(window.main_button)                          # keep
    assert e.layer_count == 1
    click(window.undo_button)                          # undo
    assert e.layer_count == 0 and window.redo_button.isEnabled()
    click(window.redo_button)                          # redo
    assert e.layer_count == 1
    click(window.stop_button)                          # stop
    assert e.state is State.STOPPED and "Play" in window.stop_button.text()
    click(window.main_button)                          # play
    assert e.state is State.PLAYING


def test_closing_shows_a_disabled_main_button(window):
    e = window.engine
    e.press()
    run(e, 16000 + BLOCK)
    run(e, 12000, 0.1)                                 # ~0.8 bars in: rounds up, so it keeps recording
    e.press()
    run(e, BLOCK)
    window.refresh()
    assert e.closing_in_samples > 0
    assert not window.main_button.isEnabled()
    assert "Closing" in window.main_button.text()


def test_transport_buttons_never_take_keyboard_focus(window):
    for b in (window.main_button, window.stop_button, window.undo_button,
              window.redo_button, window.clear_button):
        assert b.focusPolicy() == Qt.NoFocus


def test_clip_lights_go_out_by_themselves(window, monkeypatch):
    import looper.ui as ui_mod

    clock = [100.0]
    monkeypatch.setattr(ui_mod.time, "monotonic", lambda: clock[0])
    e = window.engine
    e.input_clipped = e.output_clipped = True
    window.refresh()
    assert window.meter.clipped
    assert "#d63a3a" in window.out_clip.styleSheet()
    clock[0] += 2.0
    window.refresh()
    assert window.meter.clipped                         # still within 3 s
    clock[0] += 1.5
    window.refresh()
    assert not window.meter.clipped                     # 3.5 s after: out
    assert "#d63a3a" not in window.out_clip.styleSheet()


def test_clicking_the_meter_resets_clip_lights_now(window):
    e = window.engine
    e.input_clipped = True
    window.refresh()
    assert window.meter.clipped
    window.reset_clip_lights()
    window.refresh()
    assert not window.meter.clipped


def test_loop_volume_slider_and_keys(window, tmp_path):
    e = window.engine
    window.volume_slider.setValue(5)
    assert e.loop_volume_db == 5
    assert window.volume_label.text() == "+5 dB"
    key(window, Qt.Key_Up)
    assert e.loop_volume_db == 6
    key(window, Qt.Key_Down)
    key(window, Qt.Key_Down)
    assert e.loop_volume_db == 4
    window.volume_label.click()                         # reset
    assert e.loop_volume_db == 0 and window.volume_label.text() == "0 dB"
    window.volume_slider.setValue(-3)
    window.close()
    saved = (tmp_path / "guitar-looper" / "config.json").read_text()
    assert '"loop_volume_db": -3.0' in saved
