"""Clip warning lights that switch themselves off a few seconds after the last overload."""

from __future__ import annotations

CLIP_HOLD_SECONDS = 3.0


class ClipLight:
    """Lit while overloads keep happening, and for ``hold`` seconds after the last one."""

    def __init__(self, hold: float = CLIP_HOLD_SECONDS) -> None:
        self.hold = hold
        self._until = 0.0

    def update(self, clipped: bool, now: float) -> bool:
        """Feed whether it clipped since the last call; returns whether the light is on."""
        if clipped:
            self._until = now + self.hold
        return now < self._until

    def reset(self) -> None:
        self._until = 0.0
