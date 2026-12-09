"""Pydantic models of a recorded CT scanner state (clinical, cone-beam or micro-CT).

Anchored like any spoke: ``{}`` is the whole series, ``{"c": i}`` one energy of a
dual-energy scan. Voxel spacing is an edge; what the values measure (HU) is not
stated here.
"""

from __future__ import annotations

from enum import Enum

import strawberry
from pydantic import Field, model_validator

from devicekit.models import (
    DeviceStateModel,
    InstrumentStateInputMixin,
    InstrumentStateModel,
)
from kanne_server import quantities
from kanne_server import scalars as kanne_scalars

_DOSE_DIMENSION = "[length] ** 2 / [time] ** 2"


@strawberry.enum(
    name="CtAcquisitionKind",
    description="How the gantry and table moved during the scan, as DICOM `AcquisitionType` (0018,9302) names it",
)
class AcquisitionKind(str, Enum):
    """DICOM (0018,9302)."""

    SEQUENCED = "SEQUENCED"
    SPIRAL = "SPIRAL"
    CONSTANT_ANGLE = "CONSTANT_ANGLE"
    STATIONARY = "STATIONARY"
    FREE = "FREE"


class CtStateModel(InstrumentStateModel):
    """The recorded scanner state pinned to a coordinate anchor."""

    tube_voltage: quantities.ElectricPotential | None = None
    tube_current: quantities.ElectricCurrent | None = None
    exposure_time: quantities.Duration | None = None
    exposure: quantities.ElectricCharge | None = None
    acquisition: AcquisitionKind | None = None
    pitch: float | None = None
    gantry_tilt: quantities.Angle | None = None
    slice_thickness: quantities.Length | None = None
    convolution_kernel: str | None = None
    focal_spot: quantities.Length | None = None
    source_to_detector: quantities.Length | None = None
    source_to_isocenter: quantities.Length | None = None
    projections: int | None = None
    dose_index: quantities.GenericQuantity | None = None
    contrast_agent: str | None = None
    devices: list[DeviceStateModel] = Field(default_factory=list)

    @model_validator(mode="after")
    def _a_dose_is_a_dose(self) -> CtStateModel:
        if self.dose_index is not None:
            dimension = kanne_scalars.generic_quantity_struct(self.dose_index)[
                "dimension"
            ]
            if dimension != _DOSE_DIMENSION:
                raise ValueError(
                    f"A dose index (CTDIvol) is an absorbed dose, e.g. '12 mGy', but {self.dose_index!r} is {dimension}."
                )
        return self


class CtStateInputModel(InstrumentStateInputMixin, CtStateModel):
    """A state as sent: its instrument by ref, or inline to be stored by its content."""
