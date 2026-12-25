"""Django models for the core app, split by domain.

Every public name is re-exported here so that ``from core import models``
and ``from core.models import X`` keep working everywhere (including
migrations, which reference e.g. ``core.models.create_default_color``).
"""

# Re-exported store models: the old monolithic ``core/models.py`` imported
# these at module level, and code such as ``core/filters.py`` and the
# mutations access them as ``models.ZarrStore`` etc.
#
# Dependency rule between the apps: core may depend on datalayer models (they
# are FK targets of Image/File/Table and re-exported here for convenience),
# but datalayer must never import core — it is the storage backend, agnostic
# of the domain on top of it. All
# runtime storage I/O goes through ``datalayer.datalayer.get_current_datalayer()``,
# never through boto3/zarr directly.
from arkitekt_datalayer.models import (
    BigFileStore,
    FabriksStore,
    KonnektionStore,
    MediaStore,
    ParquetStore,
    SparseStore,
    ZarrStore,
)

from .annotation import (
    Annotation,
    AnnotationCollection,
    AnnotationSource,
)
from .array_dataset import (
    AcquisitionMetadata,
    AcquisitionWindow,
    Animation,
    AnimationWaypoint,
    AnnotationLens,
    ArrayDataset,
    ArrayLens,
    ChannelLabel,
    CoordinateAnchor,
    CtState,
    DataArray,
    DefaultDisplay,
    DerivationConflict,
    EmState,
    FixtureLens,
    Instrument,
    Layer,
    Lens,
    LensCut,
    MeshLens,
    MrState,
    NetworkLens,
    OmeMetadata,
    OptikitState,
    Part,
    PhasorCalibration,
    PhasorHistogram,
    PositionLabel,
    RecordedValue,
    Recording,
    RecordingLookup,
    RigState,
    Scene,
    SceneSnapshot,
    Segmentation,
    Setup,
    SetupBlock,
    SetupFrame,
    SetupHours,
    SetupPart,
    SparseLens,
    TableLens,
    ValueHistogram,
    ValueMeaning,
    anchors_in_windows,
)
from .coords import (
    Axis,
    CoordinateSystem,
    DerivationShape,
    Fixture,
    MeshCollection,
    NetworkCollection,
    Transformation,
    TransformationField,
)
from .folder import (
    File,
    FileLink,
    FileMetadata,
    Folder,
    FolderManager,
)
from .meta import (
    MetaSchema,
    UnstructuredMeta,
)
from .scalar_dataset import ScalarDataset
from .sparse_dataset import (
    SparseArray,
    SparseAxisReference,
    SparseDataset,
)
from .table_dataset import (
    Column,
    ColumnSummary,
    TableDataset,
)
from .vouch import Attestation, LineageExport, LineageImport, TrustedHub

__all__ = [
    "ColumnSummary",
    "anchors_in_windows",
    # datalayer stores (re-exported for backwards compatibility)
    "ZarrStore",
    "BigFileStore",
    "ParquetStore",
    "FabriksStore",
    "KonnektionStore",
    "MediaStore",
    # folder
    "FolderManager",
    "Folder",
    "File",
    "FileLink",
    "FileMetadata",
    # meta
    "MetaSchema",
    "UnstructuredMeta",
    # coords (the RFC-5 coordinate system graph)
    "CoordinateSystem",
    "Axis",
    "Transformation",
    "DerivationShape",
    "TransformationField",
    "MeshCollection",
    "Fixture",
    "NetworkCollection",
    # table dataset
    "TableDataset",
    "Column",
    # scalar dataset
    "ScalarDataset",
    # sparse dataset
    "SparseDataset",
    "SparseArray",
    "SparseAxisReference",
    "SparseStore",
    # annotations
    "AnnotationCollection",
    "Annotation",
    "AnnotationSource",
    # array_dataset
    "ArrayDataset",
    "DataArray",
    "CoordinateAnchor",
    "OptikitState",
    "RigState",
    "MrState",
    "CtState",
    "EmState",
    "AcquisitionMetadata",
    "OmeMetadata",
    "ValueHistogram",
    "ChannelLabel",
    "Segmentation",
    "ValueMeaning",
    "DefaultDisplay",
    "PositionLabel",
    "AcquisitionWindow",
    "DerivationConflict",
    "Attestation",
    "LineageExport",
    "LineageImport",
    "TrustedHub",
    "Instrument",
    "Part",
    "Setup",
    "SetupPart",
    "SetupBlock",
    "SetupFrame",
    "SetupHours",
    "PhasorHistogram",
    "PhasorCalibration",
    "Lens",
    "ArrayLens",
    "LensCut",
    "TableLens",
    "SparseLens",
    "MeshLens",
    "FixtureLens",
    "NetworkLens",
    "AnnotationLens",
    "Scene",
    "SceneSnapshot",
    "Animation",
    "AnimationWaypoint",
    "Layer",
]

# The one registry of lens kinds: which lens model selects over which container, written here
# because this is the first place every container model exists. Everything that enumerates the
# kinds derives from it -- the coordinate graph's lens containers, the merge job's rounds, the
# subscriptions' and filters' kind lookups -- so a seventh kind is one line here, plus its model.
Lens.KIND_BY_CONTAINER.update(
    {
        ArrayDataset: ArrayLens,
        TableDataset: TableLens,
        SparseDataset: SparseLens,
        MeshCollection: MeshLens,
        Fixture: FixtureLens,
        NetworkCollection: NetworkLens,
        AnnotationCollection: AnnotationLens,
    }
)
