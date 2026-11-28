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

## The window

- **Top bar:** the audio interface in use (green dot; amber if there were dropouts),
  then **Export WAV…**, **Audio…** (interface, input, buffer size) and **Keys** (every
  shortcut).
- **Session** (left): tempo, beats per bar, count-in, how the first loop snaps,
  click/metronome/monitor switches, overdub sync and **Calibrate overdub timing…**.
- **The loop** (middle): the ring shows the state (READY, RECORDING, OVERDUB…), where you
  are in the loop and the beats. Under it are the layers, the transport buttons (each
  shows its key) and the drums.
- **Mixer** (right): input meter, Loop, Drums and Click faders, output meter. Click the
  number under a fader to reset it.

In a narrow window (under ~1100 px, e.g. half the screen), Session and Mixer stack on
the right and scroll on their own, so the loop and transport stay in view.

## Playing

| Key | Button | What it does |
|---|---|---|
| **Space** | big colored button | Ready → count-in → recording → *closes the loop* → overdub on/off |
| **U** / Backspace | Undo | Remove the last overdub. During an overdub, throw it away |
| **R** | Redo | Bring back an undone overdub |
| **S** / Enter | Stop / Play | Stop, or play from the top |
| hold **Esc** 1 s | Clear | Erase the loop and start over |
| **+ / −** | − / + by the tempo | Tempo (only while Ready) |
| **T** | Tap | Tap the tempo |
| **↑ / ↓** | Loop fader | Loop playback level, −12 to +12 dB (click the number to reset) |
| **K** | Metronome while playing | Click on/off during playback |
| **M** | Hear guitar through app | Hear the guitar through the computer (see below) |
| **[ / ]** | Overdub sync | Nudge overdub timing 1 ms earlier or later |
| **D** | ▶ Drums | Drums on/off (see [Drums](#drums)) |
| **F** | Fill | A drum fill in the next bar, then a crash |
| **Ctrl+E** | Export WAV… | Save the loop with all its layers (and the drums, if you like) |

**The first loop snaps to the beat.** The count-in sets the tempo, so when you press
Space to close the first loop, its length is rounded to the nearest whole bar:

- **A little early:** it keeps recording up to the bar line ("closing in 0.3s").
- **A little late:** it closes on the bar line and keeps playing in time.

Settings (Session card): *First loop snaps to Bar / Beat / Off*, *beats per bar*, *count-in*.

**Hearing yourself:** use your interface's **direct monitor** (knob or switch on the
interface). It has no delay. *Hear guitar through app* also works, but adds a few
milliseconds.

**Loop quieter than your live playing?** That's normal with an amp or interface whose
live sound follows its volume knob. The recording arrives over USB at a fixed, lower
level and comes back through the USB playback path. Raise the **Loop** fader (↑) until the
loop matches your live sound. Recordings usually have plenty of headroom, so +6 to +12 dB
is fine. If stacked layers get too loud, a limiter turns them down smoothly instead of
distorting, and the OUT meter's CLIP light tells you.

**Input level:** set the gain on the interface so your loudest playing peaks around
−12 dB on the IN meter (in the Mixer).

**Clip lights:** they light red when the sound is too loud. Each goes out by itself 3 seconds
after the last overload. Click the meter to turn them off sooner.

- **CLIP on IN:** the guitar is too loud going in. Turn the gain down on the interface.
- **CLIP on OUT:** the stacked layers are too loud coming out. Play overdubs softer, lower
  the Loop fader, or undo the one that pushed it over.

The **Click** fader sets the metronome and count-in volume.

## Drums

A drum track plays along with your loops. It's a separate track: it has its own
fader in the Mixer, and Undo never removes it.

1. Pick a groove (Rock 8ths, Funk, Blues shuffle, Bossa nova, Waltz… 13 in all)
   and set the tempo.
2. Press **D** (or **▶ Drums**). The drums start while READY, so you can jam and
   find the feel. Nothing is recorded yet.
3. Press **Space**. Recording starts on the **next bar line**; the drums are the
   count-in (the click stays quiet while drums play).
4. Press **Space** near the end of a bar to close the loop. The drums lock to the
   loop and stay locked for as long as it plays.

While playing:

- **Change the groove** in the list. It switches on the next bar line.
- **F** plays a fill in the next bar, with a crash on the following downbeat.
- **D** switches the drums off and on. They come back in time.
- **S** stops loop and drums together; Play starts both from the top.
  While READY, **S** stops the drum jam.
- **Clear** keeps the drums going, so you can record a new loop straight away.

Notes:

- With drums on, loops always snap to the bar (or beat): a free-length loop can't
  stay in time with a beat.
- The Waltz is in 3/4: picking it while READY switches to 3/4. Other grooves adapt
  to whatever beats per bar you choose.
- **Export** asks whether to include the drums. With drums, the file covers a whole
  number of loops *and* grooves (a 3-bar loop with a 2-bar groove gives 6 bars), so
  it loops cleanly.
- The kit is synthesized (a drum-machine sound): no sample files to install.

## Calibrating overdub timing

Sound takes a few milliseconds to go out to your headphones and come back in from the
guitar. The app shifts overdubs earlier by that amount, so they land on the beat. It
starts with the delay the driver reports. Calibration measures the real one:

1. Make sure the app says READY (hold Esc to clear any loop).
2. Click **Calibrate overdub timing…** (Session card) and choose a mode:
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
     (e.g. F15i). Alternatively, pick the interface itself in the app's **Audio…**
     settings. If that says the device is busy, use the PipeWire way.
   - **PulseAudio (22.04):** the app opens the interface directly. If it's the wrong
     one, choose it in **Audio…**.
3. **Guitar input:** in Audio…, pick the input number the guitar is plugged
   into. Strum and watch the IN meter move.
4. **Record a loop:** press Space, play along with the count-in click, press Space
   near a bar line. The loop should repeat with no click or gap at the seam.
5. **Overdub:** Space during playback, play, Space to keep. It should sit in time.
6. **Calibrate** (above) and check overdub timing again.
7. **Crackles or dropouts?** Audio… → buffer size 512. The device bar at the top counts
   dropouts.
8. Optional: run the tests with `./install.sh --dev` then `.venv/bin/python -m pytest -q`.

## Troubleshooting

| Problem | Fix |
|---|---|
| Double-click does nothing | Look at `~/.cache/guitar-looper/last-run.log`. If the shortcut moved or broke, run `./install-shortcut.sh` again |
| "Device busy" / can't open the interface | PipeWire: use the default device (set the interface in Settings → Sound). PulseAudio: start with `pasuspender -- ./looper.sh` |
| Wrong interface or no input | **Audio…** in the app, or `.venv/bin/python -m looper --list-devices` |
| "doesn't support 48000 Hz" | Fine. Some interfaces only run at 44.1 kHz and the app switches automatically |
| Overdubs late or early | Calibrate, or nudge with `[` `]` |
| OUT meter's CLIP keeps lighting up | Stacked layers are too loud and the limiter is working. Lower the Loop fader (↓) or play overdubs softer |
| Loop is quieter than playing live | Raise the Loop fader (↑). See "Loop quieter than your live playing?" above |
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
- `looper/ui.py`: the window (PySide6). The theme colors and the stylesheet are at the top of
  the file; `KeyButton`, `Toggle`, `Segmented`, `Fader` and `LevelMeter` are the custom
  controls. `looper/cli.py`: the terminal version.
- `looper/session.py`: device and sample-rate selection, shared by both front ends.
- `looper/calibrate.py`: latency measurement.
- `looper/drums/`: the drum kit (`kit.py`), pattern format (`pattern.py`), grooves
  (`presets.py`), rendering locked to the loop (`render.py`), and `driver.py`, which
  re-renders when the groove, tempo or loop changes.
- `DRUMS_PLAN.md`: the drum design and what comes next.
- `PLAN.md`: design notes and history.

Run the tests with `.venv/bin/python -m pytest -q`. The window tests run offscreen.
