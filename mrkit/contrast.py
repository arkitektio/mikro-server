"""What an MR image is weighted by, worked out from how it was timed.

The signal of a spin or gradient echo, with or without an inversion, for white and grey matter as they
relax at 1.5 T and 3 T (about right for other soft tissue). What it changes more with, T1 or T2, it is
weighted by. No name of a sequence counts, and where the cases disagree nothing is said. It does not
say how bright a tissue is: trains of varying pulses, which nobody records, change that.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import Enum
from math import cos, exp, sin

import strawberry


class Weighting(str, Enum):
    T1 = "T1"
    T2 = "T2"
    T2_STAR = "T2_STAR"
    PROTON_DENSITY = "PROTON_DENSITY"


@strawberry.enum(
    description="What an MR scan left no signal of: by an inversion timed for it, or by a pulse for that"
)
class Suppressed(str, Enum):
    FLUID = "FLUID"
    FAT = "FAT"
    WATER = "WATER"


class Echo(str, Enum):
    SPIN = "SPIN"
    GRADIENT = "GRADIENT"


@dataclass(frozen=True)
class Timing:
    """Times in seconds, the flip angle in radians. None: nobody said."""

    echo: float | None
    repetition: float | None
    inversion: float | None = None
    flip: float | None = None
    inverted: bool = False
    #: Whether what is left between pulses was spoiled: without it a fast scan weighs otherwise.
    spoiled: bool = False


#: T1, T2 and T2* in seconds, at 1.5 T and at 3 T: the middle of white and grey matter.
_TISSUE = ((0.9, 0.088, 0.075), (1.1, 0.085, 0.058))
#: From where to where T1 lies at these fields.
_T1_OF = {Suppressed.FLUID: (3.8, 4.5), Suppressed.FAT: (0.25, 0.40)}
#: Below this a change of T1 or T2 changes too little to call it weighted by it.
_LITTLE = 0.4
#: By so much one has to outweigh the other.
_CLEARLY = 1.5
#: So little left is suppressed.
_NOTHING_LEFT = 0.1
#: Seconds. Faster than this, what one pulse left is still there at the next.
_FAST = 0.2


def _along_field(timing: Timing, t1: float, echo: Echo) -> float:
    """How much there is to read, of 1."""
    repetition = timing.repetition or 0
    left = exp(-repetition / t1)
    if timing.inversion is not None:
        # Shorter than the inversion time, it is not how often it was inverted: fully recovered then.
        again = left if repetition > timing.inversion else 0
        return 1 - 2 * exp(-timing.inversion / t1) + again
    if echo is Echo.SPIN or timing.flip is None:
        return 1 - left
    return sin(timing.flip) * (1 - left) / (1 - left * cos(timing.flip))


def _weighted(timing: Timing, echo: Echo) -> Iterator[Weighting | None]:
    for t1, t2, t2_star in _TISSUE:
        here = abs(_along_field(timing, t1, echo))
        more, less = (_along_field(timing, t1 * by, echo) for by in (1.05, 0.95))
        by_t1 = abs(more - less) / 0.1 / max(here, 1e-6)
        by_t2 = (timing.echo or 0) / (t2 if echo is Echo.SPIN else t2_star)
        if max(by_t1, by_t2) < _LITTLE:
            yield Weighting.PROTON_DENSITY
        elif by_t1 > _CLEARLY * by_t2:
            yield Weighting.T1
        elif by_t2 > _CLEARLY * by_t1:
            yield Weighting.T2 if echo is Echo.SPIN else Weighting.T2_STAR
        else:
            yield None


def weighting(
    timing: Timing, echoes: Iterable[Echo]
) -> tuple[Weighting | None, str | None]:
    """What it is weighted by, or why that is not clear. `echoes`: which it may have been."""
    echoes = [*echoes]
    if timing.echo is None:
        return None, "Nobody said the echo time"
    if timing.repetition is None:
        return None, "Nobody said the repetition time"
    if timing.inverted and timing.inversion is None:
        return None, "Nobody said the inversion time"
    if Echo.GRADIENT in echoes and not timing.inverted:
        if timing.flip is None:
            return None, "Nobody said the flip angle"
        if timing.repetition < _FAST and not timing.spoiled:
            return None, "Nobody said whether it was spoiled"
    found = {one for echo in echoes for one in _weighted(timing, echo)}
    if len(found) == 1 and None not in found:
        return found.pop(), None
    if None not in found and found == {Weighting.T2, Weighting.T2_STAR}:
        return (
            None,
            "Nobody said whether it was a spin echo (T2) or a gradient echo (T2*)",
        )
    return None, "No one of T1 and T2 clearly outweighs the other"


def nulled(timing: Timing) -> list[Suppressed]:
    """What the inversion left nothing of when it was read."""
    if timing.inversion is None or timing.repetition is None:
        return []
    if timing.repetition <= timing.inversion:
        return []
    found: list[Suppressed] = []
    for what, bounds in _T1_OF.items():
        low, high = (_along_field(timing, t1, Echo.SPIN) for t1 in bounds)
        if low * high <= 0 or min(abs(low), abs(high)) < _NOTHING_LEFT:
            found.append(what)
    return found
