"""GraphQL input types for a recorded MRI scanner state."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.inputs import (
    ComponentStateInput,
    DeviceGraphInput,
    DeviceStateInput,
)
from kanne_server import scalars as kanne_scalars
from mrkit import models
from mrkit.models import AcquisitionKind, ScanningSequence


@pydantic.input(
    models.EncodingAxisModel,
    name="MrEncodingAxisInput",
    description="A dataset axis an encoding ran along, and the sense it was traversed in",
)
class EncodingAxisInput:
    axis: str = strawberry.field(
        description="The dataset axis, by name, e.g. 'y'. BIDS's i/j/k are array positions; name the axis instead"
    )
    reversed: bool = strawberry.field(
        default=False,
        description="True when the axis was traversed against its index order (BIDS's trailing '-')",
    )


@pydantic.input(
    models.DiffusionModel,
    name="MrDiffusionInput",
    description="The diffusion weighting of one volume",
)
class DiffusionInput:
    b_value: kanne_scalars.GenericQuantity = strawberry.field(
        description="The b-value, e.g. '1000 s/mm**2'"
    )
    direction: list[float] | None = strawberry.field(
        default=None,
        description="The unit gradient direction (x, y, z) in SCANNER space, not the image frame, so it survives resampling. Omit for a b=0 volume",
    )


@pydantic.input(
    models.MrStateInputModel,
    description="The recorded MRI scanner state: the hardware truth at the moment of acquisition. The common facts are first-class and quantity-typed, named after the BIDS sidecar; everything else (scanner, coils, gradients) is per-device named settings. Geometry is a transformation edge and slice timing an acquisition window: neither belongs here",
)
class MrStateInput:
    instrument: str | None = strawberry.field(
        default=None,
        description="The instrument -- the scanner and its parts -- by its ref (`sha256:<hex>`, from `ensureDeviceInstrument`)",
    )
    instrument_graph: DeviceGraphInput | None = strawberry.field(
        default=None,
        description="The instrument inline: stored once by its content, as `ensureDeviceInstrument` would",
    )
    components: list[ComponentStateInput] = strawberry.field(
        default_factory=list,
        description="How the instrument's components were set: which were in use, and their settings",
    )
    field_strength: kanne_scalars.MagneticFluxDensity | None = strawberry.field(
        default=None, description="The static field B0, e.g. '3 T'"
    )
    imaging_frequency: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="The resonance frequency imaged at, e.g. '123.25 MHz'"
    )
    sequence: list[ScanningSequence] = strawberry.field(
        default_factory=list,
        description="The sequence families that apply; an EPI spin echo is [ECHO_PLANAR, SPIN_ECHO]",
    )
    sequence_name: str | None = strawberry.field(
        default=None,
        description="The sequence as the scanner named it, e.g. 'tfl3d1_16ns'",
    )
    acquisition: AcquisitionKind | None = strawberry.field(
        default=None, description="Slice-by-slice or volume encoding"
    )
    repetition_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="TR, e.g. '2 s'"
    )
    echo_time: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="TE, e.g. '30 ms'. For a multi-echo series, state it on each echo's anchor",
    )
    inversion_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="TI, e.g. '900 ms'"
    )
    flip_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The excitation flip angle, e.g. '90 deg'"
    )
    phase_encoding: EncodingAxisInput | None = strawberry.field(
        default=None, description="The axis phase encoding ran along"
    )
    slice_encoding: EncodingAxisInput | None = strawberry.field(
        default=None, description="The axis slices were stacked along"
    )
    total_readout_time: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="The readout duration along the phase-encoding axis, e.g. '45 ms': what distortion correction needs",
    )
    in_plane_acceleration: float | None = strawberry.field(
        default=None,
        description="The in-plane parallel imaging factor (BIDS `ParallelReductionFactorInPlane`)",
    )
    multiband_factor: int | None = strawberry.field(
        default=None,
        description="How many slices were excited at once (BIDS `MultibandAccelerationFactor`)",
    )
    diffusion: DiffusionInput | None = strawberry.field(
        default=None,
        description="The diffusion weighting. Per volume, so state it on the anchor pinned to that volume",
    )
    devices: list[DeviceStateInput] = strawberry.field(
        default_factory=list,
        description="The recorded per-device states: the scanner, its coils, the gradient system",
    )
