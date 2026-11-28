"""The looper window (PySide6).

The window never touches audio directly: it sends commands to the engine and
redraws from the engine's state ~30 times a second.

Keys work anywhere in the window (an application-wide filter catches them
before buttons can, so Space never "clicks" a focused button):
  Space            count-in + record / close loop / overdub on-off
  U, Backspace     undo          R   redo
  S, Enter         stop / play   Esc (hold 1 s)   clear everything
  + / -            tempo         T   tap tempo
  K                metronome     M   monitor
  [ / ]            overdub timing -/+ 1 ms
  D                drums on/off  F   drum fill on the next bar
  Ctrl+E           export the loop to WAV
"""

from __future__ import annotations

import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import config as config_mod
from .cliplight import CLIP_HOLD_SECONDS, ClipLight
from .calibrate import LOOPBACK, PLAY_ALONG, CalibrationResult, Calibrator, offset_for
from .cli import BEATS_PER_BAR_CHOICES, TapTempo, apply_args, build_parser, clamp_bpm
from .devices import Device
from .drums import presets as drum_presets
from .drums.driver import DrumDriver
from .engine import DRUM_VOLUME_RANGE_DB, LOOP_VOLUME_RANGE_DB, Engine, State
from .session import Session, SessionError, open_session, prepare_audio, remember

FPS = 30
CLEAR_HOLD_MS = 1000
NOTE_SECONDS = 1.8

STATE_COLORS = {
    State.IDLE: "#5f6b7a",
    State.COUNT_IN: "#e0a800",
    State.RECORDING: "#d63a3a",
    State.PLAYING: "#2fa84f",
    State.OVERDUBBING: "#e8772e",
    State.STOPPED: "#3d7bd9",
}
STATE_TITLES = {
    State.IDLE: "READY",
    State.COUNT_IN: "COUNT-IN",
    State.RECORDING: "RECORDING",
    State.PLAYING: "PLAYING",
    State.OVERDUBBING: "OVERDUB",
    State.STOPPED: "STOPPED",
}
STATE_HINTS = {
    State.IDLE: "Space: count in and record the first loop",
    State.COUNT_IN: "Get ready... recording starts on the downbeat (Space cancels)",
    State.RECORDING: "Space at the end of a bar closes the loop",
    State.PLAYING: "Space: overdub   ·   U: undo   ·   S: stop",
    State.OVERDUBBING: "Space: keep this overdub   ·   U: throw it away",
    State.STOPPED: "Space or S: play   ·   hold Esc: clear",
}
KEY_HELP = ("Space record / overdub · U undo · R redo · S stop/play · hold Esc clear · "
            "D drums · F fill · +/− tempo · T tap · ↑↓ loop volume · K metronome · M monitor · "
            "[ ] sync · Ctrl+E export")
DRUMS_HINT = "Drums are playing · Space: record from the next bar   ·   F: fill   ·   S or D: stop drums"

BG = "#16191d"
PANEL = "#1f2328"
TRACK = "#2c323a"
TEXT = "#e6e9ed"
MUTED = "#8a939e"
DRUM_COLOR = "#8e5bd6"


# ---- what the loop ring shows (pure, testable without a screen) -----------------

@dataclass
class RingInfo:
    fraction: float        # 0..1 of the arc to fill
    ticks: int             # beat marks around the ring (0 = none)
    accent_every: int      # every n-th tick is a bar line
    current_tick: int      # highlighted tick, -1 for none
    main: str              # big centre text
    sub: str               # smaller text under it
    color: str


def ring_info(engine: Engine) -> RingInfo:
    state = engine.state
    color = STATE_COLORS[state]
    bpb = engine.beats_per_bar
    beat = engine.beat_samples
    sr = engine.samplerate

    if state is State.IDLE:
        if engine.drums_playing:
            fraction, current = engine.jam_position
            return RingInfo(fraction, bpb, bpb, current, f"{engine.bpm:g}", f"BPM · {bpb}/4 · drums",
                            DRUM_COLOR)
        return RingInfo(0.0, bpb, bpb, -1, f"{engine.bpm:g}", f"BPM · {bpb}/4", color)

    if state is State.COUNT_IN:
        # Whole bars, ending on the downbeat (a count-in from the drums may be part of a bar).
        bars = max(1, math.ceil(engine.count_in_length / engine.bar_samples - 1e-9))
        total = bars * engine.bar_samples
        done = total + engine.grid
        ticks = bpb * bars
        current = min(ticks - 1, int(done // beat))
        return RingInfo(done / total, ticks, bpb, current, str(engine.count_in_beats_left), "count-in", color)

    bar, beat_no = engine.beat_position
    length = engine.loop_length

    if state is State.RECORDING:
        if length:   # closing: we know how long the loop will be
            ticks = engine.loop_beats
            current = int(engine.grid // beat) if ticks else -1
            return RingInfo(engine.grid / length, ticks, bpb, current, f"{bar}.{beat_no}",
                            f"closing in {engine.closing_in_samples / sr:.1f}s", color)
        in_bar = engine.grid % engine.bar_samples
        return RingInfo(in_bar / engine.bar_samples, bpb, bpb, int(in_bar // beat),
                        f"{bar}.{beat_no}", f"recording · bar {bar}", color)

    if not length:
        return RingInfo(0.0, 0, bpb, -1, "", "", color)

    position = engine.position
    loop_beats = length / beat
    on_grid = engine.loop_beats > 0
    if state is State.STOPPED:
        sub = f"{length / sr:.1f}s loop" if not on_grid else f"{round(loop_beats / bpb):g} bar loop"
        return RingInfo(0.0, round(loop_beats) if on_grid and loop_beats <= 64 else 0, bpb, -1,
                        "■", sub, color)
    if on_grid:
        ticks = round(loop_beats) if loop_beats <= 64 else 0
        bars = loop_beats / bpb
        bars_text = f"{bars:g} bar" + ("" if bars == 1 else "s")
        return RingInfo(position / length, ticks, bpb, int(position // beat) if ticks else -1,
                        f"{bar}.{beat_no}", f"of {bars_text}", color)
    return RingInfo(position / length, 0, bpb, -1, f"{position / sr:.1f}s", f"of {length / sr:.1f}s", color)


@dataclass(frozen=True)
class Transport:
    main: str
    main_enabled: bool
    main_color: str
    stop: str
    stop_enabled: bool
    undo: str
    undo_enabled: bool
    redo_enabled: bool
    clear_enabled: bool


def transport_info(engine: Engine | None) -> Transport:
    """Button labels and states for the transport row. The main button does what Space does."""
    if engine is None:
        return Transport("●  Record\nSpace", False, MUTED, "■  Stop\nS", False, "↶  Undo\nU", False, False, False)
    state = engine.state
    red, green, orange = STATE_COLORS[State.RECORDING], STATE_COLORS[State.PLAYING], STATE_COLORS[State.OVERDUBBING]
    jamming = state is State.IDLE and engine.drums_playing
    main = {
        State.IDLE: ("●  Record from next bar\nSpace" if jamming else "●  Record\nSpace", True, red),
        State.COUNT_IN: ("✕  Cancel count-in\nSpace", True, STATE_COLORS[State.IDLE]),
        State.RECORDING: (("Closing on the bar line…", False, red) if engine.loop_length
                          else ("■  Close loop\nSpace", True, green)),
        State.PLAYING: ("●  Overdub\nSpace", True, orange),
        State.OVERDUBBING: ("✓  Keep overdub\nSpace", True, green),
        State.STOPPED: ("▶  Play\nSpace", True, green),
    }[state]
    playing = state in (State.PLAYING, State.OVERDUBBING)
    stop = ("▶  Play\nS", True) if state is State.STOPPED else ("■  Stop\nS", playing or jamming)
    if state is State.OVERDUBBING:
        undo = ("✕  Discard overdub\nU", True)
    else:
        undo = ("↶  Undo\nU", state in (State.PLAYING, State.STOPPED) and engine.layer_count > 0)
    redo = state in (State.PLAYING, State.STOPPED) and engine.redo_count > 0
    return Transport(*main, *stop, *undo, redo, state is not State.IDLE)


# ---- widgets ---------------------------------------------------------------------

class LoopRing(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.engine: Engine | None = None
        self.setMinimumSize(260, 260)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        side = min(self.width(), self.height()) - 12
        rect = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        thick = side * 0.075
        arc = rect.adjusted(thick / 2, thick / 2, -thick / 2, -thick / 2)

        info = ring_info(self.engine) if self.engine else RingInfo(0, 0, 4, -1, "—", "no audio", MUTED)

        pen = QPen(QColor(TRACK), thick)
        pen.setCapStyle(Qt.FlatCap)
        p.setPen(pen)
        p.drawEllipse(arc)
        if info.fraction > 0:
            pen.setColor(QColor(info.color))
            p.setPen(pen)
            p.drawArc(arc, 90 * 16, -round(min(1.0, info.fraction) * 360 * 16))

        center = rect.center()
        if info.ticks:
            r_outer = side / 2 - thick - side * 0.02
            for i in range(info.ticks):
                angle = math.radians(-90 + 360 * i / info.ticks)
                is_bar = i % info.accent_every == 0
                length = side * (0.06 if is_bar else 0.03)
                color = QColor(info.color) if i == info.current_tick else QColor(TEXT if is_bar else MUTED)
                p.setPen(QPen(color, side * (0.014 if is_bar else 0.008), Qt.SolidLine, Qt.RoundCap))
                direction = QPointF(math.cos(angle), math.sin(angle))
                p.drawLine(center + direction * r_outer, center + direction * (r_outer - length))

        font = QFont(self.font())
        font.setPixelSize(max(12, int(side * (0.26 if len(info.main) <= 4 else 0.16))))
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(TEXT))
        main_rect = QRectF(rect.left(), center.y() - side * 0.2, side, side * 0.3)
        p.drawText(main_rect, Qt.AlignCenter, info.main)
        font.setPixelSize(max(10, int(side * 0.065)))
        font.setBold(False)
        p.setFont(font)
        p.setPen(QColor(MUTED))
        p.drawText(QRectF(rect.left(), center.y() + side * 0.1, side, side * 0.12), Qt.AlignCenter, info.sub)


class LevelMeter(QWidget):
    """Horizontal input meter, -60..0 dBFS, with peak hold and a clip light."""

    FLOOR = -60.0

    def __init__(self) -> None:
        super().__init__()
        self.level_db = self.FLOOR
        self.hold_db = self.FLOOR
        self._hold_until = 0.0
        self.clipped = False
        self.setMinimumHeight(26)
        self.setToolTip(f"Guitar input level. Aim for peaks around -12 dB. CLIP lights when the input "
                        f"overloads and goes out {CLIP_HOLD_SECONDS:g} s after the last overload "
                        "(or click to reset it now).")

    def set_peak(self, peak: float, clipped: bool) -> None:
        db = 20 * math.log10(peak) if peak > 0 else self.FLOOR
        db = max(self.FLOOR, db)
        self.level_db = max(db, self.level_db - 1.2)          # falls ~36 dB/s at 30 fps
        now = time.monotonic()
        if db >= self.hold_db or now > self._hold_until:
            self.hold_db, self._hold_until = db, now + 1.5
        self.clipped = clipped
        self.update()

    def _x(self, db: float, width: float) -> float:
        return (db - self.FLOOR) / -self.FLOOR * width

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        clip_w = 48
        w, h = self.width() - clip_w - 6, self.height()
        p.fillRect(0, 0, w, h, QColor(TRACK))
        for start, end, color in ((-60, -18, "#2fa84f"), (-18, -6, "#d9b310"), (-6, 0, "#d63a3a")):
            if self.level_db > start:
                x0, x1 = self._x(start, w), self._x(min(end, self.level_db), w)
                p.fillRect(QRectF(x0, 0, x1 - x0, h), QColor(color))
        p.setPen(QPen(QColor(TEXT), 2))
        hx = self._x(self.hold_db, w)
        p.drawLine(QPointF(hx, 0), QPointF(hx, h))
        p.setPen(QColor(BG))
        for db in (-48, -36, -24, -12, -6):
            x = self._x(db, w)
            p.drawLine(QPointF(x, h - 6), QPointF(x, h))
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(6, 0, w - 12, h), Qt.AlignVCenter | Qt.AlignRight, f"{self.hold_db:.0f} dB")
        clip_rect = QRectF(w + 6, 0, clip_w, h)
        p.fillRect(clip_rect, QColor("#d63a3a" if self.clipped else TRACK))
        p.setPen(QColor(TEXT if self.clipped else MUTED))
        p.drawText(clip_rect, Qt.AlignCenter, "CLIP")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        window = self.window()
        if isinstance(window, LooperWindow):
            window.reset_clip_lights()


class LayerList(QWidget):
    """Base loop + overdub layers; undone layers greyed; the overdub in progress highlighted."""

    def __init__(self) -> None:
        super().__init__()
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(0, 0, 0, 0)
        self.layout_.setSpacing(4)
        title = QLabel("LAYERS")
        title.setStyleSheet(f"color:{MUTED}; font-weight:bold; letter-spacing:1px;")
        self.layout_.addWidget(title)
        self.rows: list[QLabel] = []
        self.empty = QLabel("Nothing recorded yet")
        self.empty.setStyleSheet(f"color:{MUTED};")
        self.layout_.addWidget(self.empty)
        self.layout_.addStretch(1)
        self._shown = None

    def refresh(self, engine: Engine | None) -> None:
        if engine is None or not engine.loop_length:
            key = None
        else:
            key = (engine.layer_count, engine.redo_count, engine.state is State.OVERDUBBING)
        if key == self._shown:
            return
        self._shown = key
        for row in self.rows:
            row.hide()                      # deleteLater alone leaves it visible until later
            self.layout_.removeWidget(row)
            row.deleteLater()
        self.rows = []
        self.empty.setVisible(key is None)
        if key is None:
            return
        layers, redo, overdubbing = key
        entries = [("Base loop", TEXT, "●")]
        entries += [(f"Overdub {i + 1}", TEXT, "●") for i in range(layers)]
        if overdubbing:
            entries.append((f"Overdub {layers + 1}  (recording…)", STATE_COLORS[State.OVERDUBBING], "●"))
        entries += [(f"Overdub {layers + i + 1}  (undone · R to redo)", MUTED, "○")
                    for i in range(redo)]
        for i, (text, color, dot) in enumerate(entries):
            row = QLabel(f"{dot}  {text}")
            row.setStyleSheet(f"color:{color}; font-size:15px;")
            self.layout_.insertWidget(1 + i, row)
            self.rows.append(row)


# ---- dialogs ------------------------------------------------------------------------

class AudioSettingsDialog(QDialog):
    def __init__(self, parent: QWidget, cfg: config_mod.Config, devices: list[Device],
                 current: Device | None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Audio settings")
        self.devices = [d for d in devices if d.max_in >= 1 and d.max_out >= 1]
        form = QFormLayout(self)

        self.device_box = QComboBox()
        for d in self.devices:
            self.device_box.addItem(d.name, d.index)
        if current and current in self.devices:
            self.device_box.setCurrentIndex(self.devices.index(current))
        form.addRow("Audio interface", self.device_box)

        self.channel_box = QSpinBox()
        self.channel_box.setRange(1, 1)
        self.channel_box.setValue(cfg.input_channel)
        form.addRow("Guitar input", self.channel_box)

        self.block_box = QComboBox()
        for size in (64, 128, 256, 512, 1024):
            self.block_box.addItem(f"{size} samples", size)
        self.block_box.setCurrentIndex(max(0, self.block_box.findData(cfg.blocksize)))
        form.addRow("Buffer size", self.block_box)

        note = QLabel("Smaller buffers mean less delay but may crackle.\n"
                      "Changing these clears the current loop.")
        note.setStyleSheet(f"color:{MUTED};")
        form.addRow(note)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

        self.device_box.currentIndexChanged.connect(self._device_changed)
        self._device_changed()
        self.channel_box.setValue(cfg.input_channel)

    def _device_changed(self) -> None:
        if self.devices:
            device = self.devices[self.device_box.currentIndex()]
            self.channel_box.setRange(1, max(1, device.max_in))

    def chosen(self) -> tuple[Device | None, int, int]:
        device = self.devices[self.device_box.currentIndex()] if self.devices else None
        return device, self.channel_box.value(), self.block_box.currentData()


CALIBRATION_HELP = {
    PLAY_ALONG.name: (
        "<b>Play along</b> — no cable needed.<br>"
        "You'll hear 16 clicks. Mute the strings with your fretting hand and strum a sharp "
        "<i>chk</i> exactly on each click. The first 4 are just to find the groove.<br>"
        "This measures the whole chain plus your own feel, which is what makes overdubs "
        "sound in time to you."),
    LOOPBACK.name: (
        "<b>Loopback cable</b> — most precise.<br>"
        "Unplug the guitar and connect a cable from the interface's output (line out or "
        "headphones) to the guitar input.<br>"
        "<b>Turn the interface's direct monitor off</b> first, or it will feed back.<br>"
        "The app plays 12 clicks and hears them come back."),
}


class CalibrationDialog(QDialog):
    """Runs a Calibrator on the engine and offers to apply the measured delay."""

    def __init__(self, window: "LooperWindow") -> None:
        super().__init__(window)
        self.window_ = window
        self.calibrator: Calibrator | None = None
        self.result: CalibrationResult | None = None
        self.setWindowTitle("Calibrate overdub timing")
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        self.play_radio = QRadioButton("Play along (no cable)")
        self.cable_radio = QRadioButton("Loopback cable")
        self.play_radio.setChecked(True)
        modes = QHBoxLayout()
        modes.addWidget(self.play_radio)
        modes.addWidget(self.cable_radio)
        modes.addStretch(1)
        layout.addLayout(modes)

        self.help = QLabel()
        self.help.setWordWrap(True)
        self.help.setTextFormat(Qt.RichText)
        self.help.setMinimumHeight(110)
        layout.addWidget(self.help)

        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        layout.addWidget(self.progress)
        self.status = QLabel(" ")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("font-size:15px;")
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("Start")
        self.apply_button = QPushButton("Apply")
        self.close_button = QPushButton("Close")
        self.apply_button.setEnabled(False)
        buttons.addStretch(1)
        for b in (self.start_button, self.apply_button, self.close_button):
            buttons.addWidget(b)
        layout.addLayout(buttons)

        self.play_radio.toggled.connect(self._mode_changed)
        self.start_button.clicked.connect(self.start)
        self.apply_button.clicked.connect(self.apply)
        self.close_button.clicked.connect(self.reject)
        self.timer = QTimer(self, interval=50)
        self.timer.timeout.connect(self._poll)
        self._mode_changed()

    @property
    def mode(self):
        return PLAY_ALONG if self.play_radio.isChecked() else LOOPBACK

    def _mode_changed(self) -> None:
        self.help.setText(CALIBRATION_HELP[self.mode.name])
        self.progress.setRange(0, self.mode.clicks)
        self.progress.setValue(0)
        self.progress.setFormat(f"%v / {self.mode.clicks} clicks")

    def start(self) -> None:
        engine = self.window_.engine
        if engine is None or engine.state is not State.IDLE:
            self.status.setText("Clear the loop first.")
            return
        self.result = None
        self.apply_button.setEnabled(False)
        self.start_button.setEnabled(False)
        self.play_radio.setEnabled(False)
        self.cable_radio.setEnabled(False)
        self.calibrator = Calibrator(engine.samplerate, self.mode, engine.beats_per_bar)
        engine.calibrator = self.calibrator
        self.status.setText("Listening…")
        self.timer.start()

    def _poll(self) -> None:
        cal = self.calibrator
        if cal is None:
            return
        self.progress.setValue(cal.clicks_played)
        if not cal.done:
            if self.mode is PLAY_ALONG:
                self.status.setText("Find the groove…" if cal.in_warmup else "Now on every click!")
            return
        self.timer.stop()
        self._stop_engine_calibration()
        self.result = cal.result()
        self.start_button.setEnabled(True)
        self.start_button.setText("Try again")
        self.play_radio.setEnabled(True)
        self.cable_radio.setEnabled(True)
        if self.result.ok:
            audio = self.window_.session.audio
            current = self.window_.engine.latency_samples / self.window_.engine.samplerate * 1000
            self.status.setText(f"{self.result.message}.\nCurrently using {current:.1f} ms. "
                                "Apply to use the measured value.")
            self.apply_button.setEnabled(True)
            self._offset = offset_for(self.result, sum(audio.latency_seconds))
        else:
            self.status.setText(self.result.message)

    def apply(self) -> None:
        if self.result and self.result.ok:
            self.window_.sync_box.setValue(self._offset)
            self.window_.save_settings()
            self.window_.note(f"Overdub timing calibrated: {self.result.delay_ms:.1f} ms")
            self.accept()

    def _stop_engine_calibration(self) -> None:
        engine = self.window_.engine
        if engine is not None and engine.calibrator is self.calibrator:
            engine.calibrator = None

    def done(self, code: int) -> None:  # called by accept/reject/close
        self.timer.stop()
        self._stop_engine_calibration()
        super().done(code)


# ---- main window ------------------------------------------------------------------

class KeyFilter(QObject):
    """Catches the looper's keys before any focused button or box sees them."""

    def __init__(self, window: "LooperWindow") -> None:
        super().__init__()
        self.window = window

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() not in (QEvent.KeyPress, QEvent.KeyRelease):
            return False
        if QApplication.activeModalWidget() is not None or not self.window.isActiveWindow():
            return False
        if event.type() == QEvent.KeyPress:
            return self.window.handle_key_press(event)
        return self.window.handle_key_release(event)


class LooperWindow(QMainWindow):
    def __init__(self, cfg: config_mod.Config, server: str, devices: list[Device],
                 session: Session | None, error: SessionError | None = None) -> None:
        super().__init__()
        self.cfg, self.server, self.devices = cfg, server, devices
        self.session = session
        self.tapper = TapTempo()
        self._note, self._note_until = "", 0.0
        self._syncing_controls = False
        self.in_clip_light = ClipLight()
        self.out_clip_light = ClipLight()
        self.drums: DrumDriver | None = DrumDriver(session.engine, cfg.drum_style) if session else None
        self._drum_row_shown = None

        self.setWindowTitle("Guitar Looper")
        self.resize(920, 720)
        self._build()

        self.clear_timer = QTimer(self, singleShot=True, interval=CLEAR_HOLD_MS)
        self.clear_timer.timeout.connect(self._clear_now)
        self.frame_timer = QTimer(self, interval=1000 // FPS)
        self.frame_timer.timeout.connect(self.refresh)
        self.frame_timer.start()
        self.stall_timer = QTimer(self, interval=1000)
        self.stall_timer.timeout.connect(self._check_stalled)
        self.stall_timer.start()

        self._load_controls()
        if error:
            self._show_error(error)
        self.refresh()

    @property
    def engine(self) -> Engine | None:
        return self.session.engine if self.session else None

    # -- layout --

    def _build(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(16, 16, 16, 10)
        outer.setSpacing(12)

        self.banner = QLabel()
        self.banner.setAlignment(Qt.AlignCenter)
        self.banner.setMinimumHeight(64)
        outer.addWidget(self.banner)

        self.hint = QLabel()
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.setStyleSheet(f"color:{TEXT}; font-size:15px;")
        outer.addWidget(self.hint)

        middle = QHBoxLayout()
        middle.setSpacing(24)
        self.ring = LoopRing()
        middle.addWidget(self.ring, 3)
        side = QVBoxLayout()
        self.layers = LayerList()
        side.addWidget(self.layers, 1)
        self.export_button = QPushButton("Export WAV…")
        self.export_button.clicked.connect(self.export_wav)
        self.export_button.setFocusPolicy(Qt.NoFocus)
        side.addWidget(self.export_button)
        middle.addLayout(side, 2)
        outer.addLayout(middle, 1)

        # Drums: a separate track next to the loop.
        drums_row = QHBoxLayout()
        drums_row.setSpacing(10)
        self.drums_button = QPushButton()
        self.drums_button.setToolTip("Drums on/off (D). While READY they play so you can jam; "
                                     "Space then records from the next bar line.")
        self.style_box = QComboBox()
        for pattern in drum_presets.PRESETS:
            self.style_box.addItem(pattern.name, pattern.key)
        self.style_box.setToolTip("Groove. Changing it while the drums play switches on the next bar line.")
        self.fill_button = QPushButton("Fill\nF")
        self.fill_button.setToolTip("Play a fill in the next bar, then a crash on the downbeat (F)")
        lo, hi = DRUM_VOLUME_RANGE_DB
        self.drum_slider = QSlider(Qt.Horizontal)
        self.drum_slider.setRange(int(lo), int(hi))
        self.drum_slider.setPageStep(3)
        self.drum_slider.setToolTip("Drum volume")
        self.drum_label = QPushButton()
        self.drum_label.setFlat(True)
        self.drum_label.setMinimumWidth(70)
        self.drum_label.setToolTip("Reset to -10 dB")
        drums_title = QLabel("DRUMS")
        drums_title.setStyleSheet(f"color:{MUTED}; font-weight:bold; letter-spacing:1px;")
        drums_row.addWidget(drums_title)
        drums_row.addWidget(self.drums_button, 2)
        drums_row.addWidget(self.style_box, 3)
        drums_row.addWidget(self.fill_button, 1)
        drums_row.addWidget(QLabel("Volume"))
        drums_row.addWidget(self.drum_slider, 3)
        drums_row.addWidget(self.drum_label)
        for w in (self.drums_button, self.style_box, self.fill_button, self.drum_slider, self.drum_label):
            w.setFocusPolicy(Qt.NoFocus)
        for b in (self.drums_button, self.fill_button):
            b.setMinimumHeight(48)
        self.drums_button.clicked.connect(self.toggle_drums)
        self.fill_button.clicked.connect(self.play_fill)
        self.style_box.currentIndexChanged.connect(self._drum_style_changed)
        self.drum_slider.valueChanged.connect(self._drum_volume_changed)
        self.drum_label.clicked.connect(lambda: self.drum_slider.setValue(-10))
        outer.addLayout(drums_row)

        # Transport: everything the keyboard does, for the mouse.
        transport = QHBoxLayout()
        transport.setSpacing(10)
        self.main_button = QPushButton()
        self.stop_button = QPushButton()
        self.undo_button = QPushButton()
        self.redo_button = QPushButton("↷  Redo\nR")
        self.clear_button = QPushButton("✕  Clear\nhold Esc")
        self.main_button.clicked.connect(lambda: self.engine and self.engine.press())
        self.stop_button.clicked.connect(lambda: self.engine and self.engine.stop_play())
        self.undo_button.clicked.connect(lambda: self.engine and self.engine.undo())
        self.redo_button.clicked.connect(lambda: self.engine and self.engine.redo())
        self.clear_button.clicked.connect(self._clear_clicked)
        transport.addWidget(self.main_button, 3)
        for b in (self.stop_button, self.undo_button, self.redo_button, self.clear_button):
            transport.addWidget(b, 1)
        for b in (self.main_button, self.stop_button, self.undo_button, self.redo_button, self.clear_button):
            b.setFocusPolicy(Qt.NoFocus)      # Space must stay the footswitch, not "click" a button
            b.setMinimumHeight(62)
        for b in (self.stop_button, self.undo_button, self.redo_button, self.clear_button):
            b.setStyleSheet("QPushButton { font-size:15px; }")
        self.main_button.setToolTip("Same as the Space bar")
        self._transport_shown = None
        outer.addLayout(transport)

        meter_row = QHBoxLayout()
        label = QLabel("Input")
        label.setStyleSheet(f"color:{MUTED}; font-weight:bold;")
        meter_row.addWidget(label)
        self.meter = LevelMeter()
        meter_row.addWidget(self.meter, 1)
        self.out_clip = QLabel("OUT CLIP")
        self.out_clip.setToolTip("Stacked layers got too loud and were limited. Play overdubs softer.")
        meter_row.addWidget(self.out_clip)
        outer.addLayout(meter_row)

        panel = QWidget()
        panel.setObjectName("panel")
        panel.setAttribute(Qt.WA_StyledBackground, True)
        panel.setStyleSheet(f"#panel {{ background:{PANEL}; border-radius:8px; }}")
        grid = QGridLayout(panel)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(14)

        self.bpm_box = QDoubleSpinBox(decimals=1, minimum=30, maximum=300, singleStep=1)
        self.bpm_box.setSuffix(" BPM")
        self.tap_button = QPushButton("Tap")
        self.beats_box = QComboBox()
        for n in BEATS_PER_BAR_CHOICES:
            self.beats_box.addItem(f"{n}/4", n)
        self.count_box = QComboBox()
        for n, text in ((0, "No count-in"), (1, "1 bar count-in"), (2, "2 bar count-in")):
            self.count_box.addItem(text, n)
        self.snap_box = QComboBox()
        for mode, text in (("bar", "Snap to bar"), ("beat", "Snap to beat"), ("off", "No snapping")):
            self.snap_box.addItem(text, mode)
        self.click_rec_box = QCheckBox("Click while recording")
        self.click_play_box = QCheckBox("Metronome while playing (K)")
        self.monitor_box = QCheckBox("Monitor through app (M)")
        self.monitor_box.setToolTip("Hear the guitar through the computer. Your interface's "
                                    "direct monitor is better: it has no delay.")
        self.sync_box = QDoubleSpinBox(decimals=0, minimum=-200, maximum=200, singleStep=1)
        self.sync_box.setPrefix("Overdub sync ")
        self.sync_box.setSuffix(" ms")
        self.sync_box.setToolTip("If overdubs sound late, raise this ( ] key ); if early, lower it ( [ key ).")
        self.settings_button = QPushButton("Audio settings…")
        self.calibrate_button = QPushButton("Calibrate…")
        self.calibrate_button.setToolTip("Measure the real delay so overdubs land exactly in time")

        grid.addWidget(QLabel("Tempo"), 0, 0)
        grid.addWidget(self.bpm_box, 0, 1)
        grid.addWidget(self.tap_button, 0, 2)
        grid.addWidget(self.beats_box, 0, 3)
        grid.addWidget(self.count_box, 0, 4)
        grid.addWidget(self.snap_box, 0, 5)
        grid.addWidget(self.click_rec_box, 1, 0, 1, 2)
        grid.addWidget(self.click_play_box, 1, 2, 1, 2)
        grid.addWidget(self.monitor_box, 1, 4)
        grid.addWidget(self.sync_box, 1, 5)
        grid.addWidget(self.settings_button, 0, 6)
        grid.addWidget(self.calibrate_button, 1, 6)

        lo, hi = LOOP_VOLUME_RANGE_DB
        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setRange(int(lo), int(hi))
        self.volume_slider.setPageStep(3)
        self.volume_slider.setTickPosition(QSlider.TicksBelow)
        self.volume_slider.setTickInterval(6)
        self.volume_slider.setFocusPolicy(Qt.NoFocus)
        self.volume_slider.setToolTip("Playback level of the loop, to match your live sound (↑ / ↓). "
                                      "Click the number to reset to 0 dB.")
        self.volume_label = QPushButton()
        self.volume_label.setFlat(True)
        self.volume_label.setFocusPolicy(Qt.NoFocus)
        self.volume_label.setToolTip("Reset to 0 dB")
        self.volume_label.setMinimumWidth(70)
        grid.addWidget(QLabel("Loop volume"), 2, 0)
        grid.addWidget(self.volume_slider, 2, 1, 1, 4)
        grid.addWidget(self.volume_label, 2, 5, Qt.AlignLeft)
        outer.addWidget(panel)

        # Mouse-only controls never take keyboard focus (so Space stays the footswitch);
        # spin boxes take focus on click so numbers can be typed.
        for w in (self.tap_button, self.beats_box, self.count_box, self.snap_box, self.click_rec_box,
                  self.click_play_box, self.monitor_box, self.settings_button, self.calibrate_button):
            w.setFocusPolicy(Qt.NoFocus)
        for w in (self.bpm_box, self.sync_box):
            w.setFocusPolicy(Qt.ClickFocus)
            w.setButtonSymbols(QDoubleSpinBox.NoButtons)   # type a value, or use the keys
            w.editingFinished.connect(lambda: self.setFocus())

        self.bpm_box.valueChanged.connect(self._bpm_changed)
        self.tap_button.clicked.connect(self.tap_tempo)
        self.beats_box.currentIndexChanged.connect(self._beats_changed)
        self.count_box.currentIndexChanged.connect(self._count_changed)
        self.snap_box.currentIndexChanged.connect(self._snap_changed)
        self.click_rec_box.toggled.connect(self._click_rec_changed)
        self.click_play_box.toggled.connect(self._click_play_changed)
        self.monitor_box.toggled.connect(self._monitor_changed)
        self.sync_box.valueChanged.connect(self._sync_changed)
        self.volume_slider.valueChanged.connect(self._volume_changed)
        self.volume_label.clicked.connect(lambda: self.volume_slider.setValue(0))
        self.settings_button.clicked.connect(self.open_settings)
        self.calibrate_button.clicked.connect(self.open_calibration)

        keys = QLabel(KEY_HELP)
        keys.setWordWrap(True)
        keys.setAlignment(Qt.AlignCenter)
        keys.setStyleSheet(f"color:{MUTED}; font-size:12px;")
        outer.addWidget(keys)

        self.device_label = QLabel()
        self.device_label.setStyleSheet(f"color:{MUTED};")
        self.statusBar().addWidget(self.device_label, 1)
        self.setFocusPolicy(Qt.StrongFocus)

    # -- controls <-> engine --

    def _load_controls(self) -> None:
        """Put the engine's (or saved) settings into the controls without echoing back."""
        e = self.engine
        self._syncing_controls = True
        try:
            self.bpm_box.setValue(e.bpm if e else self.cfg.bpm)
            bpb = e.beats_per_bar if e else self.cfg.beats_per_bar
            self.beats_box.setCurrentIndex(max(0, self.beats_box.findData(bpb)))
            count = e.count_in_bars if e else self.cfg.count_in_bars
            self.count_box.setCurrentIndex(max(0, self.count_box.findData(count)))
            snap = e.snap if e else self.cfg.snap
            self.snap_box.setCurrentIndex(max(0, self.snap_box.findData(snap)))
            self.click_rec_box.setChecked(e.click_while_recording if e else self.cfg.click_while_recording)
            self.click_play_box.setChecked(e.click_while_playing if e else self.cfg.click_while_playing)
            self.monitor_box.setChecked(e.monitor if e else self.cfg.monitor)
            offset = self.session.audio.latency_offset_ms if self.session else self.cfg.latency_offset_ms
            self.sync_box.setValue(offset)
            volume = e.loop_volume_db if e else self.cfg.loop_volume_db
            self.volume_slider.setValue(round(volume))
            self._show_volume(volume)
            style = self.drums.style if self.drums else self.cfg.drum_style
            self.style_box.setCurrentIndex(max(0, self.style_box.findData(style)))
            drum_db = e.drum_volume_db if e else self.cfg.drum_volume_db
            self.drum_slider.setValue(round(drum_db))
            self._show_drum_volume(drum_db)
        finally:
            self._syncing_controls = False

    def _bpm_changed(self, value: float) -> None:
        if not self._syncing_controls and self.engine:
            self.engine.set_tempo(clamp_bpm(value))

    def _beats_changed(self) -> None:
        if not self._syncing_controls and self.engine:
            self.engine.set_tempo(self.engine.bpm, self.beats_box.currentData())

    def _count_changed(self) -> None:
        if not self._syncing_controls and self.engine:
            self.engine.count_in_bars = self.count_box.currentData()

    def _snap_changed(self) -> None:
        if not self._syncing_controls and self.engine:
            self.engine.snap = self.snap_box.currentData()

    def _click_rec_changed(self, on: bool) -> None:
        if not self._syncing_controls and self.engine:
            self.engine.click_while_recording = on

    def _click_play_changed(self, on: bool) -> None:
        if not self._syncing_controls and self.engine:
            self.engine.click_while_playing = on

    def _monitor_changed(self, on: bool) -> None:
        if not self._syncing_controls and self.engine:
            self.engine.monitor = on

    def _show_volume(self, db: float) -> None:
        self.volume_label.setText(f"{db:+.0f} dB" if db else "0 dB")

    def _volume_changed(self, value: int) -> None:
        self._show_volume(value)
        if not self._syncing_controls and self.engine:
            self.engine.loop_volume_db = value

    def _show_drum_volume(self, db: float) -> None:
        self.drum_label.setText(f"{db:+.0f} dB" if db else "0 dB")

    def _drum_volume_changed(self, value: int) -> None:
        self._show_drum_volume(value)
        if not self._syncing_controls and self.engine:
            self.engine.drum_volume_db = value

    def _drum_style_changed(self) -> None:
        if self._syncing_controls:
            return
        key = self.style_box.currentData()
        self.cfg.drum_style = key
        e = self.engine
        if not self.drums or not e:
            return
        self.drums.set_style(key)
        pattern = drum_presets.get(key)
        if pattern.beats_per_bar != 4 and pattern.beats_per_bar != e.beats_per_bar:
            if e.state is State.IDLE:     # e.g. a waltz: switch to its meter
                self.beats_box.setCurrentIndex(max(0, self.beats_box.findData(pattern.beats_per_bar)))
                self.note(f"{pattern.name}: switched to {pattern.beats_per_bar}/4")
                return
        if pattern.beats_per_bar != e.beats_per_bar:
            self.note(f"{pattern.name}, adapted to {e.beats_per_bar}/4")
        elif e.drums_playing:
            self.note(f"{pattern.name} from the next bar")

    def toggle_drums(self) -> None:
        e = self.engine
        if not e or not self.drums or e.calibrator is not None:
            return
        on = self.drums.toggle()
        if on and e.snap == "off":
            self.snap_box.setCurrentIndex(self.snap_box.findData("bar"))
            self.note("Drums on · loops now snap to the bar so the drums stay in time")
        elif on and e.loop_length and not e.loop_beats:
            self.note("Drums on · this loop isn't on the beat, so the drums can't lock to it")
        elif on and e.state is State.STOPPED:
            self.note("Drums on · they start when you press Play")
        else:
            self.note(f"Drums {'on' if on else 'off'}")

    def play_fill(self) -> None:
        e = self.engine
        if e and e.drums_playing:
            e.fill()
            self.note("Fill on the next bar")

    def _sync_changed(self, value: float) -> None:
        if not self._syncing_controls and self.session:
            self.session.audio.set_latency_offset(value)
            ms = self.engine.latency_samples / self.engine.samplerate * 1000
            self.note(f"Overdub timing correction {ms:.0f} ms")

    # -- actions --

    def note(self, text: str) -> None:
        self._note, self._note_until = text, time.monotonic() + NOTE_SECONDS

    def tap_tempo(self) -> None:
        if not self.engine or self.engine.state is not State.IDLE:
            self.note("Clear the loop first to change tempo")
            return
        bpm = self.tapper.tap(time.monotonic())
        if bpm is None:
            self.note("Tap again…")
        else:
            self.bpm_box.setValue(bpm)
            self.note(f"Tapped {bpm:g} BPM")

    def export_wav(self) -> None:
        e = self.engine
        if not e or not e.loop_length:
            self.note("Nothing to export yet")
            return
        audio = e.mix.copy()
        if e.current is not None:
            audio += e.current
        ds = e.drum_set
        drums = ds.track_for(e.loop_length) if ds is not None and e.drums_on else None
        if drums is not None and drums.loop_length == e.loop_length:
            answer = QMessageBox.question(
                self, "Export loop", "Include the drums in the file?",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Yes)
            if answer == QMessageBox.Cancel:
                return
            if answer == QMessageBox.Yes:
                audio = mix_with_drums(audio, e.loop_gain, drums.audio, e.drum_gain)
        path, _ = QFileDialog.getSaveFileName(self, "Export loop", "loop.wav", "WAV audio (*.wav)")
        if not path:
            return
        import soundfile

        try:
            soundfile.write(path, audio.clip(-1.0, 1.0), e.samplerate, subtype="PCM_24")
        except Exception as err:  # bad path, disk full...
            QMessageBox.warning(self, "Export failed", str(err))
            return
        self.note(f"Saved {path}")

    def _clear_clicked(self) -> None:
        if self.engine and self.engine.state is not State.IDLE:
            if QMessageBox.question(self, "Clear loop", "Clear the loop and all layers?") \
                    == QMessageBox.Yes:
                self._clear_now()

    def _clear_now(self) -> None:
        if self.engine:
            self.engine.clear()
            self.note("Cleared")

    def open_settings(self) -> None:
        if self.engine and self.engine.state is not State.IDLE:
            if QMessageBox.question(self, "Audio settings",
                                    "Changing audio settings clears the loop. Continue?") != QMessageBox.Yes:
                return
        dialog = AudioSettingsDialog(self, self.cfg, self.devices,
                                     self.session.device if self.session else None)
        if dialog.exec() != QDialog.Accepted:
            return
        device, channel, blocksize = dialog.chosen()
        if device is None:
            return
        self._close_session()
        self.cfg.device, self.cfg.output_device = device.name, None
        self.cfg.input_channel, self.cfg.blocksize = channel, blocksize
        self._open_session()

    def open_calibration(self) -> None:
        if not self.engine:
            return
        if self.engine.state is not State.IDLE:
            self.note("Clear the loop first (hold Esc) to calibrate")
            return
        CalibrationDialog(self).exec()

    def save_settings(self) -> None:
        if self.session:
            remember(self.cfg, self.session)
        config_mod.save(self.cfg)

    def _close_session(self) -> None:
        if self.session:
            remember(self.cfg, self.session)
            try:
                self.session.audio.stop()
            except Exception:
                pass
            self.session = None
            self.drums = None

    def _open_session(self) -> None:
        try:
            self.session = open_session(self.cfg, self.server, self.devices)
            self.drums = DrumDriver(self.session.engine, self.cfg.drum_style)
            self.session.audio.start()
        except SessionError as err:
            self.session = self.drums = None
            self._show_error(err)
            return
        except Exception as err:  # PortAudio errors on start
            self.session = self.drums = None
            self._show_error(SessionError(str(err)))
            return
        remember(self.cfg, self.session)
        config_mod.save(self.cfg)
        self._load_controls()
        for n in self.session.notes:
            self.note(n)

    def _show_error(self, err: SessionError) -> None:
        text = str(err) + (f"\n\n{err.hint}" if err.hint else "")
        QMessageBox.warning(self, "Audio problem", text + "\n\nOpen Audio settings to choose a device.")

    def _check_stalled(self) -> None:
        if self.session and self.session.audio.check_stalled():
            self.note("Audio stalled and was restarted")

    # -- keys --

    def handle_key_press(self, event) -> bool:
        key, mods = event.key(), event.modifiers()
        e = self.engine
        typing = isinstance(QApplication.focusWidget(), (QSpinBox, QDoubleSpinBox))
        if typing and key not in (Qt.Key_Space, Qt.Key_Escape):
            return False   # let the box take digits, arrows, Enter
        if event.isAutoRepeat():
            # Holding a key must not re-trigger it (holding Space would toggle overdub).
            return key in (Qt.Key_Space, Qt.Key_Escape, Qt.Key_U, Qt.Key_R, Qt.Key_S)
        ctrl = bool(mods & Qt.ControlModifier)
        if ctrl and key == Qt.Key_E:
            self.export_wav()
            return True
        if ctrl and key == Qt.Key_Z:
            if e:
                (e.redo if mods & Qt.ShiftModifier else e.undo)()
            return True
        if ctrl or mods & Qt.AltModifier:
            return False
        if key == Qt.Key_Escape:
            if e and e.state is not State.IDLE:
                self.clear_timer.start()
                self.note("Keep holding Esc to clear…")
            return True
        if e is None:
            return False
        if key == Qt.Key_Space:
            e.press()
        elif key in (Qt.Key_U, Qt.Key_Backspace):
            e.undo()
            self.note("Undo")
        elif key == Qt.Key_R:
            e.redo()
            self.note("Redo")
        elif key in (Qt.Key_S, Qt.Key_Return, Qt.Key_Enter):
            e.stop_play()
        elif key == Qt.Key_K:
            self.click_play_box.toggle()
            self.note(f"Metronome {'on' if self.click_play_box.isChecked() else 'off'}")
        elif key == Qt.Key_M:
            self.monitor_box.toggle()
            self.note(f"Monitor {'on' if self.monitor_box.isChecked() else 'off'}")
        elif key == Qt.Key_T:
            self.tap_tempo()
        elif key == Qt.Key_D:
            self.toggle_drums()
        elif key == Qt.Key_F:
            self.play_fill()
        elif key in (Qt.Key_Plus, Qt.Key_Equal, Qt.Key_Minus, Qt.Key_Underscore):
            if e.state is not State.IDLE:
                self.note("Clear the loop first to change tempo")
            else:
                step = 1 if key in (Qt.Key_Plus, Qt.Key_Equal) else -1
                self.bpm_box.setValue(clamp_bpm(self.bpm_box.value() + step))
        elif key in (Qt.Key_Up, Qt.Key_Down):
            step = 1 if key == Qt.Key_Up else -1
            self.volume_slider.setValue(self.volume_slider.value() + step)
            self.note(f"Loop volume {self.volume_label.text()}")
        elif key in (Qt.Key_BracketLeft, Qt.Key_BracketRight):
            step = 1 if key == Qt.Key_BracketRight else -1
            self.sync_box.setValue(self.sync_box.value() + step)
        else:
            return False
        return True

    def handle_key_release(self, event) -> bool:
        if event.key() == Qt.Key_Escape and not event.isAutoRepeat():
            if self.clear_timer.isActive():
                self.clear_timer.stop()
                self.note("Hold Esc for a second to clear")
            return True
        return False

    # -- redraw --

    def refresh(self) -> None:
        e = self.engine
        if self.drums:
            self.drums.update()
        state = e.state if e else State.IDLE
        color = STATE_COLORS[state] if e else MUTED
        title = STATE_TITLES[state] if e else "NO AUDIO"
        self.banner.setText(title)
        self.banner.setStyleSheet(
            f"background:{color}; color:white; font-size:30px; font-weight:bold; "
            f"letter-spacing:3px; border-radius:10px;")

        if self._note and time.monotonic() < self._note_until:
            self.hint.setText(self._note)
        else:
            self._note = ""
            hint = STATE_HINTS[state] if e else "Open Audio settings to choose your interface"
            if e and state is State.IDLE and e.drums_playing:
                hint = DRUMS_HINT
            self.hint.setText(hint)

        self.ring.engine = e
        self.ring.update()
        self.layers.refresh(e)

        now = time.monotonic()
        clipped_in, clipped_out = e.take_clips() if e else (False, False)
        in_lit = self.in_clip_light.update(clipped_in, now)
        out_clip = self.out_clip_light.update(clipped_out, now)
        self.meter.set_peak(e.take_input_peak() if e else 0.0, in_lit)
        self.out_clip.setStyleSheet(
            f"color:{'white' if out_clip else MUTED}; background:{'#d63a3a' if out_clip else 'transparent'};"
            "padding:3px 6px; border-radius:4px; font-weight:bold;")

        idle = bool(e) and state is State.IDLE
        for w in (self.bpm_box, self.tap_button, self.beats_box, self.count_box, self.snap_box,
                  self.calibrate_button):
            w.setEnabled(idle)
        has_loop = bool(e and e.loop_length)
        self.export_button.setEnabled(has_loop)
        self._refresh_transport(transport_info(e))
        self._refresh_drum_row(e)
        if e and idle and abs(self.bpm_box.value() - e.bpm) > 0.05 and not self.bpm_box.hasFocus():
            self._syncing_controls = True
            self.bpm_box.setValue(e.bpm)
            self._syncing_controls = False

        if self.session:
            s = self.session
            ms = e.latency_samples / e.samplerate * 1000
            text = (f"{s.device.name} · input {s.channel} · {e.samplerate / 1000:g} kHz · "
                    f"overdub sync {ms:.0f} ms")
            if e.status_errors:
                text += f" · {e.status_errors} dropout(s)"
            self.device_label.setText(text)
        else:
            self.device_label.setText("No audio device")

    def _refresh_drum_row(self, e: Engine | None) -> None:
        on = bool(e and e.drums_on)
        has_fill = bool(e and e.drum_set is not None and e.drum_set.fill is not None)
        shown = (bool(e), on, bool(e and e.drums_playing) and has_fill, bool(e and e.fill_pending))
        if shown == self._drum_row_shown:
            return
        self._drum_row_shown = shown
        has_engine, on, can_fill, pending = shown
        self.drums_button.setEnabled(has_engine)
        self.drums_button.setText("■  Drums\nD" if on else "▶  Drums\nD")
        self.drums_button.setStyleSheet(
            f"QPushButton {{ background:{DRUM_COLOR}; color:white; font-weight:bold; border-radius:8px; }}"
            if on else "")
        self.fill_button.setEnabled(can_fill and not pending)
        self.fill_button.setText("Fill on next bar…" if pending else "Fill\nF")

    def reset_clip_lights(self) -> None:
        if self.engine:
            self.engine.take_clips()
        self.in_clip_light.reset()
        self.out_clip_light.reset()

    def _refresh_transport(self, t: Transport) -> None:
        if t == self._transport_shown:
            return                            # unchanged: don't restyle 30 times a second
        self._transport_shown = t
        self.main_button.setText(t.main)
        self.main_button.setEnabled(t.main_enabled)
        self.main_button.setStyleSheet(
            f"QPushButton {{ background:{t.main_color}; color:white; font-size:19px; font-weight:bold;"
            f" border-radius:10px; }} QPushButton:disabled {{ background:{TRACK}; color:{MUTED}; }}"
            f" QPushButton:pressed {{ background:{TEXT}; color:{BG}; }}")
        self.stop_button.setText(t.stop)
        self.stop_button.setEnabled(t.stop_enabled)
        self.undo_button.setText(t.undo)
        self.undo_button.setEnabled(t.undo_enabled)
        self.redo_button.setEnabled(t.redo_enabled)
        self.clear_button.setEnabled(t.clear_enabled)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._close_session()
        config_mod.save(self.cfg)
        super().closeEvent(event)


def mix_with_drums(loop: np.ndarray, loop_gain: float, drums: np.ndarray, drum_gain: float) -> np.ndarray:
    """The loop (repeated to cover the whole drum cycle) plus the drums, at their volumes.

    Scaled down if the sum would clip, so the file sounds like what you heard.
    """
    repeats = len(drums) // len(loop)
    out = np.tile(loop * loop_gain, repeats) + drums * drum_gain
    peak = float(np.max(np.abs(out))) if len(out) else 0.0
    if peak > 1.0:
        out *= 0.99 / peak
    return out.astype(np.float32)


def qt_problem() -> str | None:
    """A known-broken PySide6/Python combination, described, or None if fine."""
    import PySide6

    version = tuple(int(x) for x in PySide6.__version__.split(".")[:2])
    if version >= (6, 12) and sys.version_info < (3, 12):
        return (f"PySide6 {PySide6.__version__} crashes on Python {sys.version_info.major}."
                f"{sys.version_info.minor}. Fix it with:  .venv/bin/pip install 'PySide6-Essentials<6.12'")
    return None


def apply_dark_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    for role, color in (
        (QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, "#2a3038"),
        (QPalette.AlternateBase, TRACK), (QPalette.Text, TEXT), (QPalette.Button, "#333a44"),
        (QPalette.ButtonText, TEXT), (QPalette.Highlight, "#3d7bd9"), (QPalette.HighlightedText, "white"),
        (QPalette.ToolTipBase, PANEL), (QPalette.ToolTipText, TEXT), (QPalette.PlaceholderText, MUTED),
    ):
        palette.setColor(role, QColor(color))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor(MUTED))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(MUTED))
    palette.setColor(QPalette.Disabled, QPalette.WindowText, QColor(MUTED))
    app.setPalette(palette)
    font = app.font()
    font.setPointSize(max(font.pointSize(), 11))
    app.setFont(font)


def build_window(cfg: config_mod.Config, server: str, devices: list[Device]) -> LooperWindow:
    try:
        session = open_session(cfg, server, devices)
        error = None
    except SessionError as err:
        session, error = None, err
    window = LooperWindow(cfg, server, devices, session, error)
    if session:
        remember(cfg, session)
        config_mod.save(cfg)
        for n in session.notes:
            window.note(n)
    return window


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = config_mod.load()
    apply_args(cfg, args)
    # argv[0] and the app name become the X11 window class, which GNOME matches to
    # StartupWMClass in guitar-looper.desktop to show the right icon in the dock.
    app = QApplication(["guitar-looper"])
    app.setApplicationName("guitar-looper")
    app.setApplicationDisplayName("Guitar Looper")
    app.setDesktopFileName("guitar-looper")      # the same, for Wayland
    icon = Path(__file__).resolve().parent.parent / "assets" / "guitar-looper.svg"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    apply_dark_theme(app)

    server, devices = prepare_audio(cfg)
    window = build_window(cfg, server, devices)
    key_filter = KeyFilter(window)
    app.installEventFilter(key_filter)
    if window.session:
        try:
            window.session.audio.start()
        except Exception as err:
            window.session = None
            window._show_error(SessionError(f"Couldn't start audio: {err}"))
    window.show()
    return app.exec()
