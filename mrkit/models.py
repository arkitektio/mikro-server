"""The values of an MRI sequence that are more than a number; geometry is an edge and not stated here."""

from __future__ import annotations

import math
from enum import Enum

import strawberry
from pydantic import BaseModel, Field, model_validator

from kanne_server import quantities
from kanne_server import scalars as kanne_scalars

_B_VALUE_DIMENSION = "[time] / [length] ** 2"


@strawberry.enum(
    name="MrScanningSequence",
    description="The MR sequence family, as DICOM (0018,0020) and BIDS `ScanningSequence` name it",
)
class ScanningSequence(str, Enum):
    """The sequence family, DICOM (0018,0020)."""

    SPIN_ECHO = "SPIN_ECHO"
    INVERSION_RECOVERY = "INVERSION_RECOVERY"
    GRADIENT_RECALLED = "GRADIENT_RECALLED"
    ECHO_PLANAR = "ECHO_PLANAR"
    RESEARCH = "RESEARCH"


@strawberry.enum(
    name="MrAcquisitionKind",
    description="Whether the data was encoded slice by slice (TWO_D) or as a volume (THREE_D)",
)
class AcquisitionKind(str, Enum):
    """Slice-by-slice or volume encoding."""

    TWO_D = "TWO_D"
    THREE_D = "THREE_D"


class DiffusionModel(BaseModel):
    """The diffusion weighting of one volume."""

    b_value: quantities.GenericQuantity
    direction: list[float] | None = Field(
        None, description="Unit gradient direction (x, y, z) in scanner space"
    )

    @model_validator(mode="after")
    def _a_b_value_and_a_unit_vector(self) -> DiffusionModel:
        dimension = kanne_scalars.generic_quantity_struct(self.b_value)["dimension"]
        if dimension != _B_VALUE_DIMENSION:
            raise ValueError(
                f"A b-value is a time per area, e.g. '1000 s/mm**2', but {self.b_value!r} is {dimension}."
            )
        if self.direction is not None:
            if len(self.direction) != 3:
                raise ValueError(
                    f"A diffusion direction is (x, y, z) in scanner space, but {self.direction} has {len(self.direction)} components."
                )
            norm = math.hypot(*self.direction)
            if abs(norm - 1.0) > 1e-3:
                raise ValueError(
                    f"A diffusion direction is a unit vector, but {self.direction} has length {norm:g}. Leave it out for a b=0 volume."
                )
        return self
