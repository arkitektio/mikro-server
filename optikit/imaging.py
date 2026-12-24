"""What follows from a light path: calculated on reading, stored nowhere."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

import strawberry

from optikit.path import (
    Camera,
    Changer,
    Detector,
    Filter,
    Lens,
    LightPathModel,
    LightRole,
    Modulator,
    Objective,
    Pinhole,
    Sample,
    Scanner,
    Stage,
    StatedPinhole,
    StatedPixelSize,
    StatedTrust,
    held_by,
)

#: Further apart than this, two answers contradict each other.
TOLERANCE = 0.05


@strawberry.enum(
    description="Where a value came from. PATH: Calculated from the light path. STATED: From what the machine stated. IMAGE_SCALE: From the image's own scale"
)
class DerivedSource(str, Enum):
    PATH = "PATH"
    STATED = "STATED"
    IMAGE_SCALE = "IMAGE_SCALE"


@dataclass
class Derived:
    value: float  # lengths in the canonical unit of `quantities.Length`
    source: DerivedSource
    missing: list[str] = field(default_factory=list)
    overrides: bool = False


@dataclass
class ImagingModel:
    """What one detector saw. Each list is in the order it is trusted."""

    detector: str
    magnification: list[Derived] = field(default_factory=list)
    pixel_at_sample: list[Derived] = field(default_factory=list)
    numerical_aperture: list[Derived] = field(default_factory=list)
    resolution: list[Derived] = field(default_factory=list)
    scan_magnification: list[Derived] = field(default_factory=list)

    @property
    def contradicts(self) -> bool:
        """Whether two sources give different answers."""
        return any(
            max(values) - min(values) > TOLERANCE * max(values)
            for answers in (self.magnification, self.pixel_at_sample)
            if len(values := [answer.value for answer in answers]) > 1
        )


def _trusted(answers: list[Derived]) -> list[Derived]:
    def rank(answer: Derived) -> int:
        if answer.overrides:
            return 0
        if answer.source == DerivedSource.PATH:
            return 4 if answer.missing else 1
        if answer.source == DerivedSource.STATED and answer.missing:
            return 4
        return 2 if answer.source == DerivedSource.STATED else 3

    return sorted(answers, key=rank)


def _acting(element: object) -> object:
    """The element that acts at a station: what a changer had in the beam."""
    while isinstance(element, Changer) and element.active is not None:
        element = element.active
    return element


def _route(path: LightPathModel, detector: str) -> list[object] | None:
    """The stations from the sample to a detector, or None where the edges leave it open."""
    station = {e.id: e for e in path.elements}
    holder: dict[str, str] = {}
    for top in path.elements:
        inner = top
        while inner is not None:
            holder[inner.id] = top.id
            inner = held_by(inner)
    end = holder[detector]
    starts = [e.id for e in path.elements if isinstance(_acting(e), (Stage, Sample))]
    if len(starts) != 1:
        return None
    routes = [[starts[0]]]
    found: list[list[str]] = []
    while routes:
        route = routes.pop()
        if route[-1] == end:
            found.append(route)
            continue
        routes += [
            [*route, edge.target]
            for edge in path.edges
            if edge.source == route[-1] and edge.target not in route
        ]
    if len(found) != 1:
        return None
    return [_acting(station[name]) for name in found[0][1:]]


def _magnification(path: LightPathModel, route: list[object]) -> Derived | None:
    """Objective by tube lens where both are known, else the engraved value; times adapters."""
    missing = [
        f"what {element.label or element.id!r} had in the beam is not stated"
        for element in route
        if isinstance(element, Changer) and not element.empty
    ]
    adapters = 1.0
    focal: list[int] = []
    engraved: float | None = None
    for element in route:
        nominal = getattr(element, "nominal", None)
        if isinstance(element, (Objective, Lens)):
            missing += path.guessed(
                element,
                "magnification",
                "design_tube_length",
                "focal_length",
            )
        if isinstance(element, Objective):
            engraved = nominal.magnification if nominal else None
            if engraved and nominal and nominal.design_tube_length:
                focal.append(round(nominal.design_tube_length / engraved))
        elif isinstance(element, Lens):
            if nominal and nominal.magnification:
                adapters *= nominal.magnification
            elif nominal and nominal.focal_length:
                focal.append(nominal.focal_length)
            else:
                missing.append(
                    f"the focal length of {element.label or element.id!r} is not stated"
                )
    if len(focal) == 2:
        return Derived(focal[1] / focal[0] * adapters, DerivedSource.PATH, missing)
    if engraved is None:
        return None
    if focal and not any(
        isinstance(e, Objective) and e.nominal and e.nominal.design_tube_length
        for e in route
    ):
        missing.append("the tube length the objective was designed for is not stated")
    if len(focal) > 2:
        missing.append("more than two lenses, and their distances are not used yet")
    # Engraved for the maker's own tube lens, which files leave out.
    return Derived(engraved * adapters, DerivedSource.PATH, missing)


def _emission(
    path: LightPathModel, route: list[object]
) -> tuple[float | None, list[str]]:
    """The middle of the last band in front of the detector, and what of it was assumed."""
    for element in reversed(route):
        if not isinstance(element, Filter):
            continue
        band = element.config.band if element.config else None
        names = ("bands",) if band is None else ("band_min", "band_max")
        if band is None and element.nominal and len(element.nominal.bands or []) == 1:
            band = (element.nominal.bands or [])[0]
        if band is not None:
            return (band.min + band.max) / 2, path.guessed(element, *names)
    return None, []


def imaging(path: LightPathModel, pixel: float | None = None) -> list[ImagingModel]:
    """What each detector saw. `pixel` is the image's own pixel along x, at the sample."""
    detectors = [e for e in path.walk() if isinstance(e, (Camera, Detector))]
    scans = any(isinstance(e, Scanner) for e in path.walk())
    results = []
    for detector in detectors:
        result = ImagingModel(detector.id)
        results.append(result)
        route = _route(path, detector.id)
        scanned = route is not None and any(isinstance(e, Scanner) for e in route)

        at_sample: list[Derived] = [
            Derived(
                s.x,
                DerivedSource.STATED,
                path.guessed(detector, "PIXEL_SIZE"),
                s.trust == StatedTrust.OVERRIDE,
            )
            for s in path.stated
            if isinstance(s, StatedPixelSize) and s.detector == detector.id
        ]
        if pixel and len(detectors) == 1:
            at_sample.append(Derived(pixel, DerivedSource.IMAGE_SCALE))

        magnified = _magnification(path, route) if route and not scanned else None
        if isinstance(detector, Camera) and not scanned:
            size = detector.nominal.pixel_size if detector.nominal else None
            binning = detector.config.binning if detector.config else None
            unsure = [] if binning else ["binning is not stated"]
            unsure += path.guessed(detector, "pixel_size", "binning")
            if size:
                size = size * (binning or 1)
                result.magnification = [
                    Derived(
                        size / a.value,
                        a.source,
                        [*a.missing, *unsure],
                        a.overrides,
                    )
                    for a in at_sample
                    if a.value
                ]
                if magnified:
                    at_sample.append(
                        Derived(
                            size / magnified.value,
                            DerivedSource.PATH,
                            [*magnified.missing, *unsure],
                        )
                    )
            if magnified:
                result.magnification.append(magnified)
        result.magnification = _trusted(result.magnification)
        result.pixel_at_sample = _trusted(at_sample)
        # Light that skips the scanner on its way back is only collected: the beam alone made
        # the image, and the lens it was collected with says nothing about its detail.
        if not route or (scans and not scanned):
            continue

        objective = next((e for e in route if isinstance(e, (Objective, Lens))), None)
        aperture = (
            objective.nominal.numerical_aperture
            if objective and objective.nominal
            else None
        )
        if not aperture:
            continue
        iris = isinstance(objective, Objective) and (
            objective.config is not None and objective.config.iris is not None
        )
        missing = ["the iris may have narrowed it"] if iris else []
        missing += path.guessed(objective, "numerical_aperture")
        result.numerical_aperture = [Derived(aperture, DerivedSource.PATH, missing)]
        wavelength, assumed_light = _emission(path, route)
        if any(LightRole.DEPLETION in edge.roles for edge in path.edges):
            missing = [*missing, "depletion makes it finer than diffraction"]
        if any(
            isinstance(e, Modulator)
            and e.config
            and (e.config.period or e.config.phase is not None)
            for e in path.walk()
        ):
            missing = [*missing, "striped light can make it finer than diffraction"]
        if wavelength:
            result.resolution = [
                Derived(
                    0.61 * wavelength / aperture,
                    DerivedSource.PATH,
                    [*missing, *assumed_light],
                )
            ]
        engraved = (
            objective.nominal.magnification if objective and objective.nominal else None
        )
        pinholes = {e.id: e for e in route if isinstance(e, Pinhole)}
        for stated in path.stated:
            if not isinstance(stated, StatedPinhole) or not engraved:
                continue
            pinhole = pinholes.get(stated.pinhole)
            light = stated.wavelength or wavelength
            if pinhole and pinhole.config and pinhole.config.diameter and light:
                airy = 1.22 * light / aperture
                result.scan_magnification.append(
                    Derived(
                        pinhole.config.diameter / (stated.airy * airy * engraved),
                        DerivedSource.STATED,
                        [
                            *path.guessed(pinhole, "diameter", "PINHOLE_AIRY"),
                            *path.guessed(
                                objective, "magnification", "numerical_aperture"
                            ),
                            *([] if stated.wavelength else assumed_light),
                        ],
                    )
                )
    return results
