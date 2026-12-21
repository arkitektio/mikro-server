"""Pydantic models of a recorded MRI scanner state.

Anchored like any spoke: ``{}`` is the whole series, an echo or channel position
carries that echo's ``echo_time``, ``{"t": i}`` one volume's ``diffusion``.
Geometry (the scanner affine) is an edge and slice timing an acquisition window;
neither is stated here.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Self

import strawberry
from pydantic import BaseModel, Field, model_validator

from devicekit.models import (
    DeviceGraphModel,
    DeviceStateModel,
    InstrumentStateInputMixin,
    InstrumentStateModel,
)
from kanne_server import quantities
from kanne_server import scalars as kanne_scalars
from mrkit.train import PulseTrainModel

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


@strawberry.enum(
    name="MrNucleus",
    description="The nucleus imaged, as DICOM (0018,9100) names it",
)
class Nucleus(str, Enum):
    """DICOM (0018,9100) ResonantNucleus; classic files say it in (0018,0085)."""

    H1 = "H1"
    H2 = "H2"
    HE3 = "HE3"
    LI7 = "LI7"
    C13 = "C13"
    O17 = "O17"
    F19 = "F19"
    NA23 = "NA23"
    P31 = "P31"
    XE129 = "XE129"


#: Gyromagnetic ratio over 2 pi, in MHz per tesla, without its sign.
GYROMAGNETIC_RATIO: dict[Nucleus, float] = {
    Nucleus.H1: 42.577,
    Nucleus.H2: 6.536,
    Nucleus.HE3: 32.434,
    Nucleus.LI7: 16.546,
    Nucleus.C13: 10.708,
    Nucleus.O17: 5.772,
    Nucleus.F19: 40.078,
    Nucleus.NA23: 11.262,
    Nucleus.P31: 17.235,
    Nucleus.XE129: 11.777,
}
#: A "3 T" magnet may be 2.89 T: its frequency is 4% under the nominal field's.
_FIELD_TOLERANCE = 0.08
#: Headers round times and angles differently from tag to tag.
_SAME = 5e-3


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
    nucleus: Nucleus | None = None
    pulse_train: PulseTrainModel | None = None
    devices: list[DeviceStateModel] = Field(default_factory=list)

    def against(self, graph: DeviceGraphModel) -> Self:
        """This state checked against its instrument, the parts its train names included."""
        for step in self.pulse_train.steps if self.pulse_train else []:
            if step.component is not None and graph.component(step.component) is None:
                raise ValueError(
                    f"A {step.kind.value} step names component {step.component!r}, which instrument {self.instrument} does not have."
                )
        return super().against(graph)


def _agree(one: int, other: int) -> bool:
    return math.isclose(one, other, rel_tol=_SAME)


class MrStateInputModel(InstrumentStateInputMixin, MrStateModel):
    """A state as sent: its instrument by ref, or inline to be stored by its content.

    Its physics is checked here and not on the stored model, so a rule added later never
    stops an old state from being read.
    """

    @model_validator(mode="after")
    def _resonates_at_its_field(self) -> MrStateInputModel:
        if None in (self.nucleus, self.field_strength, self.imaging_frequency):
            return self
        assert self.nucleus and self.field_strength and self.imaging_frequency
        field = self.field_strength / kanne_scalars.MagneticFluxDensity.scale
        frequency = self.imaging_frequency / kanne_scalars.Frequency.scale / 1e6
        expected = GYROMAGNETIC_RATIO[self.nucleus] * field
        if not math.isclose(frequency, expected, rel_tol=_FIELD_TOLERANCE):
            raise ValueError(
                f"{self.nucleus.value} at {field:g} T resonates near {expected:.4g} MHz, not at {frequency:.4g} MHz. Check the frequency's unit."
            )
        return self

    @model_validator(mode="after")
    def _the_train_says_the_same(self) -> MrStateInputModel:
        train = self.pulse_train
        if train is None:
            return self
        if (
            any(step.component for step in train.steps)
            and self.instrument is None
            and self.instrument_graph is None
        ):
            raise ValueError(
                "A step names a part of an instrument, so the state must name it: set `instrument` or `instrumentGraph`."
            )
        echoes = train.echo_times()
        if self.echo_time is not None and echoes:
            if not any(_agree(self.echo_time, echo) for echo in echoes):
                raise ValueError(
                    "`echoTime` is no READ step's `at`: the echo is where the train reads it."
                )
        for name, ours, theirs in (
            ("inversionTime", self.inversion_time, train.inversion_time()),
            ("flipAngle", self.flip_angle, train.flip_angle()),
        ):
            if ours is not None and theirs is not None and not _agree(ours, theirs):
                raise ValueError(
                    f"`{name}` and the pulse train disagree. State it once, or the same twice."
                )
        return self
