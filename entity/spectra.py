"""Which fluorophore on a sample each channel sees, by light alone: how well the channel's light
excites it, times how much of its glow reaches the detector.

Wavelengths are nanometres here, picometres in the database.
"""

import dataclasses
import math
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from functools import cached_property

NM = 1000  # pm per nm

#: `(nm, how much)`, rising in wavelength.
Curve = tuple[tuple[float, float], ...]

#: How wide a dye's curve is, blue and red of its peak, where only the peak is known.
EXCITATION_WIDTHS = (28, 18)
EMISSION_WIDTHS = (13, 30)

# Set by measured spectra of common dyes in common channels: a right one scores 0.2 to 0.7, DAPI
# and Hoechst at 405 nm only 0.02 to 0.04, a wrong one mostly below 0.005.
#: Below this a dye is not seen in a channel.
LEAST = 0.005
#: Below this it may be, but is never taken for granted.
WELL = 0.015
#: The best is this many times better than the next.
CLEARLY = 2
#: A dye seen this many times better in another channel only leaks into this one.
LEAKS = 10
#: Lines this close (nm) are one colour.
NEAR = 5


@dataclasses.dataclass(frozen=True)
class Band:
    """A window of light; open where an end is None."""

    min: float | None
    max: float | None

    def holds(self, nm: float) -> bool:
        return (self.min is None or nm >= self.min) and (
            self.max is None or nm <= self.max
        )

    @property
    def middle(self) -> float | None:
        if self.min is None or self.max is None:
            return None
        return (self.min + self.max) / 2

    def said(self) -> str:
        if self.min is None:
            return f"below {self.max or 0:.0f} nm"
        if self.max is None:
            return f"above {self.min:.0f} nm"
        return f"{self.min:.0f}-{self.max:.0f} nm"


def overlap(some: Sequence[Band], others: Sequence[Band]) -> list[Band]:
    """The wavelengths let through by both."""
    found = []
    for one in some:
        for other in others:
            lows = [b for b in (one.min, other.min) if b is not None]
            highs = [b for b in (one.max, other.max) if b is not None]
            low, high = max(lows, default=None), min(highs, default=None)
            if low is None or high is None or low < high:
                found.append(Band(low, high))
    return found


def _value_at(curve: Curve, nm: float) -> float:
    """Straight between two points; nothing outside of what was measured."""
    after = bisect_left(curve, (nm, -math.inf))
    if after == len(curve):
        return 0.0
    at, value = curve[after]
    if at == nm:
        return max(0.0, value)
    if after == 0:
        return 0.0
    before, held = curve[after - 1]
    return max(0.0, held + (value - held) * (nm - before) / (at - before))


def _each_nm(curve: Curve) -> range:
    """Every nanometre it covers: one measured in steps of five weighs as one in steps of one."""
    if not curve:
        return range(0)
    return range(math.ceil(curve[0][0]), math.floor(curve[-1][0]) + 1)


def _around(peak: float, widths: tuple[int, int]) -> Curve:
    blue, red = widths
    return tuple(
        (nm, math.exp(-((nm - peak) ** 2) / (2 * (blue if nm < peak else red) ** 2)))
        for nm in range(round(peak) - 150, round(peak) + 151)
    )


@dataclasses.dataclass(frozen=True)
class Spectrum:
    """What a fluorophore takes in and gives off; a curve nobody measured is drawn around its peak."""

    excitation: Curve
    emission: Curve
    measured: bool
    #: The dye's state it fluoresces so in; None: always.
    state: str | None = None

    @classmethod
    def of(
        cls,
        excitation: float | None,
        emission: float | None,
        excitation_curve: Sequence[Sequence[float]] | None = None,
        emission_curve: Sequence[Sequence[float]] | None = None,
        state: str | None = None,
    ) -> "Spectrum":
        """From its peaks and its curves as stored (pm)."""

        def curve(
            points: Sequence[Sequence[float]] | None,
            peak: float | None,
            widths: tuple[int, int],
        ) -> Curve:
            if points:
                return tuple((at / NM, value) for at, value in points)
            return () if peak is None else _around(peak / NM, widths)

        return cls(
            curve(excitation_curve, excitation, EXCITATION_WIDTHS),
            curve(emission_curve, emission, EMISSION_WIDTHS),
            bool(excitation_curve) and bool(emission_curve),
            state,
        )

    @cached_property
    def _most(self) -> float:
        return max((value for _, value in self.excitation), default=0.0)

    def excited_by(self, nm: float) -> float:
        """How well this wavelength excites it, next to its best one."""
        return _value_at(self.excitation, nm) / self._most if self._most > 0 else 0.0

    def excited_by_band(self, band: Band) -> float:
        """The same for a window of light, on average over it."""
        within = [nm for nm in _each_nm(self.excitation) if band.holds(nm)]
        if not within:  # narrower than a nanometre, or beside the curve
            return 0.0 if band.middle is None else self.excited_by(band.middle)
        # What of the window the curve does not reach excites nothing.
        width = float(len(within))
        if band.min is not None and band.max is not None:
            width = max(width, band.max - band.min)
        return sum(self.excited_by(nm) for nm in within) / width

    def emitted_into(self, bands: Sequence[Band]) -> float:
        """How much of its glow falls into these windows."""
        everywhere = seen = 0.0
        for nm in _each_nm(self.emission):
            value = _value_at(self.emission, nm)
            everywhere += value
            if any(band.holds(nm) for band in bands):
                seen += value
        return seen / everywhere if everywhere > 0 else 0.0


@dataclasses.dataclass(frozen=True)
class Lit:
    """What lit a channel: a line, or windows of a lamp's light."""

    name: str
    nm: float | None
    bands: tuple[Band, ...] = ()
    #: Absorbed at once: two excite as one of half the wavelength.
    photons: int = 1

    @property
    def middle(self) -> float | None:
        if self.nm is not None:
            return self.nm
        return self.bands[0].middle if self.bands else None

    def excites(self, spectrum: Spectrum) -> float:
        if self.nm is not None:
            return spectrum.excited_by(self.nm / self.photons)
        return max((spectrum.excited_by_band(b) for b in self.bands), default=0.0)


@dataclasses.dataclass(frozen=True)
class Light:
    """The light of one channel; an empty side is not known."""

    lit: tuple[Lit, ...] = ()
    seen: tuple[Band, ...] = ()

    def same_colour(self, other: "Light") -> bool:
        """The confocal and the STED picture of one stain: both may show the same dye."""
        near = any(
            a.middle is not None
            and b.middle is not None
            and abs(a.middle - b.middle) <= NEAR
            for a in self.lit
            for b in other.lit
        )
        return near and bool(overlap(self.seen, other.seen))


@dataclasses.dataclass(frozen=True)
class Fit:
    dye: int
    #: 0 to 1; None: nothing to compare.
    score: float | None
    reason: str
    #: None: it has none, or it is not clear which.
    state: str | None = None

    @property
    def glow(self) -> "Glow":
        return self.dye, self.state

    @property
    def rank(self) -> float:
        return -1 if self.score is None else self.score


#: What a channel sees: a dye, in one of its states.
Glow = tuple[int, str | None]


def fits_of(dye: int, spectra: Sequence[Spectrum], light: Light | None) -> list[Fit]:
    """How much of a dye a channel sees, in each of its states (by the best of its fluorescences there)."""
    best: dict[str | None, Fit] = {}
    for spectrum in spectra:
        found = _fit(dye, spectrum, light)
        held = best.get(spectrum.state)
        if held is None or found.rank > held.rank:
            best[spectrum.state] = found
    return list(best.values()) or [Fit(dye, None, "Its spectrum is not known")]


def _fit(dye: int, spectrum: Spectrum, light: Light | None) -> Fit:
    said: list[str] = []
    score: float | None = None
    if light and light.lit and spectrum.excitation:
        best = max(light.lit, key=lambda one: one.excites(spectrum))
        score = best.excites(spectrum)
        said.append(f"the {best.name} excites it at {score:.0%} of its best")
    if light and light.seen and spectrum.emission:
        share = spectrum.emitted_into(light.seen)
        score = share if score is None else score * share
        said.append(
            f"{share:.0%} of its light falls into {' and '.join(b.said() for b in light.seen)}"
        )
    if score is None:
        return Fit(
            dye, None, "Nobody recorded which light this channel used", spectrum.state
        )
    roughly = "" if spectrum.measured else " (from its peaks only)"
    return Fit(dye, score, ", and ".join(said) + roughly, spectrum.state)


@dataclasses.dataclass
class Match:
    #: None: not clear.
    shows: Fit | None
    #: What it can be, the best first; empty where it is clear.
    candidates: list[Fit]


def match(
    lights: Sequence[Light | None],
    dyes: Mapping[int, Sequence[Spectrum]],
    said: Mapping[int, set[int]],
) -> list[Match]:
    """All channels at once: what one clearly shows is no question for the others, unless they are
    of its colour; a dye's other states still are. ``said``: what a person said a channel detects,
    by its place in ``lights``.
    """
    fits = [
        sorted(
            (f for dye, spectra in dyes.items() for f in fits_of(dye, spectra, light)),
            key=lambda f: (-f.rank, f.dye, f.state or ""),
        )
        for light in lights
    ]

    def meant(place: int, dye: int) -> set[Glow]:
        """A person names the dye; which of its states is the one its light fits, if any."""
        own = [f for f in fits[place] if f.dye == dye]
        if all(f.state is None for f in own):
            return {(dye, None)}
        return {f.glow for f in _close(own)} if own[0].rank >= LEAST else set()

    settled: dict[int, set[Glow]] = {
        place: {glow for dye in named for glow in meant(place, dye)}
        for place, named in said.items()
    }
    shows: dict[int, Fit] = {}

    def alike(place: int, other: int) -> bool:
        one, two = lights[place], lights[other]
        return one is not None and two is not None and one.same_colour(two)

    def left_for(place: int) -> list[Fit]:
        taken = {
            glow
            for other, held in settled.items()
            if not alike(place, other)
            for glow in held
        }
        return [
            f
            for f in fits[place]
            if f.glow not in taken and (f.score is None or f.score >= LEAST)
        ]

    def leaks(place: int, glow: Glow, score: float) -> bool:
        return any(
            one.glow == glow and (one.score or 0) >= LEAKS * score
            for other, others in enumerate(fits)
            if not alike(place, other)
            for one in others
        )

    while True:
        # The best fit first: a weak one must not take a dye from where it belongs.
        best: tuple[float, int, list[Fit]] | None = None
        for place in range(len(lights)):
            if place in settled:
                continue
            left = left_for(place)
            if not left or left[0].score is None or left[0].score < WELL:
                continue
            first, score = left[0], left[0].score
            close = _close(left)
            # Another dye as good, or one whose spectrum nobody knows, could be it as well.
            if any(f.dye != first.dye for f in close):
                continue
            if leaks(place, first.glow, score):
                continue
            if best is None or score > best[0]:
                best = (score, place, close)
        if best is None:
            break
        _, place, close = best
        settled[place] = {f.glow for f in close}
        # Several of its states fit alike: the dye is clear, its state is not.
        shows[place] = (
            close[0] if len(close) == 1 else dataclasses.replace(close[0], state=None)
        )

    return [
        Match(shows.get(place), [] if place in settled else left_for(place))
        for place in range(len(lights))
    ]


def _close(fits: Sequence[Fit]) -> list[Fit]:
    """The best (first) and all it is not clearly better than."""
    return [
        f
        for at, f in enumerate(fits)
        if at == 0 or f.score is None or fits[0].rank < CLEARLY * f.score
    ]
