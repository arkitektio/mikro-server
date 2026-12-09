"""Pydantic models of a recorded MRI scanner state.

Anchored like any spoke: ``{}`` is the whole series, an echo or channel position
carries that echo's ``echo_time``, ``{"t": i}`` one volume's ``diffusion``.
Geometry (the scanner affine) is an edge and slice timing an acquisition window;
neither is stated here.
"""

from __future__ import annotations

import math
from enum import Enum

import strawberry
from pydantic import BaseModel, Field, model_validator

from devicekit.models import (
    DeviceStateModel,
    InstrumentStateInputMixin,
    InstrumentStateModel,
)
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


class EncodingAxisModel(BaseModel):
    """A dataset axis and the sense it was traversed in."""

    axis: str = Field(description="A dataset axis name, e.g. 'y'")
    reversed: bool = False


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


class MrStateModel(InstrumentStateModel):
    """The recorded scanner state pinned to a coordinate anchor."""

    field_strength: quantities.MagneticFluxDensity | None = None
    imaging_frequency: quantities.Frequency | None = None
    sequence: list[ScanningSequence] = Field(default_factory=list)
    sequence_name: str | None = None
    acquisition: AcquisitionKind | None = None
    repetition_time: quantities.Duration | None = None
    echo_time: quantities.Duration | None = None
    inversion_time: quantities.Duration | None = None
    flip_angle: quantities.Angle | None = None
    phase_encoding: EncodingAxisModel | None = None
    slice_encoding: EncodingAxisModel | None = None
    total_readout_time: quantities.Duration | None = None
    in_plane_acceleration: float | None = None
    multiband_factor: int | None = None
    diffusion: DiffusionModel | None = None
    devices: list[DeviceStateModel] = Field(default_factory=list)


class MrStateInputModel(InstrumentStateInputMixin, MrStateModel):
    """A state as sent: its instrument by ref, or inline to be stored by its content."""
