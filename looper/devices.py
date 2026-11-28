"""Sound-server detection and audio device selection.

The dev machine (Ubuntu 22.04) runs PulseAudio; the target laptop (Ubuntu 26.04)
runs PipeWire. They need different devices for low latency:

* PipeWire: open the ALSA "pipewire" (or "default") device, which routes through
  PipeWire. Opening the interface's ``hw:`` device directly usually fails with
  "device busy" because PipeWire holds it.
* PulseAudio: open the interface's ``hw:`` device directly (run under
  ``pasuspender`` so PulseAudio lets go of it).
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass

# ALSA devices that route through a sound server or plugin rather than hardware.
ROUTED_NAMES = ("pipewire", "pulse", "default", "sysdefault")

# Built-in laptop sound chips: never the guitar interface.
BUILTIN_MARKERS = ("sof-hda", "hda intel", "hdmi")


@dataclass(frozen=True)
class Device:
    index: int
    name: str
    hostapi: str
    max_in: int
    max_out: int
    default_samplerate: float

    @property
    def is_hardware(self) -> bool:
        return "(hw:" in self.name

    @property
    def is_builtin(self) -> bool:
        lowered = self.name.lower()
        return any(marker in lowered for marker in BUILTIN_MARKERS)

    @property
    def is_duplex(self) -> bool:
        return self.max_in >= 1 and self.max_out >= 1

    def describe(self) -> str:
        return f"[{self.index}] {self.name} ({self.max_in} in, {self.max_out} out)"


def parse_server_name(pactl_info: str) -> str:
    """Return 'pipewire', 'pulseaudio' or 'none' from ``pactl info`` output."""
    for line in pactl_info.splitlines():
        if line.startswith("Server Name:"):
            return "pipewire" if "pipewire" in line.lower() else "pulseaudio"
    return "none"


def detect_sound_server() -> str:
    try:
        result = subprocess.run(
            ["pactl", "info"], capture_output=True, text=True, timeout=3
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return "none"
    return parse_server_name(result.stdout)


def list_devices() -> list[Device]:
    import sounddevice as sd

    hostapis = sd.query_hostapis()
    devices = []
    for index, info in enumerate(sd.query_devices()):
        devices.append(
            Device(
                index=index,
                name=info["name"],
                hostapi=hostapis[info["hostapi"]]["name"],
                max_in=info["max_input_channels"],
                max_out=info["max_output_channels"],
                default_samplerate=info["default_samplerate"],
            )
        )
    return devices


def _by_exact_name(devices: list[Device], name: str) -> Device | None:
    return next((d for d in devices if d.name == name and d.is_duplex), None)


def choose_default(devices: list[Device], server: str) -> Device | None:
    """Pick the most likely guitar interface for this sound server."""
    if server == "pipewire":
        for name in ("pipewire", "default"):
            device = _by_exact_name(devices, name)
            if device:
                return device

    # PulseAudio or no server: prefer an external (USB) duplex hardware device.
    # Docks and USB mics have one input; audio interfaces usually have two or more,
    # so take the one with the most inputs (first listed wins a tie).
    external = [d for d in devices if d.is_hardware and d.is_duplex and not d.is_builtin]
    if external:
        return max(external, key=lambda d: d.max_in)

    for name in ("default", "pulse", "pipewire"):
        device = _by_exact_name(devices, name)
        if device:
            return device
    return next((d for d in devices if d.is_duplex), None)


COMMON_RATES = (48000, 44100, 96000, 88200)


def _rate_works(device: Device, output: Device, rate: int, input_channels: int) -> bool:
    import sounddevice as sd

    try:
        sd.check_input_settings(device=device.index, channels=input_channels,
                                samplerate=rate, dtype="float32")
        sd.check_output_settings(device=output.index, channels=min(2, output.max_out),
                                 samplerate=rate, dtype="float32")
    except Exception:  # PortAudioError or ValueError, depending on the failure
        return False
    return True


def pick_samplerate(device: Device, output: Device, preferred: int, input_channels: int,
                    works=_rate_works) -> int | None:
    """The preferred rate if the devices support it, else the first one that works.

    Some interfaces only run at one rate (e.g. the F15i is 44.1 kHz only).
    Returns None if nothing works.
    """
    candidates = [preferred, int(device.default_samplerate), *COMMON_RATES]
    for rate in dict.fromkeys(candidates):   # de-duplicate, keep order
        if works(device, output, rate, input_channels):
            return rate
    return None


def stream_latency(device: Device, server: str) -> str:
    """PortAudio latency setting for this device.

    Hardware devices and PipeWire run fine at "low". PulseAudio's ALSA plugin
    stalls or drops out at "low" in duplex mode, so it gets "high" (~35 ms).
    """
    if device.is_hardware or server == "pipewire":
        return "low"
    return "high"


def pipewire_latency_env(blocksize: int, samplerate: int) -> str:
    """Value for PIPEWIRE_LATENCY, which must be set before PortAudio starts."""
    return f"{blocksize}/{samplerate}"


_ALSA_SLOT = re.compile(r"\s*\(hw:\d+,\d+\)$")


def without_slot(name: str) -> str:
    """'F15i: USB Audio (hw:2,0)' -> 'F15i: USB Audio'. The slot changes between USB ports."""
    return _ALSA_SLOT.sub("", name)


def resolve_device(spec: str, devices: list[Device]) -> Device:
    """Find a device by index ("3") or case-insensitive name substring ("scarlett").

    A saved name like 'F15i: USB Audio (hw:2,0)' still matches after the
    interface moves to another USB port and becomes hw:3,0.
    """
    if not spec.isdigit() and _ALSA_SLOT.search(spec):
        exact = [d for d in devices if d.name == spec]
        if exact:
            return exact[0]
        spec = without_slot(spec)
    if spec.isdigit():
        index = int(spec)
        for device in devices:
            if device.index == index:
                return device
        raise ValueError(f"No audio device with index {index}")

    lowered = spec.lower()
    exact = [d for d in devices if d.name.lower() == lowered]
    if exact:
        return exact[0]
    matches = [d for d in devices if lowered in d.name.lower()]
    if not matches:
        raise ValueError(f"No audio device matching {spec!r}")
    if len(matches) > 1:
        names = ", ".join(d.describe() for d in matches)
        raise ValueError(f"{spec!r} matches several devices: {names}")
    return matches[0]
