import pytest

from looper.devices import Device, choose_default, parse_server_name, resolve_device


def dev(index, name, max_in=2, max_out=2):
    return Device(index, name, "ALSA", max_in, max_out, 48000.0)


# Roughly what this dev machine (PulseAudio) shows, plus a guitar interface.
PULSE_DEVICES = [
    dev(0, "ThinkPad USB-C Dock Gen2 USB Au: Audio (hw:0,0)", 1, 2),
    dev(2, "sof-hda-dsp: - (hw:3,0)", 2, 0),
    dev(3, "sof-hda-dsp: - (hw:3,3)", 0, 2),
    dev(15, "pulse", 32, 32),
    dev(19, "default", 32, 32),
]

PIPEWIRE_DEVICES = [
    dev(0, "Scarlett 2i2 USB: Audio (hw:1,0)", 2, 2),
    dev(1, "HDA Intel PCH: ALC257 Analog (hw:0,0)", 2, 2),
    dev(5, "pipewire", 64, 64),
    dev(6, "default", 64, 64),
]


def test_parse_server_name():
    assert parse_server_name("Server Name: PulseAudio (on PipeWire 1.4.7)\n") == "pipewire"
    assert parse_server_name("Server String: x\nServer Name: pulseaudio\n") == "pulseaudio"
    assert parse_server_name("") == "none"


def test_pipewire_prefers_pipewire_device_over_hw():
    assert choose_default(PIPEWIRE_DEVICES, "pipewire").name == "pipewire"


def test_pulseaudio_prefers_external_hw_device():
    chosen = choose_default(PULSE_DEVICES, "pulseaudio")
    assert chosen.index == 0


def test_interface_with_more_inputs_beats_dock_and_mic():
    devices = [
        dev(0, "ThinkPad USB-C Dock Gen2 USB Au: Audio (hw:0,0)", 1, 2),
        dev(1, "MAONO AU-BM10: USB Audio (hw:1,0)", 1, 2),
        dev(2, "F15i: USB Audio (hw:2,0)", 2, 2),
        dev(3, "sof-hda-dsp: - (hw:3,0)", 2, 2),
        dev(20, "default", 32, 32),
    ]
    assert choose_default(devices, "pulseaudio").index == 2


def test_builtin_chip_is_not_picked_as_interface():
    devices = [dev(1, "HDA Intel PCH: ALC257 Analog (hw:0,0)"), dev(6, "default")]
    assert choose_default(devices, "pulseaudio").name == "default"


def test_resolve_by_index_and_name():
    assert resolve_device("15", PULSE_DEVICES).name == "pulse"
    assert resolve_device("scarlett", PIPEWIRE_DEVICES).index == 0
    assert resolve_device("default", PULSE_DEVICES).index == 19  # exact match beats substring


def test_resolve_errors():
    with pytest.raises(ValueError, match="No audio device"):
        resolve_device("focusrite", PULSE_DEVICES)
    with pytest.raises(ValueError, match="several"):
        resolve_device("sof-hda", PULSE_DEVICES)


def test_stream_latency_by_device_type():
    from looper.devices import stream_latency

    hw = dev(0, "Scarlett 2i2 USB: Audio (hw:1,0)")
    routed = dev(5, "pulse")
    assert stream_latency(hw, "pulseaudio") == "low"
    assert stream_latency(routed, "pulseaudio") == "high"
    assert stream_latency(dev(5, "pipewire"), "pipewire") == "low"


def test_pick_samplerate_falls_back_to_supported_rate():
    from looper.devices import pick_samplerate

    f15i = Device(2, "F15i: USB Audio (hw:2,0)", "ALSA", 2, 2, 44100.0)
    only_44k = lambda d, o, rate, ch: rate == 44100
    any_rate = lambda d, o, rate, ch: True
    nothing = lambda d, o, rate, ch: False
    assert pick_samplerate(f15i, f15i, 48000, 1, works=only_44k) == 44100
    assert pick_samplerate(f15i, f15i, 48000, 1, works=any_rate) == 48000
    assert pick_samplerate(f15i, f15i, 48000, 1, works=nothing) is None


def test_saved_name_survives_usb_port_change():
    devices = [dev(3, "F15i: USB Audio (hw:3,0)"), dev(20, "default")]
    assert resolve_device("F15i: USB Audio (hw:2,0)", devices).index == 3
