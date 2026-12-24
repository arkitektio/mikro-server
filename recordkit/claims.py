"""What a machine says its settings came to: a dose, a flip angle, a magnification.

No part's setting: a part only says what it did itself -- a coil its voltage, a lens its current --
and what came of that would have to be worked out. A machine that states it anyway makes a claim,
kept as it said it. It is about the instrument: what the sample is like belongs to the specimen that
`measures` the dataset. A claim stands where it holds: on the hold or the read it came of, or on the
whole recording.
"""

from collections.abc import Iterable, Iterator, Mapping
from enum import Enum
from typing import Annotated

import strawberry
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from ctkit.models import AcquisitionKind
from emkit.models import Mode
from kanne_server import scalars
from mrkit.train import Trajectory
from optikit.path import said
from recordkit.values import AxisValue, Extent, LookupValue, Takes, lookups


class Selects(str, Enum):
    """What a pulse excited alone."""

    WATER = "WATER"
    FAT = "FAT"


#: What each claim is, and what it takes. Named in the order they are offered in.
_LENGTH, _ANGLE = Takes(quantity=scalars.Length), Takes(quantity=scalars.Angle)
_TIMES = Takes(number=True, above=0)
#: An electron microscope's, and a CT scanner's.
_MODES = [mode.value for mode in (*Mode, *AcquisitionKind)]
_KINDS: dict[str, tuple[str, Takes]] = {
    # Light
    "PIXEL_SIZE": ("A detector's pixel at the sample, along x", _LENGTH),
    "PINHOLE_AIRY": ("A pinhole's diameter in Airy units", _TIMES),
    "INCIDENCE_ANGLE": (
        "How steeply the light met the sample, off the optical axis",
        _ANGLE,
    ),
    "SHEET_THICKNESS": ("How thick it lit the sample", _LENGTH),
    "FIELD_WIDTH": ("How wide it lit the sample", _LENGTH),
    "STRIPE_PERIOD": ("From one stripe to the next, at the sample", _LENGTH),
    # Electrons
    "MAGNIFICATION": ("The nominal magnification of a lens", _TIMES),
    "DEFOCUS": ("How far out of focus it was; negative is underfocus", _LENGTH),
    "WORKING_DISTANCE": ("From the lens to where it was in focus", _LENGTH),
    "CONVERGENCE_ANGLE": ("The half-angle of the beam's cone at the specimen", _ANGLE),
    "CAMERA_LENGTH": ("The camera length of a diffraction pattern", _LENGTH),
    "INNER_COLLECTION_ANGLE": (
        "The smallest scattering angle a detector collected",
        _ANGLE,
    ),
    "OUTER_COLLECTION_ANGLE": ("The largest", _ANGLE),
    "DOSE": (
        "The electrons the specimen took, e.g. '40 e/angstrom**2'",
        Takes(like="40 e/angstrom**2"),
    ),
    "DOSE_RATE": (
        "The same per time, e.g. '5 e/angstrom**2/s'",
        Takes(like="5 e/angstrom**2/s"),
    ),
    # X-rays
    "CT_DOSE_INDEX": (
        "The volume CT dose index (CTDIvol), e.g. '12 mGy'",
        Takes(like="12 mGy"),
    ),
    "TUBE_CHARGE": (
        "The tube current-time product, e.g. '125 mA*s'",
        Takes(quantity=scalars.ElectricCharge),
    ),
    "DOSE_LENGTH_PRODUCT": (
        "The dose along the whole scan, e.g. '500 mGy*cm'",
        Takes(like="500 mGy*cm"),
    ),
    "PITCH": (
        "A spiral's pitch factor: table feed per rotation over the total collimation",
        _TIMES,
    ),
    "ROW_WIDTH": (
        "How wide one row of a detector was, at the axis it turned around",
        _LENGTH,
    ),
    "COLLIMATION": ("How wide all the rows it used were together, there", _LENGTH),
    # Slices
    "SLICE_THICKNESS": (
        "The nominal thickness of a slice, of a section that was cut or milled, or of what a pulse excited: a slice or a slab. Not from one slice to the next",
        _LENGTH,
    ),
    # Cells. What a cell itself is like is a fact about the cell
    "SERIES_RESISTANCE": (
        "Between a pipette and the inside of its cell, e.g. '12 Mohm'",
        Takes(quantity=scalars.ElectricalResistance),
    ),
    # Spins
    "FLIP_ANGLE": (
        "How far an MR pulse tipped the magnetization, as it was asked for",
        _ANGLE,
    ),
    "MULTIBAND_FACTOR": (
        "How many slices a pulse excited at once",
        Takes(whole=True, least=1),
    ),
    "SELECTS": (
        f"What a pulse excited alone: {', '.join(what.value for what in Selects)}",
        Takes(text=True, choices=frozenset(what.value for what in Selects)),
    ),
    "B_VALUE": (
        "How strongly gradients weighted diffusion, e.g. '1000 s/mm**2'. '0 s/mm**2': not at all",
        Takes(like="1000 s/mm**2"),
    ),
    "VELOCITY_ENCODING": (
        "The speed that turns the phase by half a turn, e.g. '150 cm/s'",
        Takes(like="150 cm/s"),
    ),
    "FLOW_COMPENSATED": ("Whether steady flow left no trace", Takes(flag=True)),
    "TRAJECTORY": (
        f"The path through the frequencies: {', '.join(path.value for path in Trajectory)}",
        Takes(text=True, choices=frozenset(path.value for path in Trajectory)),
    ),
    "PIXEL_BANDWIDTH": (
        "The readout bandwidth per pixel, e.g. '240 Hz'",
        Takes(quantity=scalars.Frequency),
    ),
    "SAR": (
        "What an MR scanner's pulses heated, e.g. '0.1 W/kg'; `of` says which part of the body",
        Takes(like="0.1 W/kg"),
    ),
    "B1_RMS": (
        "How strong its pulses were over time, e.g. '1.5 uT'",
        Takes(quantity=scalars.MagneticFluxDensity),
    ),
    "DB_DT": (
        "How fast its gradients changed the field, e.g. '10 T/s'",
        Takes(like="10 T/s"),
    ),
    "SEQUENCE": (
        "Which sequence it says it played, by any of its names, e.g. 'tfl3d1_16ns' or 'gradient echo': what was really played are the blocks",
        Takes(text=True),
    ),
    "ACQUISITION_MODE": (
        f"How the machine says it worked: {', '.join(_MODES)}",
        Takes(text=True, choices=frozenset(_MODES)),
    ),
    "OTHER": ("Whatever its `name` says", Takes(anything=True)),
}


@strawberry.enum(
    description="What a machine claims. "
    + ". ".join(f"{kind}: {said_}" for kind, (said_, _) in _KINDS.items())
)
class ClaimKind(str, Enum):
    PIXEL_SIZE = "PIXEL_SIZE"
    PINHOLE_AIRY = "PINHOLE_AIRY"
    INCIDENCE_ANGLE = "INCIDENCE_ANGLE"
    SHEET_THICKNESS = "SHEET_THICKNESS"
    FIELD_WIDTH = "FIELD_WIDTH"
    STRIPE_PERIOD = "STRIPE_PERIOD"
    MAGNIFICATION = "MAGNIFICATION"
    DEFOCUS = "DEFOCUS"
    WORKING_DISTANCE = "WORKING_DISTANCE"
    CONVERGENCE_ANGLE = "CONVERGENCE_ANGLE"
    CAMERA_LENGTH = "CAMERA_LENGTH"
    INNER_COLLECTION_ANGLE = "INNER_COLLECTION_ANGLE"
    OUTER_COLLECTION_ANGLE = "OUTER_COLLECTION_ANGLE"
    DOSE = "DOSE"
    DOSE_RATE = "DOSE_RATE"
    CT_DOSE_INDEX = "CT_DOSE_INDEX"
    TUBE_CHARGE = "TUBE_CHARGE"
    DOSE_LENGTH_PRODUCT = "DOSE_LENGTH_PRODUCT"
    PITCH = "PITCH"
    ROW_WIDTH = "ROW_WIDTH"
    COLLIMATION = "COLLIMATION"
    SLICE_THICKNESS = "SLICE_THICKNESS"
    SERIES_RESISTANCE = "SERIES_RESISTANCE"
    FLIP_ANGLE = "FLIP_ANGLE"
    MULTIBAND_FACTOR = "MULTIBAND_FACTOR"
    SELECTS = "SELECTS"
    B_VALUE = "B_VALUE"
    VELOCITY_ENCODING = "VELOCITY_ENCODING"
    FLOW_COMPENSATED = "FLOW_COMPENSATED"
    TRAJECTORY = "TRAJECTORY"
    PIXEL_BANDWIDTH = "PIXEL_BANDWIDTH"
    SAR = "SAR"
    B1_RMS = "B1_RMS"
    DB_DT = "DB_DT"
    SEQUENCE = "SEQUENCE"
    ACQUISITION_MODE = "ACQUISITION_MODE"
    OTHER = "OTHER"


CLAIMS: dict[ClaimKind, Takes] = {kind: _KINDS[kind.value][1] for kind in ClaimKind}
#: Those a light path is calculated with: said of anything else they would calibrate nothing.
_ONLY_OF: dict[ClaimKind, frozenset[str]] = {
    ClaimKind.PIXEL_SIZE: frozenset({"CAMERA", "DETECTOR"}),
    ClaimKind.PINHOLE_AIRY: frozenset({"PINHOLE"}),
}


class Claim(BaseModel):
    """One thing the machine stated, of what it stands on."""

    model_config = ConfigDict(extra="forbid")

    kind: ClaimKind
    #: None: of all of what it stands on: a hold, a read, or the whole recording.
    part: str | None = None
    name: str | None = Field(None, min_length=1)
    #: What it is of, where there are several: 'whole body', '32 cm phantom', 'variant'.
    of: str | None = Field(None, min_length=1)
    value: AxisValue

    @model_validator(mode="after")
    def _named_when_other(self) -> "Claim":
        if (self.name is None) == (self.kind is ClaimKind.OTHER):
            raise ValueError("A claim has a `name` when it is an OTHER, and only then.")
        return self

    def about(self) -> str:
        """What it claims, for a message."""
        about = self.name or self.kind.value
        return f"{about} of {self.of}" if self.of else about


#: As sent: with its unset fields left out.
ClaimSent = Annotated[Claim, BeforeValidator(said)]


def check_claims(
    claims: Iterable[Claim], parts: Mapping[str, str], extent: Extent
) -> Iterator[tuple[LookupValue, Extent]]:
    """Hold claims against the parts (each with what it is) and axes there are; the lookups in them."""
    said: set[tuple[str, str | None]] = set()
    bounds: dict[tuple[ClaimKind, str | None], tuple[float, float]] = {}
    for claim in claims:
        about = claim.about()
        if (about, claim.part) in said:
            raise ValueError(
                f"The machine claims {about} twice: say it once, or `of` what each is."
            )
        said.add((about, claim.part))
        if claim.part is not None and claim.part not in parts:
            raise ValueError(
                f"{about} is claimed of {claim.part!r}, but this is about {sorted(parts)}."
            )
        only = _ONLY_OF.get(claim.kind)
        if claim.part is not None and only and parts[claim.part] not in only:
            raise ValueError(
                f"{about} is claimed of {claim.part!r}, which is a {parts[claim.part]}, not a {' or '.join(sorted(only))}."
            )
        try:
            low = claim.value.check(CLAIMS[claim.kind], extent)
        except ValueError as error:
            raise ValueError(f"The claimed {about} {error}.") from error
        yield from lookups(claim.value, extent)
        if low is not None:
            bounds[claim.kind, claim.part] = low
    for (kind, part), low in bounds.items():
        outer = bounds.get((ClaimKind.OUTER_COLLECTION_ANGLE, part))
        if kind is ClaimKind.INNER_COLLECTION_ANGLE and outer and low[0] > outer[1]:
            raise ValueError("The inner collection angle is claimed above the outer.")
