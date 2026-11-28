"""Opening the audio device and engine from saved settings.

Shared by the terminal app and the window, so both pick devices, sample rates
and latency settings the same way.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from .config import Config
from .devices import (
    Device,
    choose_default,
    detect_sound_server,
    list_devices,
    pick_samplerate,
    pipewire_latency_env,
    resolve_device,
    stream_latency,
    without_slot,
)
from .engine import AudioIO, Engine


class SessionError(Exception):
    """Could not open audio. ``hint`` suggests a fix, if there is one."""

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.hint = hint


def prepare_audio(cfg: Config) -> tuple[str, list[Device]]:
    """Detect the sound server and list devices. Call once, before anything else touches audio."""
    server = detect_sound_server()
    if server == "pipewire":
        # Must be set before PortAudio initializes (list_devices imports it).
        os.environ.setdefault("PIPEWIRE_LATENCY", pipewire_latency_env(cfg.blocksize, cfg.samplerate))
    return server, list_devices()


def pick_devices(cfg: Config, server: str, devices: list[Device]) -> tuple[Device | None, Device | None]:
    """(input device, output device) from the settings, or the automatic choice."""
    try:
        device = resolve_device(cfg.device, devices) if cfg.device else choose_default(devices, server)
        output = resolve_device(cfg.output_device, devices) if cfg.output_device else device
    except ValueError as err:
        raise SessionError(str(err), "Run with --list-devices to see what's available.") from err
    return device, output


@dataclass
class Session:
    engine: Engine
    audio: AudioIO
    device: Device
    output: Device
    server: str
    channel: int          # 1-based input number
    notes: list[str]      # things worth telling the user (e.g. a sample-rate fallback)

    @property
    def samplerate(self) -> int:
        return self.engine.samplerate

    def describe(self) -> list[str]:
        in_lat, out_lat = self.audio.latency_seconds
        sr = self.samplerate
        return [
            f"Sound server: {self.server}",
            f"Input:  {self.device.name}, input {self.channel}",
            f"Output: {self.output.name}",
            f"{sr} Hz, block {self.audio._params['blocksize']}, "
            f"reported latency in {in_lat * 1000:.1f} ms / out {out_lat * 1000:.1f} ms",
            f"Overdub timing correction: {self.engine.latency_samples / sr * 1000:.1f} ms "
            f"(offset {self.audio.latency_offset_ms:+.0f} ms)",
        ]


def open_session(cfg: Config, server: str, devices: list[Device]) -> Session:
    """Create the engine and (unstarted) audio stream described by ``cfg``."""
    device, output = pick_devices(cfg, server, devices)
    if device is None or device.max_in < 1 or output is None or output.max_out < 1:
        raise SessionError("No usable audio device found.", "Plug in the audio interface, then try again.")

    channel = cfg.input_channel
    if not 1 <= channel <= device.max_in:
        raise SessionError(f"{device.name} has {device.max_in} input(s); input {channel} doesn't exist.",
                           f"Choose an input from 1 to {device.max_in}.")

    notes = []
    samplerate = pick_samplerate(device, output, cfg.samplerate, input_channels=channel)
    if samplerate is None:
        raise SessionError(f"No common sample rate works for {device.name}"
                           + (f" and {output.name}" if output.index != device.index else "") + ".")
    if samplerate != cfg.samplerate:
        notes.append(f"{device.name} doesn't support {cfg.samplerate} Hz; using {samplerate} Hz")

    engine = Engine(
        samplerate=samplerate,
        input_channel=channel - 1,
        monitor=cfg.monitor,
        bpm=cfg.bpm,
        beats_per_bar=cfg.beats_per_bar,
        count_in_bars=cfg.count_in_bars,
        snap=cfg.snap,
        click_volume=cfg.click_volume,
        click_while_recording=cfg.click_while_recording,
        click_while_playing=cfg.click_while_playing,
        loop_volume_db=cfg.loop_volume_db,
        drum_volume_db=cfg.drum_volume_db,
    )
    try:
        audio = AudioIO(
            engine,
            input_device=device.index,
            output_device=output.index,
            input_channels=channel,
            output_channels=min(2, output.max_out),
            blocksize=cfg.blocksize,
            latency=stream_latency(device, server),
            latency_offset_ms=device_offset(cfg, device),
        )
    except Exception as err:  # PortAudio raises several types; report them all plainly
        hint = ""
        if server == "pipewire" and device.is_hardware:
            hint = "PipeWire holds the hardware device; choose the 'pipewire' device instead."
        elif server == "pulseaudio" and device.is_hardware:
            hint = "PulseAudio may be holding the device; start the app with 'pasuspender --'."
        raise SessionError(f"Couldn't open {device.name}: {err}", hint) from err

    return Session(engine, audio, device, output, server, channel, notes)


def device_offset(cfg: Config, device: Device) -> float:
    """The latency offset saved for this interface, else the general one."""
    return cfg.latency_offsets.get(without_slot(device.name), cfg.latency_offset_ms)


def remember(cfg: Config, session: Session) -> None:
    """Copy the session's current choices back into ``cfg`` (for saving).

    The sample rate is left alone: cfg keeps the preferred rate, so a fallback
    for one device doesn't stick when another device is used.
    """
    engine = session.engine
    cfg.device = session.device.name
    cfg.output_device = session.output.name if session.output.index != session.device.index else None
    cfg.input_channel = session.channel
    cfg.blocksize = session.audio._params["blocksize"]
    cfg.monitor = engine.monitor
    cfg.latency_offset_ms = session.audio.latency_offset_ms
    cfg.latency_offsets[without_slot(session.device.name)] = session.audio.latency_offset_ms
    cfg.bpm, cfg.beats_per_bar = engine.bpm, engine.beats_per_bar
    cfg.count_in_bars, cfg.snap = engine.count_in_bars, engine.snap
    cfg.click_volume = engine.click_volume
    cfg.click_while_recording = engine.click_while_recording
    cfg.click_while_playing = engine.click_while_playing
    cfg.loop_volume_db = engine.loop_volume_db
    cfg.drum_volume_db = engine.drum_volume_db
