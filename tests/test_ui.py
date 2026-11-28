"""Window tests, run offscreen with a fake audio device."""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEvent, QObject, Qt  # noqa: E402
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
        assert info.title and window.hint.text()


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
    assert window.meter.clipped and window.out_meter.clipped
    clock[0] += 2.0
    window.refresh()
    assert window.meter.clipped                         # still within 3 s
    clock[0] += 1.5
    window.refresh()
    assert not window.meter.clipped                     # 3.5 s after: out
    assert not window.out_meter.clipped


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


def test_click_fader_sets_the_click_volume(window, tmp_path):
    e = window.engine
    assert window.click_slider.value() == -6           # the default 0.5
    window.click_slider.setValue(-12)
    assert e.click_volume == pytest.approx(10 ** (-12 / 20))
    assert window.click_fader.value.text() == "-12 dB"
    window.close()
    saved = (tmp_path / "guitar-looper" / "config.json").read_text()
    assert '"click_volume": 0.25' in saved


def test_layout_follows_the_window_width(window):
    window.resize(1400, 900)
    window._arrange(window.width() >= 1100)
    assert window._wide
    assert window.body.getItemPosition(window.body.indexOf(window.mixer_card))[:2] == (0, 2)
    window._arrange(False)                               # narrow: Session over Mixer, beside the loop
    assert window.body.getItemPosition(window.body.indexOf(window.center))[:2] == (0, 0)
    assert window.body.getItemPosition(window.body.indexOf(window.side))[:2] == (0, 1)
    assert window.side_layout.indexOf(window.session_card) == 0
    assert window.side_layout.indexOf(window.mixer_card) == 1
    window._arrange(True)                                # and back
    assert window.body.getItemPosition(window.body.indexOf(window.session_card))[:2] == (0, 0)
    assert window.side_layout.indexOf(window.session_card) == -1


def test_segmented_controls_act_like_combo_boxes(window):
    e = window.engine
    window.count_box.setCurrentIndex(window.count_box.findData(2))
    assert e.count_in_bars == 2 and window.count_box.currentData() == 2
    window.beats_box.setCurrentIndex(window.beats_box.findData(3))
    run(e, BLOCK)
    assert e.beats_per_bar == 3
    assert window.snap_box.findData("nope") == -1


def test_layer_chips():
    from looper.ui import LayerChips

    chips = LayerChips()
    assert [t for t, _, _ in chips.entries(2, 1, True)] == ["Base", "Dub 1", "Dub 2", "●  Dub 3", "Dub 4"]
    assert [s for _, s, _ in chips.entries(1, 2, False)] == ["chip", "chip", "chipUndone", "chipUndone"]
    many = chips.entries(10, 0, False)
    assert many[0][0] == "Base" and many[1][0] == "+5" and many[-1][0] == "Dub 10"
    assert len(many) == 2 + LayerChips.MAX_KEPT_SHOWN - 1


def test_output_meter_reads_the_engine(window):
    e = window.engine
    e.monitor = True
    run(e, BLOCK, 0.5)
    window.refresh()
    assert window.out_meter.hold_db == pytest.approx(-6.0, abs=0.1)
    assert e.output_peak == 0.0                          # taken


# ---- drums ---------------------------------------------------------------------

def test_d_key_starts_a_drum_jam_and_space_records_on_the_next_bar(window):
    e = window.engine
    window.refresh()                                  # renders the chosen groove...
    run(e, BLOCK)                                     # ...which the engine picks up
    assert e.drum_set is not None and e.drum_set.pattern.key == "rock8"
    key(window, Qt.Key_D, "d")
    run(e, BLOCK)
    window.refresh()
    assert e.drums_playing and e.state is State.IDLE
    assert "■" in window.drums_button.text() and window.fill_button.isEnabled()
    assert "next bar" in window.main_button.text()
    assert ring_info(e).title.startswith("DRUMS")
    run(e, 5000)
    key(window, Qt.Key_Space, " ")
    run(e, BLOCK)
    assert e.state is State.COUNT_IN
    assert e.count_in_length == 16000 - 5376         # to the next bar line, not a whole bar
    window.refresh()
    assert ring_info(e).main == str(e.count_in_beats_left)
    run(e, 16000)
    assert e.state is State.RECORDING


def test_drums_lock_to_the_loop_once_it_closes(window):
    e = window.engine
    key(window, Qt.Key_D, "d")
    run(e, BLOCK)
    window.refresh()
    key(window, Qt.Key_Space, " ")
    run(e, 16000 + 2 * BLOCK)
    run(e, 3 * 16000 - 2000, 0.1)
    key(window, Qt.Key_Space, " ")
    run(e, 4000)
    assert e.loop_length == 3 * 16000 and e.loop_beats == 12
    window.refresh()
    run(e, BLOCK)
    track = e.drum_set.track_for(e.loop_length)
    assert track.loop_length == e.loop_length and len(track.audio) == e.loop_length


def test_turning_drums_on_switches_off_snapping_to_bar(window):
    e = window.engine
    window.snap_box.setCurrentIndex(window.snap_box.findData("off"))
    assert e.snap == "off"
    window.refresh()
    key(window, Qt.Key_D, "d")
    assert e.snap == "bar" and window.snap_box.currentData() == "bar"
    assert "snap to the bar" in window._note


def test_s_stops_the_drum_jam(window):
    e = window.engine
    window.refresh()
    key(window, Qt.Key_D, "d")
    run(e, BLOCK)
    window.refresh()
    assert window.stop_button.isEnabled()
    key(window, Qt.Key_S, "s")
    run(e, BLOCK)
    assert not e.drums_on and not e.drums_playing


def test_picking_a_waltz_switches_to_three_four_while_ready(window):
    e = window.engine
    window.style_box.setCurrentIndex(window.style_box.findData("waltz"))
    for _ in range(2):                                # the meter change lands a frame later
        run(e, BLOCK)
        window.refresh()
    run(e, BLOCK)
    assert e.beats_per_bar == 3 and window.cfg.drum_style == "waltz"
    assert e.drum_set.pattern.beats_per_bar == 3


def test_groove_change_while_playing_waits_for_the_bar(window):
    e = window.engine
    window.refresh()
    key(window, Qt.Key_D, "d")
    run(e, 4000)
    window.style_box.setCurrentIndex(window.style_box.findData("funk"))
    window.refresh()
    run(e, BLOCK)
    assert e._drums_next is not None and e._drums.pattern.key == "rock8"
    run(e, 16000)
    assert e._drums_next is None and e._drums.pattern.key == "funk"


def test_drum_volume_slider_and_fill(window):
    e = window.engine
    window.drum_slider.setValue(-4)
    assert e.drum_volume_db == -4 and window.drum_label.text() == "-4 dB"
    window.refresh()
    key(window, Qt.Key_D, "d")
    run(e, BLOCK)
    key(window, Qt.Key_F, "f")
    run(e, BLOCK)
    window.refresh()
    assert e.fill_pending and not window.fill_button.isEnabled()


def test_mix_with_drums_repeats_the_loop_and_avoids_clipping():
    from looper.ui import mix_with_drums

    loop = np.full(4, 0.5, np.float32)
    drums = np.zeros(8, np.float32)
    drums[5] = 1.0
    out = mix_with_drums(loop, 2.0, drums, 1.0)
    assert len(out) == 8
    assert np.max(np.abs(out)) == pytest.approx(0.99)
    assert out[0] == pytest.approx(0.99 / 2.0)


def test_export_with_drums(window, tmp_path, monkeypatch):
    import soundfile

    import looper.ui as ui_mod
    e = window.engine
    key(window, Qt.Key_D, "d")
    run(e, BLOCK)
    window.refresh()
    key(window, Qt.Key_Space, " ")
    run(e, 16000 + 2 * BLOCK)
    run(e, 3 * 16000 - 2000, 0.1)
    key(window, Qt.Key_Space, " ")
    run(e, 4000)
    window.refresh()
    run(e, BLOCK)
    path = tmp_path / "loop.wav"
    monkeypatch.setattr(ui_mod.QMessageBox, "question", lambda *a, **k: ui_mod.QMessageBox.Yes)
    monkeypatch.setattr(ui_mod.QFileDialog, "getSaveFileName", lambda *a, **k: (str(path), ""))
    window.export_wav()
    audio, sr = soundfile.read(path)
    assert sr == SR and len(audio) == 3 * 16000      # a 3-bar loop and the 1-bar groove: one pass
    assert np.max(np.abs(audio[:2000])) > 0.05        # the downbeat kick is in the file


def test_ring_redraws_only_what_changed(window):
    """The window's drawing shares Python's lock with the audio callback, so the ring
    keeps its face and numbers as cached images and skips redraws when nothing changed."""
    e = window.engine
    e.press()
    run(e, 16000 + BLOCK)
    window.refresh()
    window.ring.grab()
    face, dial = window.ring._face, window.ring._dial
    run(e, BLOCK)                                      # the arc moves, the beat doesn't
    window.refresh()
    window.ring.grab()
    assert window.ring._face is face and window.ring._dial is dial
    info = window.ring.info
    window.refresh()                                   # no audio processed: same info
    assert window.ring.info is info


def test_ring_repaints_only_the_slice_the_arc_grew_into(app):
    """Painting holds Python's lock, which the audio thread needs: while playing, each
    frame repaints just the arc's new tip, and that looks exactly like a full repaint."""
    from PySide6.QtCore import QObject

    from looper import ui

    ring = ui.LoopRing()
    ring.resize(700, 560)
    ring.show()
    app.processEvents()
    painted = []

    class Spy(QObject):
        def eventFilter(self, obj, event):  # noqa: N802
            if event.type() == QEvent.Paint:
                painted.append(event.rect().width() * event.rect().height())
            return False

    spy = Spy()
    ring.installEventFilter(spy)
    color = ui.STATE_COLORS[State.PLAYING]
    for i in range(95):
        beat = i * 16 // 100
        ring.set_info(ui.RingInfo(i / 100, 16, 4, beat, f"{beat // 4 + 1}.{beat % 4 + 1}", "of 4 bars",
                                  color, "PLAYING"))
        app.processEvents()
    full = ring.width() * ring.height()
    slices = [a for a in painted if a < full]
    assert len(slices) > 60                         # every frame within a beat
    assert max(slices) < full * 0.1

    screen = app.primaryScreen()
    shown = screen.grabWindow(ring.winId()).toImage()
    ring.update()                                   # repaint everything from scratch
    app.processEvents()
    assert screen.grabWindow(ring.winId()).toImage() == shown
    ring.close()


RING_AT_SCALE = """
import os, sys
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage, QRegion
from PySide6.QtWidgets import QApplication
from looper import ui
app = QApplication(["x"])
ring = ui.LoopRing(); ring.resize(700, 560); ring.show(); app.processEvents()
dpr = ring.devicePixelRatioF()
assert dpr == float(os.environ["QT_SCALE_FACTOR"]), dpr
def image():
    im = QImage(round(700 * dpr), round(560 * dpr), QImage.Format_ARGB32_Premultiplied)
    im.setDevicePixelRatio(dpr); im.fill(Qt.magenta); return im
shown = image()                                   # like the window's backing store
ring.render(shown, QPoint(), QRegion(ring.rect()))
color = ui.STATE_COLORS[ui.State.PLAYING]
for i in range(95):
    beat = i * 16 // 100
    new = ui.RingInfo(i / 100, 16, 4, beat, f"{beat // 4 + 1}.{beat % 4 + 1}", "of 4 bars", color, "PLAYING")
    dirty = ring._arc_growth(ring.info, new)
    ring.info = new
    ring.render(shown, QPoint(), QRegion(dirty if dirty is not None else ring.rect()))
full = image()
ring.render(full, QPoint(), QRegion(ring.rect()))
sys.exit(0 if shown == full else 1)
"""


@pytest.mark.parametrize("scale", ["1.25", "1.5"])
def test_ring_slices_line_up_at_fractional_scaling(scale):
    """Laptops often scale the screen by 125% or 150%: the slices must still match a full repaint."""
    import subprocess
    import sys

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, QT_SCALE_FACTOR=scale, PYTHONPATH=root)
    result = subprocess.run([sys.executable, "-c", RING_AT_SCALE], env=env, capture_output=True, text=True,
                            timeout=60)
    assert result.returncode == 0, result.stderr


def test_meter_readout_changes_do_not_re_lay_out_the_mixer(window, app):
    strip = window.in_strip
    window.show()                                   # Qt skips layout work for hidden widgets
    app.processEvents()
    requests = []

    class Spy(QObject):
        def eventFilter(self, obj, event):  # noqa: N802
            if event.type() == QEvent.LayoutRequest:
                requests.append(obj)
            return False

    spy = Spy()
    strip.installEventFilter(spy)
    for text in ("-9 dB", "-12 dB", "—", "-48 dB"):
        strip.readout.setText(text)
        app.processEvents()
    assert requests == []
