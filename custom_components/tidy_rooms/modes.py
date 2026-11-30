"""What a work mode of the robot does: vacuum, mop, or both."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .const import CONF_MOP_MODES, CONF_VACUUM_MODES

# Words in the names of the work modes, when the settings do not list them.
_MOP_WORDS = ("mop", "wash", "wet")
_VACUUM_WORDS = ("vac", "sweep", "suction")


def guess_mop(mode: str) -> bool:
    """Whether a work mode mops, from its name (mop, mop_after_vacuum…)."""
    return any(w in mode.lower() for w in _MOP_WORDS)


def guess_vacuum(mode: str) -> bool:
    """Whether a work mode vacuums, from its name (vacuum, vacuum_and_mop…)."""
    return any(w in mode.lower() for w in _VACUUM_WORDS)


class ModeKinds:
    """Which work modes mop and which vacuum.

    From the settings when they list them, otherwise (unset or an empty
    list) guessed from the names.
    A pass without a work mode (the robot's current one) gets everything.
    """

    def __init__(self, modes: Iterable[str], options: Mapping[str, Any]) -> None:
        """Read the settings; `modes` are the robot's work modes."""
        modes = list(modes)
        mop = options.get(CONF_MOP_MODES)
        vacuum = options.get(CONF_VACUUM_MODES)
        self.mop: frozenset[str] = frozenset(
            mop if mop else (m for m in modes if guess_mop(m))
        )
        self.vacuum: frozenset[str] = frozenset(
            vacuum if vacuum else (m for m in modes if guess_vacuum(m))
        )

    def mops(self, mode: str | None) -> bool:
        """Whether the water amount applies to a pass with this work mode."""
        return mode is None or mode in self.mop

    def vacuums(self, mode: str | None) -> bool:
        """Whether the fan speed applies to a pass with this work mode."""
        return mode is None or mode in self.vacuum
