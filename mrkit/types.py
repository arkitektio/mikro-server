"""GraphQL output types for a recorded MRI scanner state."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.types import ComponentState, DeviceState
from kanne_server import scalars as kanne_scalars
from mrkit import models
from mrkit.models import AcquisitionKind, ScanningSequence


@pydantic.type(
    models.EncodingAxisModel,
    name="MrEncodingAxis",
    description="A dataset axis an encoding ran along, and the sense it was traversed in",
)
class EncodingAxis:
    axis: str = strawberry.field(description="The dataset axis, by name")
    reversed: bool = strawberry.field(
        default=False,
        description="True when the axis was traversed against its index order",
    )


@pydantic.type(
    models.DiffusionModel,
    name="MrDiffusion",
    description="The diffusion weighting of one volume",
)
class Diffusion:
    b_value: kanne_scalars.GenericQuantity = strawberry.field(description="The b-value")
    direction: list[float] | None = strawberry.field(
        default=None,
        description="The unit gradient direction (x, y, z) in scanner space; null for a b=0 volume",
    )


@pydantic.type(
    models.MrStateModel,
    description="The recorded MRI scanner state: the hardware truth at the moment of acquisition",
)
class MrStateGraph:
    instrument: str | None = strawberry.field(
        default=None, description="The ref of the instrument it was taken on"
    )
    components: list[ComponentState] = strawberry.field(
        default_factory=list, description="How the instrument's components were set"
    )
    field_strength: kanne_scalars.MagneticFluxDensity | None = strawberry.field(
        default=None, description="The static field B0"
    )
    imaging_frequency: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="The resonance frequency imaged at"
    )
    sequence: list[ScanningSequence] = strawberry.field(
        default_factory=list, description="The sequence families that apply"
    )
    sequence_name: str | None = strawberry.field(
        default=None, description="The sequence as the scanner named it"
    )
    acquisition: AcquisitionKind | None = strawberry.field(
        default=None, description="Slice-by-slice or volume encoding"
    )
    repetition_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="TR"
    )
    echo_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="TE"
    )
    inversion_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="TI"
    )
    flip_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The excitation flip angle"
    )
    phase_encoding: EncodingAxis | None = strawberry.field(
        default=None, description="The axis phase encoding ran along"
    )
    slice_encoding: EncodingAxis | None = strawberry.field(
        default=None, description="The axis slices were stacked along"
    )
    total_readout_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="The readout duration along the phase-encoding axis"
    )
    in_plane_acceleration: float | None = strawberry.field(
        default=None, description="The in-plane parallel imaging factor"
    )
    multiband_factor: int | None = strawberry.field(
        default=None, description="How many slices were excited at once"
    )
    diffusion: Diffusion | None = strawberry.field(
        default=None, description="The diffusion weighting"
    )
    devices: list[DeviceState] = strawberry.field(
        default_factory=list, description="The recorded per-device states"
    )
