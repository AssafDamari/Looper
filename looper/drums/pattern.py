"""Drum patterns: which instrument hits on which step, and how hard.

A pattern is a grid of steps (``steps_per_beat`` per beat: 4 = 16th notes,
3 = triplets, 2 = 8th notes) spanning ``bars`` bars, plus an optional one-bar
fill. Presets are written as strings, one character per step::

    "x.x.x.x.x.x.x.x."     . or -  rest
                           o       soft (ghost note)
                           x       normal
                           X       accent

Spaces and ``|`` are ignored, so bars can be laid out readably.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from .kit import INSTRUMENTS

VELOCITY = {".": 0.0, "-": 0.0, "o": 0.45, "x": 0.75, "X": 1.0}

Rows = dict  # instrument -> tuple of velocities, one per step


@dataclass(frozen=True)
class Pattern:
    key: str                     # stable id, saved in the config
    name: str
    beats_per_bar: int
    steps_per_beat: int
    bars: int
    rows: Rows
    fill: Rows = field(default_factory=dict)   # one bar; empty = no fill
    swing: float = 0.0           # delay every second step by this fraction of a step (0..0.6)

    @property
    def steps_per_bar(self) -> int:
        return self.beats_per_bar * self.steps_per_beat

    @property
    def beats(self) -> int:
        return self.bars * self.beats_per_bar

    def step_beat(self, step: int) -> float:
        """Position of ``step`` in beats from the pattern start, with swing applied."""
        beat = step / self.steps_per_beat
        if self.swing and step % 2 == 1:
            beat += self.swing / self.steps_per_beat
        return beat

    def hits(self, rows: Rows | None = None) -> list[tuple[float, str, float]]:
        """(beat, instrument, velocity) for every hit, sorted by time."""
        rows = self.rows if rows is None else rows
        out = [(self.step_beat(i), name, v) for name, vels in rows.items()
               for i, v in enumerate(vels) if v > 0]
        return sorted(out)

    def fill_hits(self) -> list[tuple[float, str, float]]:
        return self.hits(self.fill) if self.fill else []


def parse_row(text: str) -> tuple[float, ...]:
    cleaned = text.replace(" ", "").replace("|", "")
    try:
        return tuple(VELOCITY[c] for c in cleaned)
    except KeyError as err:
        raise ValueError(f"unknown step character {err} in {text!r}") from None


def _parse_rows(rows: dict[str, str], steps_per_bar: int, bars: int | None) -> tuple[Rows, int]:
    parsed = {}
    for name, text in rows.items():
        if name not in INSTRUMENTS:
            raise ValueError(f"unknown instrument {name!r}")
        vels = parse_row(text)
        if not vels or len(vels) % steps_per_bar:
            raise ValueError(f"{name}: {len(vels)} steps is not a whole number of "
                             f"{steps_per_bar}-step bars")
        parsed[name] = vels
    longest = max(len(v) for v in parsed.values()) // steps_per_bar
    bars = bars or longest
    for name, vels in parsed.items():          # a 1-bar row repeats in a longer pattern
        n = len(vels) // steps_per_bar
        if bars % n:
            raise ValueError(f"{name}: {n} bar(s) don't fit a {bars}-bar pattern")
        parsed[name] = vels * (bars // n)
    return parsed, bars


def make_pattern(key: str, name: str, rows: dict[str, str], fill: dict[str, str] | None = None,
                 beats_per_bar: int = 4, steps_per_beat: int = 4, swing: float = 0.0) -> Pattern:
    spb = beats_per_bar * steps_per_beat
    parsed, bars = _parse_rows(rows, spb, None)
    fill_rows = _parse_rows(fill, spb, 1)[0] if fill else {}
    if fill_rows and any(len(v) != spb for v in fill_rows.values()):
        raise ValueError(f"{key}: the fill must be one bar")
    return Pattern(key, name, beats_per_bar, steps_per_beat, bars, parsed, fill_rows, swing)


def _source_beats(target: int, source: int, from_end: bool) -> list[int]:
    """Which source beat to use for each beat of a bar with ``target`` beats."""
    if target <= source:
        return list(range(source - target, source)) if from_end else list(range(target))
    # Longer bar: keep the bar, then alternate its last two beats (kick/snare feel).
    tail = [source - 2 + (i % 2) for i in range(target - source)] if source >= 2 else [0] * (target - source)
    return list(range(source)) + tail


def _remap(rows: Rows, bars: int, steps_per_beat: int, source_bpb: int, beats: list[int]) -> Rows:
    out = {}
    src_bar = source_bpb * steps_per_beat
    for name, vels in rows.items():
        new = []
        for bar in range(bars):
            for b in beats:
                start = bar * src_bar + b * steps_per_beat
                new.extend(vels[start:start + steps_per_beat])
        out[name] = tuple(new)
    return out


def fit_to_meter(pattern: Pattern, beats_per_bar: int) -> Pattern:
    """The same groove with ``beats_per_bar`` beats in each bar.

    A shorter bar keeps the first beats of the groove (and the last beats of the
    fill, where the fill builds up). A longer bar repeats the last two beats.
    """
    source = pattern.beats_per_bar
    if beats_per_bar == source:
        return pattern
    rows = _remap(pattern.rows, pattern.bars, pattern.steps_per_beat, source,
                  _source_beats(beats_per_bar, source, from_end=False))
    fill = {}
    if pattern.fill:
        if beats_per_bar <= source:
            fill = _remap(pattern.fill, 1, pattern.steps_per_beat, source,
                          _source_beats(beats_per_bar, source, from_end=True))
        else:
            # Groove first, then the whole fill on the last beats.
            extra = beats_per_bar - source
            spb = pattern.steps_per_beat
            first_bar = {n: v[:source * spb] for n, v in pattern.rows.items()}
            lead = _remap(first_bar, 1, spb, source, [i % source for i in range(extra)])
            fill = {n: lead.get(n, (0.0,) * (extra * spb)) + pattern.fill.get(n, (0.0,) * (source * spb))
                    for n in set(lead) | set(pattern.fill)}
    return replace(pattern, beats_per_bar=beats_per_bar, rows=rows, fill=fill)
