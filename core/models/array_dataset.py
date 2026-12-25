from collections.abc import Iterable
from enum import Enum
from typing import TYPE_CHECKING, Any

from arkitekt_datalayer.models import MediaStore, ZarrStore
from arkitekt_service.comments.fields import Comments
from arkitekt_service.service.described import Described
from authentikate.models import Organization
from django.contrib.auth import get_user_model
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.models import Q
from django.db.models.fields.json import KeyTransform
from django.db.models.fields.related_descriptors import ForwardManyToOneDescriptor
from django.db.models.query import ModelIterable
from django_choices_field import TextChoicesField
from koherent.fields import ProvenanceField

from core import base_models, enums
from core.derived import DerivedDateTimeField
from core.logic import acquisition
from core.logic import coords as coords_logic
from core.made import Keyed, Made, MadeWith
from core.models.coords import (  # noqa: F401  (re-exported via core.models)
    CoordinateSystem,
    Fixture,
    MeshCollection,
    NetworkCollection,
    Transformation,
)
from embeddings.models import EmbeddedDescriptionMixin

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager

    from core.models.coords import Transformation
    from core.models.sparse_dataset import SparseDataset
    from core.models.table_dataset import TableDataset


class ArrayDataset(EmbeddedDescriptionMixin, Described, MadeWith, Keyed):
    """A multi-dimensional array of data, with one or more pyramid levels attached as DataArrays.

    The dataset's dimensions and their types live on the axes of its INTRINSIC
    :class:`~core.models.CoordinateSystem` -- its level-0 pixel grid -- and its
    shape is the shape of its level-0 array. Physical units live on its
    physical spaces (unit-carrying systems), never here. Almost none of it is duplicated on
    columns: the properties below derive it, so there is no second copy that can
    disagree. That includes ``multiscale``, which is simply "more than one level".

    The one materialized exception is ``stored_spec`` (read back through the ``spec``
    property): the list of :class:`~core.enums.ArrayDatasetSpec` the axes satisfy, written
    once at creation. It is safe to store precisely because the axes are immutable (see
    below) -- a value computed from immutable inputs at write time cannot disagree with
    its source, the same reason ``DataArray`` stores its absolute scale on the edge at
    write time rather than re-deriving it. The single source of truth stays
    :func:`core.logic.coords.specs_for_axes`; the column is materialized *from* it by the
    axis writer, never re-derived on read.

    **Only ``name``, ``description`` and ``source_compression`` (what is *said* about it) are
    editable**, through ``updateArrayDataset``. Everything
    that says where the data *is* -- the arrays, the axes, the systems built from them -- is
    written at creation and never after: ``Axis.order`` is written by enumeration and the rest
    of the graph is measured against it, so an axis edit is a different space rather than a
    correction, and ``updateCoordinateSystem`` refuses a dataset's own system for that reason
    (it serves shared spaces alone). A recomputation is a new dataset.

    The editable fields are audited. ``provenance`` records a history row per save, attributed
    to the client, user and task the change happened under, and reads back as
    ``provenanceEntries``. So little about a dataset can change that it is worth knowing who
    changed it.

    The derived columns (``acquisition_start``, ``acquisition_end``) are the other exception:
    no client writes them, :func:`core.derived.rederive` does, whenever the anchor spokes they
    are derived from change. They cache what the anchors say for lists and filters and are kept
    out of the history, which records edits.
    """

    id: int

    name = models.CharField(max_length=1000, help_text="The name of the data source")
    description = models.CharField(
        max_length=1000, help_text="The description of the data source", null=True
    )

    # Residence, not ownership (RFC-9). The dataset lives in a space; the space does not
    # belong to the dataset. A plain FK rather than a one-to-one because several datasets
    # genuinely may share one frame -- a hundred tiles acquired on one stage -- while two
    # unrelated acquisitions get their own because the writer creates one each.
    coordinate_system = models.ForeignKey(
        CoordinateSystem,
        on_delete=models.PROTECT,
        # Nullable in the database only because the `historical*` twin carries rows written
        # before this column existed, and a history row must be allowed to say "not
        # recorded". Every write path sets it, so a live row never has none.
        null=True,
        blank=True,
        related_name="datasets",
        help_text="The coordinate system this dataset's pixels are expressed in: its level-0 grid. PROTECT, because a space cannot be deleted while data lives in it",
    )
    coordinate_system_id: int | None
    #: The derivation edges a list resolver fetched for many datasets at once
    #: (``graph.prefetch_derivation_edges``); None when nobody batched them.
    _derivation_edges: "list[Transformation] | None" = None

    # The scene to open for this dataset is a nomination its *whole lens* holds (`Lens.default_scene`):
    # one owner for one fact, whichever door it was written through. `nominated_scene_id` reads it.

    # Filing, not placement. A folder says where a user keeps this dataset; it says nothing
    # about what space the data is in -- that is the coordinate graph's job, and the two must
    # never be read as one. Nullable because a dataset can exist unfiled, and because every
    # row predating this column has no answer; the create mutation files new ones in the
    # user's default folder, exactly as `create_image_from_array` has always done for images.
    folder = models.ForeignKey(
        "Folder",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="array_datasets",
        help_text="The folder this dataset is filed in. Organisational only -- it says nothing about where the data sits in space",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="The time the data source was created"
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="The user that created the data source",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization the data source belongs to",
    )
    organization_id: int
    created_through = models.ForeignKey(
        "koherent.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_%(class)ss",
        help_text="The task this object was created through, if any",
    )
    created_through_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_%(class)ss",
        help_text="The assigner of the creating task, denormalized for fast filtering",
    )
    # The embedding column is storage, not an edit: keep it out of the history rows.
    provenance = ProvenanceField(
        excluded_fields=["embedding", "acquisition_start", "acquisition_end"]
    )

    # What the anchors say about all of it, cached for lists and filters (core.derived).
    acquisition_start = DerivedDateTimeField(deriver=acquisition.start, db_index=True)
    acquisition_end = DerivedDateTimeField(deriver=acquisition.end, db_index=True)

    stored_spec = models.JSONField(
        default=list,
        help_text=(
            "What this dataset structurally is: the raw ArrayDatasetSpec values (one spatial member plus a "
            "modifier per non-spatial axis type, and TRACE for a curve) that its intrinsic axes satisfy at its level-0 shape -- an axis "
            "counts only when it has more than one position -- materialized at creation by the axis writer "
            "from core.logic.coords.specs_for_axes. Immutable because the axes and the shape are, so it "
            "cannot disagree with them. Read it back as enum members through the `spec` property. Empty "
            "while the intrinsic system does not exist yet."
        ),
    )

    source_compression = TextChoicesField(
        choices_enum=enums.SourceCompressionChoices,  # pyright: ignore[reportCallIssue]
        null=True,
        blank=True,
        help_text="What compression had done to its values before it came here. Null means nobody said. A root's: data computed here is what its sources are",
    )

    comments = Comments()

    class Meta(
        EmbeddedDescriptionMixin.Meta, Described.Meta, MadeWith.Meta, Keyed.Meta
    ):
        indexes = [
            GinIndex(fields=["stored_spec"], name="array_dataset_spec_gin"),
            GinIndex(
                fields=["stored_descriptors"],
                name="array_dataset_descriptors_gin",
                opclasses=["jsonb_path_ops"],
            ),
            # Newest first per organization: the `roots` walk reads it in order and stops early.
            models.Index(
                fields=["organization", "-created_at"],
                name="array_dataset_org_newest_idx",
            ),
        ]

    @property
    def intrinsic_coordinate_system(self) -> CoordinateSystem:
        """The space this dataset's pixels live in. An alias for `coordinate_system`.

        Kept because a great deal of the graph layer says "intrinsic" to mean "the grid the
        geometry is measured against", and that is still what this is -- it is simply no
        longer a *kind* of system, just the one this dataset lives in.
        """
        return self.coordinate_system

    @property
    def multiscale(self) -> bool:
        """Whether this dataset carries a resolution pyramid. Derived: more than one level.

        ``len(.all())`` rather than ``count()``, so a page that prefetched the arrays pays no
        query per dataset here (a pyramid holds a handful of levels).
        """
        return len(self.data_arrays.all()) > 1

    @property
    def axes(self) -> list:
        """The dataset's axes, in array order."""
        system = self.intrinsic_coordinate_system
        return list(system.axes.all()) if system else []

    @property
    def axis_specs(self) -> list[coords_logic.AxisSpec]:
        """The dataset's axes, coerced for :mod:`core.logic.coords`."""
        return [
            coords_logic.AxisSpec(name=axis.name, type=axis.type) for axis in self.axes
        ]

    @property
    def axis_names(self) -> list:
        """The dataset's axis names, in array order. Derived from the intrinsic axes."""
        return [axis.name for axis in self.axes]

    @property
    def extent(self) -> dict[str, range]:
        """The positions along every axis."""
        return {
            name: range(size)
            for name, size in zip(self.axis_names, self.shape_list, strict=True)
        }

    @property
    def nominated_scene_id(self) -> int | None:
        """The scene this dataset nominates to open: the nomination its whole lens holds. One query; the GraphQL type prefetches it."""
        return (
            ArrayLens.objects.filter(dataset_id=self.pk, slices=[])
            .values_list("default_scene_id", flat=True)
            .first()
        )

    @property
    def spec(self) -> list:
        """Every spec this dataset's axes satisfy: what it structurally is.

        Read from ``stored_spec``, materialized at creation from the intrinsic
        axes -- not re-derived on read. The axes are immutable, so the column
        cannot disagree with them; this is the same write-time materialization as
        ``DataArray``'s absolute scale.

        Empty -- not SCALAR -- when the intrinsic system did not exist at creation:
        a dataset whose axes are unknown has no spatial extent to report, and
        claiming SCALAR would say it has none. A genuine no-SPACE-axis dataset
        stores ``['SCALAR', ...]``, so the two stay distinguishable.

        A stored value this build has no member for is left out rather than raised on:
        the enum grows, and a rolled-back release is started on rows a newer one wrote.
        """
        known = {member.value for member in enums.ArrayDatasetSpec}
        return [
            enums.ArrayDatasetSpec(value)
            for value in self.stored_spec
            if value in known
        ]

    @property
    def shape_list(self) -> list:
        """The dataset's shape: that of its level-0 array.

        Read off ``data_arrays.all()`` rather than an ordered ``first()``, so that a caller
        that prefetched the arrays (a page of layers reading every lens' shape) pays no query
        here; the lowest level is picked in Python either way.
        """
        arrays = [
            array for array in self.data_arrays.all() if isinstance(array.shape, list)
        ]
        if not arrays:
            return []
        return min(arrays, key=lambda array: array.level).shape

    def phasor_histogram_at(self, axis: str, harmonic: int) -> "PhasorHistogram | None":
        """The persisted phasor distribution over an axis at a harmonic, across all this dataset's anchors."""
        return PhasorHistogram.objects.filter(
            anchor__dataset=self, axis=axis, harmonic=harmonic
        ).first()

    def phasor_calibrations_at(
        self, axis: str, harmonic: int
    ) -> "PhasorCalibration | None":
        """The instrument-response correction for an axis at a harmonic, across all this dataset's anchors."""
        return PhasorCalibration.objects.filter(
            anchor__dataset=self, axis=axis, harmonic=harmonic
        ).first()


class DataArray(models.Model):
    """One level of a dataset's resolution pyramid: a zarr-backed array.

    A downsampled level's voxel-index space is an ARRAY
    :class:`~core.models.CoordinateSystem`, and the map from that space into the
    dataset's intrinsic space is a stored :class:`~core.models.Transformation`.
    Every level maps into the *same* intrinsic system -- a star, not a chain -- so
    no level's placement depends on another's. Level 0 owns no system and no edge:
    the INTRINSIC system *is* the level-0 pixel grid, by definition, and a second
    node for the same space joined by an all-ones SCALE edge would record nothing
    (see :attr:`space`).

    The old ``scale_factors`` column is gone. It stored *nominal* factors
    (1, 2, 4, 8, ...) with nothing to check them against. The absolute scale and
    offset are now fixed at write time and stored on the edge: stated by the writer
    and checked against the shapes (:func:`core.logic.coords.stated_level_transform`),
    or, from a writer that states nothing, read off the shapes as a resize
    (:func:`core.logic.coords.pyramid_transform`) -- which is all the shapes can say,
    since 36 -> 4 is a factor of 9 resized and of 8 as trimmed halvings.
    """

    store = models.ForeignKey(
        ZarrStore,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="The store of the data array",
    )
    shape = models.JSONField(help_text="The shape of the data array")
    chunk_shape = models.JSONField(help_text="The chunk shape of the data array")

    dataset = models.ForeignKey(
        ArrayDataset, on_delete=models.CASCADE, related_name="data_arrays"
    )
    level = models.IntegerField(
        help_text="The level of the data array in the resolution pyramid, 0 being the highest resolution"
    )

    # A fact of the level, not of the dataset -- the same reason `shape` lives here: a
    # pyramid may well have been built one level at a time by different code. Null on level
    # 0, which was not downsampled from anything, and null on a level whose writer did not
    # say. Stated rather than derived: two arrays are all that survives a downsample, and
    # nothing in the numbers says whether they were averaged or picked.
    scale_method = TextChoicesField(
        choices_enum=enums.ScaleMethodChoices,
        null=True,
        blank=True,
        help_text="How this level's voxels were computed from the level above it. Null for level 0, and for a level whose writer did not say. Over a dataset whose values are object ids only NEAREST and MODE are accepted -- everything else returns numbers that were not in the input, and an invented id is an object that does not exist",
    )

    # Always set, including for level 0 -- which is where this shape pays off. Level 0 used
    # to own *no* system, with a null and a "means the dataset's own grid" convention to
    # explain it; under residence it simply lives in that grid, pointing at the same node the
    # dataset does. The special case is gone rather than ported.
    coordinate_system = models.ForeignKey(
        CoordinateSystem,
        on_delete=models.PROTECT,
        # Nullable in the database only because the `historical*` twin carries rows written
        # before this column existed, and a history row must be allowed to say "not
        # recorded". Every write path sets it, so a live row never has none.
        null=True,
        blank=True,
        related_name="data_arrays",
        help_text="The coordinate system this level's voxels are expressed in. Level 0 shares its dataset's; every downsampled level has its own, with a stored edge relating the two",
    )

    class Meta:
        """Meta options for the data array."""

        # Everything -- the dataset's shape, the lens edges, the pyramid
        # derivation -- keys off "the level-0 array". Two arrays claiming the
        # same level would make all of it silently ambiguous.
        constraints = [
            models.UniqueConstraint(
                fields=["dataset", "level"], name="one_data_array_per_level"
            ),
        ]

    @property
    def space(self) -> CoordinateSystem | None:
        """The coordinate system this level's voxels live in.

        Level 0 owns no system: the dataset's INTRINSIC system *is* the level-0 pixel
        grid, by definition, so this resolves to it. Higher levels own an ARRAY system
        and a stored edge into intrinsic.
        """
        return getattr(self, "coordinate_system", None) or (
            self.dataset.intrinsic_coordinate_system if self.level == 0 else None
        )

    @property
    def to_parent(self) -> Transformation | None:
        """The stored edge from this level's voxel space into the dataset's intrinsic space.

        None for level 0: its space IS the intrinsic space, and an identity edge between one
        space and itself would be a stored fact carrying no information.

        **Both endpoints, and top-level only.** Filtering on ``input`` alone used to be enough,
        back when a level-0 array owned no system: the only edge out of a level's own space was
        its own. Under residence (level 0 shares the dataset's grid) every physical-space edge
        and every registration also leaves that space, so an input-only filter returned whichever
        of them sorted first under ``Meta.ordering`` -- a registration into a world, presented as
        the pyramid edge, exactly where this docstring promises ``None``. Naming the output pins
        it to the one edge `core.logic.graph.create_level_edge` wrote.
        """
        system = getattr(self, "coordinate_system", None)
        intrinsic = self.dataset.intrinsic_coordinate_system
        if system is None or intrinsic is None or system.pk == intrinsic.pk:
            return None
        return Transformation.objects.filter(input=system, output=intrinsic).first()


# ==========================================
# 2. THE HUB & SPOKES (Metadata)
# ==========================================


class CoordinateAnchor(Described):
    """The Axis-Agnostic Hub: what the values at some coordinates are.

    How they came to be is the :class:`Recording`'s to say; the states of a microscope or a
    scanner that hang off an anchor are from before there was one.

    An anchor belongs to exactly one container: an :class:`ArrayDataset`, whose coordinates
    are level-0 pixel indices keyed by axis name; a :class:`TableDataset`, whose
    coordinates are values of its coordinate columns keyed by column name; or a
    :class:`SparseDataset`, whose coordinates are positions along its enumerated axes. Either
    way an omitted axis means "global along it", and the spokes hanging off the anchor are the
    same models -- a measurement table taken on a microscope carries the same acquisition
    facts as the image it was segmented out of.

    ``organization`` is denormalised on purpose. Tenant scoping (:mod:`core.scoping`) walks
    only non-nullable foreign keys to find the organization, and with two nullable
    containers there is no required path to walk. The same shape as :class:`FileLink`.
    """

    id = models.BigAutoField(primary_key=True)
    dataset = models.ForeignKey(
        ArrayDataset,
        related_name="anchors",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="The array dataset this anchor pins into. Null otherwise",
    )
    dataset_id: int | None
    table = models.ForeignKey(
        "TableDataset",
        related_name="anchors",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="The table dataset this anchor pins into. Null otherwise",
    )
    table_id: int | None
    sparse = models.ForeignKey(
        "SparseDataset",
        related_name="anchors",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="The sparse dataset this anchor pins into. Null otherwise",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="coordinate_anchors",
        help_text="The organization of the anchor's container, denormalised so tenant scoping has a required path to walk",
    )
    coordinates = models.JSONField(
        default=dict,
        help_text=(
            "The coordinates this anchor is pinned to, keyed by axis name, e.g. {'c': 0, 't': 5}. For an array dataset these are level-0 pixel indices (its INTRINSIC space); "
            "for a table dataset they are values of its coordinate columns, keyed by column name; for a sparse dataset they are positions along its enumerated axes. An omitted axis "
            "means global along it"
        ),
    )

    class Meta:
        indexes = [
            GinIndex(fields=["coordinates"], name="anchor_coords_gin"),
            GinIndex(
                fields=["stored_descriptors"],
                name="anchor_desc_gin",
                opclasses=["jsonb_path_ops"],
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(dataset__isnull=False, table__isnull=True, sparse__isnull=True)
                    | Q(dataset__isnull=True, table__isnull=False, sparse__isnull=True)
                    | Q(dataset__isnull=True, table__isnull=True, sparse__isnull=False)
                ),
                name="coordinate_anchor_has_exactly_one_container",
            )
        ]

    @property
    def container(self) -> "ArrayDataset | TableDataset | SparseDataset":
        """The dataset, table or sparse dataset this anchor belongs to: the owner for scoping and deletion."""
        if self.dataset_id is not None:
            return self.dataset
        if self.table_id is not None:
            return self.table
        return self.sparse

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Fill ``organization`` from the container so every write path stays a one-liner."""
        if self.organization_id is None and self.container is not None:
            self.organization_id = self.container.organization_id
        super().save(*args, **kwargs)


class OptikitState(models.Model):
    """1:1 Spoke (Hardware Truth)"""

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="microscope", on_delete=models.CASCADE
    )
    state = models.JSONField(default=dict)

    class Meta:
        # `Instrument.datasets` and `ArrayDatasetFilter.instrument` look states up by ref.
        indexes = [
            models.Index(
                KeyTransform("instrument", "state"), name="optikit_state_instrument"
            )
        ]


class RigState(models.Model):
    """1:1 Spoke (Hardware Truth): the electrophysiology rig -- see :mod:`rigkit`."""

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="rig", on_delete=models.CASCADE
    )
    state = models.JSONField(default=dict)

    class Meta:
        indexes = [
            models.Index(
                KeyTransform("instrument", "state"), name="rig_state_instrument"
            )
        ]


class MrState(models.Model):
    """1:1 Spoke (Hardware Truth): the MRI scanner -- see :mod:`mrkit`."""

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="mr", on_delete=models.CASCADE
    )
    state = models.JSONField(default=dict)

    class Meta:
        indexes = [
            models.Index(
                KeyTransform("instrument", "state"), name="mr_state_instrument"
            )
        ]


class CtState(models.Model):
    """1:1 Spoke (Hardware Truth): the CT scanner -- see :mod:`ctkit`."""

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="ct", on_delete=models.CASCADE
    )
    state = models.JSONField(default=dict)

    class Meta:
        indexes = [
            models.Index(
                KeyTransform("instrument", "state"), name="ct_state_instrument"
            )
        ]


class EmState(models.Model):
    """1:1 Spoke (Hardware Truth): the electron microscope -- see :mod:`emkit`."""

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="em", on_delete=models.CASCADE
    )
    state = models.JSONField(default=dict)

    class Meta:
        indexes = [
            models.Index(
                KeyTransform("instrument", "state"), name="em_state_instrument"
            )
        ]


class AcquisitionMetadata(models.Model):
    """1:1 Spoke (File Truth): what the source format said (DICOM, BIDS, ABF), kept as it said it."""

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="acquisition_metadata", on_delete=models.CASCADE
    )
    metadata = models.JSONField(default=dict)
    format = models.CharField(
        max_length=200, null=True, blank=True, help_text="e.g. 'leica-lif', 'dicom'"
    )
    app = models.CharField(
        max_length=1000, null=True, blank=True, help_text="The app that read it"
    )
    release = models.CharField(
        max_length=200, null=True, blank=True, help_text="Its release"
    )


class OmeMetadata(models.Model):
    """N:1 Spoke (Image Truth)"""

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="ome_metadata", on_delete=models.CASCADE
    )
    metadata = models.JSONField(default=dict)


class ValueHistogram(models.Model):
    """N:1 Spoke (Pixel Value Distribution)"""

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="value_histogram", on_delete=models.CASCADE
    )
    histogram = models.JSONField(
        default=list, help_text="The histogram of the pixel values (y values)"
    )
    bins = models.JSONField(
        default=list, help_text="The bin indices of the histogram (x values)"
    )
    min = models.FloatField(
        help_text="The minimum pixel value of the histogram", null=True, blank=True
    )
    max = models.FloatField(
        help_text="The maximum pixel value of the histogram", null=True, blank=True
    )
    p1 = models.FloatField(
        help_text="The first percentile of the pixel values", null=True, blank=True
    )
    p99 = models.FloatField(
        help_text="The 99th percentile of the pixel values", null=True, blank=True
    )


class AcquisitionWindow(models.Model):
    """1:1 Spoke (Time Truth): when the data at this anchor's coordinates was acquired.

    A span, so an anchor holding over many frames can say when the first and the last were
    taken; one instant is a span with ``start == end``. What ``ArrayDataset.acquisition_start``
    and ``acquisition_end`` are derived from.
    """

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="acquisition_window", on_delete=models.CASCADE
    )
    start = models.DateTimeField(
        help_text="When the first of the data at these coordinates was acquired"
    )
    end = models.DateTimeField(
        help_text="When the last of the data at these coordinates was acquired. Equal to start for one instant"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(start__lte=models.F("end")),
                name="acquisition_window_starts_before_it_ends",
            )
        ]


class DerivationConflict(models.Model):
    """Anchors of a dataset that cannot all be true, found deriving one of its columns.

    An anchor that holds over another contradicts it: the whole dataset says it was acquired
    from 10:00 to 10:05, its frame 3 says 11:00. The column is left null and this row says why.
    Replaced every time the dataset is derived again, so it disappears with the contradiction.
    """

    dataset = models.ForeignKey(
        ArrayDataset, related_name="derivation_conflicts", on_delete=models.CASCADE
    )
    field = models.CharField(
        max_length=100,
        help_text="The derived column the conflict left null, e.g. 'acquisition_start'",
    )
    reason = models.TextField(help_text="What the anchors say that cannot all be true")
    anchors = models.JSONField(
        default=list, help_text="The IDs of the anchors that contradict each other"
    )
    created_at = models.DateTimeField(auto_now_add=True)


class ChannelLabel(models.Model):
    """N:1 Spoke (Channel Truth)"""

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="channel_label", on_delete=models.CASCADE
    )
    label = models.CharField(
        max_length=1000, help_text="The label of the channel", null=True, blank=True
    )


class ValueMeaning(models.Model):
    """1:1 Spoke: what the values at these coordinates are of, and in which unit."""

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="meaning", on_delete=models.CASCADE
    )
    quantity = models.CharField(
        max_length=32,
        choices=enums.ValueQuantityChoices.choices,
        help_text="What they are of",
    )
    unit = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        help_text="Their unit, as the source spells it. Null: they have none, or nobody said",
    )


class Segmentation(models.Model):
    """1:1 Spoke: the values at these coordinates are a segmentation, and of which kind."""

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="segmentation", on_delete=models.CASCADE
    )
    kind = models.CharField(
        max_length=32,
        choices=enums.SegmentationKindChoices.choices,
        help_text="Instance (one id per object) or semantic (one id per class)",
    )


class DefaultDisplay(models.Model):
    """1:1 Spoke: how the values at these coordinates are drawn unless a layer says otherwise.

    What a new intensity layer over them takes for what it leaves unset
    (:func:`core.logic.scene.declared_look`), and what data derived from them inherits: the
    colour through any derivation but a CATEGORIZED one, the window only through IDENTICAL
    ones. Written at ingest by a converter that knows the channel's colour, or later with
    ``setDefaultDisplay``. A default, never a constraint: every layer overrides it.
    """

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="default_display", on_delete=models.CASCADE
    )
    colormap = TextChoicesField(
        choices_enum=enums.ColorMapChoices,  # pyright: ignore[reportCallIssue]
        null=True,
        blank=True,
        help_text="The colormap; 'intensity' beside a tint",
    )
    color = models.JSONField(
        null=True, blank=True, help_text="A solid RGBA tint, four components 0..255"
    )
    clim_min = models.FloatField(
        null=True, blank=True, help_text="Lower contrast limit"
    )
    clim_max = models.FloatField(
        null=True, blank=True, help_text="Upper contrast limit"
    )
    gamma = models.FloatField(null=True, blank=True, help_text="Gamma correction")
    rgb = models.JSONField(
        null=True,
        blank=True,
        help_text="(dataset-wide anchor only) The channel positions drawn as red, green and blue of one picture",
    )
    white_balance = models.JSONField(
        null=True,
        blank=True,
        help_text="(with `rgb`) Per-component gains, red, green, blue",
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="default_displays",
        help_text="Who set it; null when ingest recorded it",
    )
    updated_at = models.DateTimeField(auto_now=True, help_text="When it was last set")


class PositionLabel(models.Model):
    """1:1 Spoke (a person's name for a position): what someone calls the data at an anchor's coordinates.

    The user-authored sibling of :class:`ChannelLabel`, which is what ingest recorded. Kept
    apart so a rename never overwrites the record: where both hang off one anchor this one
    wins, and deleting it brings the recorded one back. It is how a lens is named -- a lens
    is one row per selection and cannot hold a name every lens through the same channel
    should share, so the name sits at the positions the lens pins and every lens pinning
    them reads it (:mod:`core.logic.lens_names`, cached on ``Lens.name``).
    """

    anchor = models.OneToOneField(
        CoordinateAnchor, related_name="position_label", on_delete=models.CASCADE
    )
    label = models.TextField(
        help_text="What someone calls the data at these coordinates, e.g. 'GFP' or 'after washout'"
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="position_labels",
        help_text="Who gave the name",
    )
    created_at = models.DateTimeField(
        auto_now=True, help_text="When the name was last given"
    )


class Setup(models.Model):
    """Instruments that are revisions of one physical setup: an upgraded scanner, a swapped objective.

    A label over content: grouping changes no instrument's ref. An instrument is in at most
    one setup, put there by hand; its instruments may differ in modality (a 2-photon with a
    patch rig).
    """

    if TYPE_CHECKING:
        instruments: "RelatedManager[Instrument]"

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization this setup belongs to",
    )
    name = models.CharField(
        max_length=1000,
        help_text="What the facility calls it, e.g. 'Prisma, room 0.12'",
    )
    category = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="What kind of machine it is, to filter by: 'vibratome', 'confocal', 'MRI'",
    )
    description = models.TextField(
        null=True, blank=True, help_text="Free text about the setup"
    )
    thing = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        help_text="The rekuest agent (kind THING) it is: what books, places and carries it",
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="The user that made this setup",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="When this setup was made"
    )


class SetupPart(models.Model):
    """A part of a setup, for a time: a dataset taken with it then was taken on the setup."""

    if TYPE_CHECKING:
        setup_id: int
        part_id: int

    setup = models.ForeignKey(Setup, on_delete=models.CASCADE, related_name="parts")
    part = models.ForeignKey("Part", on_delete=models.CASCADE, related_name="setups")
    since = models.DateTimeField(
        null=True, blank=True, help_text="From when. Null: always"
    )
    until = models.DateTimeField(
        null=True, blank=True, help_text="Up to when. Null: still there"
    )


class SetupFrame(models.Model):
    """A setup's own frame: its stage, its scanner bore. Holds whatever was mounted."""

    setup = models.ForeignKey(Setup, on_delete=models.CASCADE, related_name="frames")
    setup_id: int
    frame = models.OneToOneField(
        "core.CoordinateSystem", on_delete=models.CASCADE, related_name="setup_frame"
    )
    frame_id: int
    created_at = models.DateTimeField(auto_now_add=True)


class SetupHours(models.Model):
    """When a setup can be booked: weekly hours on its own wall clock. A setup without them is always open."""

    setup = models.OneToOneField(Setup, on_delete=models.CASCADE, related_name="hours")
    timezone = models.CharField(
        max_length=64,
        help_text="The IANA zone its hours are read in, e.g. 'Europe/Berlin'",
    )
    weekly = models.JSONField(
        default=list,
        help_text="[{weekday: 0 (Monday) to 6, opens: 'HH:MM', closes: 'HH:MM'}]; several a day for a break. A day with none is closed",
    )


class SetupBlock(models.Model):
    """A time a setup cannot be booked: maintenance, a service visit, another facility's booking."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    setup = models.ForeignKey(Setup, on_delete=models.CASCADE, related_name="blocks")
    start = models.DateTimeField()
    end = models.DateTimeField()
    reason = models.TextField(null=True, blank=True, help_text="Why it is blocked")
    creator = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start"]
        constraints = [
            models.CheckConstraint(
                condition=Q(end__gt=models.F("start")),
                name="a_setup_block_ends_after_it_starts",
            )
        ]


class Instrument(models.Model):
    """An instrument, stored once by content.

    One that a recording names is told in parts, whatever sort of machine it is
    (:mod:`recordkit.instrument`). One that a state names by ``ref`` is a light path when OPTICAL
    (:mod:`lightpath`), and a component graph when MR, CT, EM or RIG (:mod:`devicekit`). Content is
    immutable: changed hardware is a new instrument. ``name`` is a label, not content.
    """

    id: int

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization this instrument belongs to",
    )
    organization_id: int
    ref = models.CharField(
        max_length=71,
        help_text="`sha256:` and the hex digest of the instrument's canonical JSON",
    )
    modality = models.CharField(
        max_length=20,
        choices=enums.InstrumentModalityChoices.choices,
        default=enums.InstrumentModalityChoices.OPTICAL,
        help_text="OPTICAL (a light path), MR, CT, EM or RIG (a component graph), OTHER when it is several at once, or none",
    )
    graph = models.JSONField(
        help_text="Its parts and what goes between them; of one a state names, its light path, or its components, connections and groups"
    )
    name = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        help_text="What the facility calls it, e.g. 'LSM 980, room 2.14'. Not hashed",
    )
    setup = models.ForeignKey(
        Setup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="instruments",
        help_text="The setup this instrument is a revision of. Not hashed",
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="The user that first stored this instrument",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="When this instrument was first stored"
    )

    class Meta:
        """Meta options for the instrument."""

        constraints = [
            models.UniqueConstraint(
                fields=["organization", "ref"], name="unique_instrument_ref_per_org"
            )
        ]


class Part(models.Model):
    """What one piece of hardware is, by the key the app that saw it gave it.

    Only an app can promise its keys are unique, so a part is an app's: `leica:serial:1L0030`
    of the lif-converter and of another app are two. What it holds is true wherever it is
    used; where it sat and how it was set is the light path's. A part merged into another
    (`alias`) keeps its key, and lookups follow it to the one it joined.
    """

    id: int
    if TYPE_CHECKING:
        aliases: "RelatedManager[Part]"

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization this part belongs to",
    )
    organization_id: int
    key = models.CharField(
        max_length=1000,
        help_text="Its identity, namespaced by who issued the identifier, e.g. 'leica:article:11506353'",
    )
    app = models.CharField(
        max_length=1000,
        default="",
        blank=True,
        help_text="The app whose key it is. Empty: keyed before apps were recorded",
    )
    scope = models.CharField(
        max_length=20,
        default="",
        blank=True,
        help_text="UNIT (one piece), PRODUCT (a model) or SCHEMATIC (a design). Empty: not recorded",
    )
    kind = models.CharField(
        max_length=100,
        help_text="The element kind it is, e.g. OBJECTIVE; BODY or SCHEMATIC for a whole microscope",
    )
    label = models.CharField(
        max_length=1000, help_text="The label of the element it was first seen as"
    )
    manufacturer = models.CharField(max_length=1000, null=True, blank=True)
    model = models.CharField(max_length=1000, null=True, blank=True)
    serial_number = models.CharField(max_length=1000, null=True, blank=True)
    alias = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="aliases",
        help_text="The part this one was merged into; null when it stands for itself",
    )
    instruments = models.ManyToManyField(
        Instrument,
        related_name="parts",
        blank=True,
        help_text="The instruments with an element keyed as this part",
    )
    nominal = models.JSONField(
        default=dict,
        blank=True,
        help_text="What it is sold as: engraved magnification, nominal wavelength",
    )
    optics = models.JSONField(
        default=dict,
        blank=True,
        help_text="What a simulation needs: surfaces and curves",
    )
    asset = models.CharField(
        max_length=71,
        null=True,
        blank=True,
        help_text="What it looks like: a kulisse model by content",
    )
    asset_pose = models.JSONField(
        null=True, blank=True, help_text="The model's frame in the part's"
    )
    view = models.TextField(
        null=True,
        blank=True,
        help_text="A display-only blok drawing it from an element's values",
    )
    files = models.ManyToManyField(
        "core.File",
        related_name="parts",
        blank=True,
        help_text="Its drawings, STEP files and datasheets",
    )
    release = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="The newest release of its app that described it",
    )
    pinned = models.JSONField(
        default=list,
        blank=True,
        help_text="The fields a person entered, which its app no longer writes",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="When this part was first seen"
    )

    provenance = ProvenanceField()

    class Meta:
        """Meta options for the part."""

        constraints = [
            models.UniqueConstraint(
                fields=["organization", "app", "scope", "key"],
                name="unique_part_key_per_app",
            )
        ]


class Recording(models.Model):
    """How a dataset was recorded: what was held, repeated and read, and when.

    One row per dataset. What was so at one position is worked out on reading
    (:mod:`core.logic.recording`).
    """

    id: int

    dataset = models.OneToOneField(
        ArrayDataset,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="recording",
        help_text="The array dataset it is of. Null: a table",
    )
    dataset_id: int | None
    table = models.OneToOneField(
        "TableDataset",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="recording",
        help_text="The table it is of. Null: an array dataset",
    )
    table_id: int | None
    instrument = models.ForeignKey(
        Instrument,
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="recordings",
        help_text="What it was recorded with. Several recordings can share one. Null when nobody said",
    )
    instrument_id: int | None
    root = models.JSONField(
        null=True,
        blank=True,
        help_text="The outermost block, with the others in it (`recordkit.blocks`). Null when nobody said what happened",
    )
    started_at = models.DateTimeField(
        null=True, blank=True, help_text="When it began, which its times count from"
    )
    ended_at = models.DateTimeField(
        null=True, blank=True, help_text="When it was over, as somebody said it"
    )
    stated = models.JSONField(
        default=list,
        blank=True,
        help_text="What the machine claims that is no part's setting (`recordkit.claims`)",
    )

    class Meta:
        """Meta options."""

        constraints = [
            models.CheckConstraint(
                condition=Q(dataset__isnull=True) ^ Q(table__isnull=True),
                name="recording_has_one_container",
            )
        ]

    @property
    def container(self) -> "ArrayDataset | TableDataset":
        """The array or the table it is of."""
        container = self.dataset or self.table
        assert container is not None
        return container


class RecordingLookup(models.Model):
    """An array dataset a recording reads a value from, which therefore cannot be deleted."""

    recording = models.ForeignKey(
        Recording, on_delete=models.CASCADE, related_name="lookups"
    )
    dataset = models.ForeignKey(
        ArrayDataset,
        on_delete=models.RESTRICT,
        related_name="looked_up_by",
        help_text="Where the values are",
    )
    dataset_id: int

    class Meta:
        """Meta options for the lookup."""

        constraints = [
            models.UniqueConstraint(
                fields=["recording", "dataset"], name="one_lookup_per_dataset"
            )
        ]


class RecordedValue(models.Model):
    """One value a recording is found by: a flat list beside it, made again whenever it changes.

    The recording is the truth. This says it once per read, so that a filter asks what was so during
    the same one (:mod:`recordkit.search`, :mod:`core.logic.recording_search`).
    """

    recording = models.ForeignKey(
        Recording, on_delete=models.CASCADE, related_name="found_by"
    )
    recording_id: int
    read = models.PositiveIntegerField(
        help_text="The block that read it; 0 when nobody described a read"
    )
    part = models.TextField(
        blank=True,
        default="",
        help_text="The part's id in its instrument; empty for the read itself, and what is claimed of no part",
    )
    name = models.TextField(
        help_text="What it is: 'LASER' for the part itself, 'LASER.power', 'stated.B_VALUE', 'READ.duration'",
    )
    low = models.FloatField(
        null=True, blank=True, help_text="Its lowest value, in the setting's base unit"
    )
    high = models.FloatField(null=True, blank=True, help_text="Its highest")
    text = models.TextField(
        null=True,
        blank=True,
        help_text="A name, or 'true' and 'false'. Of a number only the maker has a name for: what it measures",
    )
    nominal = models.BooleanField(
        default=False,
        help_text="What the part is sold as, and nobody said it was set otherwise",
    )

    class Meta:
        """The two ways it is read: from a value to the reads, and from a read to its values."""

        indexes = [
            models.Index(
                fields=["name", "low", "recording", "read", "part"],
                include=["high"],
                name="recorded_value_by_value",
            ),
            models.Index(
                fields=["recording", "read", "name"],
                include=["part", "low", "high"],
                name="recorded_value_by_read",
            ),
        ]


class PhasorHistogram(models.Model):
    """N:1 Spoke (Phasor Distribution).

    The phasor's answer to :class:`ValueHistogram`: a client seeds the contrast limits of an
    intensity channel from the value histogram without reading the array, and it seeds the
    value range of a phasor overlay from this without streaming a whole TCSPC or hyperspectral
    cube.

    A ForeignKey where every other spoke is a OneToOne, because the anchor's ``coordinates``
    dict can only pin *array* coordinates -- and neither the axis a phasor was taken over nor
    the harmonic it was taken at is one. Under a 1:1 spoke, computing the second harmonic
    would silently replace the first rather than sit beside it.
    """

    anchor = models.ForeignKey(
        CoordinateAnchor, related_name="phasor_histograms", on_delete=models.CASCADE
    )
    axis = models.CharField(
        max_length=32, help_text="The axis the phasor was taken over, e.g. 'tau'"
    )
    harmonic = models.PositiveSmallIntegerField(
        default=1, help_text="The harmonic the phasor was taken at"
    )
    bins = models.PositiveIntegerField(
        default=256, help_text="The resolution of the square (g, s) density grid"
    )
    g_min = models.FloatField(
        default=0.0, help_text="The lower g bound of the density grid"
    )
    g_max = models.FloatField(
        default=1.0, help_text="The upper g bound of the density grid"
    )
    s_min = models.FloatField(
        default=0.0, help_text="The lower s bound of the density grid"
    )
    s_max = models.FloatField(
        default=0.6, help_text="The upper s bound of the density grid"
    )
    counts = models.JSONField(
        default=list,
        help_text="The flattened bins x bins density, row-major with s outermost",
    )
    total = models.BigIntegerField(
        null=True,
        blank=True,
        help_text="The number of pixels that contributed, so counts can be normalized",
    )
    calibrated = models.BooleanField(
        default=False,
        help_text="Whether the g/s were reference-corrected when computed. An uncalibrated density is still a valid distribution, it is just not traceable to an absolute lifetime",
    )
    profile = models.JSONField(
        default=list,
        blank=True,
        help_text="The summed profile along the phasor axis (a decay for a MICROTIME axis, a spectrum for a SPECTRUM one), one value per bin. Calibration-free, so a client can sanity-check or recompute the transform",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["anchor", "axis", "harmonic"], name="unique_phasor_histogram"
            )
        ]


class PhasorCalibration(models.Model):
    """N:1 Spoke (Instrument Response Truth).

    The correction taking a raw phasor to a calibrated one. It lives on the dataset rather than
    on a render node because it is an *acquisition* fact: two layers over one dataset cannot
    coherently disagree about the instrument response. Being anchored makes it per detection
    channel, which is right -- the IRF differs per detector.

    Stored as a phase offset (radians) and a modulation factor (dimensionless), both
    dimension-free, so one model serves a lifetime reference and a spectral one alike. The
    reference *value* ("4.1 ns") is what someone used to derive those two numbers; it is
    recorded descriptively rather than as a quantity the server would have to interpret.

    Absent this spoke a phasor is simply uncalibrated. That is a legitimate state: the overlay
    still renders, its hue just is not traceable to an absolute lifetime.
    """

    anchor = models.ForeignKey(
        CoordinateAnchor, related_name="phasor_calibrations", on_delete=models.CASCADE
    )
    axis = models.CharField(
        max_length=32, help_text="The axis the correction applies to, e.g. 'tau'"
    )
    harmonic = models.PositiveSmallIntegerField(
        default=1, help_text="The harmonic the correction applies at"
    )
    phase_offset = models.FloatField(
        null=True,
        blank=True,
        help_text="The phase correction in radians, added to each pixel's phase",
    )
    modulation_factor = models.FloatField(
        null=True,
        blank=True,
        help_text="The modulation correction, multiplied into each pixel's modulus",
    )
    reference = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        help_text="What the correction was measured against, e.g. 'Rhodamine 6G, 4.1 ns'",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["anchor", "axis", "harmonic"], name="unique_phasor_calibration"
            )
        ]


#: What each lens kind's readers walk in Python, per kind: the container, its system and that
#: system's axes -- and for an array lens the level-0 arrays its shape is read off. Keyed by
#: the kind's `CONTAINER_FIELD`; the array kind adds its arrays.
def _source_relations(kind: "type[Lens]") -> tuple[list[str], list[str]]:
    field = kind.CONTAINER_FIELD
    select = [f"{field}__coordinate_system"]
    prefetch = [f"{field}__coordinate_system__axes", "coordinate_system__axes"]
    if field == "dataset":
        prefetch.append("dataset__data_arrays")
    elif field == "table_dataset":
        prefetch.append("table_dataset__columns")
    elif field == "sparse_dataset":
        prefetch.append("sparse_dataset__arrays")
    elif field == "network_collection":
        select.append("network_collection__store")
    return select, prefetch


def load_lens_sources(lenses: "Iterable[Lens]") -> None:
    """Batch-load, per kind, what every lens' readers walk: its container, that container's system and axes, and for an array lens its arrays.

    A lens is reached across a foreign key to the base, and Django's nested `prefetch_related`
    cannot follow a mix of kinds into their own tables (`lens__dataset` is a field of one kind
    only). So the kinds are grouped, each is fetched once with its own chain selected, and the
    loaded relations are copied onto the instances the caller holds. Flat in the number of
    lenses: one query per kind present, plus the prefetches.
    """
    by_kind: dict[type, dict[int, Lens]] = {}
    for lens in lenses:
        if lens is None or type(lens) is Lens:
            continue
        by_kind.setdefault(type(lens), {})[lens.pk] = lens
    for kind, held in by_kind.items():
        select, prefetch = _source_relations(kind)
        for loaded in (
            kind.objects.filter(pk__in=held)
            .select_related(*select)
            .prefetch_related(*prefetch)
        ):
            target = held[loaded.pk]
            target._state.fields_cache.update(loaded._state.fields_cache)
            target._prefetched_objects_cache = {
                **getattr(target, "_prefetched_objects_cache", {}),
                **getattr(loaded, "_prefetched_objects_cache", {}),
            }


def selection_label(selection: list) -> str:
    """What a stored selection selects, in one line -- ``y[0:32], c[1:2]`` -- or empty for the whole.

    Its container is not named: :attr:`Lens.label` puts it in front, and a reader already
    standing on the container (a lineage tile listing its lenses) does not need it again.
    """
    parts = []
    for entry in selection:
        if "min" in entry or "max" in entry:
            parts.append(
                f"{entry.get('axis')}[{entry.get('min', '')}..{entry.get('max', '')}]"
            )
        else:
            start, stop = entry.get("start"), entry.get("stop")
            parts.append(
                f"{entry.get('axis')}[{'' if start is None else start}:{'' if stop is None else stop}]"
            )
    return ", ".join(parts)


def as_kinds(rows: "list[Lens]", annotations: Iterable[str] = ()) -> "list[Lens]":
    """``rows`` with every base row replaced by its kind's row, in order: one query per kind.

    What a base row was loaded with -- its select_related relations, its annotations -- is
    carried over to the kind's row.
    """
    by_kind: dict[str, dict[int, Lens]] = {}
    for row in rows:
        if type(row) is Lens:
            by_kind.setdefault(row.kind, {})[row.pk] = row
    if not by_kind:
        return rows
    names = list(annotations)
    real: dict[int, Lens] = {}
    for kind, held in by_kind.items():
        for found in Lens.model_of(kind).objects.filter(pk__in=held):
            base = held[found.pk]
            found._state.fields_cache.update(base._state.fields_cache)
            for name in names:
                setattr(found, name, getattr(base, name))
            real[found.pk] = found
    return [real.get(row.pk, row) if type(row) is Lens else row for row in rows]


class LensIterable(ModelIterable):
    """Rows of the base come back as their kind, a chunk at a time (``iterator()`` too)."""

    CHUNK = 100

    def __iter__(self):  # noqa: ANN204 -- Django's iterable protocol
        rows = super().__iter__()
        if self.queryset.model is not Lens:
            yield from rows
            return
        annotations = list(self.queryset.query.annotations)
        chunk: list[Lens] = []
        for row in rows:
            chunk.append(row)
            if len(chunk) == self.CHUNK:
                yield from as_kinds(chunk, annotations)
                chunk = []
        yield from as_kinds(chunk, annotations)


class LensQuerySet(models.QuerySet):
    """Lenses as their kinds, with an opt-in to load every row's container chain in a batch."""

    _load_sources: bool = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._iterable_class = LensIterable

    def delete(self) -> tuple[int, dict[str, int]]:
        """Delete through the base rows: the collector files a batch under its first row's model, so mixed kinds must not reach it."""
        plain = self._chain()  # type: ignore[attr-defined] -- QuerySet's, unstubbed
        plain._iterable_class = ModelIterable
        return models.QuerySet.delete(plain)

    def with_sources(self) -> "LensQuerySet":
        """Load each row's container, its system and axes (and an array's arrays) once the rows are fetched."""
        clone = self._chain()
        clone._load_sources = True
        return clone

    def _clone(self) -> "LensQuerySet":
        clone: LensQuerySet = super()._clone()  # type: ignore[attr-defined] -- QuerySet's, unstubbed
        clone._load_sources = self._load_sources
        return clone

    def _fetch_all(self) -> None:
        super()._fetch_all()
        if self._load_sources and self._result_cache:
            load_lens_sources(self._result_cache)
            self._load_sources = False


class Lens(Described, MadeWith):
    """A selection over a container that lives in a coordinate system. Nothing else.

    **One row per selection.** A lens is a deterministic function of what it selects: the
    selection is stored in one normalized spelling (:func:`core.logic.coords.normalize_slices`
    for an array, :func:`core.logic.coords.normalize_windows` for everything else), and the
    creators in :mod:`core.logic.coordinate_system` hand back the existing row for a
    (container, selection) pair before they make one; the database holds them to it. Every
    container has its *whole* lens -- the one that selects everything -- from creation; it is
    the handle an action is given for the container itself, and it cannot be deleted on its
    own.

    **Six kinds, one table per kind, this base for what they share.** What a lens selects
    over decides what a selection is:

    * :class:`ArrayLens` selects by index *slices*. A slice re-indexes -- lens voxel 0 is
      dataset voxel ``start`` -- which is a real fact, so a sliced array lens owns a
      coordinate system of its own and a stored :class:`~core.models.Transformation` back
      into the dataset's intrinsic grid (the edge is derived from the slices, never
      authored). An unsliced one lives in the intrinsic grid and points at that node.
    * :class:`TableLens`, :class:`SparseLens`, :class:`MeshLens`, :class:`NetworkLens` and
      :class:`AnnotationLens` select by value *windows* in their container's own axes. A
      window keeps and re-indexes nothing: a row with ``t = 4.5`` is the same row, at the
      same ``t``, inside the lens. So a windowed lens lives in its container's coordinate
      system, owns no system and no edge, and nothing spatial is stored for it.

    Lenses are immutable. Nothing is derived from them that a second copy could disagree
    with: an array lens' shape, axes and edge follow from its dataset and its slices. The one
    materialized exception is ``stored_spec``, kept for the reason ``ArrayDataset.stored_spec``
    is -- a filter has to read it in SQL -- and safe for the same one: it is computed once
    from inputs that never change.
    """

    id: int

    #: Rows of the base come back as their kind, here and through every FK to the base
    #: (:func:`lens_fks_as_kinds`). The base manager stays plain: deletes collect base rows.
    objects = models.Manager.from_queryset(LensQuerySet)()

    kind = models.CharField(
        max_length=20,
        editable=False,
        help_text="Which kind's table holds the rest of it: a LensKind value, set on save",
    )

    # Denormalized from the container, so a list across every kind scopes in one hop.
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="lenses",
        help_text="The organization of the container this lens selects over",
    )

    # Who made the selection, when, and under which task -- the same four facts every
    # container carries. The first to ask for a selection is its creator: asking again hands
    # back the row and changes nothing. A whole lens exists from its container's creation and
    # carries the container's provenance. `creator` is SET_NULL where a container's is CASCADE:
    # a lens is shared by every composition over its selection, and a user leaving must not
    # empty other people's scenes. No history table: the only edits are the name and the
    # nomination, and `HistoricalLens` was dropped with the kinds for that reason. (The name is
    # no longer one of them: it is a cache the server writes, below.)
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="When this selection was first asked for"
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_lenses",
        help_text="Who made this selection: the first to ask for it. The container's creator for a whole lens, which exists from the container's creation",
    )
    created_through = models.ForeignKey(
        "koherent.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_lenses",
        help_text="The task this selection was made under, if any",
    )
    created_through_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_lenses",
        help_text="The assigner of the creating task, denormalized for fast filtering",
    )

    # The name that wins, cached. Nobody writes it: a lens is named by what it selects -- the
    # labels at the positions it pins (`PositionLabel` over `ChannelLabel`, on its container's
    # anchors) and, for a crop cut to a shape, that shape's name -- so naming channel 1 "GFP"
    # names every lens through channel 1 at once, which a column one row per selection never
    # could. Stored because search and the pickers filter on it in SQL; unlike `stored_spec`
    # its inputs change, so whoever writes one refreshes it in the same transaction
    # (`core.logic.lens_names`, wired in `core/signals.py`), and `merge_duplicate_lenses`
    # repairs drift. Never the container's name: renaming a dataset touches no lens.
    name = models.TextField(
        null=True,
        blank=True,
        help_text=(
            "What this selection is called, derived and cached: the labels at the positions it pins and the name of the shape it was cut to, e.g. 'GFP · nucleus 3'. "
            "Null when nothing names it. Written by the server only; name a position with `setPositionLabel`, a region through its annotation"
        ),
    )

    # A nomination, and bookkeeping: it says which composition to open for this selection and
    # where its thumbnail comes from, and nothing about where the data sits. The one owner of
    # the fact for every kind: a container's nomination *is* its whole lens' (an array dataset
    # answers through it), and a crop or a window that nominates nothing falls back to it.
    default_scene = models.ForeignKey(
        "Scene",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="default_for_lenses",
        help_text=(
            "The scene to open for this lens, and the one its thumbnail is taken from. The one place a nomination lives: a container's is its whole lens', and a selection that nominates "
            "nothing falls back to that. Bookkeeping, not placement -- which scenes *show* this lens is `scenes`. Cleared, not cascaded, when the scene is deleted"
        ),
    )

    # An array lens' own crop space, or the container's system. Never null: a selection is
    # stated in a space, and the database holds every writer to it.
    coordinate_system = models.ForeignKey(
        CoordinateSystem,
        on_delete=models.PROTECT,
        related_name="lenses",
        help_text="The coordinate system this lens' selection is expressed in: a sliced array lens' own crop space, with a stored edge carrying the shift; otherwise the container's own system",
    )
    coordinate_system_id: int

    stored_spec = models.JSONField(
        default=list,
        # Held by the database too: the release before this column inserts lens rows without
        # naming it, and a rolled-back build must still be able to.
        db_default=models.Value([], output_field=models.JSONField()),
        help_text=(
            "What this selection structurally is: the raw values of its kind's spec enum (ArrayDatasetSpec, TableDatasetSpec or SparseDatasetSpec), "
            "materialized from `derive_spec` when the row is made. A lens is immutable and so is its container, so the column cannot disagree with "
            "what it was computed from. Empty for the kinds that have no spec vocabulary (mesh, network, annotation). Read it back as enum members "
            "through the `spec` property"
        ),
    )

    class Meta(Described.Meta, MadeWith.Meta):
        indexes = [
            GinIndex(fields=["stored_spec"], name="lens_spec_gin"),
            # `jsonb_path_ops`: containment is the only operator a `requires` equality compiles to.
            GinIndex(
                fields=["stored_descriptors"],
                name="lens_descriptors_gin",
                opclasses=["jsonb_path_ops"],
            ),
            # Where every lens picker starts: one organization's lenses of one kind.
            models.Index(fields=["organization", "kind"], name="lens_org_kind_idx"),
        ]

    #: The concrete kinds, by the container model each selects over. Filled in as each
    #: subclass is defined below; read by `core.logic.coordinate_system.whole_lens`.
    KIND_BY_CONTAINER: "dict[type, type[Lens]]" = {}

    #: The spec enum a subclass' selection is described in, or None for a kind with no spec
    #: vocabulary. Set per subclass.
    SPEC_ENUM: "type[Enum] | None" = None

    def derive_spec(self) -> list:
        """Every spec the selection satisfies, computed from the container and the selection.

        The single source of ``stored_spec``: the creators in
        :mod:`core.logic.coordinate_system` materialize it when the row is made, and
        ``merge_duplicate_lenses`` gives it to rows written before the column existed. One
        rule for every kind: an axis the selection holds to a single position does not count.
        """
        return []

    @property
    def spec(self) -> list:
        """The stored spec, as members of the kind's enum.

        A stored value this build has no member for is left out rather than raised on: the
        enums grow, and a rolled-back release is started on rows a newer one wrote.
        """
        real = self._real()
        enum = type(real).SPEC_ENUM
        if enum is None:
            return []
        known = {member.value for member in enum}
        return [enum(value) for value in real.stored_spec if value in known]

    #: The name of the one container FK a subclass carries. Set per subclass.
    CONTAINER_FIELD: str = ""

    #: The `LensKind` value a subclass answers. Set per subclass.
    KIND: str = ""

    @classmethod
    def model_of(cls, kind: str) -> "type[Lens]":
        """The lens model of a `LensKind` value."""
        return next(
            model for model in cls.KIND_BY_CONTAINER.values() if model.KIND == kind
        )

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Record the kind the row is of."""
        if not self.kind:
            self.kind = type(self).KIND
        super().save(*args, **kwargs)

    def _real(self) -> "Lens":
        """This row as its kind.

        A row reached through a `select_related` across a lens FK arrives as the base;
        everything else (a manager, a prefetch, a plain FK access) arrives as the kind. The base
        answers for its kind by fetching it once, so no reader has to know which path it took.
        """
        if type(self) is Lens:
            return Lens.model_of(self.kind).objects.get(pk=self.pk)
        return self

    @property
    def container(self) -> models.Model:
        """The container this lens selects over: the one FK its kind carries."""
        real = self._real()
        return getattr(real, type(real).CONTAINER_FIELD)

    @property
    def container_id(self) -> int:
        """The id of the container this lens selects over, without fetching it."""
        real = self._real()
        return getattr(real, f"{type(real).CONTAINER_FIELD}_id")

    @property
    def selection(self) -> list:
        """The stored selection: slices for an array lens, windows for every other kind."""
        real = self._real()
        if type(real) is Lens:
            raise NotImplementedError
        return real.selection

    @property
    def is_whole(self) -> bool:
        """Whether this lens selects all of its container."""
        return not self.selection

    @property
    def origin(self) -> str:
        """The name of the container this lens selects over. Never empty: a container nobody named is called by its lens' kind and id."""
        real = self._real()
        return (
            getattr(real.container, "name", None) or ""
        ).strip() or f"{type(real).__name__} {self.pk}"

    @property
    def title(self) -> str:
        """What a layer drawing this lens is called: its own name when something names it, else its container's.

        Never empty. The short half of :attr:`label`: a reader already told the container (a
        heading over its lenses) needs only this.
        """
        return (self.name or "").strip() or self.origin

    @property
    def detail(self) -> str:
        """What this lens selects that its name does not already say: ``y[0:32]`` for a crop of "GFP", empty for the channel itself.

        An axis the lens holds to one position, at an anchor whose label is in the name, is
        left out: "GFP" has said ``c[1:2]``. Every other axis stays, which is what tells a
        name's lenses apart -- a name is shared by every lens through the same positions.
        An unnamed lens keeps its whole selection; a whole lens has none.
        """
        from core.logic import lens_names

        real = self._real()
        named = lens_names.named_axes(real)
        return selection_label(
            [entry for entry in real.selection if entry.get("axis") not in named]
        )

    @property
    def label(self) -> str:
        """What to call this lens in a list, on one line: its title, its container when the title is not already it, and what else it selects.

        Never empty, which is the point: most lenses are never named, and a picker's row has
        to say something. The title first, because a row is cut at its end and the title is
        what tells one container's lenses apart; a whole lens is its container. The parts are
        :attr:`title`, :attr:`origin` and :attr:`detail`, for a reader that lays them out itself.
        """
        title, origin = self.title, self.origin
        parts = [title, origin if origin != title else "", self.detail]
        return " · ".join(part for part in parts if part)

    @property
    def active_anchors(self) -> "models.QuerySet[CoordinateAnchor]":
        """The coordinate anchors this selection keeps. Empty for a container kind that carries none."""
        return CoordinateAnchor.objects.none()

    @property
    def nominated_scene_id(self) -> int | None:
        """The scene to open for this lens: its own nomination, else its container's whole lens'.

        The fallback is what keeps a crop or a window nobody has staged from going blank --
        until it has a composition of its own, the picture of its container is the best one
        there is -- and it is the same for every kind, because every container's nomination is
        held by its whole lens.
        """
        if self.default_scene_id is not None or self.is_whole:
            return self.default_scene_id
        real = self._real()
        kind = type(real)
        column = "slices" if kind is ArrayLens else "windows"
        return (
            kind.objects.filter(
                **{f"{kind.CONTAINER_FIELD}_id": real.container_id, column: []}
            )
            .values_list("default_scene_id", flat=True)
            .first()
        )


def anchors_in_windows(
    anchors: "models.QuerySet[CoordinateAnchor]",
    windows: "list[base_models.WindowModel]",
) -> "models.QuerySet[CoordinateAnchor]":
    """Narrow anchors to the ones inside every window: global along the window's axis, or in its range.

    An anchor that says nothing about an axis holds for every position on it, so it is inside
    any window on that axis -- the axis-agnostic rule every lens keeps.
    """
    for window in windows:
        axis_is_global = ~Q(coordinates__has_key=window.axis)
        in_range = Q()
        if window.min is not None:
            in_range &= Q(**{f"coordinates__{window.axis}__gte": window.min})
        if window.max is not None:
            in_range &= Q(**{f"coordinates__{window.axis}__lte": window.max})
        anchors = anchors.filter(axis_is_global | in_range)
    return anchors


class LensKindDescriptor(ForwardManyToOneDescriptor):
    """A forward FK to the base `Lens` that hands the lens back as its kind (prefetches too)."""

    def get_queryset(self, **hints: Any) -> models.QuerySet:  # noqa: ANN401 -- Django's hints
        return Lens.objects.db_manager(hints=hints).all()


def lens_fks_as_kinds() -> None:
    """Make every forward FK to the base `Lens` hand back the kind. Called once the apps are ready."""
    from django.apps import apps

    for model in apps.get_models():
        for field in model._meta.concrete_fields:  # type: ignore[attr-defined]
            if (
                field.is_relation
                and field.related_model is Lens
                and not field.remote_field.parent_link
            ):
                setattr(model, field.name, LensKindDescriptor(field))


class WindowedLens(models.Model):
    """What the five value-windowed kinds share: the windows column, in each kind's own table."""

    windows = models.JSONField(
        help_text="The selection this lens makes, as a list of per-axis value windows in the container's own axes, in the one normalized spelling",
        default=list,
    )

    class Meta:
        abstract = True

    @property
    def windows_list(self) -> list[base_models.WindowModel]:
        """The windows of the lens as models."""
        return (
            [base_models.WindowModel(**window) for window in self.windows]
            if isinstance(self.windows, list)
            else []
        )

    @property
    def selection(self) -> list:
        """The stored selection."""
        return list(self.windows) if isinstance(self.windows, list) else []

    def _anchors_in_windows(
        self, anchors: "models.QuerySet[CoordinateAnchor]"
    ) -> "models.QuerySet[CoordinateAnchor]":
        """Narrow a container's anchors to the ones inside every window: global along an axis, or in its range."""
        return (
            anchors_in_windows(anchors, self.windows_list)
            .select_related("microscope", "rig", "mr", "ct", "em")
            .prefetch_related("ome_metadata", "value_histogram")
        )


class ArrayLens(Lens):
    """A selection over an array dataset, by index slices.

    Its shape and dimensions are derived from the dataset and the slices -- they were
    columns, and two people computing them from the same slices are guaranteed to agree,
    so there was no reason for a second copy that could drift.

    The lens-to-parent edge is **derived from the slices, never authored** -- recreating a
    lens from its slices reproduces its geometry exactly. In particular, per-channel
    corrections (chromatic drift) are not lens properties: they are acquisition facts, and a
    correction stored on a view would be a second copy free to disagree with the next view
    of the same channel. If channel-wise correction becomes a first-class need, it will be a
    dataset-owned ``aligned`` system with one channel-wise edge from intrinsic -- the
    physical-space pattern again, never per-view state.
    """

    CONTAINER_FIELD = "dataset"
    KIND = "ARRAY"

    dataset = models.ForeignKey(
        ArrayDataset, on_delete=models.CASCADE, related_name="lenses"
    )
    dataset_id: int
    slices = models.JSONField(
        help_text="The selection this lens makes over its dataset, as a list of per-dimension slices in the one normalized spelling",
        default=list,
    )
    display_colors = models.JSONField(
        default=list,
        blank=True,
        help_text="The default colour of each channel the lens keeps, RGBA or null, in channel order. Cached from the `DefaultDisplay` spokes (its dataset's, then its sources'); refreshed by their writers",
    )
    cropped = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether the selection narrows a SPACE axis: a crop, not a channel or a frame of the whole field. Fixed with the selection",
    )

    class Meta:
        constraints = [
            # One row per selection. The slices are always written normalized, so JSONB
            # equality is the selection's equality.
            models.UniqueConstraint(
                fields=["dataset", "slices"], name="one_array_lens_per_selection"
            ),
        ]

    @property
    def selection(self) -> list:
        """The stored selection."""
        return list(self.slices) if isinstance(self.slices, list) else []

    @property
    def slices_list(self) -> list[base_models.SliceModel]:
        """Return the slices of the lens as a list."""
        return (
            [base_models.SliceModel(**slice_dict) for slice_dict in self.slices]
            if isinstance(self.slices, list)
            else []
        )

    @property
    def axis_names(self) -> list:
        """The lens' axis names. A selection never drops or reorders an axis."""
        return self.dataset.axis_names

    @property
    def axis_specs(self) -> list[coords_logic.AxisSpec]:
        """The lens' axes, coerced for :mod:`core.logic.coords`."""
        return self.dataset.axis_specs

    @property
    def shape_list(self) -> list:
        """The shape this lens' slices cut out of its dataset."""
        return coords_logic.lens_shape(
            self.dataset.shape_list, self.dataset.axis_names, self.slices_list
        )

    SPEC_ENUM = enums.ArrayDatasetSpec

    def derive_cropped(self) -> bool:
        """Whether a slice narrows a SPACE axis. Normalized slices never span a whole axis, so any one there is a cut."""
        space = {axis.name for axis in coords_logic.spatial_axes(self.axis_specs)}
        return any(entry.get("axis") in space for entry in self.selection)

    def derive_spec(self) -> list:
        """Its dataset's vocabulary over the shape its slices cut out: one plane of a stack is an IMAGE, one row of an image a TRACE.

        Empty for a lens whose dataset's axes and shape disagree.
        """
        try:
            return coords_logic.specs_for_axes(self.axis_specs, self.shape_list)
        except ValueError:
            return []

    @property
    def to_parent(self) -> Transformation | None:
        """The stored edge from this lens' space back into its dataset's intrinsic space.

        None for an unsliced lens: its space IS the intrinsic space, and there is no shift to
        record.

        Both endpoints named, and top-level only, for the same reason as
        :attr:`DataArray.to_parent` -- an input-only filter returns any edge leaving the space,
        which for an unsliced lens (sharing the dataset's grid) is every registration the dataset
        has.
        """
        system = getattr(self, "coordinate_system", None)
        intrinsic = self.dataset.intrinsic_coordinate_system
        if system is None or intrinsic is None or system.pk == intrinsic.pk:
            return None
        return Transformation.objects.filter(input=system, output=intrinsic).first()

    def get_size_of_axis(self, axis_name: str) -> int:
        """Get the size of an axis by its name."""
        axis_names, shape = self.axis_names, self.shape_list
        try:
            return shape[axis_names.index(axis_name)]
        except ValueError as error:
            raise ValueError(
                f"Axis {axis_name} not found in lens axes {axis_names}."
            ) from error

    @property
    def active_anchors(self) -> "models.QuerySet[CoordinateAnchor]":
        """
        THE WORKSPACE QUERY:
        Finds all anchors that fall within the boundaries of this Lens.
        Respects the "Axis-Agnostic" rule: If an anchor is global ({})
        or partial ({"c": 0}), it is included as long as it doesn't contradict the Lens.
        """
        qs = CoordinateAnchor.objects.filter(dataset=self.dataset)

        # Every stored slice is normalized -- explicit start, stop and step -- so there is no
        # spelling to fall back on: each one narrows the query.
        for slc in self.slices_list:
            axis = slc.axis
            start, stop, step = (
                int(slc.start or 0),
                int(slc.stop or 0),
                int(slc.step or 1),
            )

            # Condition A: The anchor is global for this axis (key doesn't exist)
            axis_is_global = ~Q(coordinates__has_key=axis)

            if step == 1:
                axis_in_range = Q(
                    **{
                        f"coordinates__{axis}__gte": start,
                        f"coordinates__{axis}__lt": stop,
                    }
                )
            else:
                # A stepped lens keeps every k-th index and nothing between: an anchor on a
                # skipped row is not in this lens, however far inside the range it sits. The
                # indices are enumerated rather than tested by congruence, so a pin spelled
                # `2.0` in the JSON still matches as a number.
                axis_in_range = Q(
                    **{f"coordinates__{axis}__in": list(range(start, stop, step))}
                )

            # The anchor must either be global for this axis, OR fall inside the slice limits
            qs = qs.filter(axis_is_global | axis_in_range)

        # OPTIMIZATION: prefetch/select the spokes to prevent N+1 database death
        return qs.select_related(
            "microscope", "rig", "mr", "ct", "em"
        ).prefetch_related("ome_metadata", "value_histogram")


class LensCut(models.Model):
    """That a lens was cut to a shape: ``createLens(annotation:)``, recorded.

    **A row of its own, because nothing else can carry it.** A lens is one row per
    selection, so the crop two people cut to two shapes with one box -- or one typed its
    slices and the other drew them -- is the same lens, and a column on it could name one
    of them. Its edge back into the dataset cannot carry the shape either: that edge is
    derived from the slices and shared with the row.

    **A record of the act, not a relation in space.** The lens is immutable and the shape
    is not: move the shape afterwards and the lens still selects what it selected, and
    this row still says where the box came from. Whether the two *still* meet is
    ``LensFilter.relatedTo`` (OVERLAPS), which composes both extents per request.

    The sibling of ``Transformation.annotation``, which says the same for data that was
    *computed* from a shape. A lens writes no pixels and is derived from nothing, so it has
    no derivation edge to say it on.
    """

    annotation = models.ForeignKey(
        "Annotation",
        on_delete=models.CASCADE,
        related_name="lens_cuts",
        help_text="The shape the lens was cut to",
    )
    lens = models.ForeignKey(
        ArrayLens,
        on_delete=models.CASCADE,
        related_name="cuts",
        help_text="The lens the cut gave: the dataset's row for the voxels under the shape's box at the time",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="When this lens was first cut to this shape"
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lens_cuts",
        help_text="Who first cut this lens to this shape",
    )
    created_through = models.ForeignKey(
        "koherent.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lens_cuts",
        help_text="The task the cut was made under, if any",
    )
    created_through_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_lens_cuts",
        help_text="The assigner of the cutting task, denormalized for fast filtering",
    )

    class Meta:
        """One row per (shape, lens): cutting twice is the same cut."""

        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["annotation", "lens"], name="lens_cut_once_per_shape"
            )
        ]

    def __str__(self) -> str:
        """The lens and the shape it was cut to."""
        return f"lens {self.lens_id} <- annotation {self.annotation_id}"


class TableLens(WindowedLens, Lens):
    """A selection over a table dataset: the rows whose coordinate columns lie in the windows."""

    CONTAINER_FIELD = "table_dataset"
    KIND = "TABLE"

    table_dataset = models.ForeignKey(
        "TableDataset", on_delete=models.CASCADE, related_name="lenses"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["table_dataset", "windows"], name="one_table_lens_per_selection"
            )
        ]

    SPEC_ENUM = enums.TableDatasetSpec

    def derive_spec(self) -> list:
        """Its table's columns, less the coordinates its windows pin to one value."""
        return coords_logic.specs_for_columns(
            self.table_dataset.column_specs, coords_logic.pinned_axes(self.windows_list)
        )

    @property
    def active_anchors(self) -> "models.QuerySet[CoordinateAnchor]":
        """The table's anchors inside the windows."""
        return self._anchors_in_windows(
            CoordinateAnchor.objects.filter(table=self.table_dataset)
        )


class SparseLens(WindowedLens, Lens):
    """A selection over a sparse dataset: the positions along its axes that lie in the windows. A subset, never a re-indexing: the positions are ids."""

    CONTAINER_FIELD = "sparse_dataset"
    KIND = "SPARSE"

    sparse_dataset = models.ForeignKey(
        "SparseDataset", on_delete=models.CASCADE, related_name="lenses"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["sparse_dataset", "windows"],
                name="one_sparse_lens_per_selection",
            )
        ]

    SPEC_ENUM = enums.SparseDatasetSpec

    def derive_spec(self) -> list:
        """Its matrix's vocabulary over what its windows leave free."""
        return self.sparse_dataset.spec_for(self.windows_list)

    @property
    def active_anchors(self) -> "models.QuerySet[CoordinateAnchor]":
        """The sparse dataset's anchors inside the windows."""
        return self._anchors_in_windows(
            CoordinateAnchor.objects.filter(sparse=self.sparse_dataset)
        )


class MeshLens(WindowedLens, Lens):
    """A selection over a mesh collection: the geometry inside the windows of its own space."""

    CONTAINER_FIELD = "mesh_collection"
    KIND = "MESH"

    mesh_collection = models.ForeignKey(
        MeshCollection, on_delete=models.CASCADE, related_name="lenses"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["mesh_collection", "windows"],
                name="one_mesh_lens_per_selection",
            )
        ]


class NetworkLens(WindowedLens, Lens):
    """A selection over a network collection: the nodes and edges inside the windows of its own space."""

    CONTAINER_FIELD = "network_collection"
    KIND = "NETWORK"

    network_collection = models.ForeignKey(
        "NetworkCollection", on_delete=models.CASCADE, related_name="lenses"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["network_collection", "windows"],
                name="one_network_lens_per_selection",
            )
        ]


class FixtureLens(WindowedLens, Lens):
    """A selection over a fixture: the part of it inside the windows of its own space -- a clip box, empty for the whole model."""

    CONTAINER_FIELD = "fixture"
    KIND = "FIXTURE"

    fixture = models.ForeignKey(
        Fixture, on_delete=models.CASCADE, related_name="lenses"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["fixture", "windows"], name="one_fixture_lens_per_selection"
            )
        ]


class AnnotationLens(WindowedLens, Lens):
    """A selection over an annotation collection: the shapes inside the windows of its drawing space."""

    CONTAINER_FIELD = "annotation_collection"
    KIND = "ANNOTATION"

    annotation_collection = models.ForeignKey(
        "AnnotationCollection", on_delete=models.CASCADE, related_name="lenses"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["annotation_collection", "windows"],
                name="one_annotation_lens_per_selection",
            )
        ]


#: Which lens kind selects over which container, by the container model.
class Scene(Described, Made):
    """A composition of layers over a shared world coordinate system.

    ``world`` is *which* space the scene composes over, and it is always set. It is
    deliberately not ownership: a scene never owns a space. A scene created bare gets
    an ordinary ownerless SHARED system created for convenience; a scene created over
    an existing system merely references it -- either way many scenes can compose over
    one space, the space outlives every one of them (``on_delete=RESTRICT`` refuses to
    delete a space out from under a scene), and no scene's deletion deletes a space:
    that is ``deleteCoordinateSystem``'s explicit job.

    The scene carries no units: they are per-axis, on the axes of its world
    system. It carries no affine either -- the map to a parent scene is an edge
    between the two scenes' world systems, like every other spatial fact.

    There is deliberately no membership set (RFC-6). Which registrations this
    composition uses is not a scene-level pool: a layer carries no placement
    reference at all, and its path to world is fixed by the graph alone -- see
    ``Layer``, which says the same thing from the other side. Two scenes over one
    world therefore *agree* about a dataset's position by construction, which is
    the point of the shared space. A scene is its world plus its layers, nothing
    more.

    This paragraph used to describe a ``Layer.registration`` column, which RFC-8
    removed along with ``affine_matrix`` and ``validity`` -- and which contradicted
    ``Layer``'s own docstring two hundred lines below. Where two scenes genuinely
    need to disagree, that is rival edges plus the widest-path search in
    ``core.logic.graph._bfs_tree``, not a per-view pointer.
    """

    id: int

    name = models.TextField()
    world = models.ForeignKey(
        "CoordinateSystem",
        on_delete=models.RESTRICT,
        related_name="scenes",
        help_text=(
            "The space this scene composes its layers over: a shared world system created for "
            "convenience alongside the scene, or an adopted existing system -- a shared space, a "
            "dataset's intrinsic grid, a physical space, a collection's space. Never owned by the "
            "scene: many scenes can share it, it outlives each of them, and deleting a scene "
            "never deletes it. RESTRICT: while a scene is rooted in a space, neither the space "
            "nor its owning container can be deleted"
        ),
    )
    world_id: int
    blending = TextChoicesField(
        choices_enum=enums.BlendingChoices,
        default=enums.BlendingChoices.ADDITIVE.value,
        help_text="The blending of the scene",
    )
    # Viewer preferences: how a client should *look* at this composition. Preferences, not
    # constraints -- nothing server-side reads them, and a viewer that ignores them is not
    # wrong. They sit here rather than in a layer's render graph because that graph says
    # what the pixels are; these say where the eye goes, which is a fact about the whole
    # composition and about no layer in particular.
    preferred_view = TextChoicesField(
        choices_enum=enums.PreferredViewChoices,
        default=enums.PreferredViewChoices.AUTO.value,
        help_text="How a viewer should open this scene: flat, volumetric, in four linked panels, or its own choice. Defaults to AUTO -- a scene nobody has expressed a preference for should not claim one",
    )
    background_color = models.JSONField(
        null=True,
        blank=True,
        help_text="The viewer background, as RGBA. Null to let the viewer use its own",
    )
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    # Nullable: a scene made before the column existed has the time its first history row
    # records (migration 0014), and none when it has no such row -- never the migration's.
    created_at = models.DateTimeField(
        auto_now_add=True,
        null=True,
        blank=True,
        help_text="The time this scene was created",
    )

    provenance = ProvenanceField()

    class Meta(Described.Meta, Made.Meta):
        pass


class Animation(MadeWith):
    """A named camera tour of a scene: the poses a viewer pans through, in order.

    A view artifact, not a spatial fact. It hangs off the scene and cascades with it, and
    no placement walk crosses it: refining a registration moves the data, and it must
    never move the camera. That is the same footing :class:`SceneSnapshot` stands on, and
    deliberately not :class:`~core.models.Annotation`'s -- an annotation is owned by
    its collection and outlives every scene, because it is a claim about where
    something *is*.

    Its waypoints are written as a whole list, never one at a time, which is what makes
    ``AnimationWaypoint.order`` trustworthy -- see the mutation.
    """

    scene = models.ForeignKey(
        Scene,
        on_delete=models.CASCADE,
        related_name="animations",
        help_text="The scene this tour flies through",
    )
    name = models.TextField(
        help_text="The name of the tour, e.g. 'overview' or 'dive to the mitochondria'"
    )
    description = models.CharField(
        max_length=1000, null=True, blank=True, help_text="What the tour shows"
    )

    created_at = models.DateTimeField(
        auto_now_add=True, help_text="The time the tour was created"
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="The user that created the tour",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization the tour belongs to",
    )
    created_through = models.ForeignKey(
        "koherent.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_%(class)ss",
        help_text="The task this object was created through, if any",
    )
    created_through_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_%(class)ss",
        help_text="The assigner of the creating task, denormalized for fast filtering",
    )
    provenance = ProvenanceField()


class AnimationWaypoint(models.Model):
    """One camera pose in a tour, and how the viewer travels to it.

    Carries no creator, organization or provenance of its own: a waypoint is written by
    its animation's mutation and cascades with it, exactly as an :class:`Axis` is written
    by its coordinate system's. The animation is what a delete guard and org-scoping act
    on; a waypoint is never independently owned.
    """

    animation = models.ForeignKey(
        Animation,
        on_delete=models.CASCADE,
        related_name="waypoints",
        help_text="The tour this pose belongs to",
    )
    order = models.PositiveSmallIntegerField(
        help_text="The pose's index in the tour. Written by enumeration from the authored list, never supplied by a caller"
    )
    name = models.TextField(
        blank=True, default="", help_text="What this stop shows, e.g. 'the nucleus'"
    )
    camera = models.JSONField(
        help_text="Where the camera is, as a CameraState: a position keyed by the world's axis names, plus the flat and volumetric views of it"
    )
    duration_ms = models.PositiveIntegerField(
        default=1000,
        help_text="How long the viewer takes to travel TO this pose, in milliseconds. Ignored for the first pose, which is where the tour starts",
    )
    easing = TextChoicesField(
        choices_enum=enums.EasingChoices,
        default=enums.EasingChoices.EASE_IN_OUT.value,
        help_text="How the viewer eases the camera along that travel",
    )

    class Meta:
        """Meta options for the animation waypoint."""

        ordering = ["order"]
        constraints = [
            # Safe precisely because `order` is written by enumeration over the whole
            # authored list: two waypoints are never swapped in place, so this can never
            # be transiently violated and needs no deferral.
            models.UniqueConstraint(
                fields=["animation", "order"], name="unique_animation_waypoint_order"
            ),
        ]

    def __str__(self) -> str:
        """The waypoint's position in its tour."""
        return f"{self.animation_id}[{self.order}]"


class SceneSnapshot(MadeWith):
    """A pre-rendered picture of a composition: every layer of the scene, blended.

    A picture of the *scene*, and deliberately not of any one dataset in it -- there is
    no lens or dataset FK, because what a single dataset looks like on its own is not a
    question this model answers. It cascades with the scene: once the composition is
    gone, a picture of it depicts nothing that still exists.

    Not a spatial fact, and deliberately not on the coordinate graph: a snapshot
    records that a picture was taken, never a claim about where anything is. Nothing
    walks it, and refining a registration does not move it.

    A dataset can still be previewed from these, through the scene it nominates as its
    ``default_scene`` -- which is what ``ArrayDataset.latestSnapshot`` reads. That is a choice
    someone made, not a fact derived from the graph, so the picture may well show other data
    staged in the same scene.
    """

    scene = models.ForeignKey(
        Scene,
        on_delete=models.CASCADE,
        related_name="snapshots",
        help_text="The composition this is a picture of",
    )
    store = models.ForeignKey(
        MediaStore,
        on_delete=models.CASCADE,
        related_name="scene_snapshots",
        help_text="The media store holding the rendered image",
    )
    name = models.CharField(
        max_length=1000, default="", help_text="The name of the snapshot"
    )

    created_at = models.DateTimeField(
        auto_now_add=True, help_text="The time the snapshot was taken"
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="The user that took the snapshot",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization the snapshot belongs to",
    )
    created_through = models.ForeignKey(
        "koherent.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_%(class)ss",
        help_text="The task this object was created through, if any",
    )
    created_through_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_%(class)ss",
        help_text="The assigner of the creating task, denormalized for fast filtering",
    )
    provenance = ProvenanceField()
    pinned_by = models.ManyToManyField(
        get_user_model(),
        related_name="pinned_scene_snapshots",
        blank=True,
        help_text="The users that have pinned the snapshot",
    )

    class Meta(MadeWith.Meta):
        indexes = [
            models.Index(
                fields=["scene", "-created_at"], name="scene_snapshot_latest_idx"
            ),
        ]


class Layer(Made):
    """View state, and the unit that gets alpha-blended. No spatial fields.

    A single table discriminated by ``kind``: it carries the shared placement and
    compositing settings plus the source and render settings for every layer kind.
    Exactly one source FK is set per kind, enforced by the create mutations -- though
    a *kind* is not one-to-one with a source: ``POINT`` and ``TRACK`` share
    ``table_dataset``, and ``IMAGE``, ``INTENSITY``, ``RGB``, ``PHASOR`` and ``LABEL``
    all share ``lens``. What separates them is the second half of
    :class:`~core.enums.LayerKind`'s job: which render settings apply. In GraphQL this
    one model is exposed as a ``Layer`` interface with concrete types resolved by
    ``kind``.

    **Only ``IMAGE`` carries a render graph, and that is the point of the split.** A
    tree is what a layer that genuinely composites needs; the four kinds beside it have
    a fixed shape, so they carry their settings as columns. The graph form of an
    intensity layer was a blend node with a single child, and additively blending one
    thing is that thing -- a level of nesting that said nothing and that every reader
    had to walk anyway. RGB is the sharper case: as a graph, a photograph and three
    fluorescence markers coloured red/green/blue are the *same* three-child additive
    blend, and the second reading is much the commoner one, so the authored fact was
    destroyed at write time and unrecoverable on read. It is a kind now, and states
    itself.

    The columns those kinds carry are deliberately **exactly what their builder
    mutations take as input** -- no more. ``createIntensityLayer`` accepts no transfer
    curve, no inverted mapping and no per-channel opacity, so ``IntensityLayer`` has no
    field for them and they stay what they have always been: a reason to use ``IMAGE``.
    That rule is what keeps "which kind am I" answerable without judgment, and it is why
    this split loses nothing.

    A solid tint was on that list once and is not any more -- see ``color`` below. The
    line it moved across is *compositing*, not "anything the graph can also say": a
    second channel, an authored curve and a per-channel opacity all need a tree because
    they describe how two things combine, where a tint describes one ramp's hue and is
    the same shape ``colormap`` already is. The rule survives the move intact, because
    the question it answers is still "does this layer composite".

    ``clim_min``, ``clim_max`` and ``gamma`` were columns here once and were dropped
    when ``render_graph`` arrived. Their return is not a reversal of that decision: the
    graph is still the only honest description of a layer that *composites*. What
    changed is that it stopped being applied to layers that never did.

    **The rule this model exists to obey (RFC-8):** a spatial fact is a node or an
    edge, never a column here, and a layer's spatial questions are answered by
    *deriving over its path* -- stored nowhere. Check any proposed field against it:
    if two layers over one dataset could carry two copies of it and disagree, it
    belongs on the edge.

    Every removal on this model is that rule applied. The layer no longer carries an
    ``affine_matrix``: registration belongs to the dataset, not to a view of it, and
    it is a :class:`~core.models.Transformation` edge into the scene's world -- under
    RFC-6 unique per (data, world), so the layer carries no placement reference at
    all and its path to world is fixed by the graph alone. It no longer carries
    ``validity`` or ``status`` (RFC-8): how well a placement is known is
    a fact of the *edge*, and the layer derives the weakest one on its path. Nor does
    it carry ``x_dim`` and friends -- those follow from the axis types, and are
    derived by :func:`core.logic.coords.resolve_render_axes`.

    The same rule decides what *stays*. Which columns hold a point layer's
    coordinates is not here either: the table dataset declares them by role, and a
    per-layer copy could disagree with the dataset's own schema. ``size_column`` and
    friends pick among the remaining measure columns for display, which is honestly
    per-layer view state.

    Two scalar lengths below (``point_size``, ``line_width``) are in *scene units*,
    which RFC-8 defines as the world's spatial-axis unit -- meaningful for a layer
    exactly when its path to world preserves lengths up to one factor
    (``placementInvariance`` of SIMILARITY or better).
    """

    # --- shared placement / compositing ---
    scene = models.ForeignKey(Scene, related_name="layers", on_delete=models.CASCADE)
    scene_id: int
    kind = TextChoicesField(
        choices_enum=enums.LayerKindChoices,
        default=enums.LayerKindChoices.IMAGE.value,
        help_text="The kind of layer, discriminating its data source and render settings",
    )
    blending = TextChoicesField(
        choices_enum=enums.BlendingChoices,
        default=enums.BlendingChoices.ADDITIVE.value,
        help_text="The blending mode used to composite this layer over the layers below it",
    )
    opacity = models.FloatField(
        default=1.0, help_text="Layer alpha for alpha-over compositing (0..1)"
    )
    visible = models.BooleanField(
        default=True, help_text="Whether the layer participates in compositing"
    )
    order = models.IntegerField(
        default=0,
        help_text="Explicit z-index for deterministic back-to-front compositing. A scene lists its layers by it, lowest first",
    )
    # What a layer is *called*, which until now it had no way to be. The channel name a
    # bootstrapped scene knows ("DAPI", from a `ChannelLabel` spoke) was written into the
    # render graph's root node `label`, because that was the only string on the row -- a
    # workaround `core.logic.scene` said so at the time. The flat kinds have no graph root,
    # so the workaround had nowhere left to stand, and the honest field is this one. On the
    # interface rather than per kind: a heterogeneous `Scene.layers` list wants one name
    # field, not a fragment per kind to read the same string.
    name = models.TextField(
        null=True,
        blank=True,
        help_text="A human-readable name for the layer, e.g. the channel it draws ('DAPI'). Null when nobody has named it",
    )

    # --- the source: one lens, whatever the kind ---
    # Every layer draws through a lens: an array lens for the six array kinds, a table lens
    # for a point or track layer, a mesh, network or annotation lens for the collection kinds.
    # The lens is the selection and the space; the layer carries how it is drawn.
    lens = models.ForeignKey(
        Lens,
        on_delete=models.CASCADE,
        related_name="layers",
        help_text="The lens this layer draws through: the selection over its container, and the space the data is placed from. An array lens for the array kinds, a table lens for point and track layers, a mesh, network or annotation lens for the collection kinds",
    )
    lens_id: int
    # --- image render settings ---
    render_graph = models.JSONField(
        null=True,
        blank=True,
        default=None,
        help_text="(image) The composable render recipe (channels + transfer functions + in-layer blend) that is the single source of truth for how the image layer is rendered.",
    )

    # --- intensity / rgb render settings ---
    # Columns, not a graph, because these kinds have a fixed shape -- see the class docstring.
    # The contrast limits are shared between INTENSITY and RGB the way `lens` is shared across
    # every array-sourced kind: one fact, one column, whoever asks it. Which channel a layer
    # draws is not a column at all: it is its lens' selection (a single-channel lens, or for
    # RGB the three component lenses below).
    clim_min = models.FloatField(
        null=True,
        blank=True,
        help_text="(intensity/rgb/vector) Lower contrast limit, in the data's own units -- not a normalized fraction. For intensity and RGB that means intensity units (RGB shares one pair across all three channels, because they are components of one picture rather than three signals); for a vector layer it means vector MAGNITUDE, in the component axis's unit -- the two readings share this column, so both are stated here rather than left to collide",
    )
    clim_max = models.FloatField(
        null=True,
        blank=True,
        help_text="(intensity/rgb/vector) Upper contrast limit, in the data's own units -- not a normalized fraction. For a vector layer: vector magnitude, in the component axis's unit",
    )
    gamma = models.FloatField(
        null=True,
        blank=True,
        help_text="(intensity) Gamma correction applied to the normalized intensities",
    )
    # A solid tint, and the one member of the transfer function's vocabulary that crossed
    # over. It is here because it is not a curve: `stops` and `invert` reshape the mapping
    # from intensity to colour and need a tree to say so, where a tint only says which hue
    # the one ramp ends at -- the same shape `colormap` already is, spelled as a colour
    # rather than chosen from a list. A converter that knows a channel's emission
    # wavelength, or reads the acquisition software's own colour for it, has an RGBA quad
    # and no named map that means it; before this column that fact alone forced the whole
    # layer onto a render graph.
    #
    # `default=None` for `colormap`'s reason below. For an intensity layer it excludes rather
    # than overrides: a tinted layer's `colormap` is INTENSITY, and the mutations refuse any
    # other map beside a tint (`core.inputs.validators.tint_colormap`). A vector layer still
    # keeps `TransferFunction`'s rule -- both may be set, and the colour wins.
    color = models.JSONField(
        null=True,
        blank=True,
        default=None,
        help_text="(intensity/vector) A solid RGBA color instead of a colormap: four components, each 0..255. For intensity, a tint over the channel; for a vector layer, a flat glyph colour where a magnitude ramp is noise",
    )
    # Null means draw the plane. A projection is a setting on one channel rather than a kind
    # of its own: it collapses z, it does not composite anything, so a VOLUME layer is an
    # INTENSITY layer with this set. `BootstrapLayerKind.VOLUME` is the policy that sets it.
    projection_mode = TextChoicesField(
        choices_enum=enums.ProjectionModeChoices,
        null=True,
        blank=True,
        default=None,
        help_text="(intensity) How z is collapsed. Null means draw the plane; set means project over z",
    )
    # An RGB layer composites three channels of one picture, and a channel is a selection: each
    # component is a single-channel lens cut from `lens`, the extent all three share. Three
    # columns rather than three indices into an axis, so the layer reads its lenses and nothing
    # narrower -- the one rule every array layer follows.
    red_lens = models.ForeignKey(
        "ArrayLens",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="red_layers",
        help_text="(rgb) The single-channel lens drawn as red: a crop of `lens` with its channel axis at one position",
    )
    red_lens_id: int | None
    green_lens = models.ForeignKey(
        "ArrayLens",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="green_layers",
        help_text="(rgb) The single-channel lens drawn as green",
    )
    green_lens_id: int | None
    blue_lens = models.ForeignKey(
        "ArrayLens",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="blue_layers",
        help_text="(rgb) The single-channel lens drawn as blue",
    )
    blue_lens_id: int | None
    # The single-channel lenses an image layer's render graph samples: an index of what the JSON
    # recipe names, kept so a lens a graph draws through is PROTECTed like one a layer draws
    # through (`assert_lens_deletable`). Written with the graph, never by hand.
    channel_lenses = models.ManyToManyField(
        "ArrayLens",
        related_name="channel_layers",
        blank=True,
        help_text="(image) The single-channel lenses the render graph's channel and phasor nodes sample, each a crop of `lens`",
    )
    # Gains, not a colour temperature: a temperature is one camera model's opinion of what the
    # three multipliers should be, and the multipliers are what a renderer applies. Applied to
    # each component before the shared contrast window, so a colour cast is corrected without
    # giving up the one-window rule that makes the three a single picture.
    white_balance = models.JSONField(
        null=True,
        blank=True,
        default=None,
        help_text="(rgb) Per-component gains [red, green, blue], each > 0, multiplied into the components before the shared contrast limits. Null: no correction, the same as [1, 1, 1]",
    )

    # --- phasor render settings ---
    # JSON rather than columns, for the reason `label_render` is: a phasor's transfer maps
    # the *reduction's* output -- a (g, s) pair plus a photon count -- and carries a list of
    # cursors, so it is a nested document rather than a handful of scalars. The same models
    # `core.render.layer.models` already declares for the phasor render *node*, which is what
    # composites a phasor inside an IMAGE layer's graph.
    phasor_render = models.JSONField(
        null=True,
        blank=True,
        default=None,
        help_text="(phasor) Which axis is reduced to a phasor, at which harmonic, and how the resulting (g, s) becomes color. The single source of truth for how the phasor layer is rendered.",
    )

    # --- label render settings ---
    # A second column rather than a second schema inside `render_graph`: that column's
    # invariant is "the root is a blend node", and a label map has no compositing tree to
    # put under one. Keeping them apart is what makes "a label source additively blended
    # with a fluorescence channel" unrepresentable rather than merely unbuilt.
    label_render = models.JSONField(
        null=True,
        blank=True,
        default=None,
        help_text="(label) How discrete object ids become color: the hashing seed, the transparent background id, contour-or-fill, the selection, and an optional `colorBy` naming a column of the table this mask's FIELD edge keys into. The single source of truth for how the label layer is rendered.",
    )
    # Shared by INTENSITY with point and track, the way `lens` and `table_dataset` are shared:
    # one column for one fact, whichever kind is asking. `default=None` and not VIRIDIS,
    # because the kinds disagree about what a sensible default *is* -- a fluorescence channel
    # opens grey, a point cloud coloured by a measure opens viridis -- and a column default
    # can only be one of them. Every writer names its own: `createIntensityLayer` grey,
    # `createPointLayer` and `_materialize_table_layer` viridis. A column default here would
    # be a fourth answer, silently right for two kinds and wrong for the third.
    colormap = TextChoicesField(
        choices_enum=enums.ColorMapChoices,
        default=None,
        help_text="(intensity/point/track/vector) The applying color map. A vector layer applies it over glyph magnitude",
        null=True,
        blank=True,
    )

    # --- point/track render choices. Which columns provide the COORDINATES (and the
    # track/point identity) is never stored here: the table dataset declares them by
    # role, and a second per-layer copy could disagree with the dataset's own schema.
    # These pick among the remaining measure columns for display, which is honestly
    # per-layer view state.
    size_column = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        help_text="(point) The table column mapped to per-point size",
    )
    point_size = models.FloatField(
        null=True,
        blank=True,
        help_text="(point) The default point size, in scene units -- the world's spatial-axis unit, which is a well-defined length for a layer only when its `placementInvariance` is SIMILARITY or better (RFC-8)",
    )
    color_by_column = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        help_text="(track) The table column used to color tracks (used with colormap)",
    )
    line_width = models.FloatField(
        null=True,
        blank=True,
        help_text="(track) The width of the track lines, in scene units -- the world's spatial-axis unit, which is a well-defined length for a layer only when its `placementInvariance` is SIMILARITY or better (RFC-8)",
    )
    tail_window = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="(track) How many timepoints of each track's past are drawn behind the current one; 0 draws the whole track. Null lets the viewer choose",
    )

    # --- mesh render settings (and a fixture's, which takes the same two) ---
    material_color = models.JSONField(
        default=None,
        null=True,
        blank=True,
        help_text="(mesh/cad model) The material (surface) color, RGBA. For a fixture null keeps the model's own materials, and a colour overrides all of them",
    )
    wireframe = models.BooleanField(
        default=False,
        help_text="(mesh/cad model) Whether the surface is rendered as a wireframe instead of a solid",
    )
    shading = TextChoicesField(
        choices_enum=enums.MeshShadingChoices,
        default=enums.MeshShadingChoices.SMOOTH.value,
        help_text="(mesh) How the surface is lit. Vocabulary a mesh needs and an image has no use for -- a raster has no normals to shade with",
    )
    # A cap, never a choice of level: which level a viewer loads follows from the zoom, and
    # this only says how far it may go. Its own column rather than a field on the collection
    # because it is a per-layer budget -- two layers over one collection may honestly want
    # different ones -- and RFC-8 licenses that: it says what is drawn, never where the
    # geometry is.
    max_level = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="(mesh) The deepest octree level this layer may load, capping detail against the collection's declared `grid.levels`. Null lets the viewer decide",
    )

    # --- network render settings ---
    #
    # Two width sources rather than one, because the two kinds of data this serves measure
    # different things. A traced arbor carries a radius **per node** -- the calibre of the
    # dendrite, a measurement the tracer made -- and the segment between two nodes tapers
    # between their radii. A connectome carries a weight **per edge** and every segment is
    # uniform. Both are optional and fall back to the flat `line_width` the track kind
    # already has; `node_size_column` wins when both are given, since a per-node profile is
    # strictly the more specific statement.
    node_size_column = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        help_text="(network) The per-node column giving each node's radius, so a segment tapers between its endpoints. Read from the collection's attributes, in scene units",
    )
    edge_width_column = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        help_text="(network) The per-edge column giving each segment a uniform width. Ignored when `nodeSizeColumn` is set, which is the more specific statement",
    )
    # Direction is always in the data -- an edge is stored source-to-target -- so this says
    # only whether to *draw* it. A traced arbor is directed (soma outward) and usually drawn
    # without arrowheads anyway; a connectome is directed and usually drawn with them.
    directed = models.BooleanField(
        default=False,
        help_text="(network) Whether to draw the edge direction, e.g. as arrowheads. The data is always ordered source-to-target; this is a render setting, not a fact about the graph",
    )
    show_nodes = models.BooleanField(
        default=False,
        help_text="(network) Whether to draw a glyph at each node as well as the segments between them. Useful for a sparse graph, noise on a dense arbor",
    )

    # The same shape `label_render` carries under `colorBy`, and for the same reason: a
    # collection's objects carry ids, a FIELD edge keys them to a table, and picking one of
    # its columns to color by is per-layer view state (RFC-8). Its own column rather than a
    # `mesh_render` blob because the settings above are flat already, and folding them in
    # would be a migration that moves data to say nothing new.
    #
    # **A list.** A set of objects is routinely worth reading several ways at once -- volume as
    # a continuous colormap, cell type through a qualitative one -- and which one a viewer sees now
    # is a decision the person at the screen makes, not the author. So the author publishes an
    # ordered *picker* and the viewer chooses within it. Every entry is validated exactly as the
    # single colouring this replaced was: reachable by a FIELD edge, column declared, colouring
    # matched to the column's role.
    #
    # A label layer's `label_render` carries the same two pickers under the same names, built by
    # the same functions (`core.mutations.layer.build_color_bys` / `build_filter_bys`). They sit
    # in a JSON blob there rather than in columns here only because a label layer already had
    # one -- not because the two say anything different.
    mesh_color_bys = models.JSONField(
        default=list,
        blank=True,
        help_text="(mesh) The colourings this layer offers, in the order a picker should show them. Each colours objects by a column of a table this collection's FIELD edge keys into. Empty means the flat material color is the only rendering",
    )
    # An index into that list rather than a copy of the chosen entry, or a flag on it: a
    # duplicate is free to disagree with the entry it duplicates, and a per-entry `active`
    # boolean makes "two active at once" representable when only one can be drawn.
    active_color_by = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="(mesh) Which entry of `meshColorBys` is currently drawn, as an index into it. Null renders the flat material color -- what having no colouring has always meant",
    )

    # The colour picker's sibling, over the same FIELD edge and checked by the same code: where
    # a colouring says what an object looks like, a filter says whether it is drawn at all.
    #
    # Two entries may name one column here, and deliberately -- "small cells" and "large cells"
    # are two rules over one measure, which is exactly what a picker is for. The colour picker
    # refuses a repeat because two entries with the same column, colormap and window are
    # one colouring wearing two names; there is no such thing as two identical *rules* that
    # differ in what they select.
    mesh_filter_bys = models.JSONField(
        default=list,
        blank=True,
        help_text="(mesh) The filters this layer offers, in the order a picker should show them. Each keeps or drops objects by a column of a table this collection's FIELD edge keys into. Empty means nothing is offered and every object draws",
    )
    # A list of indices, not one: filters *compose*, and several being on at once is the normal
    # case rather than a contradiction -- which is the whole reason this is a list where
    # `active_color_by` is a single index. Applied conjunctively; an object draws when every
    # active rule keeps it.
    active_filter_bys = models.JSONField(
        default=list,
        blank=True,
        help_text="(mesh) Which entries of `meshFilterBys` are currently applied, as indices into it. Combined with AND -- an object is drawn when every active rule keeps it. Empty applies none of them, so everything draws",
    )

    # The same two pickers again, for a point layer.
    #
    # Separate columns from the mesh pair rather than shared ones, for the reason the comment
    # above gives about `label_render`: one row is one layer of one kind, and a column named for
    # the kind that uses it cannot be read as the other's by accident. `active_color_by` and
    # `active_filter_bys` ARE shared, because an index into "this layer's picker" means the same
    # thing whichever picker it indexes.
    #
    # A point layer needs these for the reason a mesh layer does and more sharply: its objects
    # have positions and nothing else, so a colouring is the only thing that makes one point
    # differ from another. A picker names tables and sparse slices alike, which is most of what
    # there is to colour a point cloud by; the flat colour column that predated it is gone.
    point_color_bys = models.JSONField(
        default=list,
        blank=True,
        help_text="(point) The colourings this layer offers, in the order a picker should show them. Each colours points by a column of a table this layer's ids key into, or by one slice of a sparse matrix they index. Empty means every point takes the flat colour",
    )
    point_filter_bys = models.JSONField(
        default=list,
        blank=True,
        help_text="(point) The filters this layer offers, in the order a picker should show them. Each keeps or drops points by a column of a table this layer's ids key into. Empty means nothing is offered and every point draws",
    )

    # The same two pickers a fourth time, for a network layer -- columns named for the kind,
    # `active_color_by`/`active_filter_bys` shared, exactly per the rule stated above the point
    # pair. What is new here is not the shape but a third entry kind: alongside COLUMN (a table
    # keyed by this collection's *object* ids) and SPARSE, a GRAPH entry reads a per-node value
    # the collection itself carries -- Strahler order, degree, depth, component, a stored
    # radius, a writer's own column -- validated against the collection's manifest rather than
    # against a table, and aimed at nodes or edges by its `target`.
    network_color_bys = models.JSONField(
        default=list,
        blank=True,
        help_text="(network) The colourings this layer offers, in the order a picker should show them. Each colours objects by a table column or sparse slice their ids reach, or nodes by a per-node attribute the collection itself carries. Empty means the flat material color is the only rendering",
    )
    network_filter_bys = models.JSONField(
        default=list,
        blank=True,
        help_text="(network) The filters this layer offers, in the order a picker should show them. Each keeps or drops objects by a reachable table column or sparse slice, or nodes and segments by a per-node attribute the collection carries. Empty means nothing is offered and everything draws",
    )

    # The colour picker once more, for an annotation layer: shapes coloured by the row their
    # `index` keys. `active_color_by` is shared, per the rule above the point pair.
    annotation_color_bys = models.JSONField(
        default=list,
        blank=True,
        help_text="(annotation) The colourings this layer offers, in the order a picker should show them. Each colours shapes by a column of a table this collection keys. Empty means each shape takes its own stroke and fill",
    )

    # --- vector render settings ---
    #
    # The columns pass the RFC-8 test above: two layers over one flow field may honestly
    # disagree about all three -- a coarse overview beside a dense inset is the normal case.
    # Which axis holds the components is NOT here, deliberately: it is a fact of the array
    # (the DISPLACEMENT axis), derived by `resolve_render_axes` like `x_dim` and friends,
    # and a per-layer copy could disagree with the axes themselves. Named `glyph_*` rather
    # than `vector_*` because a future table-backed glyph kind shares this vocabulary the
    # way `colormap` is shared across intensity, point and track.
    glyph = TextChoicesField(
        choices_enum=enums.VectorGlyphChoices,
        default=enums.VectorGlyphChoices.ARROW.value,
        help_text="(vector) How one sampled vector is drawn: an arrow, a bare line, or a cone. Always triangle geometry, never a sprite -- a sprite is not an occluder in a volume pass",
    )
    glyph_stride = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="(vector) Sample every Nth voxel per spatial axis. Null lets the renderer pick a stride from its own glyph budget -- a dense field at full resolution is millions of glyphs, which is a picture of overdraw rather than of flow",
    )
    glyph_scale = models.FloatField(
        null=True,
        blank=True,
        help_text="(vector) How a magnitude becomes a drawn length: scene units per unit of the component axis. Null auto-normalizes to the sampled maximum. In scene units, so like `point_size` it is well defined for a layer only when its `placementInvariance` is SIMILARITY or better (RFC-8)",
    )

    class Meta(Made.Meta):
        # Back to front: a scene's layers read in the order they composite.
        ordering = ["order", "id"]

    @classmethod
    def order_or_top(cls, scene: Scene, order: int | None) -> int:
        """``order`` when given, else one above the scene's topmost layer."""
        if order is not None:
            return order
        top = cls.objects.filter(scene=scene).aggregate(top=models.Max("order"))["top"]
        return 0 if top is None else top + 1
