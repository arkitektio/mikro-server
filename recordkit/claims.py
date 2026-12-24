"""What a machine says of its own doing: a dose, an angle at the sample, how it heats a body.

No part's setting: a part only says how it was set, and what that did at the sample would have
to be worked out. A machine that states it anyway makes a claim, kept as it said it.
"""

from collections.abc import Iterable, Iterator, Mapping
from enum import Enum
from typing import Annotated

import strawberry
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from kanne_server import scalars
from optikit.path import said
from recordkit.values import AxisValue, Extent, LookupValue, Takes, lookups


@strawberry.enum(
    description="What a machine claims. INCIDENCE_ANGLE: How steeply the light met the sample, off the optical axis. SHEET_THICKNESS, FIELD_WIDTH: How thick and how wide it lit the sample. STRIPE_PERIOD: From one stripe to the next, at the sample. DOSE, DOSE_RATE: The electrons the specimen took, e.g. '40 e/angstrom**2', and per time, e.g. '5 e/angstrom**2/s'. CT_DOSE_INDEX: The volume CT dose index (CTDIvol), e.g. '12 mGy'. TUBE_CHARGE: The tube current-time product, e.g. '125 mA*s'. DOSE_LENGTH_PRODUCT: The dose along the whole scan, e.g. '500 mGy*cm'. SLICE_THICKNESS: The nominal thickness of a slice; not from one slice to the next. SERIES_RESISTANCE, MEMBRANE_CAPACITANCE: What an amplifier measured of the cell, e.g. '12 Mohm' and '25 pF'. SAR: What an MR scanner's pulses heated, e.g. '0.1 W/kg'; `of` says which part of the body. B1_RMS: How strong they were over time, e.g. '1.5 uT'. DB_DT: How fast its gradients changed the field, e.g. '10 T/s'. SEQUENCE: Which sequence it says it played, by any of its names, e.g. 'tfl3d1_16ns' or 'gradient echo': what was really played are the blocks. OTHER: Whatever its `name` says"
)
class ClaimKind(str, Enum):
    INCIDENCE_ANGLE = "INCIDENCE_ANGLE"
    SHEET_THICKNESS = "SHEET_THICKNESS"
    FIELD_WIDTH = "FIELD_WIDTH"
    STRIPE_PERIOD = "STRIPE_PERIOD"
    DOSE = "DOSE"
    DOSE_RATE = "DOSE_RATE"
    CT_DOSE_INDEX = "CT_DOSE_INDEX"
    TUBE_CHARGE = "TUBE_CHARGE"
    DOSE_LENGTH_PRODUCT = "DOSE_LENGTH_PRODUCT"
    SLICE_THICKNESS = "SLICE_THICKNESS"
    SERIES_RESISTANCE = "SERIES_RESISTANCE"
    MEMBRANE_CAPACITANCE = "MEMBRANE_CAPACITANCE"
    SAR = "SAR"
    B1_RMS = "B1_RMS"
    DB_DT = "DB_DT"
    SEQUENCE = "SEQUENCE"
    OTHER = "OTHER"


_LENGTH = Takes(quantity=scalars.Length)
CLAIMS: dict[ClaimKind, Takes] = {
    ClaimKind.INCIDENCE_ANGLE: Takes(quantity=scalars.Angle),
    ClaimKind.SHEET_THICKNESS: _LENGTH,
    ClaimKind.FIELD_WIDTH: _LENGTH,
    ClaimKind.STRIPE_PERIOD: _LENGTH,
    ClaimKind.DOSE: Takes(like="40 e/angstrom**2"),
    ClaimKind.DOSE_RATE: Takes(like="5 e/angstrom**2/s"),
    ClaimKind.CT_DOSE_INDEX: Takes(like="12 mGy"),
    ClaimKind.TUBE_CHARGE: Takes(quantity=scalars.ElectricCharge),
    ClaimKind.DOSE_LENGTH_PRODUCT: Takes(like="500 mGy*cm"),
    ClaimKind.SLICE_THICKNESS: _LENGTH,
    ClaimKind.SERIES_RESISTANCE: Takes(quantity=scalars.ElectricalResistance),
    ClaimKind.MEMBRANE_CAPACITANCE: Takes(quantity=scalars.Capacitance),
    ClaimKind.SAR: Takes(like="0.1 W/kg"),
    ClaimKind.B1_RMS: Takes(quantity=scalars.MagneticFluxDensity),
    ClaimKind.DB_DT: Takes(like="10 T/s"),
    ClaimKind.SEQUENCE: Takes(text=True),
    ClaimKind.OTHER: Takes(anything=True),
}


class Claim(BaseModel):
    """One thing the machine stated, over the whole dataset."""

    model_config = ConfigDict(extra="forbid")

    kind: ClaimKind
    part: str | None = None  # None: of the machine as a whole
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
    claims: Iterable[Claim], parts: Mapping[str, object], extent: Extent
) -> Iterator[tuple[LookupValue, Extent]]:
    """Hold claims against the parts and axes there are; the lookups in them."""
    said: set[tuple[str, str | None]] = set()
    for claim in claims:
        about = claim.about()
        if (about, claim.part) in said:
            raise ValueError(
                f"The machine claims {about} twice: say it once, or `of` what each is."
            )
        said.add((about, claim.part))
        if claim.part is not None and claim.part not in parts:
            raise ValueError(
                f"{about} is claimed of {claim.part!r}, which is not one of {sorted(parts)}."
            )
        try:
            claim.value.check(CLAIMS[claim.kind], extent)
        except ValueError as error:
            raise ValueError(f"The claimed {about} {error}.") from error
        yield from lookups(claim.value, extent)
