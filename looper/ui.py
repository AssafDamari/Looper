"""The looper window (PySide6).

The window never touches audio directly: it sends commands to the engine and
redraws from the engine's state ~30 times a second.

Layout (wide window): Session settings on the left, the loop ring and the
transport in the middle (drums under them), the mixer on the right. In a
narrow window the loop goes on top and the two side cards sit under it.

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
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStyle,
    QStyleOptionButton,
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
ASSETS = (Path(__file__).resolve().parent.parent / "assets").as_posix()
WIDE_MIN_WIDTH = 1100
AUDIO_SWITCH_INTERVAL = 0.0005   # seconds; see main()          # narrower than this: side cards move under the loop
CLICK_VOLUME_RANGE_DB = (-30.0, 0.0)
CLICK_RESET_DB = -6.0
LOOP_RESET_DB = 0.0
DRUM_RESET_DB = -10.0

# ---- theme -----------------------------------------------------------------------

BG = "#111720"           # window
SURFACE = "#1a2230"      # cards
SURFACE_HI = "#202a3b"   # the ring's face
RAISED = "#243044"       # buttons, inputs
RAISED_HI = "#2d3b52"    # hover
BORDER = "#2c384c"
BORDER_HI = "#3d4d66"
TRACK = "#273246"        # empty ring, meter and fader tracks
TEXT = "#e6edf5"
MUTED = "#8593a6"
DIM = "#56637a"          # disabled text
ACCENT = "#2dd4bf"       # teal
ACCENT_BG = "#173f45"
DRUM_COLOR = "#a78bfa"
CLICK_COLOR = "#94a3b8"
CLIP_COLOR = "#ef4444"
METER_COLORS = ((-60, -18, "#22c55e"), (-18, -6, "#eab308"), (-6, 0, "#ef4444"))

STATE_COLORS = {
    State.IDLE: "#64748b",
    State.COUNT_IN: "#f5b83d",
    State.RECORDING: "#ef4444",
    State.PLAYING: "#22c55e",
    State.OVERDUBBING: "#f97316",
    State.STOPPED: "#3b82f6",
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
DRUMS_HINT = "Drums are playing · Space: record from the next bar   ·   F: fill   ·   S or D: stop drums"
KEY_ROWS = (
    ("Space", "Record · close the loop · overdub on/off"),
    ("S  or  Enter", "Stop / play"),
    ("U  or  Backspace", "Undo (while overdubbing: throw the overdub away)"),
    ("R", "Redo"),
    ("Esc (hold 1 s)", "Clear everything"),
    ("D", "Drums on/off"),
    ("F", "Drum fill on the next bar"),
    ("+  /  −", "Tempo"),
    ("T", "Tap tempo"),
    ("↑  /  ↓", "Loop volume"),
    ("K", "Metronome while playing"),
    ("M", "Monitor through the app"),
    ("[  /  ]", "Overdub sync −/+ 1 ms"),
    ("Ctrl+E", "Export the loop to WAV"),
)


def stylesheet() -> str:
    return f"""
QWidget {{ color:{TEXT}; }}
QMainWindow, QDialog, QWidget#root {{ background:{BG}; }}
QScrollArea {{ background:{BG}; border:none; }}
QFrame#card {{ background:{SURFACE}; border:1px solid {BORDER}; border-radius:14px; }}
QFrame#sep {{ background:{BORDER}; border:none; max-height:1px; min-height:1px; }}
QLabel {{ background:transparent; }}
QLabel#cardTitle {{ color:{MUTED}; font-size:11px; font-weight:bold; letter-spacing:1.5px; }}
QLabel#field {{ color:{MUTED}; font-size:12px; }}
QLabel#appTitle {{ font-size:17px; font-weight:bold; }}
QLabel#logo {{ color:{ACCENT}; font-size:18px; }}
QLabel#pill {{ background:{RAISED}; border:1px solid {BORDER}; border-radius:13px;
               padding:4px 12px; color:{MUTED}; }}
QLabel#hint {{ color:{TEXT}; font-size:14px; }}
QLabel#stripTitle {{ color:{MUTED}; font-size:11px; font-weight:bold; letter-spacing:1px; }}
QLabel#readout {{ color:{MUTED}; font-size:12px; }}
QLabel#unit {{ color:{MUTED}; font-size:11px; font-weight:bold; letter-spacing:1px; }}
QLabel#kbd {{ background:{RAISED}; border:1px solid {BORDER_HI}; border-radius:6px; padding:2px 8px;
              color:{TEXT}; font-weight:bold; }}
QLabel#chip {{ background:{RAISED}; border:1px solid {BORDER}; border-radius:11px; padding:2px 10px; }}
QLabel#chipRec {{ background:#3a2616; border:1px solid {STATE_COLORS[State.OVERDUBBING]};
                  border-radius:11px; padding:2px 10px; color:{STATE_COLORS[State.OVERDUBBING]}; }}
QLabel#chipUndone {{ background:transparent; border:1px dashed {BORDER_HI}; border-radius:11px;
                     padding:2px 10px; color:{DIM}; }}
QPushButton {{ background:{RAISED}; border:1px solid {BORDER}; border-radius:8px; padding:6px 14px; }}
QPushButton:hover {{ background:{RAISED_HI}; border-color:{BORDER_HI}; }}
QPushButton:pressed {{ background:{BORDER}; }}
QPushButton:disabled {{ color:{DIM}; background:{SURFACE}; border-color:{BORDER}; }}
QPushButton[role="ghost"] {{ background:transparent; border-color:transparent; color:{MUTED}; }}
QPushButton[role="ghost"]:hover {{ background:{RAISED}; color:{TEXT}; }}
QPushButton[role="ghost"]:disabled {{ color:{DIM}; }}
QPushButton[role="round"] {{ border-radius:17px; padding:0; min-width:34px; max-width:34px;
                             min-height:34px; max-height:34px; font-size:18px; font-weight:bold; }}
QPushButton[role="value"] {{ background:transparent; border:none; color:{MUTED}; font-size:12px; padding:2px; }}
QPushButton[role="value"]:hover {{ color:{TEXT}; }}
QFrame#seg {{ background:{BG}; border:1px solid {BORDER}; border-radius:9px; }}
QPushButton[role="seg"] {{ background:transparent; border:none; border-radius:6px; padding:5px 4px;
                           color:{MUTED}; min-width:26px; }}
QPushButton[role="seg"]:hover {{ color:{TEXT}; background:{RAISED}; }}
QPushButton[role="seg"]:checked {{ background:{ACCENT_BG}; color:{ACCENT}; font-weight:bold; }}
QPushButton[role="seg"]:disabled {{ color:{DIM}; }}
QPushButton[role="seg"]:checked:disabled {{ background:{RAISED}; color:{MUTED}; }}
QComboBox {{ background:{RAISED}; border:1px solid {BORDER}; border-radius:8px; padding:6px 10px; }}
QComboBox:hover {{ border-color:{BORDER_HI}; }}
QComboBox::drop-down {{ border:none; width:28px; }}
QComboBox::down-arrow {{ image:url("{ASSETS}/chevron-down.svg"); width:12px; height:8px; }}
QComboBox:disabled {{ color:{DIM}; background:{SURFACE}; }}
QComboBox QAbstractItemView {{ background:{RAISED}; border:1px solid {BORDER_HI}; outline:0;
                               selection-background-color:{ACCENT_BG}; selection-color:{TEXT}; }}
QAbstractSpinBox {{ background:{RAISED}; border:1px solid {BORDER}; border-radius:8px; padding:4px 8px; }}
QAbstractSpinBox:focus {{ border-color:{ACCENT}; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ subcontrol-origin:border; width:0; height:0; border:none; }}
QAbstractSpinBox:disabled {{ color:{DIM}; background:{SURFACE}; }}
QDoubleSpinBox#bpm {{ background:transparent; border:1px solid transparent; font-size:32px; font-weight:bold;
                      padding:0 4px; }}
QDoubleSpinBox#bpm:hover {{ border-color:{BORDER}; }}
QDoubleSpinBox#bpm:focus {{ border-color:{ACCENT}; }}
QDoubleSpinBox#bpm:disabled {{ background:transparent; color:{MUTED}; }}
QSlider::groove:vertical {{ width:6px; background:{TRACK}; border-radius:3px; }}
QSlider::handle:vertical {{ height:14px; margin:0 -10px; border-radius:5px; background:#dbe4ee;
                            border:1px solid #9fb0c3; }}
QSlider::handle:vertical:hover {{ background:#ffffff; }}
QSlider::sub-page:vertical {{ background:{TRACK}; border-radius:3px; }}
QProgressBar {{ background:{RAISED}; border:1px solid {BORDER}; border-radius:6px; text-align:center;
                min-height:20px; }}
QProgressBar::chunk {{ background:{ACCENT_BG}; border-radius:5px; }}
QToolTip {{ background:{RAISED}; color:{TEXT}; border:1px solid {BORDER_HI}; padding:6px; }}
"""


def db_text(db: float) -> str:
    return f"{db:+.0f} dB" if round(db) else "0 dB"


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
    title: str = ""        # state word above the number


def ring_info(engine: Engine) -> RingInfo:
    state = engine.state
    color = STATE_COLORS[state]
    title = STATE_TITLES[state]
    bpb = engine.beats_per_bar
    beat = engine.beat_samples
    sr = engine.samplerate

    if state is State.IDLE:
        if engine.drums_playing:
            fraction, current = engine.jam_position
            return RingInfo(fraction, bpb, bpb, current, f"{engine.bpm:g}", f"BPM · {bpb}/4",
                            DRUM_COLOR, "DRUMS · READY")
        return RingInfo(0.0, bpb, bpb, -1, f"{engine.bpm:g}", f"BPM · {bpb}/4", color, title)

    if state is State.COUNT_IN:
        # Whole bars, ending on the downbeat (a count-in from the drums may be part of a bar).
        bars = max(1, math.ceil(engine.count_in_length / engine.bar_samples - 1e-9))
        total = bars * engine.bar_samples
        done = total + engine.grid
        ticks = bpb * bars
        current = min(ticks - 1, int(done // beat))
        return RingInfo(done / total, ticks, bpb, current, str(engine.count_in_beats_left),
                        "recording starts on the downbeat", color, title)

    bar, beat_no = engine.beat_position
    length = engine.loop_length

    if state is State.RECORDING:
        if length:   # closing: we know how long the loop will be
            ticks = engine.loop_beats
            current = int(engine.grid // beat) if ticks else -1
            return RingInfo(engine.grid / length, ticks, bpb, current, f"{bar}.{beat_no}",
                            f"closing in {engine.closing_in_samples / sr:.1f}s", color, title)
        in_bar = engine.grid % engine.bar_samples
        return RingInfo(in_bar / engine.bar_samples, bpb, bpb, int(in_bar // beat),
                        f"{bar}.{beat_no}", f"bar {bar}", color, title)

    if not length:
        return RingInfo(0.0, 0, bpb, -1, "", "", color, title)

    position = engine.position
    loop_beats = length / beat
    on_grid = engine.loop_beats > 0
    if state is State.STOPPED:
        sub = f"{length / sr:.1f}s loop" if not on_grid else f"{round(loop_beats / bpb):g} bar loop"
        return RingInfo(0.0, round(loop_beats) if on_grid and loop_beats <= 64 else 0, bpb, -1,
                        "■", sub, color, title)
    if on_grid:
        ticks = round(loop_beats) if loop_beats <= 64 else 0
        bars = loop_beats / bpb
        bars_text = f"{bars:g} bar" + ("" if bars == 1 else "s")
        return RingInfo(position / length, ticks, bpb, int(position // beat) if ticks else -1,
                        f"{bar}.{beat_no}", f"of {bars_text}", color, title)
    return RingInfo(position / length, 0, bpb, -1, f"{position / sr:.1f}s", f"of {length / sr:.1f}s",
                    color, title)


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
        return Transport("●  Record", False, MUTED, "■  Stop", False, "↶  Undo", False, False, False)
    state = engine.state
    red, green, orange = STATE_COLORS[State.RECORDING], STATE_COLORS[State.PLAYING], STATE_COLORS[State.OVERDUBBING]
    jamming = state is State.IDLE and engine.drums_playing
    main = {
        State.IDLE: ("●  Record from next bar" if jamming else "●  Record", True, red),
        State.COUNT_IN: ("✕  Cancel count-in", True, STATE_COLORS[State.IDLE]),
        State.RECORDING: (("Closing on the bar line…", False, red) if engine.loop_length
                          else ("■  Close loop", True, green)),
        State.PLAYING: ("●  Overdub", True, orange),
        State.OVERDUBBING: ("✓  Keep overdub", True, green),
        State.STOPPED: ("▶  Play", True, green),
    }[state]
    playing = state in (State.PLAYING, State.OVERDUBBING)
    stop = ("▶  Play", True) if state is State.STOPPED else ("■  Stop", playing or jamming)
    if state is State.OVERDUBBING:
        undo = ("✕  Discard", True)
    else:
        undo = ("↶  Undo", state in (State.PLAYING, State.STOPPED) and engine.layer_count > 0)
    redo = state in (State.PLAYING, State.STOPPED) and engine.redo_count > 0
    return Transport(*main, *stop, *undo, redo, state is not State.IDLE)


# ---- widgets ---------------------------------------------------------------------

def draw_key_chip(p: QPainter, rect: QRectF, text: str, color: QColor, border: QColor) -> None:
    """A small keyboard-key label, like the ones printed under footswitches."""
    p.setPen(QPen(border, 1))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(rect, 4, 4)
    p.setPen(color)
    p.drawText(rect, Qt.AlignCenter, text)


class KeyButton(QPushButton):
    """A button with its keyboard key shown on it: under the label, or beside it (``inline``)."""

    def __init__(self, text: str = "", key: str = "", inline: bool = False) -> None:
        super().__init__(text)
        self.key = key
        self.inline = inline
        self.text_color = TEXT
        self.big = False
        self.setFocusPolicy(Qt.NoFocus)      # Space must stay the footswitch, not "click" a button
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(36 if inline else 58)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed if inline else QSizePolicy.Preferred)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        width = fm.horizontalAdvance(self.text()) + 36
        if self.inline and self.key:
            width += fm.horizontalAdvance(self.key) + 24
        return QSize(max(width, 90), 38 if self.inline else 64)

    def minimumSizeHint(self) -> QSize:
        return QSize(70, self.minimumHeight())

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        p = QPainter(self)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text = ""
        self.style().drawControl(QStyle.CE_PushButton, opt, p, self)   # background from the stylesheet
        p.setRenderHint(QPainter.Antialiasing)
        enabled = self.isEnabled()
        color = QColor(self.text_color if enabled else DIM)
        hint = QColor(color)
        hint.setAlphaF(0.75 if enabled else 0.6)
        r = QRectF(self.rect()).adjusted(8, 4, -8, -4)

        font = QFont(self.font())
        if self.inline:
            font.setPixelSize(14)
        else:
            font.setPixelSize(int(max(14, min(26 if self.big else 18, r.height() * (0.36 if self.big else 0.3)))))
        font.setBold(True)
        key_font = QFont(self.font())
        key_font.setPixelSize(11 if self.inline else max(10, min(13, font.pixelSize() // 2 + 2)))
        p.setFont(key_font)
        key_w = p.fontMetrics().horizontalAdvance(self.key) + 12 if self.key else 0
        key_h = p.fontMetrics().height() + 2

        p.setFont(font)
        fm = p.fontMetrics()
        room = r.width() - (key_w + 8 if self.inline else 0) - 6     # slack: elidedText trims glyph overhang
        text = self.text()
        while font.pixelSize() > 12 and fm.horizontalAdvance(text) > room:
            font.setPixelSize(font.pixelSize() - 1)
            p.setFont(font)
            fm = p.fontMetrics()
        if fm.horizontalAdvance(text) > room and "  " in text:
            text = text.split("  ", 1)[1]               # "✕  Discard" -> "Discard"
        if self.inline:
            gap = 8 if self.key else 0
            label = fm.elidedText(text, Qt.ElideRight, int(r.width() - key_w - gap))
            total = fm.horizontalAdvance(label) + gap + key_w
            x = r.center().x() - total / 2
            p.setPen(color)
            p.drawText(QRectF(x, r.top(), total, r.height()), Qt.AlignVCenter | Qt.AlignLeft, label)
            if self.key:
                p.setFont(key_font)
                chip = QRectF(x + total - key_w, r.center().y() - key_h / 2, key_w, key_h)
                draw_key_chip(p, chip, self.key, hint, hint)
            return
        label = fm.elidedText(text, Qt.ElideRight, int(r.width()))
        gap = 6 if self.key else 0
        block = fm.height() + (gap + key_h if self.key else 0)
        top = r.center().y() - block / 2
        p.setPen(color)
        p.drawText(QRectF(r.left(), top, r.width(), fm.height()), Qt.AlignCenter, label)
        if self.key:
            p.setFont(key_font)
            chip = QRectF(r.center().x() - key_w / 2, top + fm.height() + gap, key_w, key_h)
            border = QColor(hint)
            border.setAlphaF(0.45)
            draw_key_chip(p, chip, self.key, hint, border)


class Toggle(QCheckBox):
    """An on/off switch with its label (and key, if any) on the left."""

    def __init__(self, text: str, key: str = "") -> None:
        super().__init__(text)
        self.key = key
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMinimumHeight(30)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance(self.text()) + 100, max(30, fm.height() + 12))

    def minimumSizeHint(self) -> QSize:
        return QSize(160, 30)

    def hitButton(self, pos) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, enabled = self.isChecked(), self.isEnabled()
        tw, th = 38.0, 22.0
        x, y = self.width() - tw - 1, (self.height() - th) / 2
        track = QColor(ACCENT if on else RAISED_HI)
        if not enabled:
            track.setAlphaF(0.4)
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(x, y, tw, th), th / 2, th / 2)
        d = th - 6
        p.setBrush(QColor("#0b1118" if on else "#c3cfdc"))
        p.drawEllipse(QRectF(x + tw - d - 3 if on else x + 3, y + 3, d, d))

        p.setFont(self.font())
        fm = p.fontMetrics()
        p.setPen(QColor(TEXT if enabled else DIM))
        label = fm.elidedText(self.text(), Qt.ElideRight, int(x - 40))
        p.drawText(QRectF(0, 0, x - 8, self.height()), Qt.AlignVCenter | Qt.AlignLeft, label)
        if self.key:
            small = QFont(self.font())
            small.setPixelSize(11)
            p.setFont(small)
            kw = p.fontMetrics().horizontalAdvance(self.key) + 10
            kh = p.fontMetrics().height() + 2
            chip = QRectF(fm.horizontalAdvance(label) + 8, (self.height() - kh) / 2, kw, kh)
            draw_key_chip(p, chip, self.key, QColor(MUTED), QColor(BORDER_HI))


class Segmented(QFrame):
    """A row of choices, one selected. Mirrors the bits of QComboBox the window uses."""

    currentIndexChanged = Signal(int)

    def __init__(self, items: list[tuple[str, object]], tooltip: str = "") -> None:
        super().__init__()
        self.setObjectName("seg")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(2)
        self._data = [data for _, data in items]
        self._buttons: list[QPushButton] = []
        self._index = -1
        for i, (text, _) in enumerate(items):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setProperty("role", "seg")
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, i=i: self.setCurrentIndex(i))
            layout.addWidget(b, 1)
            self._buttons.append(b)
        if tooltip:
            self.setToolTip(tooltip)

    def count(self) -> int:
        return len(self._data)

    def findData(self, data) -> int:  # noqa: N802
        return self._data.index(data) if data in self._data else -1

    def currentIndex(self) -> int:  # noqa: N802
        return self._index

    def currentData(self):  # noqa: N802
        return self._data[self._index] if 0 <= self._index < len(self._data) else None

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        for j, b in enumerate(self._buttons):
            b.setChecked(j == index)
        if index != self._index:
            self._index = index
            self.currentIndexChanged.emit(index)


class TempoBox(QDoubleSpinBox):
    """The tempo, without a trailing .0 (it still takes 97.5)."""

    def textFromValue(self, value: float) -> str:  # noqa: N802
        return f"{value:g}"


NO_AUDIO_RING = RingInfo(0, 0, 4, -1, "—", "no audio device", MUTED, "NO AUDIO")


class LoopRing(QWidget):
    """The loop as a ring. Only the moving arc is drawn every frame: the face and the
    numbers/beat dots are cached as images and redrawn only when they change. Every
    millisecond the window spends in Python here is a millisecond the audio thread
    might have to wait (they share Python's lock), so this matters."""

    def __init__(self) -> None:
        super().__init__()
        self.info = NO_AUDIO_RING
        self._face_key = self._face = None
        self._dial_key = self._dial = None
        self.setMinimumSize(220, 220)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAttribute(Qt.WA_OpaquePaintEvent)    # the face layer covers everything: no parent redraw

    def set_info(self, info: RingInfo) -> None:
        if info == self.info:
            return
        old, self.info = self.info, info
        dirty = self._arc_growth(old, info)
        if dirty is None:
            self.update()
        elif not dirty.isEmpty():
            self.update(dirty)          # only the slice the arc grew into

    def _arc_growth(self, old: RingInfo, new: RingInfo) -> QRect | None:
        """The area to repaint when only the arc grew, or None for a full repaint.

        While playing, only the tip of the arc moves. Repainting just that slice keeps
        each frame tiny: Qt's drawing holds Python's lock, which the audio thread needs.
        """
        a, b = min(1.0, old.fraction), min(1.0, new.fraction)
        if b < a or b >= 1.0 or replace(old, fraction=new.fraction) != new:   # not just the arc grew
            return None
        side, rect, thick, arc = self._geometry()
        radius = arc.width() / 2
        if side < 60 or radius <= 0:
            return None
        width = thick * 1.8                                  # the glow is the widest stroke
        pad = math.degrees(width / radius) + 1.0             # round cap, either end
        lo, hi = a * 360 - pad, b * 360 + pad
        angles = [lo, hi] + [q for q in range(-90, 451, 90) if lo < q < hi]
        center = rect.center()
        xs, ys = [], []
        for deg in angles:
            t = math.radians(deg)                            # clockwise from 12 o'clock
            for r in (radius - width / 2, radius + width / 2):
                xs.append(center.x() + r * math.sin(t))
                ys.append(center.y() - r * math.cos(t))
        return QRectF(QPointF(min(xs), min(ys)), QPointF(max(xs), max(ys))).adjusted(-2, -2, 2, 2).toAlignedRect()

    def _geometry(self) -> tuple[float, QRectF, float, QRectF]:
        side = min(self.width(), self.height()) - 8
        rect = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        thick = max(6.0, side * 0.048)
        arc = rect.adjusted(thick, thick, -thick, -thick)       # room for the glow
        return side, rect, thick, arc

    def _layer(self, area: QRectF, fill: QColor) -> tuple[QPixmap, QPainter]:
        """An image covering ``area`` of the widget, painted in widget coordinates."""
        dpr = self.devicePixelRatioF()
        pixmap = QPixmap(math.ceil(area.width() * dpr), math.ceil(area.height() * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(fill)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(-area.topLeft())
        return pixmap, p

    def _draw_face(self) -> QPixmap:
        side, rect, thick, arc = self._geometry()
        pixmap, p = self._layer(QRectF(self.rect()), QColor(BG))     # opaque: a plain copy each frame
        face = arc.adjusted(thick * 0.9, thick * 0.9, -thick * 0.9, -thick * 0.9)
        gradient = QRadialGradient(rect.center(), face.width() / 2)
        gradient.setColorAt(0.0, QColor(SURFACE_HI))
        gradient.setColorAt(1.0, QColor(SURFACE))
        p.setPen(Qt.NoPen)
        p.setBrush(gradient)
        p.drawEllipse(face)
        pen = QPen(QColor(TRACK), thick)
        pen.setCapStyle(Qt.FlatCap)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(arc)
        p.end()
        return pixmap

    def _draw_dial(self, info: RingInfo) -> QPixmap:
        """The face with the beat dots and text on it: these change once a beat at most."""
        side, rect, thick, arc = self._geometry()
        center = rect.center()
        pixmap = QPixmap(self._face)          # a copy: the face only changes with the size
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.Antialiasing)
        if info.ticks:
            r = side / 2 - thick * 2.6
            dot = max(1.6, side * 0.009 * min(1.0, 24 / info.ticks) ** 0.5)
            p.setPen(Qt.NoPen)
            for i in range(info.ticks):
                angle = math.radians(-90 + 360 * i / info.ticks)
                pos = center + QPointF(math.cos(angle), math.sin(angle)) * r
                is_bar = i % info.accent_every == 0
                size = dot * (1.7 if is_bar else 1.0)
                if i == info.current_tick:
                    p.setBrush(QColor(info.color))
                    size *= 1.6
                else:
                    p.setBrush(QColor(TEXT if is_bar else DIM))
                p.drawEllipse(pos, size, size)

        font = QFont(self.font())
        font.setBold(True)
        font.setPixelSize(max(10, int(side * 0.045)))
        font.setLetterSpacing(QFont.AbsoluteSpacing, max(1.0, side * 0.006))
        p.setFont(font)
        p.setPen(QColor(info.color))
        p.drawText(QRectF(rect.left(), center.y() - side * 0.25, side, side * 0.08), Qt.AlignCenter, info.title)

        font.setLetterSpacing(QFont.PercentageSpacing, 100)
        font.setPixelSize(max(14, int(side * (0.22 if len(info.main) <= 4 else 0.15))))
        p.setFont(font)
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(rect.left(), center.y() - side * 0.16, side, side * 0.28), Qt.AlignCenter, info.main)

        font.setBold(False)
        font.setPixelSize(max(10, int(side * 0.048)))
        p.setFont(font)
        p.setPen(QColor(MUTED))
        p.drawText(QRectF(rect.left() + side * 0.15, center.y() + side * 0.13, side * 0.7, side * 0.08),
                   Qt.AlignCenter, info.sub)
        p.end()
        return pixmap

    def paintEvent(self, event) -> None:  # noqa: N802
        side, rect, thick, arc = self._geometry()
        if side < 60:
            return
        info = self.info
        dpr = self.devicePixelRatioF()
        size_key = (self.width(), self.height(), dpr)
        if self._face_key != size_key:
            self._face_key, self._face = size_key, self._draw_face()
            self._dial_key = None
        dial_key = (size_key, info.ticks, info.accent_every, info.current_tick, info.main, info.sub,
                    info.color, info.title)
        if self._dial_key != dial_key:
            self._dial_key, self._dial = dial_key, self._draw_dial(info)

        p = QPainter(self)
        # Usually just the slice the arc grew into. Copied in whole screen pixels, so it lines
        # up exactly at fractional scaling (125%, 150%) too.
        r = event.rect()
        source = QRectF(r.x() * dpr, r.y() * dpr, r.width() * dpr, r.height() * dpr).toAlignedRect()
        p.drawPixmap(QRectF(source.x() / dpr, source.y() / dpr, source.width() / dpr, source.height() / dpr),
                     self._dial, QRectF(source))
        fraction = min(1.0, info.fraction)
        if fraction > 0:
            p.setRenderHint(QPainter.Antialiasing)
            span = -round(fraction * 360 * 16)
            glow = QColor(info.color)
            glow.setAlphaF(0.12)
            glow_pen = QPen(glow, thick * 1.8)
            glow_pen.setCapStyle(Qt.FlatCap)
            p.setPen(glow_pen)
            p.drawArc(arc, 90 * 16, span)
            pen = QPen(QColor(info.color), thick)
            pen.setCapStyle(Qt.RoundCap if fraction < 1 else Qt.FlatCap)
            p.setPen(pen)
            p.drawArc(arc, 90 * 16, span)


class LevelMeter(QWidget):
    """Vertical level meter, -60..0 dBFS, with peak hold and a clip light on top."""

    FLOOR = -60.0
    LAMP = 18

    def __init__(self, tooltip: str) -> None:
        super().__init__()
        self.level_db = self.FLOOR
        self.hold_db = self.FLOOR
        self._hold_until = 0.0
        self.clipped = False
        self._shown = None
        self.setMinimumSize(30, 120)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        # Paints its own background, so a level change doesn't also repaint the card behind it.
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setToolTip(tooltip + f" CLIP goes out {CLIP_HOLD_SECONDS:g} s after the last overload "
                        "(or click to reset it now).")

    def set_peak(self, peak: float, clipped: bool) -> None:
        db = 20 * math.log10(peak) if peak > 0 else self.FLOOR
        db = max(self.FLOOR, db)
        self.level_db = max(db, self.level_db - 1.2)          # falls ~36 dB/s at 30 fps
        now = time.monotonic()
        if db >= self.hold_db or now > self._hold_until:
            self.hold_db, self._hold_until = db, now + 1.5
        self.clipped = clipped
        shown = (round(self.level_db * 2), round(self.hold_db * 2), clipped)
        if shown != self._shown:                 # silence or a steady level: no redraw
            self._shown = shown
            self.update()

    def readout(self) -> str:
        return "—" if self.hold_db <= self.FLOOR else f"{self.hold_db:.0f} dB"

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(SURFACE))        # the card's color (opaque: see __init__)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        lamp = QRectF(1, 0, w - 2, self.LAMP)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(CLIP_COLOR if self.clipped else TRACK))
        p.drawRoundedRect(lamp, 4, 4)
        small = QFont(self.font())
        small.setPixelSize(9)
        small.setBold(True)
        p.setFont(small)
        p.setPen(QColor("white" if self.clipped else DIM))
        p.drawText(lamp, Qt.AlignCenter, "CLIP")

        bar_w = 10.0
        top, bottom = self.LAMP + 6.0, h - 1.0
        bar = QRectF((w - bar_w) / 2, top, bar_w, bottom - top)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(TRACK))
        p.drawRoundedRect(bar, 3, 3)

        def y(db: float) -> float:
            return bottom - (db - self.FLOOR) / -self.FLOOR * bar.height()

        for start, end, color in METER_COLORS:
            if self.level_db > start:
                y0, y1 = y(start), y(min(end, self.level_db))
                p.fillRect(QRectF(bar.left(), y1, bar_w, y0 - y1), QColor(color))
        if self.hold_db > self.FLOOR:
            p.setPen(QPen(QColor(TEXT), 2))
            hy = y(self.hold_db)
            p.drawLine(QPointF(bar.left() - 2, hy), QPointF(bar.right() + 2, hy))
        p.setPen(QPen(QColor(DIM), 1))
        for db in (-48, -36, -24, -12, -6):
            ty = y(db)
            p.drawLine(QPointF(bar.right() + 3, ty), QPointF(bar.right() + 6, ty))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        window = self.window()
        if isinstance(window, LooperWindow):
            window.reset_clip_lights()


class MixerStrip(QWidget):
    """One mixer column: name on top, a fader or meter, a readout underneath."""

    def _assemble(self, name: str, body: QWidget, footer: QWidget, top: int = 0) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        title = QLabel(name)
        title.setObjectName("stripTitle")
        title.setAlignment(Qt.AlignCenter)
        layout.addWidget(title)
        layout.addSpacing(top)
        layout.addWidget(body, 1, Qt.AlignHCenter)
        footer.setMinimumWidth(52)
        layout.addWidget(footer, 0, Qt.AlignHCenter)


class Fader(MixerStrip):
    """A volume fader in dB. Click the number under it to reset."""

    def __init__(self, name: str, lo: float, hi: float, reset: float, color: str, tooltip: str) -> None:
        super().__init__()
        self.slider = QSlider(Qt.Vertical)
        self.slider.setRange(int(lo), int(hi))
        self.slider.setPageStep(3)
        self.slider.setFocusPolicy(Qt.NoFocus)
        self.slider.setToolTip(tooltip)
        self.slider.setMinimumHeight(120)
        self.slider.setCursor(Qt.PointingHandCursor)
        self.slider.setStyleSheet(f"QSlider::add-page:vertical {{ background:{color}; border-radius:3px; }}")
        self.value = QPushButton()
        self.value.setProperty("role", "value")
        self.value.setFocusPolicy(Qt.NoFocus)
        self.value.setToolTip(f"Reset to {db_text(reset)}")
        self._assemble(name, self.slider, self.value, top=LevelMeter.LAMP + 6)
        self.slider.valueChanged.connect(lambda v: self.value.setText(db_text(v)))
        self.value.clicked.connect(lambda: self.slider.setValue(round(reset)))
        self.slider.setValue(round(reset))
        self.value.setText(db_text(self.slider.value()))


class MeterStrip(MixerStrip):
    def __init__(self, name: str, tooltip: str) -> None:
        super().__init__()
        self.meter = LevelMeter(tooltip)
        self.readout = QLabel("—")
        self.readout.setObjectName("readout")
        self.readout.setAlignment(Qt.AlignCenter)
        self._assemble(name, self.meter, self.readout)
        # Changes several times a second. A fixed size (both ways: Qt only skips the
        # re-layout then) keeps that from re-laying out the Mixer card.
        self.readout.setFixedSize(56, self.readout.sizeHint().height())

    def set_peak(self, peak: float, clipped: bool) -> None:
        self.meter.set_peak(peak, clipped)
        text = self.meter.readout()
        if text != self.readout.text():
            self.readout.setText(text)


class LayerChips(QWidget):
    """The base loop and overdub layers as chips; undone ones dashed, the overdub in progress orange."""

    MAX_KEPT_SHOWN = 6

    def __init__(self) -> None:
        super().__init__()
        self.layout_ = QHBoxLayout(self)
        self.layout_.setContentsMargins(0, 0, 0, 0)
        self.layout_.setSpacing(6)
        title = QLabel("LAYERS")
        title.setObjectName("cardTitle")
        self.layout_.addWidget(title)
        self.layout_.addSpacing(4)
        self.empty = QLabel("Nothing recorded yet")
        self.empty.setStyleSheet(f"color:{DIM};")
        self.layout_.addWidget(self.empty)
        self.layout_.addStretch(1)
        self.chips: list[QLabel] = []
        self._shown = None
        self.setMinimumHeight(26)

    def entries(self, layers: int, redo: int, overdubbing: bool) -> list[tuple[str, str, str]]:
        """(text, style, tooltip) for each chip."""
        out = [("Base", "chip", "The first loop")]
        first = 1
        if layers > self.MAX_KEPT_SHOWN:
            first = layers - self.MAX_KEPT_SHOWN + 2
            out.append((f"+{first - 1}", "chip", f"Overdubs 1–{first - 1}"))
        out += [(f"Dub {i}", "chip", f"Overdub {i}") for i in range(first, layers + 1)]
        if overdubbing:
            out.append((f"●  Dub {layers + 1}", "chipRec", "Recording now · Space keeps it, U throws it away"))
        after = layers + (2 if overdubbing else 1)
        out += [(f"Dub {after + i}", "chipUndone", "Undone · R brings it back") for i in range(redo)]
        return out

    def refresh(self, engine: Engine | None) -> None:
        if engine is None or not engine.loop_length:
            key = None
        else:
            key = (engine.layer_count, engine.redo_count, engine.state is State.OVERDUBBING)
        if key == self._shown:
            return
        self._shown = key
        for chip in self.chips:
            chip.hide()                      # deleteLater alone leaves it visible until later
            self.layout_.removeWidget(chip)
            chip.deleteLater()
        self.chips = []
        self.empty.setVisible(key is None)
        if key is None:
            return
        for i, (text, style, tip) in enumerate(self.entries(*key)):
            chip = QLabel(text)
            chip.setObjectName(style)
            chip.setToolTip(tip)
            self.layout_.insertWidget(2 + i, chip)
            self.chips.append(chip)


def card(title: str = "", horizontal: bool = False) -> tuple[QFrame, QVBoxLayout | QHBoxLayout]:
    frame = QFrame()
    frame.setObjectName("card")
    layout = QHBoxLayout(frame) if horizontal else QVBoxLayout(frame)
    layout.setContentsMargins(18, 14, 18, 16)
    layout.setSpacing(12 if horizontal else 8)
    if title:
        label = QLabel(title.upper())
        label.setObjectName("cardTitle")
        layout.addWidget(label)
    return frame, layout


def field_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("field")
    return label


def separator() -> QFrame:
    line = QFrame()
    line.setObjectName("sep")
    return line


# ---- dialogs ------------------------------------------------------------------------

class AudioSettingsDialog(QDialog):
    def __init__(self, parent: QWidget, cfg: config_mod.Config, devices: list[Device],
                 current: Device | None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Audio settings")
        self.devices = [d for d in devices if d.max_in >= 1 and d.max_out >= 1]
        form = QFormLayout(self)
        form.setContentsMargins(22, 20, 22, 18)
        form.setVerticalSpacing(10)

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
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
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



class KeysDialog(QDialog):
    """Every key, in a table (the Keys button in the top bar)."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Keyboard")
        grid = QGridLayout(self)
        grid.setContentsMargins(24, 20, 24, 20)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        for row, (keys, action) in enumerate(KEY_ROWS):
            chip = QLabel(keys)
            chip.setObjectName("kbd")
            grid.addWidget(chip, row, 0, Qt.AlignRight)
            grid.addWidget(QLabel(action), row, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        grid.addWidget(buttons, len(KEY_ROWS), 0, 1, 2)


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
        self._wide: bool | None = None

        self.setWindowTitle("Guitar Looper")
        self.setStyleSheet(stylesheet())
        self._build()
        screen = QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        width = min(1440, int(avail.width() * 0.92)) if avail else 1280
        height = min(920, int(avail.height() * 0.92)) if avail else 820
        self.resize(max(width, 800), max(height, 600))
        self._arrange(self.width() >= WIDE_MIN_WIDTH)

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
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setFocusPolicy(Qt.NoFocus)
        self.setCentralWidget(scroll)
        root = QWidget()
        root.setObjectName("root")
        scroll.setWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(20, 12, 20, 18)
        outer.setSpacing(14)
        outer.addLayout(self._build_top_bar())

        self.session_card = self._build_session_card()
        self.center = self._build_center()
        self.mixer_card = self._build_mixer_card()
        # Narrow window: Session over Mixer in their own scroll, so the transport never scrolls away.
        self.side = QScrollArea()
        self.side.setWidgetResizable(True)
        self.side.setFrameShape(QFrame.NoFrame)
        self.side.setFocusPolicy(Qt.NoFocus)
        self.side.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        side_inner = QWidget()
        side_inner.setObjectName("root")
        self.side_layout = QVBoxLayout(side_inner)
        self.side_layout.setContentsMargins(0, 0, 0, 0)
        self.side_layout.setSpacing(16)
        self.side.setWidget(side_inner)
        self.side.setFixedWidth(372)
        self.side.hide()
        self.body = QGridLayout()
        self.body.setSpacing(16)
        outer.addLayout(self.body, 1)
        self.setFocusPolicy(Qt.StrongFocus)

    def _build_top_bar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(8)
        logo = QLabel("◉")
        logo.setObjectName("logo")
        title = QLabel("Guitar Looper")
        title.setObjectName("appTitle")
        self.device_label = QLabel()
        self.device_label.setObjectName("pill")
        self.device_label.setMinimumWidth(60)                   # may shrink in a narrow window
        bar.addWidget(logo)
        bar.addWidget(title)
        bar.addSpacing(10)
        bar.addWidget(self.device_label)
        bar.addStretch(1)

        self.export_button = KeyButton("Export WAV…", "Ctrl+E", inline=True)
        self.export_button.setToolTip("Save the loop as a WAV file")
        self.export_button.clicked.connect(self.export_wav)
        self.settings_button = KeyButton("Audio…", inline=True)
        self.settings_button.setToolTip("Audio interface, guitar input and buffer size")
        self.settings_button.clicked.connect(self.open_settings)
        self.keys_button = KeyButton("Keys", "?", inline=True)
        self.keys_button.setToolTip("Every keyboard shortcut")
        self.keys_button.clicked.connect(lambda: KeysDialog(self).exec())
        for b in (self.export_button, self.settings_button, self.keys_button):
            b.setProperty("role", "ghost")
            b.text_color = MUTED
            b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            bar.addWidget(b)
        return bar

    def _build_session_card(self) -> QFrame:
        frame, layout = card("Session")
        layout.setSpacing(6)

        layout.addWidget(field_label("Tempo"))
        tempo = QHBoxLayout()
        tempo.setSpacing(8)
        self.tempo_down = QPushButton("−")
        self.tempo_up = QPushButton("+")
        for b, step in ((self.tempo_down, -1), (self.tempo_up, 1)):
            b.setProperty("role", "round")
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip("Tempo −/+ 1 (the − and + keys)")
            b.setAutoRepeat(True)
            b.clicked.connect(lambda _=False, s=step: self.bpm_box.setValue(clamp_bpm(self.bpm_box.value() + s)))
        self.bpm_box = TempoBox(decimals=1, minimum=30, maximum=300, singleStep=1)
        self.bpm_box.setObjectName("bpm")
        self.bpm_box.setAlignment(Qt.AlignCenter)
        self.bpm_box.setMinimumSize(110, 48)
        self.bpm_box.setToolTip("Click to type a tempo")
        number = QVBoxLayout()
        number.setSpacing(0)
        number.addWidget(self.bpm_box)
        unit = QLabel("BPM")
        unit.setObjectName("unit")
        unit.setAlignment(Qt.AlignCenter)
        number.addWidget(unit)
        self.tap_button = KeyButton("Tap", "T", inline=True)
        self.tap_button.setToolTip("Tap the beat a few times (or press T)")
        self.tap_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        tempo.addWidget(self.tempo_down)
        tempo.addLayout(number, 1)
        tempo.addWidget(self.tempo_up)
        tempo.addSpacing(4)
        tempo.addWidget(self.tap_button)
        layout.addLayout(tempo)
        layout.addSpacing(6)

        layout.addWidget(field_label("Beats per bar"))
        self.beats_box = Segmented([(str(n), n) for n in BEATS_PER_BAR_CHOICES])
        layout.addWidget(self.beats_box)
        layout.addSpacing(4)
        layout.addWidget(field_label("Count-in"))
        self.count_box = Segmented([("Off", 0), ("1 bar", 1), ("2 bars", 2)])
        layout.addWidget(self.count_box)
        layout.addSpacing(4)
        layout.addWidget(field_label("First loop snaps to"))
        self.snap_box = Segmented([("Bar", "bar"), ("Beat", "beat"), ("Off", "off")],
                                  "Where the first loop's end lands when you press Space")
        layout.addWidget(self.snap_box)
        layout.addSpacing(8)
        layout.addWidget(separator())
        layout.addSpacing(4)

        self.click_rec_box = Toggle("Click while recording")
        self.click_play_box = Toggle("Metronome while playing", "K")
        self.monitor_box = Toggle("Hear guitar through app", "M")
        self.monitor_box.setToolTip("Hear the guitar through the computer. Your interface's "
                                    "direct monitor is better: it has no delay.")
        for t in (self.click_rec_box, self.click_play_box, self.monitor_box):
            layout.addWidget(t)
        layout.addSpacing(4)
        layout.addWidget(separator())
        layout.addSpacing(4)

        sync = QHBoxLayout()
        sync.addWidget(field_label("Overdub sync"))
        sync.addStretch(1)
        self.sync_box = QDoubleSpinBox(decimals=0, minimum=-200, maximum=200, singleStep=1)
        self.sync_box.setSuffix(" ms")
        self.sync_box.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.sync_box.setMinimumSize(90, 32)
        self.sync_box.setToolTip("If overdubs sound late, raise this ( ] key ); if early, lower it ( [ key ). "
                                 "Calibrate… measures it for you.")
        sync.addWidget(self.sync_box)
        layout.addLayout(sync)
        self.calibrate_button = KeyButton("Calibrate overdub timing…", inline=True)
        self.calibrate_button.setToolTip("Measure the real delay so overdubs land exactly in time "
                                         "(the loop must be cleared)")
        self.calibrate_button.clicked.connect(self.open_calibration)
        layout.addWidget(self.calibrate_button)
        layout.addStretch(1)

        # Mouse-only controls never take keyboard focus (so Space stays the footswitch);
        # spin boxes take focus on click so numbers can be typed.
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
        frame.setMinimumWidth(300)
        return frame

    def _build_center(self) -> QWidget:
        center = QWidget()
        layout = QVBoxLayout(center)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.ring = LoopRing()
        layout.addWidget(self.ring, 1)
        self.layers = LayerChips()
        layout.addWidget(self.layers)

        # Transport: everything the keyboard does, for the mouse.
        transport = QHBoxLayout()
        transport.setSpacing(10)
        self.main_button = KeyButton("", "Space")
        self.main_button.big = True
        self.main_button.text_color = "white"
        self.main_button.setMinimumHeight(68)
        self.main_button.setToolTip("Same as the Space bar")
        self.stop_button = KeyButton("", "S")
        self.undo_button = KeyButton("", "U")
        self.redo_button = KeyButton("↷  Redo", "R")
        self.clear_button = KeyButton("✕  Clear", "hold Esc")
        self.clear_button.setToolTip("Clear the loop and all layers")
        self.main_button.clicked.connect(lambda: self.engine and self.engine.press())
        self.stop_button.clicked.connect(lambda: self.engine and self.engine.stop_play())
        self.undo_button.clicked.connect(lambda: self.engine and self.engine.undo())
        self.redo_button.clicked.connect(lambda: self.engine and self.engine.redo())
        self.clear_button.clicked.connect(self._clear_clicked)
        transport.addWidget(self.main_button, 2)
        for b in (self.stop_button, self.undo_button, self.redo_button, self.clear_button):
            b.setMinimumHeight(68)
            transport.addWidget(b, 1)
        self._transport_shown = None
        layout.addLayout(transport)

        self.hint = QLabel()
        self.hint.setObjectName("hint")
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.setMinimumHeight(24)
        layout.addWidget(self.hint)

        # Drums: a separate track next to the loop (its volume is in the mixer).
        frame, row = card(horizontal=True)
        row.setContentsMargins(18, 10, 12, 10)
        title = QLabel("DRUMS")
        title.setObjectName("cardTitle")
        self.drums_button = KeyButton("", "D", inline=True)
        self.drums_button.setMinimumHeight(40)
        self.drums_button.setToolTip("Drums on/off (D). While READY they play so you can jam; "
                                     "Space then records from the next bar line.")
        self.style_box = QComboBox()
        for pattern in drum_presets.PRESETS:
            self.style_box.addItem(pattern.name, pattern.key)
        self.style_box.setToolTip("Groove. Changing it while the drums play switches on the next bar line.")
        self.style_box.setMinimumHeight(40)
        self.style_box.setFocusPolicy(Qt.NoFocus)
        self.style_box.setCursor(Qt.PointingHandCursor)
        self.fill_button = KeyButton("Fill", "F", inline=True)
        self.fill_button.setMinimumHeight(40)
        self.fill_button.setToolTip("Play a fill in the next bar, then a crash on the downbeat (F)")
        row.addWidget(title)
        row.addWidget(self.drums_button, 2)
        row.addWidget(self.style_box, 3)
        row.addWidget(self.fill_button, 2)
        self.drums_button.clicked.connect(self.toggle_drums)
        self.fill_button.clicked.connect(self.play_fill)
        self.style_box.currentIndexChanged.connect(self._drum_style_changed)
        layout.addWidget(frame)
        center.setMinimumWidth(420)
        return center

    def _build_mixer_card(self) -> QFrame:
        frame, layout = card("Mixer")
        strips = QHBoxLayout()
        strips.setSpacing(4)
        self.in_strip = MeterStrip("IN", "Guitar input level. Aim for peaks around -12 dB.")
        self.meter = self.in_strip.meter
        lo, hi = LOOP_VOLUME_RANGE_DB
        self.loop_fader = Fader("LOOP", lo, hi, LOOP_RESET_DB, ACCENT,
                                "Playback level of the loop, to match your live sound (↑ / ↓)")
        lo, hi = DRUM_VOLUME_RANGE_DB
        self.drum_fader = Fader("DRUMS", lo, hi, DRUM_RESET_DB, DRUM_COLOR, "Drum volume")
        lo, hi = CLICK_VOLUME_RANGE_DB
        self.click_fader = Fader("CLICK", lo, hi, CLICK_RESET_DB, CLICK_COLOR, "Metronome and count-in volume")
        self.out_strip = MeterStrip("OUT", "What you hear. CLIP means stacked layers got too loud and "
                                           "were turned down: play overdubs softer or lower the loop.")
        self.out_meter = self.out_strip.meter
        for strip in (self.in_strip, self.loop_fader, self.drum_fader, self.click_fader, self.out_strip):
            strips.addWidget(strip, 1)
        layout.addLayout(strips, 1)
        self.volume_slider, self.volume_label = self.loop_fader.slider, self.loop_fader.value
        self.drum_slider, self.drum_label = self.drum_fader.slider, self.drum_fader.value
        self.click_slider = self.click_fader.slider
        self.volume_slider.valueChanged.connect(self._volume_changed)
        self.drum_slider.valueChanged.connect(self._drum_volume_changed)
        self.click_slider.valueChanged.connect(self._click_volume_changed)
        frame.setMinimumWidth(320)
        return frame

    def _arrange(self, wide: bool) -> None:
        """Three columns in a wide window; in a narrow one, Session sits on top of the Mixer."""
        if wide == self._wide:
            return
        self._wide = wide
        for w in (self.session_card, self.center, self.mixer_card, self.side):
            self.body.removeWidget(w)
        for w in (self.session_card, self.mixer_card):
            self.side_layout.removeWidget(w)
        for i in range(3):
            self.body.setColumnStretch(i, 0)
            self.body.setRowStretch(i, 0)
        if wide:
            self.body.addWidget(self.session_card, 0, 0)
            self.body.addWidget(self.center, 0, 1)
            self.body.addWidget(self.mixer_card, 0, 2)
            self.body.setColumnStretch(1, 1)
            self.body.setRowStretch(0, 1)
            self.session_card.setMaximumWidth(340)
            self.mixer_card.setMaximumWidth(380)
            self.side.hide()
        else:
            self.side_layout.addWidget(self.session_card)
            self.side_layout.addWidget(self.mixer_card, 1)     # the mixer takes the spare height
            self.body.addWidget(self.center, 0, 0)
            self.body.addWidget(self.side, 0, 1)
            self.body.setColumnStretch(0, 1)
            self.body.setRowStretch(0, 1)
            self.session_card.setMaximumWidth(360)
            self.mixer_card.setMaximumWidth(360)
            self.side.show()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._arrange(self.width() >= WIDE_MIN_WIDTH)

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
            self.volume_slider.setValue(round(e.loop_volume_db if e else self.cfg.loop_volume_db))
            self.drum_slider.setValue(round(e.drum_volume_db if e else self.cfg.drum_volume_db))
            click = e.click_volume if e else self.cfg.click_volume
            self.click_slider.setValue(round(20 * math.log10(click)) if click > 0 else self.click_slider.minimum())
            style = self.drums.style if self.drums else self.cfg.drum_style
            self.style_box.setCurrentIndex(max(0, self.style_box.findData(style)))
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

    def _volume_changed(self, value: int) -> None:
        if not self._syncing_controls and self.engine:
            self.engine.loop_volume_db = value

    def _drum_volume_changed(self, value: int) -> None:
        if not self._syncing_controls and self.engine:
            self.engine.drum_volume_db = value

    def _click_volume_changed(self, value: int) -> None:
        if not self._syncing_controls and self.engine:
            self.engine.click_volume = 10 ** (value / 20)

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
        # An undo/redo may still be being applied. Wait while the audio thread is working
        # on it; if audio has stopped (stalled stream), settle it on the copy instead.
        blocks, progress = e.blocks_processed, time.monotonic()
        while e.mix_pending and time.monotonic() - progress < 0.25:
            time.sleep(0.01)
            if e.blocks_processed != blocks:
                blocks, progress = e.blocks_processed, time.monotonic()
        audio = e.settled_mix()           # includes an overdub in progress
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

        if self._note and time.monotonic() < self._note_until:
            hint = self._note
        else:
            self._note = ""
            hint = STATE_HINTS[state] if e else "Open Audio… to choose your interface"
            if e and state is State.IDLE and e.drums_playing:
                hint = DRUMS_HINT
        if hint != self.hint.text():
            self.hint.setText(hint)

        self.ring.set_info(ring_info(e) if e else NO_AUDIO_RING)
        self.layers.refresh(e)

        now = time.monotonic()
        clipped_in, clipped_out = e.take_clips() if e else (False, False)
        in_lit = self.in_clip_light.update(clipped_in, now)
        out_lit = self.out_clip_light.update(clipped_out, now)
        self.in_strip.set_peak(e.take_input_peak() if e else 0.0, in_lit)
        self.out_strip.set_peak(e.take_output_peak() if e else 0.0, out_lit)

        idle = bool(e) and state is State.IDLE
        for w in (self.bpm_box, self.tempo_down, self.tempo_up, self.tap_button, self.beats_box,
                  self.count_box, self.snap_box, self.calibrate_button):
            if w.isEnabled() != idle:
                w.setEnabled(idle)
        has_loop = bool(e and e.loop_length)
        if self.export_button.isEnabled() != has_loop:
            self.export_button.setEnabled(has_loop)
        self._refresh_transport(transport_info(e))
        self._refresh_drum_row(e)
        if e and idle and abs(self.bpm_box.value() - e.bpm) > 0.05 and not self.bpm_box.hasFocus():
            self._syncing_controls = True
            self.bpm_box.setValue(e.bpm)
            self._syncing_controls = False
        self._refresh_device(e)

    def _refresh_device(self, e: Engine | None) -> None:
        if self.session:
            s = self.session
            ms = e.latency_samples / e.samplerate * 1000
            name = s.device.name.split(":")[0].strip() or s.device.name
            text = f"●  {name}  ·  input {s.channel}  ·  {e.samplerate / 1000:g} kHz  ·  sync {ms:.0f} ms"
            if e.status_errors:
                text += f"  ·  {e.status_errors} dropout(s)"
            tip = s.device.name
            color = "#f5b83d" if e.status_errors else STATE_COLORS[State.PLAYING]
        else:
            text, tip, color = "●  No audio device", "Open Audio… to choose your interface", CLIP_COLOR
        shown = (text, color)
        if getattr(self, "_device_shown", None) == shown:
            return
        self._device_shown = shown
        dot, rest = text[0], text[1:]
        self.device_label.setText(f"<span style='color:{color}'>{dot}</span>{rest}")
        self.device_label.setToolTip(tip)

    def _refresh_drum_row(self, e: Engine | None) -> None:
        on = bool(e and e.drums_on)
        has_fill = bool(e and e.drum_set is not None and e.drum_set.fill is not None)
        shown = (bool(e), on, bool(e and e.drums_playing) and has_fill, bool(e and e.fill_pending))
        if shown == self._drum_row_shown:
            return
        self._drum_row_shown = shown
        has_engine, on, can_fill, pending = shown
        self.drums_button.setEnabled(has_engine)
        self.drums_button.setText("■  Drums on" if on else "▶  Drums")
        self.drums_button.text_color = "white" if on else TEXT
        self.drums_button.setStyleSheet(
            f"QPushButton {{ background:{DRUM_COLOR}; border-color:{DRUM_COLOR}; }}"
            f" QPushButton:hover {{ background:#b9a1fc; }}" if on else "")
        self.fill_button.setEnabled(can_fill and not pending)
        self.fill_button.setText("Fill on next bar…" if pending else "Fill")
        self.fill_button.update()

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
        hover = QColor(t.main_color).lighter(115).name()
        self.main_button.setStyleSheet(
            f"QPushButton {{ background:{t.main_color}; border:1px solid {t.main_color}; border-radius:12px; }}"
            f" QPushButton:hover {{ background:{hover}; }}"
            f" QPushButton:pressed {{ background:{TEXT}; }}"
            f" QPushButton:disabled {{ background:{RAISED}; border-color:{BORDER}; }}")
        self.stop_button.setText(t.stop)
        self.stop_button.setEnabled(t.stop_enabled)
        self.undo_button.setText(t.undo)
        self.undo_button.setEnabled(t.undo_enabled)
        self.redo_button.setEnabled(t.redo_enabled)
        self.clear_button.setEnabled(t.clear_enabled)
        for b in (self.main_button, self.stop_button, self.undo_button):
            b.update()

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
    """Fusion with the window's colors, so dialogs and menus match the stylesheet."""
    app.setStyle("Fusion")
    palette = QPalette()
    for role, color in (
        (QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, RAISED),
        (QPalette.AlternateBase, SURFACE), (QPalette.Text, TEXT), (QPalette.Button, RAISED),
        (QPalette.ButtonText, TEXT), (QPalette.Highlight, ACCENT_BG), (QPalette.HighlightedText, TEXT),
        (QPalette.ToolTipBase, RAISED), (QPalette.ToolTipText, TEXT), (QPalette.PlaceholderText, MUTED),
        (QPalette.Mid, BORDER), (QPalette.Dark, BG), (QPalette.Light, RAISED_HI),
    ):
        palette.setColor(role, QColor(color))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        palette.setColor(QPalette.Disabled, role, QColor(DIM))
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
    # The audio callback runs Python too and needs Python's lock for every block. By
    # default a busy thread keeps the lock up to 5 ms before handing it over; the
    # window's drawing could then make the callback miss its deadline (crackles).
    sys.setswitchinterval(AUDIO_SWITCH_INTERVAL)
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
