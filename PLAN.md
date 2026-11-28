# Guitar Looper — Plan

A desktop looper for electric guitar on Ubuntu: plug the guitar into a USB audio
interface, press **Space** to record a first loop after a count-in click, and keep
layering overdubs on top of it, like a looper pedal.

## 1. Tech choice

| Piece | Choice | Why |
|---|---|---|
| Language | Python 3.10+ | Already on Ubuntu 22.04; easy to install on the second laptop |
| Audio I/O | `sounddevice` (PortAudio) + `numpy` | One full-duplex stream with a callback gives sample-accurate timing |
| GUI | `PySide6` (Qt) | Installs from pip (no apt packages), handles key events and custom drawing well |
| WAV export | `soundfile` | Save the loop / stems |
| Audio backend | Auto-detected per machine (see "Two different audio stacks" below) | The dev machine runs PulseAudio, the target laptop runs PipeWire |

Rejected alternative: a browser app (Web Audio). Zero-install, but higher and less
predictable latency, and less control over the audio device.

### Two different audio stacks
| | Dev machine (this one) | Target laptop |
|---|---|---|
| OS | Ubuntu 22.04.5 | **Ubuntu 26.04.1 LTS** |
| Sound server | PulseAudio | **PipeWire** (with WirePlumber) |
| System Python | 3.10 | newer (3.13/3.14 era) |
| Display | X11 | Wayland by default |

The app picks a backend at startup (detected with `pactl info`) and lets you override
it in settings:
- **PipeWire (target laptop, primary):** open the PortAudio ALSA `pipewire` device.
  The launcher sets `PIPEWIRE_LATENCY=128/48000`, which asks PipeWire for a small
  buffer (~2.7 ms). Fallback: run under `pw-jack` and use PortAudio's JACK API.
  Opening the interface directly as `hw:` is avoided here, because PipeWire
  normally holds the device and the open would fail with "device busy".
- **PulseAudio (dev machine):** open the interface's ALSA `hw:` device directly
  (~5–10 ms). The launcher wraps the app in `pasuspender` so PulseAudio releases it.
- **Calibration matters more on PipeWire:** the latency PortAudio reports through the
  PipeWire ALSA plugin is less reliable, so the app suggests running calibration the
  first time a device is used, and saves the offset per device name.

## 2. How it behaves

### Controls
| Key | Action |
|---|---|
| **Space** | Main footswitch (see the state machine) |
| **Backspace / U** | Undo last layer (press again = redo) |
| **Enter / S** | Stop / play the loop |
| **Esc** (hold 1 s) | Clear everything, back to idle |
| **M** | Metronome on/off during playback |
| **↑ / ↓** | BPM ±1 (only while idle) |
| **Ctrl+E** | Export the mix to WAV |

Settings panel: input device, output device, input channel (guitar is usually
input 1 or 2 on the interface), BPM, time signature (default 4/4), count-in length
(1 or 2 bars), snap mode (bar / beat / off), latency offset, click volume.

### State machine (Space)
```
IDLE ──Space──▶ COUNT_IN ──(count-in ends on the downbeat)──▶ RECORDING_FIRST
RECORDING_FIRST ──Space──▶ (snap) ──▶ [CLOSING until snap point] ──▶ PLAYING
PLAYING ──Space──▶ OVERDUBBING ──Space──▶ PLAYING
PLAYING / OVERDUBBING ──Enter──▶ STOPPED ──Enter──▶ PLAYING
any ──Esc hold──▶ IDLE
```

### Count-in (requirement 4)
- BPM and time signature are set before recording (default 100 BPM, 4/4).
- Space starts a 1-bar count-in: synthesized clicks, accented on beat 1, with a big
  4-3-2-1 countdown on screen.
- Recording starts at exactly the next downbeat. The engine counts samples, so the
  start is sample-accurate (not tied to when the keypress was handled).
- The metronome can keep running during the first recording (default on) and is
  optional after that.

### Smart loop close: snapping to the beat (requirement 5)
Because the BPM is known from the count-in, the loop length can be snapped to the
musical grid instead of trusting the exact keypress moment:

1. At the second Space press, measure `E` = samples since the recording downbeat,
   minus a reaction-time allowance.
2. `n = max(1, round(E / bar_len))` → loop length `L = n × bar_len`
   (bar by default; beat or off in settings).
3. **Pressed early** (`L > E`): keep recording until `L`, then close automatically.
   The UI shows "closing in 0.4 s…".
4. **Pressed late** (`L ≤ E`): close right away. The extra audio past `L` (e.g. a
   ringing chord) is mixed into the start of the loop, so the tail isn't lost.
   This is what hardware loopers do.
5. Apply a ~5 ms equal-power crossfade at the seam so it doesn't click.

The loop length is always a whole number of bars at the set BPM, so the metronome,
the loop, and the overdubs stay locked with no drift. Snap mode "off" gives a
free-length loop.

### Overdubs (requirement 3)
- The first loop sets `L`. Every later recording is a **layer** the same length as
  `L`, written at `(play_position − latency) mod L`.
- Overdub keeps going across loop passes, summing into the same layer, until Space
  is pressed again (like a pedal).
- The playback mix is a cached buffer: `mix += input` while overdubbing, and
  `mix −= layer` on undo, so the audio callback stays cheap.
- Soft limiter on the output so stacked layers don't clip.

### Latency compensation (key to "no drift")
What you hear is late by the output latency, and what you play reaches the computer
late by the input latency. Without correction, every overdub lands ~10–40 ms late
and the layers smear.
- Default offset = `stream.latency` (input + output) reported by PortAudio.
- **Calibrate** button: plays a click and records it back. Either hold the guitar
  pickup near the speaker or run a cable from the interface output to its input. It
  then measures the round-trip time by cross-correlation and saves the offset.
- Manual ± ms slider for fine-tuning.
- Monitoring: use the interface's **direct monitor** (zero latency). Software
  monitoring is an optional toggle, off by default.

### Screen
- Large state banner, color-coded (grey idle, yellow count-in, red recording,
  green playing, orange overdub).
- Circular loop-progress ring with beat ticks, current bar and beat.
- Countdown digits during count-in.
- Input level meter with a clip indicator, for setting guitar gain.
- Layer list (layer 1, 2, 3…, with undo state) and the BPM / loop-length readout.

## 3. Architecture

```
looper/
  __main__.py      # entry point: python -m looper
  engine.py        # audio stream + callback, state machine, buffers
  timing.py        # BPM/bar math, snap logic (pure functions, unit-tested)
  click.py         # synthesized click samples (accent / normal)
  layers.py        # layer store, mix cache, undo/redo, tail wrap, crossfade
  calibrate.py     # round-trip latency measurement
  config.py        # ~/.config/guitar-looper/config.json
  ui.py            # PySide6 window, key handling, drawing
tests/
  test_timing.py   # snap math: early/late press, min 1 bar, beat mode
  test_layers.py   # overdub wrap, undo/redo, tail mixing, crossfade
  test_engine.py   # drive the callback offline with a fake sine input
install.sh         # setup on any Ubuntu machine (see section 4)
guitar-looper.desktop
requirements.txt   # version ranges that work on Python 3.10 through 3.14
README.md
```

Real-time rules for the audio callback (48 kHz, 256-frame blocks ≈ 5.3 ms):
- All buffers are preallocated (max loop of 5 minutes at 48 kHz mono, ~58 MB float32).
- The UI talks to the engine through a lock-free command queue (`SimpleQueue.get_nowait`).
  The engine publishes state (position, levels) through plain attributes the UI
  polls at 30 fps.
- No allocation, logging or locks inside the callback. Numpy slice operations only.

## 4. Running it on the other Ubuntu laptop (requirement 6)

The project is a plain folder (git repo or zip on a USB stick). On the laptop:

```bash
./install.sh
```

`install.sh` does the following:
1. `sudo apt install python3-venv libportaudio2 libsndfile1 libxcb-cursor0`.
   `libxcb-cursor0` lets Qt fall back to X11 if Wayland has problems.
2. Creates `.venv` with the system Python and runs `pip install -r requirements.txt`.
   A venv is required on 26.04: system-wide `pip install` is blocked there (PEP 668).
3. Detects the sound server. On PipeWire it checks that `pipewire-alsa` (and
   optionally `pipewire-jack`) is installed. On PulseAudio it adds the user to the
   `audio` group.
4. Installs `guitar-looper.desktop` into `~/.local/share/applications`, so it shows in
   the app menu, plus a `looper` launcher script that sets the backend environment
   (`PIPEWIRE_LATENCY` or `pasuspender`, as above).

No Claude Code or dev tools are needed there. README.md covers interface setup,
direct monitoring, and troubleshooting for both sound servers.

**Dependency versions:** the two machines have different Python versions, so
`requirements.txt` uses version ranges instead of exact pins. For example, current
numpy releases no longer support Python 3.10, while old ones don't support 3.14, so
pip has to pick a different numpy on each machine. Only stable APIs are used.

**Testing gap:** development and automated tests run here (22.04, PulseAudio). The
PipeWire path can only be fully checked on the laptop, so milestone 6 includes a
short checklist to run there: device shows up, calibration result, loop and
overdub timing by ear.

Dropped: the single-file PyInstaller build. A binary built on 22.04 would run on
26.04, but its bundled Qt and PortAudio could clash with PipeWire and Wayland.
Installing from source on the laptop is more reliable.

## 5. Build milestones

1. ✅ **Audio engine core**: device selection, full-duplex stream, record a buffer and
   loop it. Tested offline with a fake input, then with the guitar through a
   terminal test harness (`python -m looper`).
   Findings on this machine:
   - Direct `hw:` device at "low" latency: ~10.7 ms each way, no dropouts.
   - Through PulseAudio's ALSA plugin, "low" latency usually stalls the duplex
     stream; "high" (~35 ms) is reliable. The app picks this automatically, and a
     watchdog reopens a stalled stream and falls back to "high".
   - Ubuntu 22.04's PortAudio has no JACK host API, so the `pw-jack` fallback only
     works if 26.04's PortAudio build includes JACK. Check this on the laptop.
2. ✅ **Count-in + snap**: metronome, count-in, sample-accurate start, snap logic,
   crossfade. Built on one shared timeline (`grid`) in `engine.py` instead of a
   separate `timing.py`. Clicks, the first take and overdubs are all placed on it
   and corrected by the round-trip latency, and playback clicks are locked to the
   loop position, so nothing drifts. Changed from the original plan: audio played
   after the bar line is not folded into the loop start, because a chord struck on
   the next "one" would double the downbeat. Only a 10 ms crossfade is used. Terminal
   keys: `+ -` tempo, `t` tap tempo, `b` beats per bar, `g` snap mode,
   `k` metronome during playback.
3. ✅ **Overdubs** (built before milestone 2, at the user's request): layers, mix
   cache, multi-level undo/redo, stop/play, output clip protection, and latency
   compensation from the reported stream latency plus a manual offset (`[ ]` keys,
   saved). F15i: 44.1 kHz only, 5.8 ms each way, so overdubs are shifted 11.6 ms.
   The limiter is a hard clip for now; a soft limiter is still to do.
4. ✅ **GUI** (`looper/ui.py`, PySide6-Essentials, ~250 MB instead of 670 MB for full
   PySide6): state banner, loop ring with beat ticks, layer list, input meter with
   clip lights, tempo/count-in/snap/metronome/monitor/sync controls, an audio
   settings dialog, and WAV export. `python -m looper` opens the window;
   `--cli` keeps the terminal version. Shared startup code lives in
   `looper/session.py`. Keys are caught application-wide so Space never "clicks" a
   focused button, and held keys don't repeat. Clear is hold-Esc (1 s) or the button
   with a confirmation.
   PySide6 6.12.0 drops a reference to `None` on every call when running on
   Python < 3.12, which crashed the window within seconds here (Python 3.10). The
   requirements limit it to < 6.12 on those Pythons, `qt_problem()` falls back to the
   terminal version if a broken combination is installed, and
   `test_redraw_does_not_leak_none` guards against it coming back.
5. ✅ **Latency calibration** (`looper/calibrate.py`): the engine plays clicks and
   records at the same time. The delay to each answering onset, in the engine's
   clock, is the overdub correction. Two modes: play along (16 clicks, hit muted
   strings, first 4 are warm-up; measures your feel too) and loopback cable
   (12 clicks, sub-0.1 ms accurate, with the click's own attack bias subtracted).
   Results are rejected when too few clicks are answered or the timing is too
   uneven. They're saved per interface (ignoring the ALSA slot). Window: "Calibrate…"
   button. Terminal: `--calibrate play|cable`.
6. ✅ **Packaging**: `install.sh` installs missing system libraries (it checks for the
   library files and tries the old and new `t64` package names), creates `.venv`,
   checks that everything loads, adds the shortcut, and lists audio devices. It's
   safe to re-run. Tested on a fresh copy here: about 30 s the first time, 4.5 s on a
   re-run, and all tests pass in the copy. `README.md` covers install, keys,
   calibration, troubleshooting, moving to another computer (`git archive`), and a
   first-run checklist for the 26.04 laptop.
   **Still to do on the laptop:** run the checklist. The PipeWire path, Wayland, and
   Python 3.13/3.14 have only been tested in theory.
   After milestone 6: clip lights switch off 3 s after the last overload. A Loop
   volume control (−12..+12 dB, ↑/↓) handles the F15i case, where the live sound
   follows the amp's volume knob but the USB recording arrives around −20 dBFS. The
   hard clip was replaced by a block-based peak limiter (unity below full scale,
   ~1 ms attack, ~0.25 s release). The terminal now reads arrow keys as whole escape
   sequences.
7. Nice-to-haves (later): WAV export, per-layer volume/mute, multiply loop length
   (×2), MIDI footswitch support, save/load sessions.

## 6. Machines

- **Dev (this machine):** Ubuntu 22.04.5, Python 3.10.12, PulseAudio, JACK installed.
  `sounddevice` is not installed yet; it goes into the project venv.
- **Target laptop:** Ubuntu 26.04.1 LTS, PipeWire, Wayland. No Claude Code.
  Installed with `install.sh`.

## Drums (after milestone 6)

Phase 1 of `DRUMS_PLAN.md` is done ✅: a synthesized kit, 13 grooves with fills, a drum jam
while READY (Space records from the next bar), and a drum track locked to the loop.
Phases 2 (step sequencer / drum pad) and 3 (MIDI / WAV import) are next.
