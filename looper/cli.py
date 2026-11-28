"""Terminal front end, used to play with the engine before the GUI exists.

Keys:
  Space   count-in + record / close loop / overdub on-off
  u / r   undo / redo the last overdub
  s       stop / play          c   clear everything
  + / -   tempo +/- 1 BPM (while ready)   t   tap tempo (while ready)
  b       beats per bar (while ready)     g   snap: bar / beat / off (while ready)
  k       metronome during playback       m   play the guitar through the app
  [ / ]   overdub timing -/+ 1 ms         up / down   loop volume +/- 1 dB
  d       drums on/off   f   fill          y   next groove
  q       quit
"""

from __future__ import annotations

import argparse
import math
import select
import shutil
import sys
import termios
import time
import tty

from . import config as config_mod
from .devices import Device
from .drums.driver import DrumDriver
from .engine import SNAP_MODES, AudioIO, Engine, State
from .calibrate import MODES, Calibrator, offset_for
from .cliplight import ClipLight
from .session import SessionError, open_session, pick_devices, prepare_audio, remember

METER_WIDTH = 20
METER_FLOOR_DB = -60.0
MIN_BPM, MAX_BPM = 30.0, 300.0
BEATS_PER_BAR_CHOICES = (2, 3, 4, 5, 6, 7)

STATE_LABELS = {
    State.IDLE: "READY",
    State.COUNT_IN: "COUNT",
    State.RECORDING: "RECORDING",
    State.PLAYING: "PLAYING",
    State.OVERDUBBING: "OVERDUB",
    State.STOPPED: "STOPPED",
}

# Shown briefly after a key press, so it's clear the key reached the app.
KEY_NOTES = {
    " ": "space", "u": "undo", "r": "redo", "s": "stop/play", "c": "clear", "m": "monitor",
}

HELP = """\
Space = count-in + record / close loop / overdub on-off   u = undo   r = redo
s = stop/play   c = clear   + - = tempo   t = tap tempo   b = beats/bar   g = snap
k = metronome while playing   m = monitor   [ ] = overdub timing   up/down = loop volume
d = drums on/off   f = drum fill   y = next groove   q = quit
"""


class TapTempo:
    """Average the intervals of recent taps; a pause of 2 s starts over."""

    RESET_AFTER = 2.0
    MAX_TAPS = 5

    def __init__(self) -> None:
        self.taps: list[float] = []

    def tap(self, now: float) -> float | None:
        if self.taps and now - self.taps[-1] > self.RESET_AFTER:
            self.taps = []
        self.taps = (self.taps + [now])[-self.MAX_TAPS:]
        if len(self.taps) < 2:
            return None
        interval = (self.taps[-1] - self.taps[0]) / (len(self.taps) - 1)
        return clamp_bpm(60.0 / interval)


def clamp_bpm(bpm: float) -> float:
    return round(min(MAX_BPM, max(MIN_BPM, bpm)), 1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="looper", description="Guitar looper")
    parser.add_argument("--cli", action="store_true", help="run in the terminal instead of opening a window")
    parser.add_argument("--list-devices", action="store_true", help="list audio devices and exit")
    parser.add_argument("-d", "--device", help="audio device: index or part of its name")
    parser.add_argument("--output-device", help="separate output device (default: same as --device)")
    parser.add_argument("-c", "--input-channel", type=int, help="input number the guitar is plugged into (1-based)")
    parser.add_argument("--samplerate", type=int)
    parser.add_argument("--blocksize", type=int, help="frames per audio block (smaller = less latency)")
    parser.add_argument("--offset-ms", type=float,
                        help="overdub timing correction added to the reported latency "
                             "(positive = overdubs land earlier)")
    parser.add_argument("--monitor", action="store_true", default=None,
                        help="play the guitar through the app (prefer the interface's direct monitor)")
    parser.add_argument("--bpm", type=float, help="tempo for the count-in and snapping")
    parser.add_argument("--beats", type=int, help="beats per bar (default 4)")
    parser.add_argument("--count-in", type=int, help="count-in length in bars (0 = none)")
    parser.add_argument("--calibrate", choices=("play", "cable"),
                        help="measure overdub timing (play along with clicks, or a loopback cable) and exit")
    parser.add_argument("--snap", choices=SNAP_MODES, help="round the first loop to a bar, a beat, or not at all")
    return parser


def print_devices(devices: list[Device], server: str, chosen: Device | None) -> None:
    print(f"Sound server: {server}")
    for device in devices:
        marker = "*" if chosen and device.index == chosen.index else " "
        print(f" {marker} {device.describe()}")
    print("(* = picked automatically)")


def meter(peak: float, width: int = METER_WIDTH) -> str:
    db = 20 * math.log10(peak) if peak > 0 else METER_FLOOR_DB
    db = max(db, METER_FLOOR_DB)
    filled = round((db - METER_FLOOR_DB) / -METER_FLOOR_DB * width)
    return "#" * filled + "-" * (width - filled) + f" {db:5.1f}dB"


def where(engine: Engine) -> str:
    """Position text for the status line, e.g. '2.3/4 bars' or '1.2/3.5s'."""
    sr = engine.samplerate
    state = engine.state
    if state is State.COUNT_IN:
        return ""
    bar, beat = engine.beat_position
    if state is State.RECORDING:
        text = f"bar {bar}.{beat}"
        if engine.closing_in_samples:
            text += f" closing {engine.closing_in_samples / sr:.1f}s"
        return text
    if state in (State.PLAYING, State.OVERDUBBING, State.STOPPED):
        bars = engine.loop_length / engine.bar_samples
        if engine.loop_beats and abs(bars - round(bars)) < 1e-6:
            return f"{bar}.{beat}/{round(bars)} bars"
        return f"{engine.position / sr:.1f}/{engine.loop_length / sr:.1f}s"
    return ""


def status_line(engine: Engine, peak: float, width: int = 80, note: str = "",
                clips: tuple[bool, bool] | None = None) -> str:
    """One status line that always fits in ``width`` columns.

    It must never wrap: ``\\r`` only returns to the start of the current screen
    row, so a wrapped line leaves a copy behind on every refresh.
    """
    state = engine.state
    label = STATE_LABELS[state]
    if state is State.COUNT_IN:
        label = f"COUNT {engine.count_in_beats_left}"
    parts = [f"[{label:^9}]"]

    if state is State.IDLE:
        parts.append(f"{engine.bpm:g}bpm {engine.beats_per_bar}/4 snap:{engine.snap}")
    elif state is not State.COUNT_IN:
        parts.append(where(engine))
    if engine.loop_length and state not in (State.RECORDING,):
        layers = f"layers {1 + engine.layer_count}"
        if engine.redo_count:
            layers += f" +{engine.redo_count}redo"
        parts.append(layers)
    if engine.drums_on:
        parts.append("drums" + (" fill" if engine.fill_pending else ""))
    elif engine.click_while_playing and state is not State.IDLE:
        parts.append("click")
    clip_in, clip_out = clips if clips is not None else (engine.input_clipped, engine.output_clipped)
    if clip_in:
        parts.append("IN-CLIP!")
    if clip_out:
        parts.append("OUT-CLIP!")
    if engine.monitor:
        parts.append("mon")
    if note:
        parts.append(f"> {note}")
    left = " ".join(p for p in parts if p)

    # The meter takes whatever room is left (at most METER_WIDTH, at least 5 bars).
    budget = width - 1 - len(left) - len("  in ") - len(" -00.0dB")
    meter_width = max(5, min(METER_WIDTH, budget))
    line = f"{left}  in {meter(peak, meter_width)}"
    return line[:max(1, width - 1)]


def apply_args(cfg: config_mod.Config, args: argparse.Namespace) -> None:
    """Command-line options override (and are saved into) the settings."""
    if args.device:
        cfg.device = args.device
    if args.output_device:
        cfg.output_device = args.output_device
    if args.input_channel:
        cfg.input_channel = args.input_channel
    if args.samplerate:
        cfg.samplerate = args.samplerate
    if args.blocksize:
        cfg.blocksize = args.blocksize
    if args.offset_ms is not None:
        cfg.latency_offset_ms = args.offset_ms
    if args.monitor is not None:
        cfg.monitor = args.monitor
    if args.bpm is not None:
        cfg.bpm = clamp_bpm(args.bpm)
    if args.beats is not None:
        cfg.beats_per_bar = args.beats
    if args.count_in is not None:
        cfg.count_in_bars = max(0, args.count_in)
    if args.snap is not None:
        cfg.snap = args.snap


def main(argv: list[str] | None = None) -> int:
    sys.setswitchinterval(0.0005)    # let the audio callback get Python's lock quickly (see ui.main)
    args = build_parser().parse_args(argv)
    cfg = config_mod.load()
    apply_args(cfg, args)
    server, devices = prepare_audio(cfg)

    if args.list_devices:
        try:
            device, _ = pick_devices(cfg, server, devices)
        except SessionError as err:
            print(f"Error: {err}", file=sys.stderr)
            return 2
        print_devices(devices, server, device)
        return 0

    try:
        session = open_session(cfg, server, devices)
    except SessionError as err:
        print(f"Error: {err}", file=sys.stderr)
        if err.hint:
            print(f"Hint: {err.hint}", file=sys.stderr)
        return 1
    remember(cfg, session)
    config_mod.save(cfg)

    engine, audio = session.engine, session.audio
    for note in session.notes:
        print(f"Note: {note}")
    if args.calibrate:
        ok = run_calibration(session, MODES[args.calibrate])
        if ok:
            remember(cfg, session)
            config_mod.save(cfg)
        return 0 if ok else 1
    print("\n".join(session.describe()))
    print(f"Tempo {engine.bpm:g} BPM, {engine.beats_per_bar}/4, count-in {engine.count_in_bars} bar(s), "
          f"snap to {engine.snap}")
    print(HELP)

    drums = DrumDriver(engine, cfg.drum_style)
    run_terminal(engine, audio, drums)

    cfg.drum_style = drums.style
    remember(cfg, session)
    config_mod.save(cfg)
    if engine.status_errors:
        print(f"Audio dropouts during session: {engine.status_errors}")
    if audio.restarts:
        print(f"Audio stream stalled and was restarted {audio.restarts} time(s)")
    return 0


CALIBRATION_STEPS = {
    "play": "Mute the strings and strum a sharp 'chk' on every click (16 clicks; "
            "the first 4 are warm-up).",
    "cable": "Connect the interface's output to its input with a cable, and turn the "
             "interface's direct monitor OFF (it would feed back).",
}


def run_calibration(session, mode) -> bool:
    """Measure the round trip, apply it, and report. Returns True on success."""
    engine, audio = session.engine, session.audio
    print(CALIBRATION_STEPS[mode.name])
    calibrator = Calibrator(engine.samplerate, mode, engine.beats_per_bar)
    with audio:
        for n in (3, 2, 1):
            print(f"  starting in {n}...", flush=True)
            time.sleep(1.0)
        engine.calibrator = calibrator
        shown = -1
        while not calibrator.done:
            time.sleep(0.02)
            if calibrator.clicks_played != shown:
                shown = calibrator.clicks_played
                print(f"\r  click {shown}/{mode.clicks}", end="", flush=True)
        engine.calibrator = None
    print()
    result = calibrator.result()
    if not result.ok:
        print(f"Calibration failed: {result.message}")
        return False
    before = engine.latency_samples / engine.samplerate * 1000
    audio.set_latency_offset(offset_for(result, sum(audio.latency_seconds)))
    after = engine.latency_samples / engine.samplerate * 1000
    print(f"{result.message}. Overdub timing correction: {before:.1f} ms -> {after:.1f} ms "
          f"(offset {audio.latency_offset_ms:+.1f} ms). Saved.")
    return True


ESCAPE_KEYS = {"\x1b[A": "UP", "\x1b[B": "DOWN", "\x1bOA": "UP", "\x1bOB": "DOWN"}


def read_key() -> str:
    """One key press. Arrow keys arrive as escape sequences (ESC [ A) and are returned
    as 'UP'/'DOWN'; other sequences are swallowed whole so their '[' isn't taken as
    the timing key."""
    key = sys.stdin.read(1)
    if key != "\x1b":
        return key
    seq = key
    while len(seq) < 8 and select.select([sys.stdin], [], [], 0.01)[0]:
        seq += sys.stdin.read(1)
        if seq[-1].isalpha() or seq[-1] == "~":
            break
    return ESCAPE_KEYS.get(seq, "")


def handle_key(key: str, engine: Engine, audio: AudioIO, tapper: TapTempo, now: float,
               drums: DrumDriver | None = None) -> str | None:
    """Act on one key. Returns a short note to show, or None to quit."""
    if not key:
        return ""            # an unknown escape sequence: ignore (note "" is "in" every string)
    lower = key.lower()
    idle = engine.state is State.IDLE
    if key == " ":
        engine.press()
    elif lower == "u":
        engine.undo()
    elif lower == "r":
        engine.redo()
    elif lower == "s":
        engine.stop_play()
    elif lower == "c":
        engine.clear()
    elif lower == "m":
        engine.monitor = not engine.monitor
    elif lower == "k":
        engine.click_while_playing = not engine.click_while_playing
        return f"metronome {'on' if engine.click_while_playing else 'off'}"
    elif lower == "d" and drums is not None:
        on = drums.toggle()
        if on and engine.snap == "off":
            engine.snap = "bar"
            return "drums on (snap: bar)"
        return f"drums {'on' if on else 'off'}"
    elif lower == "f" and drums is not None:
        engine.fill()
        return "fill on the next bar"
    elif lower == "y" and drums is not None:
        return f"groove: {drums.next_style().name}"
    elif key in ("UP", "DOWN"):
        engine.loop_volume_db = engine.loop_volume_db + (1 if key == "UP" else -1)
        db = engine.loop_volume_db
        return f"loop volume {db:+.0f} dB" if db else "loop volume 0 dB"
    elif key in "[]":
        step = 1.0 if key == "]" else -1.0
        audio.set_latency_offset(audio.latency_offset_ms + step)
        return (f"overdub sync {engine.latency_samples / engine.samplerate * 1000:.0f}ms "
                f"({audio.latency_offset_ms:+.0f})")
    elif key in "+=-_" or lower in "tbg":
        if not idle:
            return "clear (c) first to change tempo"
        if key in "+=-_":
            bpm = clamp_bpm(engine.bpm + (1 if key in "+=" else -1))
            engine.set_tempo(bpm)
            return f"{bpm:g} bpm"
        if lower == "t":
            bpm = tapper.tap(now)
            if bpm is None:
                return "tap again..."
            engine.set_tempo(bpm)
            return f"tap {bpm:g} bpm"
        if lower == "b":
            choices = BEATS_PER_BAR_CHOICES
            nxt = choices[(choices.index(engine.beats_per_bar) + 1) % len(choices)] \
                if engine.beats_per_bar in choices else 4
            engine.set_tempo(engine.bpm, nxt)
            return f"{nxt}/4"
        if lower == "g":
            engine.snap = SNAP_MODES[(SNAP_MODES.index(engine.snap) + 1) % len(SNAP_MODES)]
            return f"snap {engine.snap}"
    elif lower == "q":   # (not Esc: arrow keys send Esc sequences and would quit by accident)
        return None
    return KEY_NOTES.get(lower, "")


def run_terminal(engine: Engine, audio: AudioIO, drums: DrumDriver | None = None) -> None:
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    tty.setcbreak(fd)
    shown_peak = 0.0
    next_stall_check = time.monotonic() + 1.0
    note, note_until = "", 0.0
    tapper = TapTempo()
    in_light, out_light = ClipLight(), ClipLight()
    try:
        with audio:
            while True:
                now = time.monotonic()
                if now >= next_stall_check:
                    audio.check_stalled()
                    next_stall_check = now + 1.0
                if drums is not None:
                    drums.update()
                ready, _, _ = select.select([sys.stdin], [], [], 0.02)
                if ready:
                    key = read_key()
                    result = handle_key(key, engine, audio, tapper, time.monotonic(), drums)
                    if result is None:
                        break
                    note, note_until = result, time.monotonic() + 1.5
                # Peak-hold meter that falls ~20 dB/s.
                shown_peak = max(engine.take_input_peak(), shown_peak * 0.94)
                if note and time.monotonic() > note_until:
                    note = ""
                width = shutil.get_terminal_size((80, 24)).columns
                clipped_in, clipped_out = engine.take_clips()
                now = time.monotonic()
                clips = (in_light.update(clipped_in, now), out_light.update(clipped_out, now))
                sys.stdout.write("\r" + status_line(engine, shown_peak, width, note, clips) + "\x1b[K")
                sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        print()
