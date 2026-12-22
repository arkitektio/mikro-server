"""Pydantic models of a recorded electron microscope state (TEM, STEM, SEM, FIB-SEM).

Anchored like any spoke: ``{}`` is the whole dataset, ``{"t": i}`` one tilt of a series,
``{"c": i}`` one detector's signal. Pixel size and slice spacing are edges.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Annotated, Self

import strawberry
from pydantic import BaseModel, Field, model_validator

from devicekit.models import (
    DeviceGraphModel,
    DeviceStateModel,
    InstrumentStateInputMixin,
    InstrumentStateModel,
    measuring,
)
from emkit.hardware import EmHardwareModel, HardwareKind
from kanne_server import quantities
from kanne_server import scalars as kanne_scalars

_PLANCK = 6.62607015e-34
_ELECTRON_MASS = 9.1093837015e-31
_ELEMENTARY_CHARGE = 1.602176634e-19
_LIGHT_SPEED = 299792458.0

#: Headers round a dose, its rate and its time on their own.
_SAME_DOSE = 0.1

Energy = Annotated[quantities.GenericQuantity | None, measuring("20 eV")]
Dose = Annotated[quantities.GenericQuantity | None, measuring("40 e/angstrom**2")]
DoseRate = Annotated[quantities.GenericQuantity | None, measuring("5 e/angstrom**2/s")]
Pressure = Annotated[quantities.GenericQuantity | None, measuring("1e-5 Pa")]


@strawberry.enum(
    name="EmMode",
    description="How the beam meets the specimen: TEM floods it, STEM scans a probe and reads what passes through, SEM scans a probe and reads what comes back",
)
class Mode(str, Enum):
    TEM = "TEM"
    STEM = "STEM"
    SEM = "SEM"


@strawberry.enum(
    name="EmSignal",
    description="What a detector heard. The angles a STEM image was collected between tell bright field from dark field",
)
class Signal(str, Enum):
    TRANSMITTED = "TRANSMITTED"
    BRIGHT_FIELD = "BRIGHT_FIELD"
    DARK_FIELD = "DARK_FIELD"
    HIGH_ANGLE_DARK_FIELD = "HIGH_ANGLE_DARK_FIELD"
    DIFFRACTION = "DIFFRACTION"
    ENERGY_LOSS = "ENERGY_LOSS"
    SECONDARY = "SECONDARY"
    BACKSCATTERED = "BACKSCATTERED"
    XRAY = "XRAY"
    CATHODOLUMINESCENCE = "CATHODOLUMINESCENCE"
    SPECIMEN_CURRENT = "SPECIMEN_CURRENT"


@strawberry.enum(
    name="EmRemovalMethod",
    description="How a volume's sections were taken: milled or cut off the block face that is imaged, or cut first and imaged as sections",
)
class RemovalMethod(str, Enum):
    ION_BEAM = "ION_BEAM"
    BLOCK_FACE = "BLOCK_FACE"
    SERIAL_SECTIONS = "SERIAL_SECTIONS"


class StagePoseModel(BaseModel):
    """Where the stage held the specimen."""

    x: quantities.Length | None = None
    y: quantities.Length | None = None
    z: quantities.Length | None = None
    tilt: quantities.Angle | None = None  # alpha
    second_tilt: quantities.Angle | None = None  # beta
    rotation: quantities.Angle | None = None


class DetectionModel(BaseModel):
    """What was detected, by which detector, between which angles."""

    signal: Signal | None = None
    component: str | None = None
    inner_angle: quantities.Angle | None = Field(None, ge=0)
    outer_angle: quantities.Angle | None = Field(None, gt=0)
    counting: bool | None = None  # None: not stated


class EnergyWindowModel(BaseModel):
    """The energy loss an energy filter let through."""

    component: str | None = None
    loss: Energy = None  # of its centre; 0 eV keeps the zero-loss peak
    width: Energy = None


class RemovalModel(BaseModel):
    """What was taken off between one section and the next."""

    method: RemovalMethod
    thickness: quantities.Length | None = Field(None, gt=0)
    component: str | None = None


class EmStateModel(InstrumentStateModel):
    """The recorded microscope state pinned to a coordinate anchor."""

    mode: Mode | None = None
    acceleration_voltage: quantities.ElectricPotential | None = Field(None, gt=0)
    stage_bias: quantities.ElectricPotential | None = None
    beam_current: quantities.ElectricCurrent | None = None
    convergence_angle: quantities.Angle | None = Field(None, ge=0)
    defocus: quantities.Length | None = None
    magnification: float | None = Field(None, gt=0)
    camera_length: quantities.Length | None = Field(None, gt=0)
    working_distance: quantities.Length | None = Field(None, gt=0)
    dose: Dose = None
    dose_rate: DoseRate = None
    dwell_time: quantities.Duration | None = Field(None, gt=0)
    exposure_time: quantities.Duration | None = Field(None, gt=0)
    frames: int | None = Field(None, ge=1)
    chamber_pressure: Pressure = None
    temperature: quantities.Temperature | None = None
    stage: StagePoseModel | None = None
    detection: DetectionModel | None = None
    energy_window: EnergyWindowModel | None = None
    removal: RemovalModel | None = None
    devices: list[DeviceStateModel] = Field(default_factory=list)

    def named_parts(self) -> list[tuple[str, str, HardwareKind | None]]:
        """The parts it names beside `components`: (field, id, the kind each has to be)."""
        milled = (
            self.removal is not None and self.removal.method == RemovalMethod.ION_BEAM
        )
        return [
            (field, fact.component, kind)
            for field, fact, kind in (
                ("detection", self.detection, HardwareKind.DETECTOR),
                ("energyWindow", self.energy_window, HardwareKind.ENERGY_FILTER),
                ("removal", self.removal, HardwareKind.ION_COLUMN if milled else None),
            )
            if fact is not None and fact.component is not None
        ]

    def against(self, graph: DeviceGraphModel) -> Self:
        """This state checked against its instrument, the parts its facts name included."""
        for field, component, kind in self.named_parts():
            part = graph.component(component)
            if part is None:
                raise ValueError(
                    f"`{field}` names component {component!r}, which instrument {self.instrument} does not have."
                )
            if (
                isinstance(graph, EmHardwareModel)
                and kind is not None
                and part.kind not in (kind, HardwareKind.CUSTOM)
            ):
                raise ValueError(
                    f"`{field}` names component {component!r}, which is a {HardwareKind(part.kind).value} and no {kind.value}."
                )
        return super().against(graph)

    def landing_voltage(self) -> float | None:
        """What the electrons fell through when they hit the specimen, in volts."""
        if self.acceleration_voltage is None:
            return None
        scale = kanne_scalars.ElectricPotential.scale
        return (self.acceleration_voltage + (self.stage_bias or 0)) / scale

    def wavelength(self) -> str | None:
        """The electrons' wavelength at the specimen, relativistic. Follows from the voltages."""
        volts = self.landing_voltage()
        if volts is None or volts <= 0:
            return None
        energy = _ELEMENTARY_CHARGE * volts
        rest = 2 * _ELECTRON_MASS * _LIGHT_SPEED**2
        metres = _PLANCK / math.sqrt(2 * _ELECTRON_MASS * energy * (1 + energy / rest))
        return f"{metres * 1e12:.4g} pm"


def _magnitude(quantity: quantities.GenericQuantity) -> float:
    return kanne_scalars.parse_generic_quantity(quantity).to_base_units().magnitude


class EmStateInputModel(InstrumentStateInputMixin, EmStateModel):
    """A state as sent: its instrument by ref, or inline to be stored by its content.

    Its physics is checked here and not on the stored model, so a rule added later never
    stops an old state from being read.
    """

    hardware: EmHardwareModel | None = None

    @model_validator(mode="after")
    def _one_way_to_name_it(self) -> EmStateInputModel:
        if self.hardware is not None and (
            self.instrument is not None or self.instrument_graph is not None
        ):
            raise ValueError(
                "Name the instrument once: `instrument` (its ref), `hardware` or `instrumentGraph`."
            )
        if (
            self.named_parts()
            and self.instrument is None
            and self.instrument_graph is None
            and self.hardware is None
        ):
            field, component, _ = self.named_parts()[0]
            raise ValueError(
                f"`{field}` names component {component!r}, so the state must name its instrument: set `instrument` or `hardware`."
            )
        return self

    @model_validator(mode="after")
    def _a_beam_that_can_be(self) -> EmStateInputModel:
        landing = self.landing_voltage()
        if landing is not None and landing <= 0:
            raise ValueError(
                "`stageBias` stops the beam before the specimen: it must take less than `accelerationVoltage`."
            )
        if self.mode == Mode.TEM and self.dwell_time is not None:
            raise ValueError(
                "A TEM beam does not scan, so it dwells nowhere: its time is `exposureTime`."
            )
        return self

    @model_validator(mode="after")
    def _angles_of_a_ring(self) -> EmStateInputModel:
        seen = self.detection
        if (
            seen is not None
            and seen.inner_angle is not None
            and seen.outer_angle is not None
            and seen.inner_angle >= seen.outer_angle
        ):
            raise ValueError(
                "`detection` collects between `innerAngle` and `outerAngle`, so the inner is the smaller."
            )
        return self

    @model_validator(mode="after")
    def _the_dose_adds_up(self) -> EmStateInputModel:
        if None in (self.dose, self.dose_rate, self.exposure_time):
            return self
        assert self.dose and self.dose_rate and self.exposure_time
        seconds = self.exposure_time / kanne_scalars.Duration.scale
        if not math.isclose(
            _magnitude(self.dose),
            _magnitude(self.dose_rate) * seconds,
            rel_tol=_SAME_DOSE,
        ):
            raise ValueError(
                f"`dose` is not `doseRate` over `exposureTime`: {seconds:g} s at that rate give another. State the two you know."
            )
        return self
