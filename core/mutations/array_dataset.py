import datetime
import json
import logging
from typing import Any

import kante
import strawberry
from arkitekt_datalayer.datalayer import get_current_datalayer
from django.db import transaction
from kante.types import Info
from pydantic import BaseModel, Field, field_validator, model_validator

from core import derived, enums, models, scalars, types
from core import descriptors as descriptors_logic
from core.creation import CreationContext
from core.input_unions import prose_errors
from core.inputs.coords import (
    JUDGED_FROM_DESCRIPTION,
    AxisInput,
    AxisInputModel,
    DerivedFromInput,
    DerivedSources,
)
from core.inputs.display import DefaultDisplayInput, DefaultDisplayInputModel
from core.inputs.file_link import SourceFileInput, SourceFileInputModel
from core.logic import coordinate_system as coordinate_system_logic
from core.logic import coords as coords_logic
from core.logic import deletion as deletion_logic
from core.logic import derivation_key
from core.logic import file_link as file_link_logic
from core.logic import folder as folder_logic
from core.logic import graph as graph_logic
from core.logic import instrument as instrument_logic
from core.logic import light_path as light_path_logic
from core.logic import recording as recording_logic
from core.logic import scene as scene_logic
from core.mutations._generic import (
    assert_app_may_judge,
    assert_can_delete,
    make_delete,
    self_owner,
)
from core.scoping import get_for_org
from ctkit.inputs import CtStateInput
from ctkit.models import CtStateInputModel, CtStateModel
from emkit.inputs import EmStateInput
from emkit.models import EmStateInputModel, EmStateModel
from mrkit.inputs import MrStateInput
from mrkit.models import MrStateInputModel, MrStateModel
from optikit.inputs import OptikitStateInput, OptikitStateInputModel
from recordkit.blocks import BlockSent
from recordkit.claims import ClaimSent
from recordkit.inputs import ClaimInput, RecordedWithInput, RecordingBlockInput
from recordkit.instruments import RecordedWithSent
from rigkit.inputs import RigStateInput
from rigkit.models import RigStateInputModel, RigStateModel

logger = logging.getLogger(__name__)


class AxisAnchorInputModel(BaseModel):
    axis: str
    value: int


@kante.pydantic_input(
    AxisAnchorInputModel,
    description="Input type for an axis anchor, which pins one axis to one discrete position",
)
class AxisAnchorInput:
    axis: str = strawberry.field(
        description="The axis to anchor to, e.g. 'x', 'y', 'z', 'c', or 't'"
    )
    value: int = strawberry.field(
        description="The position to anchor the axis to, e.g. 0 for the first position along that axis"
    )


class OmeMetadataInputModel(BaseModel):
    metadata_string: str = Field(..., description="The OME metadata as a JSON string")


@kante.pydantic_input(OmeMetadataInputModel, description="Input type for OME metadata")
class OmeMetadataInput:
    metadata_string: str = strawberry.field(
        description="The OME metadata as a JSON string"
    )


class AcquisitionMetadataInputModel(BaseModel):
    metadata_string: str = Field(
        ..., description="The acquisition metadata as a JSON string"
    )
    format: str | None = None


@kante.pydantic_input(
    AcquisitionMetadataInputModel,
    description="Input type for acquisition metadata: what the source format said (a DICOM header, a BIDS sidecar, an ABF header), kept as a JSON object",
)
class AcquisitionMetadataInput:
    metadata_string: str = strawberry.field(
        description="The acquisition metadata as a JSON string. Must be a JSON object"
    )
    format: str | None = strawberry.field(
        default=None,
        description="The format it was read from, e.g. 'leica-lif', 'nikon-nd2', 'dicom'",
    )


class ValueHistogramInputModel(BaseModel):
    histogram: list[float] = Field(
        ..., description="The histogram of the pixel values (y values)"
    )
    bins: list[float] = Field(
        ..., description="The bin indices of the histogram (x values)"
    )
    min: float | None = Field(
        None, description="The minimum pixel value of the histogram"
    )
    max: float | None = Field(
        None, description="The maximum pixel value of the histogram"
    )
    p1: float | None = Field(
        None, description="The 1st percentile pixel value of the histogram"
    )
    p99: float | None = Field(
        None, description="The 99th percentile pixel value of the histogram"
    )


@kante.pydantic_input(
    ValueHistogramInputModel,
    description="Input type for a value histogram, which specifies the histogram of pixel values along certain dimensions to provide additional context about the distribution of pixel values in an image",
)
class ValueHistogramInput:
    histogram: list[float] = strawberry.field(
        description="The histogram of the pixel values (y values)"
    )
    bins: list[float] = strawberry.field(
        description="The bin indices of the histogram (x values)"
    )
    min: float | None = strawberry.field(
        default=None, description="The minimum pixel value of the histogram"
    )
    max: float | None = strawberry.field(
        default=None, description="The maximum pixel value of the histogram"
    )
    p1: float | None = strawberry.field(
        default=None, description="The 1st percentile pixel value of the histogram"
    )
    p99: float | None = strawberry.field(
        default=None, description="The 99th percentile pixel value of the histogram"
    )


#: One distinct value of a column, as the parquet holds it.
DistinctValue = str | float | int | bool | None


class ColumnSummaryInputModel(BaseModel):
    column: str = Field(..., description="The name of the column summarised")
    histogram: list[float] = Field(
        default_factory=list, description="The counts per bin (y values)"
    )
    bins: list[float] = Field(
        default_factory=list,
        description="The bins (x values): their edges, one more than the counts, or their centres, as many",
    )
    distinct_values: list[DistinctValue] | None = Field(
        None, description="The distinct values, most frequent first"
    )
    distinct_count: int | None = Field(
        None, ge=0, description="How many distinct values the column holds"
    )

    @model_validator(mode="after")
    def _bins_fit_the_counts(self) -> "ColumnSummaryInputModel":
        if self.histogram and len(self.bins) not in (
            len(self.histogram),
            len(self.histogram) + 1,
        ):
            raise ValueError(
                f"A histogram of {len(self.histogram)} counts has {len(self.histogram)} bin centres or {len(self.histogram) + 1} bin edges, but `bins` has {len(self.bins)} entries."
            )
        return self


@kante.pydantic_input(
    ColumnSummaryInputModel,
    description=(
        "What a client computed over one column of a table, pinned to an anchor of it so every later reader finds it: a histogram, the distinct values. The server never "
        "scans a table's rows; whoever holds an access grant computes this once"
    ),
)
class ColumnSummaryInput:
    column: str = strawberry.field(
        description="The name of the column summarised. Must be a column of the anchor's table"
    )
    histogram: list[float] = strawberry.field(
        default_factory=list, description="The counts per bin (y values)"
    )
    bins: list[float] = strawberry.field(
        default_factory=list,
        description="The bins (x values): their edges, one more than the counts, or their centres, as many as the counts",
    )
    distinct_values: scalars.Any | None = strawberry.field(
        default=None,
        description="The column's distinct values as a JSON list, most frequent first, as many as you listed",
    )
    distinct_count: scalars.RowCount | None = strawberry.field(
        default=None, description="How many distinct values the column holds"
    )


class PhasorHistogramInputModel(BaseModel):
    axis: str = Field(..., description="The axis the phasor was taken over")
    counts: list[float] = Field(..., description="The flattened bins x bins density")
    # Optional with a None default rather than a real default, because the strawberry bridge
    # passes None through for an unset field; the defaults are applied where they are written.
    harmonic: int | None = Field(
        None, description="The harmonic the phasor was taken at"
    )
    bins: int | None = Field(
        None, description="The resolution of the square (g, s) density grid"
    )
    g_min: float | None = Field(None)
    g_max: float | None = Field(None)
    s_min: float | None = Field(None)
    s_max: float | None = Field(None)
    total: int | None = Field(None)
    calibrated: bool | None = Field(None)
    profile: list[float] | None = Field(None)


@kante.pydantic_input(
    PhasorHistogramInputModel,
    description="Input type for a phasor distribution: the 2D (g, s) density of a phasor taken over one axis at one harmonic, plus the summed profile it came from. Persisted so a client can pick a value range for a phasor overlay without reading the cube",
)
class PhasorHistogramInput:
    axis: str = strawberry.field(
        description="The axis the phasor was taken over, e.g. 'tau'. Must be a MICROTIME or SPECTRUM axis of the dataset"
    )
    counts: list[float] = strawberry.field(
        description="The flattened bins x bins (g, s) density, row-major with s outermost"
    )
    harmonic: int | None = strawberry.field(
        default=None, description="The harmonic the phasor was taken at (default 1)"
    )
    bins: int | None = strawberry.field(
        default=None,
        description="The resolution of the square density grid (default 256)",
    )
    g_min: float | None = strawberry.field(
        default=None, description="The lower g bound of the grid (default 0)"
    )
    g_max: float | None = strawberry.field(
        default=None, description="The upper g bound of the grid (default 1)"
    )
    s_min: float | None = strawberry.field(
        default=None, description="The lower s bound of the grid (default 0)"
    )
    s_max: float | None = strawberry.field(
        default=None, description="The upper s bound of the grid (default 0.6)"
    )
    total: int | None = strawberry.field(
        default=None,
        description="The number of pixels that contributed, so counts can be normalized",
    )
    calibrated: bool | None = strawberry.field(
        default=None,
        description="Whether the g/s were reference-corrected when computed (default false)",
    )
    profile: list[float] | None = strawberry.field(
        default=None,
        description="The summed profile along the phasor axis: a decay for a MICROTIME axis, a spectrum for a SPECTRUM one",
    )


class PhasorCalibrationInputModel(BaseModel):
    axis: str = Field(..., description="The axis the correction applies to")
    harmonic: int | None = Field(
        None, description="The harmonic the correction applies at"
    )
    phase_offset: float | None = Field(
        None, description="The phase correction in radians"
    )
    modulation_factor: float | None = Field(
        None, description="The modulation correction"
    )
    reference: str | None = Field(
        None, description="What the correction was measured against"
    )


@kante.pydantic_input(
    PhasorCalibrationInputModel,
    description="Input type for an instrument-response correction: the phase offset and modulation factor taking a raw phasor to a calibrated one",
)
class PhasorCalibrationInput:
    axis: str = strawberry.field(
        description="The axis the correction applies to, e.g. 'tau'. Must be a MICROTIME or SPECTRUM axis of the dataset"
    )
    harmonic: int | None = strawberry.field(
        default=None, description="The harmonic the correction applies at (default 1)"
    )
    phase_offset: float | None = strawberry.field(
        default=None,
        description="The phase correction in radians, added to each pixel's phase",
    )
    modulation_factor: float | None = strawberry.field(
        default=None,
        description="The modulation correction, multiplied into each pixel's modulus",
    )
    reference: str | None = strawberry.field(
        default=None,
        description="What the correction was measured against, e.g. 'Rhodamine 6G, 4.1 ns'",
    )


class LabelInputModel(BaseModel):
    label: str


@kante.pydantic_input(
    LabelInputModel,
    description="Input type for a label, which specifies a label to associate with a coordinate anchor or an image",
)
class LabelInput:
    label: str = strawberry.field(
        description="The label to associate with the coordinate anchor or image, which can provide additional context about the content of the image or the significance of the coordinate anchor"
    )


class ValueMeaningInputModel(BaseModel):
    quantity: enums.ValueQuantity
    unit: str | None = Field(None, min_length=1, max_length=100)


@kante.pydantic_input(
    ValueMeaningInputModel,
    description="What the values at the anchor's coordinates are of, where they are not simply how much signal there was",
)
class ValueMeaningInput:
    quantity: enums.ValueQuantity = strawberry.field(description="What they are of")
    unit: str | None = strawberry.field(
        default=None,
        description="Their unit, as the source spells it, e.g. 'rad', 'cm/s' or 'HU'",
    )


class SegmentationInputModel(BaseModel):
    kind: enums.SegmentationKind


@kante.pydantic_input(
    SegmentationInputModel,
    description="The values at the anchor's coordinates are a segmentation of this kind",
)
class SegmentationInput:
    kind: enums.SegmentationKind = strawberry.field(
        description="Instance (one id per object) or semantic (one id per class)"
    )


class AcquisitionWindowInputModel(BaseModel):
    start: datetime.datetime = Field(
        ..., description="When the first of the data at these coordinates was acquired"
    )
    end: datetime.datetime | None = Field(
        None,
        description="When the last of it was acquired. Defaults to start: one instant",
    )

    @model_validator(mode="after")
    def _a_window_is_a_span_of_known_moments(self) -> "AcquisitionWindowInputModel":
        # A naive time is a moment in no particular place: stored, it would be read as the
        # server's zone and compared with everyone else's as if it were.
        for name, moment in (("start", self.start), ("end", self.end)):
            if moment is not None and moment.utcoffset() is None:
                raise ValueError(
                    f"The acquisition window's {name} ({moment.isoformat()}) has no time zone. State it with an offset, e.g. {moment.isoformat()}+00:00 for UTC."
                )
        if self.end is not None and self.end < self.start:
            raise ValueError(
                f"The acquisition window ends ({self.end.isoformat()}) before it starts ({self.start.isoformat()})."
            )
        return self


@kante.pydantic_input(
    AcquisitionWindowInputModel,
    description="Input type for an acquisition window: when the data at an anchor's coordinates was acquired, from the first of it to the last",
)
class AcquisitionWindowInput:
    start: datetime.datetime = strawberry.field(
        description="When the first of the data at these coordinates was acquired, with a time zone"
    )
    end: datetime.datetime | None = strawberry.field(
        default=None,
        description="When the last of it was acquired, with a time zone. Defaults to start: one instant",
    )


class CoordinateAnchorInputModel(BaseModel):
    axis_anchors: list[AxisAnchorInputModel]
    microscope: OptikitStateInputModel | None = None
    rig: RigStateInputModel | None = None
    mr: MrStateInputModel | None = None
    ct: CtStateInputModel | None = None
    em: EmStateInputModel | None = None
    ome_metadata: OmeMetadataInputModel | None = None
    acquisition_metadata: AcquisitionMetadataInputModel | None = None
    value_histogram: ValueHistogramInputModel | None = None
    label: LabelInputModel | None = None
    meaning: ValueMeaningInputModel | None = None
    segmentation: SegmentationInputModel | None = None
    default_display: DefaultDisplayInputModel | None = None
    phasor_histogram: PhasorHistogramInputModel | None = None
    phasor_calibration: PhasorCalibrationInputModel | None = None
    acquisition_window: AcquisitionWindowInputModel | None = None
    column_summaries: list[ColumnSummaryInputModel] | None = None


@kante.pydantic_input(
    CoordinateAnchorInputModel,
    description="Input type for a coordinate anchor, which specifies a list of dimension anchors to anchor to",
)
class CoordinateAnchorInput:
    axis_anchors: list[AxisAnchorInput] = strawberry.field(
        description="A list of dimension anchors to anchor to, e.g. [{'axis': 'z', 'value': 0}, {'axis': 't', 'value': 5}] to anchor to the first position along the z dimension and the sixth position along the t dimension"
    )
    microscope: OptikitStateInput | None = strawberry.field(
        default=None,
        description="Optional recorded microscope (Optikit) state at this coordinate: the instrument it was taken on (by ref, or inline to be stored by its content), how its elements were set -- engaged, powers, exposures, angles -- and stage, focus and environment. Or, where only what the light went through is known, its `lightPath`",
    )
    rig: RigStateInput | None = strawberry.field(
        default=None,
        description="Optional recorded electrophysiology rig state: clamp mode, holding level, the amplifier's measurements and per-device settings at this coordinate. Pin it to a channel for one headstage, to a sweep for a value that drifted",
    )
    mr: MrStateInput | None = strawberry.field(
        default=None,
        description="Optional recorded MRI scanner state: field, sequence timing, encoding and per-device settings at this coordinate. Pin it to an echo for its echo time, to a volume for its diffusion weighting",
    )
    ct: CtStateInput | None = strawberry.field(
        default=None,
        description="Optional recorded CT scanner state: tube voltage and current, exposure, pitch, reconstruction kernel and per-device settings at this coordinate. Pin it to a channel for one energy of a dual-energy scan",
    )
    em: EmStateInput | None = strawberry.field(
        default=None,
        description="Optional recorded electron microscope state: voltage, dose, defocus, detector, stage tilt and per-device settings at this coordinate. Pin it to a tilt of a series, or to a channel for one detector",
    )
    acquisition_metadata: AcquisitionMetadataInput | None = strawberry.field(
        default=None,
        description="Optional acquisition metadata: what the source format said (a DICOM header, a BIDS sidecar, an ABF header), kept as it said it",
    )
    ome_metadata: OmeMetadataInput | None = strawberry.field(
        default=None,
        description="Deprecated: send the source's own header as `acquisitionMetadata`, and what it says of the microscope as `microscope`",
    )
    value_histogram: ValueHistogramInput | None = strawberry.field(
        default=None,
        description="Optional value histogram to associate with the coordinate anchor, which can provide additional context about the distribution of pixel values along the anchored dimensions",
    )
    label: LabelInput | None = strawberry.field(
        default=None,
        description="Optional label to associate with the coordinate anchor, which can provide additional context about the significance of the coordinate anchor or the content of the image at that coordinate",
    )
    meaning: ValueMeaningInput | None = strawberry.field(
        default=None,
        description="What the values here are of: a phase in rad, a velocity in cm/s, a CT's HU. Left out: how much signal there was, or not known",
    )
    segmentation: SegmentationInput | None = strawberry.field(
        default=None,
        description="The values here are a segmentation: instance or semantic ids",
    )
    default_display: DefaultDisplayInput | None = strawberry.field(
        default=None,
        description="How the values here are drawn unless a layer says otherwise: a converter that knows a channel's colour records it here",
    )
    phasor_histogram: PhasorHistogramInput | None = strawberry.field(
        default=None,
        description="Optional phasor distribution to associate with the coordinate anchor, for a converter that already computed one. It is more usually attached after ingest with createPhasorHistogram, since computing it means reading the cube",
    )
    phasor_calibration: PhasorCalibrationInput | None = strawberry.field(
        default=None,
        description="Optional instrument-response correction to associate with the coordinate anchor, taking a raw phasor at this coordinate to a calibrated one",
    )
    acquisition_window: AcquisitionWindowInput | None = strawberry.field(
        default=None,
        description="Optional acquisition window: when the data at these coordinates was acquired. An anchor holding over the whole dataset gives its span; one pinned to a frame gives that frame's. The dataset's `acquisitionStart`/`acquisitionEnd` are derived from these",
    )
    column_summaries: list[ColumnSummaryInput] | None = strawberry.field(
        default=None,
        description="(table only) What you computed over columns of the table, one entry per column: a histogram, the distinct values. Pinned to the global anchor (no axis anchors) it summarises the whole table; a summary stated again for a column replaces the earlier one",
    )


_LEVEL_SCALE_DESCRIPTION = (
    "This level's absolute scale per axis, in array order: level voxel i sits at scale * i + translation in level-0 voxels. "
    "Stated with `translation` or not at all. Checked against the shapes -- the level must hold floor or ceil of level 0's extent over the scale -- "
    "and needed whenever the shapes alone mislead: trimmed halvings (36 -> 18 -> 9 -> 4 is 8, not 36/4) and strides. "
    "Omitted, the level is read as a resize: scale shape_0 / shape_level, translation (scale - 1) / 2. A categorical axis takes 1"
)
_LEVEL_TRANSLATION_DESCRIPTION = "This level's offset per axis, in level-0 voxels and array order: where its voxel 0's centre sits. 0 for a stride (`[::2]` keeps voxel 0); (scale - 1) / 2 for a block reduction (a mean or max of 2 voxels is centred at 0.5). Stated with `scale` or not at all. A categorical axis takes 0"


class ScaleInputModel(BaseModel):
    level: int
    array: str = Field(
        ..., description="The array-like object to create the image from"
    )
    scale_method: enums.ScaleMethod | None = None
    scale: list[float] | None = Field(
        default=None, description=_LEVEL_SCALE_DESCRIPTION
    )
    translation: list[float] | None = Field(
        default=None, description=_LEVEL_TRANSLATION_DESCRIPTION
    )

    @model_validator(mode="after")
    def _both_or_neither(self) -> "ScaleInputModel":
        # No translation is implied by a scale: a stride's is 0 and a block reduction's is a
        # half voxel per halving, and only the writer knows which it ran.
        if (self.scale is None) != (self.translation is None):
            raise ValueError(
                f"Pyramid level {self.level}: state `scale` and `translation` together, or neither -- a scale alone does not say whether a voxel is a strided sample (offset 0) or a block's centre ((scale - 1) / 2)"
            )
        return self


@kante.pydantic_input(
    ScaleInputModel,
    description="Input type for one pyramid level: the array backing it, how it was downsampled, and -- from a writer that knows -- where it sits in level 0's grid. Without `scale` and `translation` the level is read as a resize covering all of level 0",
)
class ScaleInput:
    """Input for one pyramid level."""

    level: int = strawberry.field(
        description="The level of the scale, where 0 is the highest resolution scale and higher levels are lower resolution scales"
    )
    array: scalars.ArrayLike = strawberry.field(
        description="The array-like object to create the image from"
    )
    scale: list[float] | None = strawberry.field(
        default=None, description=_LEVEL_SCALE_DESCRIPTION
    )
    translation: list[float] | None = strawberry.field(
        default=None, description=_LEVEL_TRANSLATION_DESCRIPTION
    )
    scale_method: enums.ScaleMethod | None = strawberry.field(
        default=None,
        description="How this level's voxels were computed from the level above it. Stated, never derived -- nothing about two arrays says whether one was averaged or picked out of the other. **Required, and restricted to NEAREST or MODE, when this dataset's primary derivation is declared CATEGORIZED, or when any of its axes is an INDEX axis** -- an axis that enumerates objects: over an array of object ids every other method returns numbers that were not in the input, and an invented id is an object that does not exist",
    )


class RecordedInputModel(BaseModel):
    """What is said of how a dataset was recorded."""

    recorded_with: RecordedWithSent | None = None
    recording: BlockSent | None = None
    started_at: datetime.datetime | None = None
    ended_at: datetime.datetime | None = None
    stated: list[ClaimSent] | None = None

    @field_validator("started_at", "ended_at")
    @classmethod
    def _in_a_time_zone(
        cls, moment: datetime.datetime | None
    ) -> datetime.datetime | None:
        if moment is not None and moment.tzinfo is None:
            raise ValueError(
                f"State a time with its time zone, e.g. '{moment.isoformat()}+02:00'."
            )
        return moment

    def said(self) -> dict[str, Any]:
        """All of it, as `core.logic.recording.record` takes it."""
        return {name: getattr(self, name) for name in RecordedInputModel.model_fields}


class CreateDatasetInputModel(RecordedInputModel):
    data: str
    scales: list[ScaleInputModel] = Field(default_factory=list)
    name: str
    axes: list[AxisInputModel]
    folder: str | None = None
    anchors: list[CoordinateAnchorInputModel] | None = None
    source_files: list[SourceFileInputModel] | None = None
    source_compression: enums.SourceCompression | None = None


class CreateDerivedDatasetInputModel(DerivedSources):
    data: str
    scales: list[ScaleInputModel] = Field(default_factory=list)
    key: str
    axes: list[AxisInputModel]
    anchors: list[CoordinateAnchorInputModel] | None = None


@prose_errors
@kante.pydantic_input(
    CreateDatasetInputModel,
    description="Input type for creating a root array dataset: an acquisition or an import. Data computed from other data is created with `createDerivedArrayDataset`. Its axes are structural (name and kind); physical units, if known, arrive afterwards through createCoordinateSystem with a registrations entry naming the dataset",
)
class CreateArrayDatasetInput:
    """Input for creating an array dataset."""

    data: scalars.ArrayLike = strawberry.field(
        description="The array-like object to create the image from"
    )
    scales: list[ScaleInput] = strawberry.field(
        default_factory=list,
        description="The lower-resolution pyramid levels. Omit for a single-level dataset. A level placed by its `scale` and `translation`, checked against its shape; one that states neither is read as a resize of level 0, its scale level 0's shape over its own",
    )
    name: str = strawberry.field(description="The name of the image")
    axes: list[AxisInput] = strawberry.field(
        description="The dataset's structural axes, in array order (slowest-varying first) -- they must describe the store's dimensions, and are checked against its shape. No ordering by type is required beyond that: (z, c, y, x) and (c, z, y, x) are both accepted as given. They carry no units: the intrinsic space is the pixel grid"
    )
    folder: strawberry.ID | None = strawberry.field(
        default=None,
        description="The folder to file this dataset in. Organisational only -- it says nothing about where the data sits in space. Defaults to the user's default folder",
    )
    anchors: list[CoordinateAnchorInput] | None = strawberry.field(
        default=None,
        description="Optional list of coordinate anchors to associate with the dataset, each pinning metadata spokes (OME metadata, histograms, labels) to specific positions along certain axes",
    )
    source_files: list[SourceFileInput] | None = strawberry.field(
        default=None,
        description=(
            "Optional statement of which files this dataset's arrays were converted from -- the CZI or LIF a converter read to write this Zarr, named per series. **Not a "
            "`derivedFrom` entry, deliberately**: a derivation is an edge of the coordinate graph and every one of them relates two spaces, while a file has no space at all. "
            "This records lineage between bytes and data, claims no geometry, and leaves the graph untouched"
        ),
    )
    source_compression: enums.SourceCompression | None = strawberry.field(
        default=None,
        description="What compression had done to these values before they came here: LOSSY for a JPEG photograph or a slide scan stored as JPEG, LOSSLESS when every value is as it was measured. Leave it out when you do not know; a JPEG among `sourceFiles` says LOSSY by itself",
    )
    recorded_with: RecordedWithInput | None = strawberry.field(
        default=None,
        description="What it was recorded with: every part, and how they were connected, once for the whole dataset",
    )
    recording: RecordingBlockInput | None = strawberry.field(
        default=None,
        description="How it was recorded: what was held, repeated and read, as a tree of blocks. Its settings are those of the parts of `recordedWith`, each a value over the axes. Leave out what nobody knows; it is not taken to have been off",
    )
    started_at: datetime.datetime | None = strawberry.field(
        default=None,
        description="When the recording began, with a time zone. Every time in `recording` counts from here",
    )
    ended_at: datetime.datetime | None = strawberry.field(
        default=None,
        description="When it was over. Left out: when the last read of the `recording` ended, if it says",
    )
    stated: list[ClaimInput] | None = strawberry.field(
        default=None,
        description="What the machine states about its own doing that is no part's setting: a dose, the angle its light met the sample at, a reconstruction kernel",
    )


@prose_errors
@kante.pydantic_input(
    CreateDerivedDatasetInputModel,
    description="Input type for creating an array dataset computed from other data. It has no name of its own -- it is named `<primary source> › <key>` and filed with its primary source -- and says what its app calls it through `key`",
)
class CreateDerivedArrayDatasetInput:
    """Input for creating a derived array dataset."""

    data: scalars.ArrayLike = strawberry.field(
        description="The array-like object to create the image from"
    )
    scales: list[ScaleInput] = strawberry.field(
        default_factory=list,
        description="The lower-resolution pyramid levels, as on `createArrayDataset`",
    )
    key: scalars.DerivationKey = strawberry.field(
        description="What your app calls this output (`mask`, `deconvolved`): a literal, never built from data"
    )
    axes: list[AxisInput] = strawberry.field(
        description="The dataset's structural axes, in array order, as on `createArrayDataset`"
    )
    derived_from: list[DerivedFromInput] | None = strawberry.field(
        default=None,
        description="Where this dataset's pixels came from, at least one entry: one entry per source lens -- a deconvolution or resample has one, a fusion of two channels or tiles has several -- each carrying the map back into that lens' space. Stored as edges of the coordinate graph, not as labels: the derived dataset then inherits its sources' placements, so refining a source's registration moves it too, and a layer over it resolves `pathToWorld` through a source. The order is the priority: the first entry is the primary parent (it drives `derivedFrom` order and the lineage root); later entries are additional sources whose edges are just as walkable. An UNMAPPABLE entry records history only and may not precede a mappable one",
    )
    judged_from: list[DerivedFromInput] | None = strawberry.field(
        default=None, description=JUDGED_FROM_DESCRIPTION
    )
    anchors: list[CoordinateAnchorInput] | None = strawberry.field(
        default=None,
        description="Optional coordinate anchors, as on `createArrayDataset`",
    )


def _parse_json_object(value: str | None, field: str) -> dict:
    """Parse a JSON-object string a client sent, and say so when it is not what it claims to be.

    The spoke columns are JSONFields, so the string must be a JSON *object*. It is an easy
    field to get wrong -- OME metadata is classically XML, and an empty upload is a string of
    whitespace -- and a bare `json.loads` reports every one of those the same way:
    "Expecting value: line 1 column 1 (char 0)", with no hint that it was talking about this
    field rather than, say, the zarr metadata read a few lines earlier.
    """
    if value is None or value.strip() == "":
        return {}

    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        head = value.strip()[:80]
        hint = (
            " It looks like XML; OME-XML must be converted to JSON before it is sent."
            if head.startswith("<")
            else ""
        )
        raise ValueError(
            f"{field} is not valid JSON ({exc}).{hint} It starts: {head!r}"
        ) from exc

    if not isinstance(parsed, dict):
        raise ValueError(
            f"{field} must be a JSON object, not a {type(parsed).__name__}."
        )

    return parsed


def assert_pyramid_is_label_compliant(
    name: str,
    scales: list[ScaleInputModel],
    axes: list[AxisInputModel],
    derived_from: list | None,
) -> None:
    """A pyramid over object ids may only have been built by picking, never by averaging.

    The guard exists because the damage is silent and permanent. Downsample a mask with an
    area average and level 1 holds 41.5 where objects 41 and 42 meet -- an id belonging to
    no object, along every boundary in the image. Nothing later notices: the array is
    well-formed, it renders, and the phantom ids only show up as objects that cannot be
    looked up in the table the mask keys into. By then level 0 is the only trustworthy
    level and no server-side fix exists, because the original assignment is gone.

    So it is checked at the one moment it can be: when the levels are written, and on two
    signals rather than one.

    The first is the primary derivation's ``value_relation`` -- the same statement
    ``_infer_kind`` reads to bootstrap a label layer -- taken off the *input*, since the
    edges themselves are not written until after the levels exist.

    The second is an **INDEX axis**: a dimension that enumerates objects rather than
    measuring anything. It says the array is not intensities as loudly as CATEGORIZED does,
    and it says it through a door the first signal cannot see -- a mask ingested with no
    derivation at all states nothing about its values, and until this it was checked by
    nothing. It refuses more than it strictly must: an INDEX axis can never shrink between
    levels (``core.logic.coords._DOWNSAMPLABLE_TYPES``), so what a ``(object, y, x)`` pyramid
    downsamples is y and x, and a stack of per-object *intensity* crops is honestly built
    with AREA. That case is refused too, deliberately: the cost of a wrong refusal is a
    caller restating a method, and the cost of a wrong acceptance is a pyramid of ids that
    belong to nothing.

    Neither signal catches a mask that is declared later, by a ``keyedBy`` edge authored when
    its object table is created: by then the pyramid is already written, and refusing that
    edge would fail a *table*'s creation over a *mask*'s history without repairing anything.
    That case is reported instead, on ``ArrayDataset.pyramidIsLabelCompliant``.
    """
    primary = next(iter(derived_from or []), None)
    categorized = (
        primary is not None
        and primary.value_relation == enums.ValueRelation.CATEGORIZED
    )
    indexed = [axis.name for axis in axes if axis.type == enums.AxisType.INDEX]
    if not categorized and not indexed:
        return

    if categorized:
        claim = "is declared CATEGORIZED -- its values are object ids"
        short = "is declared CATEGORIZED"
    else:
        named = ", ".join(f"'{axis}'" for axis in indexed)
        noun = "axes" if len(indexed) > 1 else "axis"
        claim = f"carries the INDEX {noun} {named} -- {'they enumerate' if len(indexed) > 1 else 'it enumerates'} objects rather than measuring them"
        short = f"carries the INDEX {noun} {named}"

    allowed = ", ".join(sorted(enums.LABEL_COMPLIANT_SCALE_METHODS))
    for scale in scales:
        if scale.scale_method is None:
            raise ValueError(
                f"'{name}' {claim} -- so pyramid level {scale.level} must say how it was downsampled, and say one of {allowed}. "
                "A label pyramid built by averaging holds ids belonging to no object along every boundary, and nothing downstream can tell those apart from real ones."
            )
        if scale.scale_method.value not in enums.LABEL_COMPLIANT_SCALE_METHODS:
            raise ValueError(
                f"'{name}' {short}, so pyramid level {scale.level} may not have been downsampled with {scale.scale_method.value}: it returns values that were not in the input, and an invented id is an object that does not exist. Use one of {allowed}."
            )


def assert_axes_describe_the_store(axes: list, store: "models.ZarrStore") -> None:
    """Check the declared axes against what the zarr itself says, before anything is written.

    Two checks, and the second is the one that has never existed. ``ZarrStore.fill_info``
    reads ``dimension_names`` off the array and stores it (`datalayer/models.py:296`); it is
    published in the SDL (`datalayer/types.py:503`); and nothing has ever compared it to the
    caller's ``axes``. So a ``(z, y, x)`` store declared ``(x, y, z)`` was accepted, and the
    failure is not an error: the render axes are derived from the *position* of the spatial
    axes, so it renders transposed.

    That the names are redundant with the bytes is exactly why they are worth checking rather
    than dropping. The *type* is not redundant -- nothing in a zarr says an axis is TIME
    rather than SPACE -- so ``axes`` stays required; mapping ``{x, y, z} -> SPACE`` here
    would be convention-guessing, which is the thing this codebase argues against everywhere
    else. Declare the type, and the name is checked for free.

    Entry-wise, skipping nulls: zarr v3 permits a null per dimension, which
    :class:`~arkitekt_datalayer.base_models.ZarrMetadata` types as ``list[str | None] | None``. A null
    is the store declining to name that dimension, not a disagreement. A store with no
    ``dimension_names`` at all -- zarr v2, or written before the field existed -- is skipped
    entirely rather than refused: the check is on what the bytes say, and those bytes say
    nothing.
    """
    declared = [axis.name for axis in axes]

    if len(store.shape) != len(declared):
        raise ValueError(
            f"The data has {len(store.shape)} dimensions but {len(declared)} "
            f"{'axis was' if len(declared) == 1 else 'axes were'} declared "
            f"({', '.join(declared) or 'none'}). Every dimension of the array needs an axis: "
            "an axis is what gives a dimension a type, and the type is what decides how it is "
            "rendered, coarsened and composed."
        )

    named = store.dimension_names
    if not named:
        return

    disagree = [
        (index, stored, declared[index])
        for index, stored in enumerate(named)
        if stored is not None and stored != declared[index]
    ]
    if disagree:
        detail = "; ".join(
            f"dimension {index} is {stored!r} in the store and was declared {given!r}"
            for index, stored, given in disagree
        )
        raise ValueError(
            f"The declared axes do not describe this array: {detail}. The store names its "
            f"dimensions {list(named)} and the declaration reads {declared}. This is refused "
            "rather than reconciled because the failure would not be an error -- the render "
            "axes are derived from the *position* of the spatial axes, so a transposed "
            "declaration renders the wrong picture instead of raising. Reorder the axes to "
            "match the array, or transpose the array before uploading it."
        )


@transaction.atomic
def create_array_dataset(
    info: Info,
    input: CreateArrayDatasetInput,
) -> types.ArrayDataset:
    """Create a root array dataset: an acquisition or an import."""
    model = input.to_pydantic()
    return _create_array_dataset(
        info,
        model,
        name=model.name,
        folder=model.folder,
        source_files=model.source_files or [],
        source_compression=model.source_compression,
        recorded=model.said(),
    )


@transaction.atomic
def create_derived_array_dataset(
    info: Info,
    input: CreateDerivedArrayDatasetInput,
) -> types.ArrayDataset:
    """Create an array dataset computed from other data, named by its source and key."""
    model = input.to_pydantic()
    derivation_key.assert_derived(model.key, model.derived_from)
    assert_app_may_judge(info, model.origin)
    return _create_array_dataset(
        info,
        model,
        name=derivation_key.derived_name(info, model.key, model.derived_from),
        derived_from=model.derived_from,
        key=model.key,
        origin=model.origin,
    )


def _create_array_dataset(
    info: Info,
    model: CreateDatasetInputModel | CreateDerivedDatasetInputModel,
    *,
    name: str,
    folder: str | None = None,
    derived_from: list | None = None,
    key: str = derivation_key.ROOT,
    source_files: list | None = None,
    source_compression: enums.SourceCompression | None = None,
    recorded: dict[str, Any] | None = None,
    origin: str = enums.OriginChoices.COMPUTED.value,
) -> types.ArrayDataset:
    """Create an array dataset, its coordinate systems and the edges placing every level in its intrinsic space."""
    # Before anything is written: a pyramid the values forbid must not leave a dataset behind.
    assert_pyramid_is_label_compliant(name, model.scales, model.axes, derived_from)

    datalayer = get_current_datalayer()

    data_store = get_for_org(models.ZarrStore, info, id=model.data)
    data_store.fill_info(datalayer)

    base_shape = data_store.shape
    # An `assert`, until 2026-08-20: it vanished under `-O` and surfaced as an
    # AssertionError rather than as prose a caller could act on.
    assert_axes_describe_the_store(model.axes, data_store)

    axis_specs = [
        coords_logic.AxisSpec(name=axis.name, type=axis.type.value)
        for axis in model.axes
    ]

    # The declared order is taken as given. It is the store's dimension order -- that is
    # what `assert_axes_describe_the_store` above has just checked it against -- and no
    # further ordering is required of it: (z, c, y, x) and (c, z, y, x) are ordinary ways
    # to write an acquisition, and `resolve_render_axes` reads neither the position of the
    # channel axis nor that of the time axis.

    ctx = CreationContext.from_info(info)
    # The space first, then the data that lives in it. Under residence nothing points from a
    # space back at its data, so there is no cycle to break and no second write: one INSERT
    # each, in the order the dependency actually runs.
    intrinsic = models.CoordinateSystem.objects.create(
        name=f"{name}/intrinsic",
        creator=ctx.user,
        organization=ctx.organization,
    )
    dataset = models.ArrayDataset.objects.create(
        name=name,
        coordinate_system=intrinsic,
        folder=folder_logic.folder_for_new_container(info, ctx, folder, derived_from),
        key=key,
        source_compression=source_compression.value if source_compression else None,
        creator=ctx.user,
        organization=ctx.organization,
        **ctx.provenance_kwargs(),
    )
    graph_logic.create_pixel_axes(intrinsic, model.axes, shape=base_shape)
    # The axis writer materialized the spec onto the row, not onto this instance: read it
    # back, or the mutation answers `spec: []` for the dataset it has just described.
    dataset.refresh_from_db(fields=["stored_spec"])

    levels = [(0, data_store)] + [
        (scale.level, get_for_org(models.ZarrStore, info, id=scale.array))
        for scale in model.scales
    ]
    scale_methods = {
        scale.level: scale.scale_method.value
        for scale in model.scales
        if scale.scale_method is not None
    }
    stated = {
        scale.level: (scale.scale, scale.translation)
        for scale in model.scales
        if scale.scale is not None and scale.translation is not None
    }

    for level, store in levels:
        if level != 0:
            store.fill_info(datalayer)
            # The same check level 0 gets, and for the same reason: a level is the *same*
            # array at a coarser grid, so it has the same axes in the same order. A level
            # whose zarr names its dimensions differently is the transposition bug one zoom
            # down -- the dataset renders correctly until the viewer crosses into that level.
            # This was a second bare `assert`, on rank only, until 2026-08-20.
            try:
                assert_axes_describe_the_store(model.axes, store)
            except ValueError as error:
                raise ValueError(f"Pyramid level {level}: {error}") from None

        # Level 0 lives in the dataset's own grid -- it *is* that grid -- so it points at
        # the same space rather than getting a duplicate node joined by an all-ones SCALE.
        # Only a level whose space really differs gets one of its own.
        array_system = intrinsic
        if level != 0:
            array_system = models.CoordinateSystem.objects.create(
                name=f"{name}/{level}",
                creator=ctx.user,
                organization=ctx.organization,
            )

        models.DataArray.objects.create(
            level=level,
            store=store,
            dataset=dataset,
            coordinate_system=array_system,
            shape=store.shape,
            chunk_shape=store.chunks,
            # Null for level 0: it was not downsampled from anything.
            scale_method=scale_methods.get(level),
        )

        if level == 0:
            continue

        graph_logic.create_pixel_axes(array_system, model.axes)

        graph_logic.create_level_edge(
            array_system=array_system,
            intrinsic=intrinsic,
            shape_0=base_shape,
            shape_level=store.shape,
            axis_specs=axis_specs,
            ctx=ctx,
            stated=stated.get(level),
        )

    # The lens selecting all of it, from the start: it is the handle an action is handed for
    # the dataset, and every scene and chart over the dataset draws through this one row.
    coordinate_system_logic.whole_lens(dataset)

    if derived_from:
        coordinate_system_logic.write_derivation_edges(
            info,
            name=dataset.name,
            own_system=intrinsic,
            derived_from=derived_from,
            ctx=ctx,
            origin=origin,
        )

    file_link_logic.write_file_links(
        info, container=dataset, source_files=source_files or [], ctx=ctx
    )

    # One derivation for all that is stated, not one per spoke (core.derived).
    with derived.deferred():
        recording_logic.record(dataset.organization, dataset, **recorded or {})
        for anchor in model.anchors or []:
            coordinate_anchor = _get_or_create_anchor(dataset, anchor.axis_anchors)
            _write_anchor_spokes(coordinate_anchor, anchor, axis_specs=axis_specs)

    # The dataset arrives with the lens that selects all of it. A lens is what a viewer opens
    # and what a processing step is handed, so "the whole array" has to be something that can
    # be named from the first moment -- not a row that appears as a side effect of staging the
    # first scene. It costs one row and no system: an unsliced lens lives in the grid above.

    if derived_from:
        # Its lenses were minted before the edges they inherit a default colour through.
        scene_logic.refresh_display_colors([dataset.pk])

    # The hub's rekuest hears of this dataset through its model signal (mikro_server/service.py),
    # after the commit — when the axes and levels written above exist too.
    return dataset


# ---------------------------------------------------------------------------
# Phasor metadata
#
# Both spokes describe a *phasor*: the DFT of a pixel's profile along one axis at
# one harmonic. Neither the axis nor the harmonic is an array coordinate, so the
# anchor's `coordinates` dict cannot pin them -- which is why both spokes carry
# them as columns, are ForeignKeys rather than the usual OneToOne, and are keyed
# on (anchor, axis, harmonic).
#
# They are attached post-ingest far more often than at ingest: a distribution
# means reading the cube, and a calibration means measuring a reference dye.
# Until now there was no way to attach any metadata to a dataset after ingest at
# all -- anchors were only ever created inside create_array_dataset.
# ---------------------------------------------------------------------------


def _assert_phasor_axis(
    axis_name: str, axis_specs: list[coords_logic.AxisSpec]
) -> None:
    """Check the axis a phasor was taken over is one a DFT means something over.

    The same rule the render node enforces (`core.mutations.layer.assert_phasor_axis`), applied
    at the metadata boundary too: a density stored against the `z` axis is not a phasor, and
    nothing downstream could tell it from one.
    """
    axis = next((spec for spec in axis_specs if spec.name == axis_name), None)
    if axis is None:
        raise ValueError(
            f"axis '{axis_name}' is not an axis of this dataset ({[spec.name for spec in axis_specs]})"
        )
    if not coords_logic.is_phasor_axis(axis.type):
        raise ValueError(
            f"axis '{axis_name}' is a {axis.type} axis, not a MICROTIME or SPECTRUM axis. A phasor is only defined over a continuously sampled axis -- an arrival-time histogram or a spectrum."
        )


def _write_phasor_histogram(
    anchor: "models.CoordinateAnchor",
    input: PhasorHistogramInputModel,
    axis_specs: list[coords_logic.AxisSpec],
) -> "models.PhasorHistogram":
    """Create or replace the phasor distribution at (anchor, axis, harmonic)."""
    _assert_phasor_axis(input.axis, axis_specs)

    bins = input.bins if input.bins is not None else 256
    if len(input.counts) != bins * bins:
        raise ValueError(
            f"counts has {len(input.counts)} entries but bins is {bins}, which needs {bins * bins}. It is the flattened bins x bins density grid, row-major with s outermost."
        )

    histogram, _ = models.PhasorHistogram.objects.update_or_create(
        anchor=anchor,
        axis=input.axis,
        harmonic=input.harmonic if input.harmonic is not None else 1,
        defaults={
            "bins": bins,
            "counts": input.counts,
            "g_min": input.g_min if input.g_min is not None else 0.0,
            "g_max": input.g_max if input.g_max is not None else 1.0,
            "s_min": input.s_min if input.s_min is not None else 0.0,
            "s_max": input.s_max if input.s_max is not None else 0.6,
            "total": input.total,
            "calibrated": input.calibrated if input.calibrated is not None else False,
            "profile": input.profile or [],
        },
    )
    return histogram


def _write_phasor_calibration(
    anchor: "models.CoordinateAnchor",
    input: PhasorCalibrationInputModel,
    axis_specs: list[coords_logic.AxisSpec],
) -> "models.PhasorCalibration":
    """Create or replace the instrument-response correction at (anchor, axis, harmonic)."""
    _assert_phasor_axis(input.axis, axis_specs)

    calibration, _ = models.PhasorCalibration.objects.update_or_create(
        anchor=anchor,
        axis=input.axis,
        harmonic=input.harmonic if input.harmonic is not None else 1,
        defaults={
            "phase_offset": input.phase_offset,
            "modulation_factor": input.modulation_factor,
            "reference": input.reference,
        },
    )
    return calibration


#: The spokes that describe an *array* and nothing else: a phasor is the DFT of a pixel's
#: profile along an array axis, and its writers need the dataset's axis specs. A table has
#: no pixels, so on a table anchor these are refused rather than stored meaninglessly.
_ARRAY_ONLY_SPOKES: tuple[str, ...] = (
    "phasor_histogram",
    "phasor_calibration",
    "meaning",
    "segmentation",
    "default_display",
)


#: Which anchor column each container kind is keyed on.
_CONTAINER_FIELDS: dict[type, str] = {
    models.ArrayDataset: "dataset",
    models.TableDataset: "table",
    models.SparseDataset: "sparse",
}


def _get_or_create_anchor(
    container: "models.ArrayDataset | models.TableDataset | models.SparseDataset",
    axis_anchors: list[AxisAnchorInputModel] | None,
) -> "models.CoordinateAnchor":
    """Get-or-create rather than create: two spokes at one coordinate are two spokes of *one* anchor.

    A phasor distribution and an intensity histogram at the same coordinate, or a microscope
    state stated at ingest and a channel label attached later, all hang off the same hub.
    Keyed on the container -- an array, table or sparse dataset -- and the coordinates; the
    namespaces cannot collide because an anchor has exactly one container.
    """
    coordinates = {
        axis_anchor.axis: axis_anchor.value for axis_anchor in axis_anchors or []
    }
    try:
        field = next(
            field
            for kind, field in _CONTAINER_FIELDS.items()
            if isinstance(container, kind)
        )
    except StopIteration:
        raise TypeError(
            f"A coordinate anchor pins into an array, table or sparse dataset, not a {type(container).__name__}."
        ) from None
    anchor, _ = models.CoordinateAnchor.objects.get_or_create(
        coordinates=coordinates, **{field: container}
    )
    return anchor


def assert_anchors_name_axes(
    anchors: list, axis_names: list[str], *, what: str = "dataset"
) -> None:
    """Refuse an anchor pinned along an axis the container does not have, or pinned twice.

    An anchor's ``coordinates`` are keyed by axis name and read back by name, so ``{"z": 3}``
    on a table whose coordinate columns are ``(x, y)`` is not an error anywhere downstream --
    it is a label that silently labels nothing. Two anchors with the same coordinates are
    refused for the same reason a spoke is one-to-one: the second would be a rival answer to
    the first.
    """
    seen: list[dict] = []
    for anchor in anchors:
        coordinates = {entry.axis: entry.value for entry in anchor.axis_anchors}
        if len(coordinates) != len(anchor.axis_anchors):
            raise ValueError(
                f"An anchor names an axis once, but {[entry.axis for entry in anchor.axis_anchors]} repeats one. One position per axis; a second position is a second anchor."
            )
        unknown = sorted(set(coordinates) - set(axis_names))
        if unknown:
            if not axis_names:
                raise ValueError(
                    f"This {what} has no coordinate columns, so its anchors can only be global ({{}}), but an anchor pins {unknown}."
                )
            raise ValueError(
                f"An anchor pins the axes its {what} has, but {unknown} {'is' if len(unknown) == 1 else 'are'} not among {axis_names}."
            )
        if coordinates in seen:
            raise ValueError(
                f"Two anchors are pinned to the same coordinates {coordinates or '{} (the whole ' + what + ')'}. One anchor per coordinate: put every spoke for it on the one anchor."
            )
        seen.append(coordinates)


def _write_anchor_spokes(
    anchor: "models.CoordinateAnchor",
    input: CoordinateAnchorInputModel,
    *,
    axis_specs: list | None = None,
    imported: bool = False,
) -> None:
    """Write every spoke the input states onto ``anchor``, replacing one already there.

    The one write path for anchor metadata, whether stated at ingest (``createArrayDataset``,
    ``createTableDataset``) or attached afterwards (``createCoordinateAnchor``). Each
    one-to-one spoke is ``update_or_create``: a later statement replaces the earlier one,
    which is what the phasor writers already do and what "attach after the fact" needs to be
    idempotent. ``axis_specs`` is only needed for the phasor spokes, which an array has and a
    table does not. ``imported``: another hub's anchor, so this request's app did not read
    its source.
    """
    if anchor.dataset_id is None:
        offending = [
            name for name in _ARRAY_ONLY_SPOKES if getattr(input, name) is not None
        ]
        if offending:
            raise ValueError(
                f"{', '.join(repr(name) for name in offending)} {'is an array-only spoke' if len(offending) == 1 else 'are array-only spokes'} and cannot be attached to a table or sparse anchor."
            )

    if input.microscope:
        # The typed model's dump IS the stored JSON, so the column never grows a shape the
        # types cannot express; the instrument is stored first, and the state checked on it.
        state = instrument_logic.resolve_state(anchor.organization, input.microscope)
        models.OptikitState.objects.update_or_create(
            anchor=anchor, defaults={"state": state.model_dump()}
        )

    if input.rig:
        rig = instrument_logic.resolve_device_state(
            anchor.organization, enums.InstrumentModality.RIG, input.rig, RigStateModel
        )
        models.RigState.objects.update_or_create(
            anchor=anchor, defaults={"state": rig.model_dump()}
        )

    if input.mr:
        # An encoding axis is read back by name; on an array it must be one of its axes.
        axis_names = [spec.name for spec in axis_specs or []]
        for role in ("phase_encoding", "slice_encoding"):
            encoding = getattr(input.mr, role)
            if axis_names and encoding is not None and encoding.axis not in axis_names:
                raise ValueError(
                    f"An MR {role.replace('_', ' ')} names an axis of its dataset, but {encoding.axis!r} is not among {axis_names}."
                )
        mr = instrument_logic.resolve_device_state(
            anchor.organization, enums.InstrumentModality.MR, input.mr, MrStateModel
        )
        models.MrState.objects.update_or_create(
            anchor=anchor, defaults={"state": mr.model_dump()}
        )

    if input.ct:
        ct = instrument_logic.resolve_device_state(
            anchor.organization, enums.InstrumentModality.CT, input.ct, CtStateModel
        )
        models.CtState.objects.update_or_create(
            anchor=anchor, defaults={"state": ct.model_dump()}
        )

    if input.em:
        em = instrument_logic.resolve_device_state(
            anchor.organization, enums.InstrumentModality.EM, input.em, EmStateModel
        )
        models.EmState.objects.update_or_create(
            anchor=anchor, defaults={"state": em.model_dump()}
        )

    if input.acquisition_metadata:
        app, release = (None, None) if imported else light_path_logic.caller()
        models.AcquisitionMetadata.objects.update_or_create(
            anchor=anchor,
            defaults={
                "metadata": _parse_json_object(
                    input.acquisition_metadata.metadata_string,
                    "anchor.acquisitionMetadata.metadataString",
                ),
                "format": input.acquisition_metadata.format,
                "app": app or None,
                "release": release,
            },
        )

    if input.ome_metadata:
        logger.debug(
            "Creating OME metadata for coordinate anchor with coordinates %s",
            anchor.coordinates,
        )
        models.OmeMetadata.objects.update_or_create(
            anchor=anchor,
            defaults={
                "metadata": _parse_json_object(
                    input.ome_metadata.metadata_string,
                    "anchor.omeMetadata.metadataString",
                )
            },
        )

    if input.value_histogram:
        models.ValueHistogram.objects.update_or_create(
            anchor=anchor,
            defaults={
                "histogram": input.value_histogram.histogram,
                "bins": input.value_histogram.bins,
                "min": input.value_histogram.min,
                "max": input.value_histogram.max,
                "p1": input.value_histogram.p1,
                "p99": input.value_histogram.p99,
            },
        )

    if input.label:
        models.ChannelLabel.objects.update_or_create(
            anchor=anchor, defaults={"label": input.label.label}
        )

    if input.meaning:
        models.ValueMeaning.objects.update_or_create(
            anchor=anchor,
            defaults={
                "quantity": input.meaning.quantity.value,
                "unit": input.meaning.unit,
            },
        )

    if input.segmentation:
        models.Segmentation.objects.update_or_create(
            anchor=anchor, defaults={"kind": input.segmentation.kind.value}
        )

    if input.default_display:
        if input.default_display.rgb is not None and anchor.coordinates:
            raise ValueError(
                f"An RGB display maps the channels of the whole dataset: put it on the dataset-wide anchor (no axis anchors), not on {anchor.coordinates}."
            )
        models.DefaultDisplay.objects.update_or_create(
            anchor=anchor, defaults=input.default_display.fields()
        )
        # A table's or a sparse dataset's anchor has no dataset, and no array lens to colour.
        if anchor.dataset_id is not None:
            scene_logic.refresh_display_colors([anchor.dataset_id])

    if input.acquisition_window:
        # Saving it derives the container's acquisition columns again (core/signals.py).
        window = input.acquisition_window
        models.AcquisitionWindow.objects.update_or_create(
            anchor=anchor,
            defaults={"start": window.start, "end": window.end or window.start},
        )

    if input.phasor_histogram:
        _write_phasor_histogram(anchor, input.phasor_histogram, axis_specs or [])

    if input.phasor_calibration:
        _write_phasor_calibration(anchor, input.phasor_calibration, axis_specs or [])

    if input.column_summaries:
        _write_column_summaries(anchor, input.column_summaries)


def _write_column_summaries(
    anchor: "models.CoordinateAnchor", summaries: list[ColumnSummaryInputModel]
) -> None:
    """Pin each column summary to ``anchor``, replacing one already pinned for that column."""
    if anchor.table_id is None:
        raise ValueError(
            "Column summaries summarise a table's columns, so they pin to a table's anchor; this anchor is an array's or a sparse dataset's."
        )
    columns = {
        column.name: column
        for column in models.Column.objects.filter(table_id=anchor.table_id)
    }
    named = [summary.column for summary in summaries]
    if len(set(named)) != len(named):
        raise ValueError(
            f"A column is summarised once per anchor, but {named} repeats one."
        )
    unknown = sorted(set(named) - set(columns))
    if unknown:
        raise ValueError(
            f"{unknown} {'is' if len(unknown) == 1 else 'are'} not a column of this table; its columns are {sorted(columns)}."
        )
    for summary in summaries:
        models.ColumnSummary.objects.update_or_create(
            anchor=anchor,
            column=columns[summary.column],
            defaults={
                "histogram": summary.histogram,
                "bins": summary.bins,
                "distinct_values": summary.distinct_values,
                "distinct_count": summary.distinct_count,
            },
        )


class CreatePhasorHistogramInputModel(PhasorHistogramInputModel):
    dataset: str = Field(
        description="The ID of the dataset the phasor was computed from"
    )
    axis_anchors: list[AxisAnchorInputModel] | None = Field(
        None, description="The coordinates the distribution is pinned to"
    )


@kante.pydantic_input(
    CreatePhasorHistogramInputModel,
    description="Attach a phasor distribution to a dataset: the 2D (g, s) density of a phasor taken over one axis at one harmonic. Computed after ingest by a task that reads the cube; recomputing at the same harmonic replaces it, while a second harmonic lands beside the first",
)
class CreatePhasorHistogramInput:
    dataset: strawberry.ID = strawberry.field(
        description="The ID of the dataset the phasor was computed from"
    )
    axis: str = strawberry.field(
        description="The axis the phasor was taken over, e.g. 'tau'. Must be a MICROTIME or SPECTRUM axis of the dataset"
    )
    counts: list[float] = strawberry.field(
        description="The flattened bins x bins (g, s) density, row-major with s outermost"
    )
    axis_anchors: list[AxisAnchorInput] | None = strawberry.field(
        default=None,
        description="The coordinates the distribution is pinned to, e.g. [{'axis': 'c', 'value': 0}] for one detection channel. Omit for a distribution global over the dataset",
    )
    harmonic: int | None = strawberry.field(
        default=None, description="The harmonic the phasor was taken at (default 1)"
    )
    bins: int | None = strawberry.field(
        default=None,
        description="The resolution of the square density grid (default 256)",
    )
    g_min: float | None = strawberry.field(
        default=None, description="The lower g bound of the grid (default 0)"
    )
    g_max: float | None = strawberry.field(
        default=None, description="The upper g bound of the grid (default 1)"
    )
    s_min: float | None = strawberry.field(
        default=None, description="The lower s bound of the grid (default 0)"
    )
    s_max: float | None = strawberry.field(
        default=None, description="The upper s bound of the grid (default 0.6)"
    )
    total: int | None = strawberry.field(
        default=None,
        description="The number of pixels that contributed, so counts can be normalized",
    )
    calibrated: bool | None = strawberry.field(
        default=None,
        description="Whether the g/s were reference-corrected when computed (default false)",
    )
    profile: list[float] | None = strawberry.field(
        default=None,
        description="The summed profile along the phasor axis: a decay for a MICROTIME axis, a spectrum for a SPECTRUM one",
    )


def create_phasor_histogram(
    info: Info, input: CreatePhasorHistogramInput
) -> types.PhasorHistogram:
    """Attach a phasor distribution to a dataset."""
    model = input.to_pydantic()

    dataset = get_for_org(models.ArrayDataset, info, id=model.dataset)
    anchor = _get_or_create_anchor(dataset, model.axis_anchors)
    return _write_phasor_histogram(anchor, model, dataset.axis_specs)


class CreatePhasorCalibrationInputModel(PhasorCalibrationInputModel):
    dataset: str = Field(description="The ID of the dataset the correction applies to")
    axis_anchors: list[AxisAnchorInputModel] | None = Field(
        None, description="The coordinates the correction is pinned to"
    )


@kante.pydantic_input(
    CreatePhasorCalibrationInputModel,
    description="Attach an instrument-response correction to a dataset, taking a raw phasor to a calibrated one. Measured once per detector from a reference acquisition. Its absence is legitimate: an uncalibrated phasor still renders, its hue is just not traceable to an absolute lifetime",
)
class CreatePhasorCalibrationInput:
    dataset: strawberry.ID = strawberry.field(
        description="The ID of the dataset the correction applies to"
    )
    axis: str = strawberry.field(
        description="The axis the correction applies to, e.g. 'tau'. Must be a MICROTIME or SPECTRUM axis of the dataset"
    )
    axis_anchors: list[AxisAnchorInput] | None = strawberry.field(
        default=None,
        description="The coordinates the correction is pinned to, e.g. [{'axis': 'c', 'value': 0}] -- the IRF differs per detector. Omit for a correction global over the dataset",
    )
    harmonic: int | None = strawberry.field(
        default=None, description="The harmonic the correction applies at (default 1)"
    )
    phase_offset: float | None = strawberry.field(
        default=None,
        description="The phase correction in radians, added to each pixel's phase",
    )
    modulation_factor: float | None = strawberry.field(
        default=None,
        description="The modulation correction, multiplied into each pixel's modulus",
    )
    reference: str | None = strawberry.field(
        default=None,
        description="What the correction was measured against, e.g. 'Rhodamine 6G, 4.1 ns'",
    )


def create_phasor_calibration(
    info: Info, input: CreatePhasorCalibrationInput
) -> types.PhasorCalibration:
    """Attach an instrument-response correction to a dataset."""
    model = input.to_pydantic()

    dataset = get_for_org(models.ArrayDataset, info, id=model.dataset)
    anchor = _get_or_create_anchor(dataset, model.axis_anchors)
    return _write_phasor_calibration(anchor, model, dataset.axis_specs)


class UpdateArrayDatasetInputModel(BaseModel):
    id: str
    name: str | None = None
    description: str | None = None
    source_compression: enums.SourceCompression | None = None


@kante.pydantic_input(
    UpdateArrayDatasetInputModel,
    description="Input for renaming or redescribing a dataset, or saying what compression had done to its values. These fields are the whole of what is editable: the arrays, the axes and the coordinate systems built from them are fixed at creation, and a recomputation is a new dataset",
)
class UpdateArrayDatasetInput:
    """Input for updating a dataset."""

    id: strawberry.ID = strawberry.field(description="The ID of the dataset to update")
    name: str | None = strawberry.field(default=None, description="A new name")
    description: str | None = strawberry.field(
        default=None, description="A new description"
    )
    source_compression: enums.SourceCompression | None = strawberry.field(
        default=None,
        description="What compression had done to its values before they came here. Refused on data computed from other data: say it on its source",
    )


@transaction.atomic
def update_array_dataset(
    info: Info, input: UpdateArrayDatasetInput
) -> types.ArrayDataset:
    """Rename a dataset, redescribe it, or say what compression had done to its values. That is the whole of what is editable.

    Deliberately not here: the arrays, the axes, and the coordinate systems derived from them.
    The dataset's geometry is not a set of columns to be corrected -- its dimensions live on
    its INTRINSIC system's axes, and ``Axis.order`` is written by enumeration with the rest of
    the graph measured against it, so an axis edit is a *different space*, not a repair of this
    one. ``updateCoordinateSystem`` refuses a dataset's own system for that reason; it serves
    anchors alone. A recomputation is a new dataset.

    They are audited: ``ArrayDataset.provenance`` records a history row per save, attributed
    to the client, user and task the change happened under, and ``ArrayDataset.provenanceEntries``
    reads them back. That is the whole point of routing a rename through a mutation rather than
    leaving the column writable by whatever happens to hold the row.
    """
    model = input.to_pydantic()
    dataset = get_for_org(models.ArrayDataset, info, id=model.id)
    if model.name is not None:
        dataset.name = model.name
    if model.description is not None:
        dataset.description = model.description
    if model.source_compression is not None:
        if dataset.key not in (derivation_key.ROOT, derivation_key.PENDING):
            raise ValueError(
                f"'{dataset.name}' was computed from other data: say what compression did on what it was computed from"
            )
        dataset.source_compression = enums.SourceCompressionChoices(
            model.source_compression.value
        )
    dataset.save()
    if model.source_compression is not None:
        descriptors_logic.restore_source_compression(dataset)
    return dataset


class SetDefaultSceneInputModel(BaseModel):
    """A dataset and the scene it nominates, or null to clear."""

    dataset: str = Field(description="The dataset to nominate a scene for")
    scene: str | None = Field(
        default=None,
        description="The scene to nominate, or null to clear the nomination",
    )


@kante.pydantic_input(
    SetDefaultSceneInputModel,
    description="Nominate the scene to open for a dataset, and take its thumbnail from: the same write as `setLensDefaultScene` on the dataset's whole lens",
)
class SetDefaultSceneInput:
    """Input for nominating a dataset's default scene."""

    dataset: strawberry.ID = strawberry.field(
        description="The dataset to nominate a scene for"
    )
    scene: strawberry.ID | None = strawberry.field(
        default=None,
        description="The scene to nominate. Null clears the nomination, and the dataset then reports no `latestSnapshot`",
    )


def nominate_default_scene(
    info: Info, dataset: "models.ArrayDataset", scene: "models.Scene | None"
) -> "models.ArrayDataset":
    """Write one dataset's nomination -- which its whole lens holds -- having checked the caller may.

    **Guarded on the dataset, not the scene**: the dataset's cards are what this changes. Without the check any member of the organization could repoint any
    dataset's thumbnail.

    Org scoping is the caller's job (both ids arrive through `get_for_org`); this is the
    ownership half, which scoping does not cover.
    """
    assert_can_delete(info, dataset, self_owner)
    whole = coordinate_system_logic.whole_lens(dataset)
    whole.default_scene = scene
    whole.save(update_fields=["default_scene"])
    return dataset


def set_default_scene(info: Info, input: SetDefaultSceneInput) -> types.ArrayDataset:
    """Nominate the scene to open for a dataset, or clear the nomination.

    No check that the scene actually shows the dataset. Two dataset-to-scene relations already
    exist and disagree -- layer-based (`ArrayDataset.scenes`) and the anchor-based rule this field
    replaced -- so validating against either would silently pick one as authoritative and make
    the nomination a claim about placement, which is exactly what it must not be.
    """
    model = input.to_pydantic()
    dataset = get_for_org(models.ArrayDataset, info, id=model.dataset)
    scene = get_for_org(models.Scene, info, id=model.scene) if model.scene else None
    return nominate_default_scene(info, dataset, scene)


class StateRecordingInputModel(RecordedInputModel):
    dataset: str


@prose_errors
@kante.pydantic_input(
    StateRecordingInputModel,
    description="Input for saying, or correcting, how a dataset was recorded. What is given replaces what was said before, whole; what is left out stays",
)
class StateRecordingInput:
    dataset: strawberry.ID = strawberry.field(description="The array dataset's id")
    recorded_with: RecordedWithInput | None = strawberry.field(
        default=None,
        description="What it was recorded with: every part, and how they were connected, once for the whole dataset. The `recording` said before must still fit it",
    )
    recording: RecordingBlockInput | None = strawberry.field(
        default=None,
        description="How it was recorded: what was held, repeated and read, as a tree of blocks. Its settings are those of the parts of `recordedWith`, each a value over the axes. Leave out what nobody knows; it is not taken to have been off",
    )
    started_at: datetime.datetime | None = strawberry.field(
        default=None,
        description="When the recording began, with a time zone. Every time in `recording` counts from here",
    )
    ended_at: datetime.datetime | None = strawberry.field(
        default=None,
        description="When it was over. Left out: when the last read of the `recording` ended, if it says",
    )
    stated: list[ClaimInput] | None = strawberry.field(
        default=None,
        description="What the machine states about its own doing that is no part's setting: a dose, the angle its light met the sample at, a reconstruction kernel",
    )


@transaction.atomic
def state_recording(info: Info, input: StateRecordingInput) -> types.ArrayDataset:
    """Say how a dataset was recorded, after it was made."""
    model = input.to_pydantic()
    dataset = get_for_org(models.ArrayDataset, info, id=model.dataset)
    recording_logic.record(dataset.organization, dataset, **model.said())
    return dataset  # pyright: ignore[reportReturnType]


class DeleteArrayDatasetInputModel(BaseModel):
    id: str = Field(description="The ID of the array dataset to delete")
    cascade: bool = Field(default=False, description=deletion_logic.CASCADE_DESCRIPTION)


@kante.pydantic_input(
    DeleteArrayDatasetInputModel,
    description="Input for deleting an array dataset by ID",
)
class DeleteArrayDatasetInput:
    """Input for deleting an array dataset by ID"""

    id: strawberry.ID = strawberry.field(
        description="The ID of the array dataset to delete"
    )
    cascade: bool = strawberry.field(
        default=False, description=deletion_logic.CASCADE_DESCRIPTION
    )


delete_array_dataset = make_delete(
    models.ArrayDataset,
    DeleteArrayDatasetInput,
    owner=self_owner,
    lineage_kind="dataset",
)
