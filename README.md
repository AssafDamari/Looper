# Guitar Looper

A looper for electric guitar, like a looper pedal on your computer. Plug the guitar
into a USB audio interface and press **Space**. After a one-bar count-in it records
your first loop. Press **Space** again at the end of a bar and the loop locks to the
beat and starts playing. Keep layering overdubs on top.

Works on Ubuntu 22.04 (PulseAudio) and Ubuntu 26.04 (PipeWire).

## Install

Copy this folder to the machine (see [Moving it to another computer](#moving-it-to-another-computer)), then:

```bash
cd Looper
./install.sh
```

The script installs any missing system libraries (it asks for your password only
if something is missing), sets up a private Python environment in `.venv`, and adds
a **Guitar Looper** shortcut to the Desktop and the app menu. Running it again is
safe.

## Start

- Double-click **Guitar Looper** on the Desktop, or find it in the app menu.
- From a terminal: `./looper.sh`. For the terminal-only version: `.venv/bin/python -m looper --cli`.

## Playing

| Key | Button | What it does |
|---|---|---|
| **Space** | big colored button | Ready → count-in → recording → *closes the loop* → overdub on/off |
| **U** / Backspace | Undo | Remove the last overdub. During an overdub, throw it away |
| **R** | Redo | Bring back an undone overdub |
| **S** / Enter | Stop / Play | Stop, or play from the top |
| hold **Esc** 1 s | Clear | Erase the loop and start over |
| **+ / −** | Tempo box | Tempo (only while Ready) |
| **T** | Tap | Tap the tempo |
| **K** | Metronome while playing | Click on/off during playback |
| **M** | Monitor through app | Hear the guitar through the computer (see below) |
| **[ / ]** | Overdub sync | Nudge overdub timing 1 ms earlier or later |
| **Ctrl+E** | Export WAV… | Save the loop with all its layers |

**The first loop snaps to the beat.** The count-in sets the tempo, so when you press
Space to close the first loop, its length is rounded to the nearest whole bar:

- **A little early:** it keeps recording up to the bar line ("closing in 0.3s").
- **A little late:** it closes on the bar line and keeps playing in time.

Settings: *Snap to bar / beat / no snapping*, *beats per bar*, *count-in length*.

**Hearing yourself:** use your interface's **direct monitor** (knob or switch on the
interface). It has no delay. *Monitor through app* also works, but adds a few
milliseconds.

**Input level:** set the gain on the interface so your loudest playing peaks around
−12 dB on the Input meter. If the red CLIP light comes on, turn the gain down. Click the
meter to reset the light.

## Calibrating overdub timing

Sound takes a few milliseconds to go out to your headphones and come back in from the
guitar. The app shifts overdubs earlier by that amount, so they land on the beat. It
starts with the delay the driver reports. Calibration measures the real one:

1. Make sure the app says READY (hold Esc to clear any loop).
2. Click **Calibrate…** and choose a mode:
   - **Play along (no cable):** mute the strings and strum a sharp *chk* on each of 16
     clicks. This measures your own feel too.
   - **Loopback cable (most precise):** connect the interface's output to its guitar
     input with a cable. Turn **direct monitor off** first, or it will feed back.
3. Click **Apply**. The result is saved for that interface.

If overdubs still sound a bit late, press `]`. If they sound early, press `[`.

## First run on a new machine

Checklist for the Ubuntu 26.04 laptop (PipeWire), or any new install:

1. **`./install.sh` finished** and printed the audio device list.
2. **Choose the interface.**
   - **PipeWire (26.04):** the app plays and records through PipeWire's default
     device. In **Settings → Sound**, set **both Output and Input to your interface**
     (e.g. F15i). Alternatively, pick the interface itself in the app's **Audio
     settings…**. If that says the device is busy, use the PipeWire way.
   - **PulseAudio (22.04):** the app opens the interface directly. If it's the wrong
     one, choose it in **Audio settings…**.
3. **Guitar input:** in Audio settings, pick the input number the guitar is plugged
   into. Strum and watch the Input meter move.
4. **Record a loop:** press Space, play along with the count-in click, press Space
   near a bar line. The loop should repeat with no click or gap at the seam.
5. **Overdub:** Space during playback, play, Space to keep. It should sit in time.
6. **Calibrate** (above) and check overdub timing again.
7. **Crackles or dropouts?** Audio settings → buffer size 512. The status bar counts
   dropouts.
8. Optional: run the tests with `./install.sh --dev` then `.venv/bin/python -m pytest -q`.

## Troubleshooting

| Problem | Fix |
|---|---|
| Double-click does nothing | Look at `~/.cache/guitar-looper/last-run.log`. If the shortcut moved or broke, run `./install-shortcut.sh` again |
| "Device busy" / can't open the interface | PipeWire: use the default device (set the interface in Settings → Sound). PulseAudio: start with `pasuspender -- ./looper.sh` |
| Wrong interface or no input | **Audio settings…** in the app, or `.venv/bin/python -m looper --list-devices` |
| "doesn't support 48000 Hz" | Fine. Some interfaces only run at 44.1 kHz and the app switches automatically |
| Overdubs late or early | Calibrate, or nudge with `[` `]` |
| OUT CLIP lights up | Stacked layers got too loud. Play overdubs a little softer |
| Window says "not available", terminal version starts instead | The message says how to fix it. Usually re-run `./install.sh` |

Settings are saved in `~/.config/guitar-looper/config.json`. Delete that file to
start fresh.

## Moving it to another computer

Make an archive of the code (without the Python environment):

```bash
git archive --format=tar.gz --prefix=Looper/ -o ~/guitar-looper.tar.gz HEAD
```

Copy `guitar-looper.tar.gz` to the other computer (USB stick, cloud drive…), then:

```bash
tar xzf guitar-looper.tar.gz && cd Looper && ./install.sh
```

To update later, repeat with a new archive. Your settings stay in `~/.config`.

## Uninstall

```bash
rm ~/.local/share/applications/guitar-looper.desktop ~/Desktop/guitar-looper.desktop
rm -r ~/.config/guitar-looper ~/.cache/guitar-looper
```

Then delete the `Looper` folder.

## For developers

- `looper/engine.py`: the audio engine. The count-in, loop, overdubs and click all run
  on one sample-accurate timeline.
- `looper/ui.py`: the window (PySide6). `looper/cli.py`: the terminal version.
- `looper/session.py`: device and sample-rate selection, shared by both front ends.
- `looper/calibrate.py`: latency measurement.
- `PLAN.md`: design notes and history.

Run the tests with `.venv/bin/python -m pytest -q`. The window tests run offscreen.
