"""Keeps the engine's drums rendered for the chosen groove, tempo and loop.

Front ends (window and terminal) call ``update()`` regularly on their own
thread. It re-renders only when something it depends on changed, and tells the
engine how to switch: a new groove starts on the next bar line, a new tempo
restarts the jam, and a loop that just closed (or was cleared) swaps in
seamlessly because it's the same groove at the same position.
"""

from __future__ import annotations

from . import presets
from .pattern import Pattern
from .render import build_drumset


class DrumDriver:
    def __init__(self, engine, style: str | None = None) -> None:
        self.engine = engine
        self.pattern: Pattern = presets.get(style)
        self._sent = None

    @property
    def style(self) -> str:
        return self.pattern.key

    def set_style(self, key: str) -> None:
        self.pattern = presets.get(key)

    def next_style(self, step: int = 1) -> Pattern:
        keys = [p.key for p in presets.PRESETS]
        i = keys.index(self.style) if self.style in keys else 0
        self.pattern = presets.PRESETS[(i + step) % len(keys)]
        return self.pattern

    def toggle(self) -> bool:
        """Drums on/off. Returns the new setting."""
        on = not self.engine.drums_on
        self.engine.set_drums_on(on)
        return on

    def update(self) -> bool:
        """Render and hand over a new DrumSet if needed. Returns True if it did."""
        e = self.engine
        loop = (e.loop_length, e.loop_beats) if e.loop_length and e.loop_beats else (0, 0)
        key = (self.pattern.key, e.samplerate, e.bpm, e.beats_per_bar, loop)
        sent, self._sent = self._sent, key
        if key == sent:
            return False
        if sent is None:
            when = "now"
        elif sent[1:4] != key[1:4]:
            when = "restart"          # tempo or meter (only changes while READY)
        elif sent[0] != key[0]:
            when = "bar"              # another groove: from the next bar line
        else:
            when = "now"              # loop closed or cleared: same groove, same place
        e.set_drums(build_drumset(self.pattern, e.samplerate, e.bpm, e.beats_per_bar, *loop), when)
        return True
