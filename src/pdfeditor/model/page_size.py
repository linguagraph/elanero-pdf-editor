"""Page sizes for new blank pages: presets, orientation and unit conversion (pure).

No Qt, no engine and no I/O: the dialogs and services build on these values (issue #1122).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

Unit = Literal["mm", "in", "pt"]

PT_PER_MM = 72.0 / 25.4
PT_PER_INCH = 72.0
_UNIT_POINTS: dict[str, float] = {"mm": PT_PER_MM, "in": PT_PER_INCH, "pt": 1.0}

# The PDF page-size limit without a UserUnit: every page side is 3 to 14,400 points.
MIN_SIDE = 3.0
MAX_SIDE = 14_400.0


@dataclass(frozen=True)
class PageSize:
    """A page size in points, portrait or landscape. ``name`` is the label shown to the user."""

    width: float
    height: float
    name: str = "Custom"

    @property
    def is_landscape(self) -> bool:
        return self.width > self.height

    def landscape(self) -> PageSize:
        """The same size turned on its side; the name is kept."""
        return replace(self, width=self.height, height=self.width)

    def check(self) -> None:
        """Raise ValueError unless both sides are within the PDF page-size limit.

        NaN fails the comparison, so it is refused too.
        """
        for side in (self.width, self.height):
            if not MIN_SIDE <= side <= MAX_SIDE:
                raise ValueError(
                    f"The page size must be between {MIN_SIDE:g} and {MAX_SIDE:,.0f} points."
                )

    @classmethod
    def from_units(cls, width: float, height: float, unit: Unit) -> PageSize:
        """A custom size given in ``mm``, ``in`` or ``pt``. The result is not checked; call
        :meth:`check` before use."""
        if unit not in _UNIT_POINTS:
            raise ValueError(f"unknown unit {unit!r}; use mm, in or pt")
        factor = _UNIT_POINTS[unit]
        return cls(width * factor, height * factor, "Custom")


# Portrait presets. Sizes are the ISO and North American paper sizes in points.
A3 = PageSize(841.89, 1190.55, "A3")
A4 = PageSize(595.28, 841.89, "A4")
A5 = PageSize(419.53, 595.28, "A5")
LETTER = PageSize(612.0, 792.0, "Letter")
LEGAL = PageSize(612.0, 1008.0, "Legal")

PRESETS: tuple[PageSize, ...] = (A4, LETTER, LEGAL, A3, A5)
