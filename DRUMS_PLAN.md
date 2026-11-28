# Drum Layer — Design Plan

Goal: a drum track that plays in time with the loops, can be used before, during and
after recording, and never drifts.

## 1. Ways to get drums, compared

| Option | What you do | Pros | Cons | Verdict |
|---|---|---|---|---|
| **A. Built-in grooves** | Pick a style ("Rock 8ths", "Funk 16ths", "Shuffle"…) | Zero effort, follows tempo and time signature automatically, works like a looper pedal's rhythm section | Limited to the styles provided | **Phase 1**, the foundation |
| **B. Step sequencer** | Click a grid (instruments × 16th-note steps) to build or edit a pattern | Creates any groove, always perfectly in time, editable, saveable | Takes a few minutes per pattern | **Phase 2**, your "create a drum loop" idea |
| **C. Live drum pad** | Tap keys or pads while it plays; taps land on the step grid | Fun and fast, feels like playing | Timing from a keyboard is rough, so it needs quantizing | **Phase 2**, a recording mode of B |
| **D. Import WAV drum loop** | Load a ready-made loop file | Real recorded drums, huge free libraries | The file has its own tempo. The loop then sets the tempo; changing the tempo needs time-stretching | **Phase 3** |
| **E. Import MIDI groove** | Load a `.mid` drum file | Thousands of free grooves, played back at **any** tempo, editable in B | Sounds like the built-in kit, not the original recording | **Phase 3**, better than D for most uses |
| F. Record drums through the guitar input | Beatbox or tap the guitar body as an overdub | Already works today | Hard to sound like drums | No work needed |
| G. Auto-generated / AI drums | Drums that follow your playing | Impressive | Complex, unpredictable timing, heavy dependencies | Not planned |

**Recommendation:** start with **A**, which delivers the most value. Then add **B+C** (create your own) and
**E/D** (import). All of them feed the same drum engine, so each phase builds on the last.

## 2. How the drums fit the looper

### One more track, not a layer
The drums are a **separate track** next to the loop, **not** mixed into the loop:

- **Own controls:** drum volume, mute (`D`), and pattern change at any time, without touching the guitar.
- **Undo/redo** affects only guitar layers. Undo never removes the drums.
- **Export** offers "with drums" or "guitar only".

### Timing: same shared timeline, no drift
The engine already places everything on one sample-accurate timeline (`grid`): the
click, the first take, overdubs. Drums use it the same way:

- A pattern (hits at beat positions, with velocities) is **pre-rendered into an
  audio buffer** on the UI thread whenever the pattern, kit, tempo or time signature
  changes. The audio thread then only copies samples, as it does for the loop, so it's
  cheap and safe.
- **Before the loop closes**, the drums play from `grid mod drum_length`.
- **After the loop closes**, the drum buffer is re-rendered to an exact
  **multiple of the loop length**: for a 3-bar loop with a 2-bar groove, 6 bars, which
  is the least common multiple. Drum position = `grid mod (k × loop_length)`. That locks
  the drums to the loop permanently, even when a beat isn't a whole number of
  samples. This is the same trick that keeps the metronome locked today.
- Latency compensation needs no changes. You play along with the drums exactly as you
  do with the click, and your playing lands on the grid.

### The new flow (drums on)
1. Choose a groove and tempo. Press **▶ Drums** (or `D`). The drums start playing while READY,
   so you can jam and find the feel. Nothing is recorded yet.
2. Press **Space**. Recording starts on the **next bar line**; the drums *are*
   the count-in, so the click is muted. If the drums weren't playing, Space starts them
   with a one-bar count-in, as the click does now.
3. Press **Space** again to close the loop. It snaps to the bar as usual, and the drums carry on.
4. Overdub as usual. Change the groove, mute the drums (`D`) or play a fill (`F`) at any time.

With drums on, "No snapping" isn't allowed: a free-length loop can't stay in time with a drum
beat. The snap setting switches to "bar" and explains why.

### Drum sounds (the kit)
- **Built-in synthesized kit:** kick (pitched sine sweep), snare (noise and tone),
  closed/open hi-hat (filtered noise), clap, rim, toms, crash/ride. No sound files,
  no licensing questions, small, and the same on every machine. It sounds like a drum machine.
- **Custom kit folder:** drop `kick.wav`, `snare.wav`, `hihat.wav`… into a folder and
  choose it as the kit, to use real drum samples you like. Missing pieces fall back to
  the synthesized ones.
- Mono to start with, matching the current output. Stereo panning (hats left, ride right)
  comes later.

## 3. Phases

### Phase 1: drum engine + built-in grooves ✅ done

Built as planned, with these differences:
- **Mute is the on/off switch (`D`).** Drums are always placed by the timeline, so
  switching them back on mid-loop brings them back in time. No separate mute needed.
- **The groove restarts from its top on the recording downbeat**, so bar 1 of the
  groove is always bar 1 of the loop. Every later render (lock, groove change) relies on that.
- **Fills** replace the groove for one bar and add a crash on the next downbeat.
- Short fades (3 ms out, 1 ms in) around every jump (groove change, fill, restart)
  keep ringing cymbals from clicking.
- **S** while jamming stops the drums. **Clear** keeps them going (except when
  stopped). Space while jamming records from the next bar.
- 13 grooves (6/8 ballad replaced by "Slow blues 12/8" and "Hip-hop (swung)"), since
  the app's meters are in quarter notes.
- Terminal version: `d` drums, `f` fill, `y` next groove.
- Export asks "Include the drums?". With drums it writes a whole drum cycle.
- Audio-thread cost: about 0.4% of real time at 48 kHz/256.

Original plan:
- `looper/drums/`:
  - `kit.py`: synthesized drum sounds.
  - `pattern.py`: the pattern data model (instruments × steps × velocity, length in bars,
    steps per beat, swing).
  - `render.py`: renders a pattern to audio at a given tempo and sample rate.
  - `presets.py`: about 12 grooves: rock 8ths, rock 16ths, half-time, pop, disco,
    funk, shuffle/blues (swing), reggae one-drop, bossa, metal double-kick, 6/8 ballad,
    3/4 waltz. Each one includes a 1-bar fill.
- Engine:
  - the drum track (buffer, volume, mute) and playback locked to the grid
  - drums playing while READY, with recording starting on the next bar line
  - re-rendering to a multiple of the loop length on close
  - the drums replace the count-in click when they're already playing
- Window: a **Drums** row with ▶/■ Drums, a style dropdown, drum volume, mute,
  and Fill. Keys: `D` (drums on/off/mute), `F` (fill on the next bar).
- Export: "with drums" checkbox.
- Tests: hit positions against the grid, locking over 1000 loop cycles at non-integer
  beat lengths, start on the next bar, undo leaves the drums alone, mute/volume, rendering speed.

### Phase 2: create your own (step sequencer + drum pad, about 1 session)
- **Pattern editor** window: a grid of rows (kick, snare, hats, …) by 16th-note
  columns, for 1–4 bars.
  - A click cycles each cell: off → soft → normal → accent.
  - Copy bar, clear row, and a swing slider.
- Changes are heard **live while the loop plays**; the buffer is re-rendered on each edit.
- **Pad mode:** keys `Z X C V B N` (kick, snare, closed hat, open hat, clap, tom) or
  the on-screen pads. Taps are recorded into the pattern, quantized to the nearest
  16th note and corrected for latency like overdubs, then appear in the grid for editing.
- Save and load patterns as small JSON files in `~/.config/guitar-looper/patterns/`.
  They appear in the style dropdown under "My grooves". Any built-in groove can be opened
  and edited as a starting point.

### Phase 3: import (about 1 session)
- **MIDI grooves** (`mido`, 55 KB, pure Python):
  - General MIDI drum notes are mapped onto the kit; the original timing feel is kept.
  - The loop length is rounded up to whole bars.
  - The groove plays at any tempo, and can be opened in the editor.
- **WAV drum loops** (`soundfile`; `soxr`, 245 KB, for clean sample-rate conversion):
  - The **file sets the tempo**. From its duration the app proposes a bar count and the
    matching BPM ("4 bars at 92.0 BPM"), and you can pick 2, 4 or 8 bars instead.
  - Only possible while READY, since it changes the tempo.
  - Trim silence at the start; give a warning if the file isn't a clean loop.
- **Custom kit folder** (see "Drum sounds" above).

### Phase 4: extras (later, pick what you miss)
- A/B pattern variations (verse/chorus), switched on the next bar.
- Intro count with drumsticks, and an ending hit when you stop.
- Automatic fill on the last bar before the loop repeats.
- Stereo output with a panned kit.
- Time-stretching WAV loops to the current tempo (needs Rubber Band; heavier dependency).
- Save/load a whole session: guitar layers, drum pattern and settings.

## 4. Risks and how they're handled

| Risk | Handling |
|---|---|
| Rendering a long pattern takes time | Render on the UI thread into a new buffer, then swap it in at the next drum-cycle boundary. A 6-bar render is a few ms of numpy |
| Changing the groove mid-loop jumps awkwardly | Swap at the next **bar line**, never mid-bar |
| CPU for audio thread | Drums are one buffer copy per block, the same cost as the loop |
| Drums plus loop too loud | Separate drum volume. The existing limiter protects the output |
| WAV loop tempo is ambiguous (46/92/184 BPM) | Offer the candidates and let the user pick |
| Licensing of drum sounds | The built-in kit is synthesized, so no samples are shipped. Users bring their own kits and loops |
| Keyboard taps are imprecise | Pad mode quantizes to 16ths with latency correction; edit afterwards |

## 5. Decisions for you

1. **Kit sound:** synthesized drum-machine kit to start (recommended, no licensing),
   or bundle a free (CC0) sampled acoustic kit, which sounds more realistic but adds about 2–5 MB.
2. **Drums before recording:** drums can run while READY so you can jam first, with recording
   starting on the next bar (recommended, like a looper pedal's rhythm mode). The
   alternative is drums that start only together with recording.
3. **Order of phases 2 and 3:** create-your-own first (recommended), or import first,
   if you already have drum loops or MIDI files you want to use.
