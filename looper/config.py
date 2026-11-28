"""Settings saved between runs in ~/.config/guitar-looper/config.json."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "guitar-looper" / "config.json"


@dataclass
class Config:
    device: str | None = None          # input (and output, unless output_device is set)
    output_device: str | None = None
    input_channel: int = 1             # 1-based, as printed on the interface
    samplerate: int = 48000
    blocksize: int = 256
    monitor: bool = False              # software monitoring (prefer the interface's direct monitor)
    latency_offset_ms: float = 0.0     # added to the reported latency; + moves overdubs earlier
    # Per-interface offsets from calibration or [ ] tuning, keyed by device name
    # without its ALSA slot. Used instead of latency_offset_ms when present.
    latency_offsets: dict = field(default_factory=dict)
    bpm: float = 100.0
    beats_per_bar: int = 4
    count_in_bars: int = 1
    snap: str = "bar"                  # first-loop length: "bar", "beat" or "off"
    click_volume: float = 0.5
    click_while_recording: bool = True # keep the click going during the first take
    click_while_playing: bool = False  # metronome during playback (toggle with k)
    loop_volume_db: float = 0.0        # loop playback level, -12..+12 dB
    drum_style: str = "rock8"          # groove key from looper/drums/presets.py
    drum_volume_db: float = -10.0      # drum track level, -30..+6 dB


def load(path: Path | None = None) -> Config:
    path = path or config_path()
    try:
        data = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return Config()
    known = {f.name for f in fields(Config)}
    return Config(**{k: v for k, v in data.items() if k in known})


def save(config: Config, path: Path | None = None) -> None:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(config), indent=2) + "\n")
