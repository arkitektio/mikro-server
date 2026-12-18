"""The coordinate system graph (RFC-5 inspired).

Coordinate systems are nodes, transformations are directed edges, and every
spatial fact in the array-dataset world is exactly one node or one edge. Pixel
grids, pyramid levels, crops, physical spaces, registrations and ROIs all live
here; nothing else in the schema carries a duplicate copy of a spatial fact.

Four rules govern this module.

**Edges are facts, paths are queries.** The API ships transformations as
``(input, output, params)`` edges. It does not resolve "to world" on a dataset
or a system, and it stores no composed matrix anywhere: the same dataset can
appear in two scenes under two different registrations, so any single stored
answer would be wrong in one of them. The one sanctioned path *query* hangs off a
layer -- a layer belongs to exactly one scene, so it has a single destination to
answer about (see :class:`core.logic.scene_graph.SceneGraph`).

That query answers in two shapes, and the rule above is what makes both safe.
``Layer.pathToWorld`` gives the ordered list of edges, each with its own validity,
invariance and provenance. ``Layer.asAffine`` gives the same path composed into
one matrix, derived on read like everything else here -- so refining an edge moves
it, and nothing can hold a stale copy. Composing is not the thing the rule forbids;
*storing* the result is, and neither field does.

**Store what was authored or measured; derive everything else.** A registration,
a crop and a physical-space edge took a judgement call, so they are stored. A pyramid
level's absolute scale follows from the shapes, so it is derived once by
:mod:`core.logic.coords` at write time -- and the *result* is stored, never
re-derived at read, so that no two readers can disagree.

**Pixel space is structural; physical space is an interpretation.** A dataset's
INTRINSIC system is its level-0 pixel grid: axes with names and semantic types,
never units. It is always known, never wrong, and never revised, which is why
ROIs and anchors resolve against it. Physical space enters the model exactly
once, as a *physical space*: an ordinary system (axes carrying the units) plus one
edge mapping intrinsic pixels into it. Refining a physical space rewrites that edge;
nothing drawn in pixels moves. The same discipline is *intended* for a
future channel-dependent correction (chromatic drift): a dataset-level fact,
never per-view state on a lens or a layer.

**That correction is not expressible yet, and this paragraph used to claim it was.**
It described the shape as "one ``aligned`` system plus one channel-wise edge" as
though the model already carried it. There is no channel-wise edge: ``input_axes``
and ``output_axes`` select axes *by name*, and nothing on this row -- or anywhere in
the composer -- reads a coordinate **value** to choose parameters. So "for c=2,
translate by (0.3, 0.1)" cannot be written as one edge, and neither can
per-timepoint drift. BY_DIMENSION does not help: naming ``["t"]`` retimes the clock,
it does not make the ``zyx`` block a function of ``t``. The supported pattern today
is one ``Lens`` per channel with its own edge, at the cost of one ``Layer`` each --
see ``Lens``, which states the same thing in the future tense and is the honest one.

**Coordinate systems are nodes, not strings.** RFC-5 nests ``{path, name}``
because Zarr has no global identifiers and a system's name is unique only within
its container. We have IDs, so ``input``/``output`` are foreign keys, exposed as
GraphQL node references: cacheable, dedupable, and unable to dangle. The Zarr
writer translates them back to ``{path, name}`` on serialization. The API shape
and the on-disk shape are deliberately not the same document.
"""

from typing import TYPE_CHECKING

from arkitekt_service.comments.fields import Comments
from arkitekt_service.service.described import Described
from authentikate.models import Organization
from django.contrib.auth import get_user_model
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django_choices_field import TextChoicesField
from koherent.fields import ProvenanceField

from core import enums
from core.made import Assigned, Keyed, MadeWith

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager

    from core.models.annotation import AnnotationCollection


class CoordinateSystem(Described, MadeWith, Assigned):
    """A coordinate space: a node in the transformation graph, and nothing else.

    The whole model is three concepts. A **space** is a node (this). A **map** between two
    spaces is an edge (:class:`Transformation`). **Data** lives in exactly one space, and says
    so with a foreign key of its own -- ``ArrayDataset.coordinate_system``,
    ``DataArray.coordinate_system``, and the same on every other data model.

    That is the entire ontology. A space does not know what lives in it, does not own
    anything, and carries no classification: ask it for :attr:`residents` and it answers by
    looking at who points at it.

    **Why there is no ownership here any more (RFC-9).** Seven nullable owner FKs used to
    point back at the containers, and they were carrying three jobs, each of which dissolved:

    *Telling a fact from a claim.* ``is_registration_target`` was "no owner FK is set", and
    the walk kept only edges whose output was not one. But that was a second, lossy encoding
    of something :attr:`Transformation.validity` already states -- a pyramid edge is
    VALIDATED because the server derived it, an authored alignment is MANUAL. To know how far
    to trust an edge, read the edge.

    *Lifecycle.* A cascade was how "this space is no longer used" got said. Residence says it
    directly: a space nothing lives in and no scene composes over is garbage, and
    ``deleteOrphanedCoordinateSystems`` collects it together with its edges.

    *``kind``.* It only ever labelled which container pointed back, and the honest question
    about a space -- what data lives here -- is a list, not an enum.

    The old shape also forced two special cases that are simply gone. A *calibration* was a
    dataset-owned PHYSICAL system; it is now an ordinary space with an edge into it, which is
    all it ever was, and several datasets may share one. And a level-0 array and an unsliced
    lens used to own *no* system, with a null standing in for "the dataset's own grid"; they
    now point at that grid like everything else.
    """

    if TYPE_CHECKING:
        axes: "RelatedManager[Axis]"
        annotation_collections: "RelatedManager[AnnotationCollection]"

    name = models.TextField(help_text="The name of the coordinate space")

    epoch = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "The wall-clock instant this system's time axis has its origin at, so that "
            "`wall_clock = epoch + t * unit`. A property of the *space*, not of any composition over it -- "
            "two scenes sharing one space cannot disagree about when its clock starts. Meaningful only for "
            "a space with a unit-carrying TIME axis; optional even there: an unanchored clock is still a "
            "perfectly composable relative coordinate"
        ),
    )

    reference = models.TextField(
        null=True,
        blank=True,
        help_text=(
            "The frame this space *is*, so two callers asking for it get the same row: the spatial "
            "counterpart of the epoch, an identity rather than a value. A URI (`nifti:mni152`, "
            "`templateflow:MNI152NLin2009cAsym`) names a frame that means the same thing to everyone, "
            "so one space per organization holds it; a plain key (`stage`) is the calling app's own, "
            "namespaced by `reference_app`. Null for a space nobody needs to find again"
        ),
    )

    reference_app = models.CharField(
        max_length=2000,
        null=True,
        blank=True,
        help_text=(
            "The identifier of the app an app-scoped `reference` belongs to -- the app, never its OAuth "
            "client, which rotates on re-login. Null for a URI reference, which belongs to nobody"
        ),
    )

    # A space has no foreign key to anything now, so `core.scoping._find_org_path` has no
    # path to follow and every scoped read would raise LookupError without this column. It
    # was already required when the owner FKs existed, because all seven were nullable and
    # that walk follows only required ones.
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization this coordinate space belongs to",
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="The user that created this coordinate space",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="The time this coordinate space was created"
    )

    provenance = ProvenanceField()

    class Meta(Described.Meta, MadeWith.Meta, Assigned.Meta):
        indexes = [
            GinIndex(
                fields=["stored_descriptors"],
                name="coord_system_desc_gin",
                opclasses=["jsonb_path_ops"],
            )
        ]
        constraints = [
            # Two constraints, not one over all three columns: a unique index treats NULLs as
            # distinct, so `(org, reference, NULL)` would never collide with itself and two
            # converters would mint two MNI152 spaces -- the bug the reference exists to end.
            models.UniqueConstraint(
                fields=["organization", "reference"],
                condition=models.Q(reference__isnull=False, reference_app__isnull=True),
                name="one_space_per_global_reference",
            ),
            models.UniqueConstraint(
                fields=["organization", "reference_app", "reference"],
                condition=models.Q(
                    reference__isnull=False, reference_app__isnull=False
                ),
                name="one_space_per_app_reference",
            ),
        ]

    def __str__(self) -> str:
        """The space's name."""
        return self.name


class Axis(models.Model):
    """One named, typed dimension of a coordinate system.

    ``order`` is this axis' position in the system's canonical axis order, and that
    identity is load-bearing: it is what makes "the last spatial axis is x" a
    well-defined statement. For an array-backed system (INTRINSIC/ARRAY) that
    position is the index into the array shape, and it is what ties ``scale[i]`` to
    ``shape[i]``; for a TABLE system it is the canonical order of the coordinate
    columns, and no shape exists to index. Nothing recovers it if it drifts, so it
    is enforced unique per system and always written by enumeration, never supplied
    by a caller.

    **No ordering by axis *type* is required.** RFC-5 states one -- time, then channel
    and custom types, then space -- and it was enforced at ingest for every array-backed
    system, but nothing reads it: :func:`core.logic.coords.resolve_render_axes` finds the
    time, channel and phasor axes by type rather than by position. Enforced, it refused
    ``(z, c, y, x)`` and ``(c, z, y, x)`` -- ordinary ways to write an acquisition -- to
    protect a derivation that never consulted it, and it accepted ``t, x, y`` while
    refusing ``x, y, t`` though both derive exactly the same render axes.

    What the derivation actually reads is narrower: the relative order of the **spatial**
    axes, the last being x, the one before it y. Axis *names* are free-form ("z", "tau"),
    and ``zyx`` ordering among the spatial axes is only a convention -- an unguarded one,
    which is why ``x, y, z`` still derives ``x=z`` when the names are not the screen's.
    The type ordering never guarded that either.

    What is still required is that ``order`` be the store's dimension order, which is the
    rule that genuinely describes bytes. ``create_array_dataset`` checks the axes against
    the store's shape, and every writer assigns ``order`` by enumeration.
    """

    coordinate_system = models.ForeignKey(
        CoordinateSystem,
        on_delete=models.CASCADE,
        related_name="axes",
        help_text="The coordinate system this axis belongs to",
    )
    order = models.PositiveSmallIntegerField(
        help_text="This axis' position in the system's canonical axis order. For an array-backed system it is the index into the array shape; for a table system it is the order of the coordinate columns"
    )
    name = models.CharField(
        max_length=255,
        help_text="The name of the axis, e.g. 'z', 'c' or 'tau'. Free-form; as long as a table column's name, because a table's coordinate columns name its axes",
    )
    type = TextChoicesField(
        choices_enum=enums.AxisTypeChoices,
        default=enums.AxisTypeChoices.SPACE.value,
        help_text="The semantic kind of the axis, which fixes its position in the axis ordering and drives render-axis derivation",
    )
    unit = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        help_text="The physical unit of the axis, e.g. 'micrometer'. A pint unit (the kanne `Unit` scalar), validated on write; 'a.u.' for arbitrary units. Set on unit-carrying axes (a physical space, a world), always null on pixel-grid axes",
    )
    metric_group = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        help_text=(
            "The axes that share one distance with this one, as a label: a step along one is comparable to a step along another. Null means the default -- 'space' for a SPACE "
            "axis, no group for any other -- which lives in code (`core.logic.coords.effective_metric_group`) so that every space written before groups existed keeps its frame"
        ),
    )
    # Kept beside `description` on purpose: this is the short label a picker searches and a
    # UI prints, that one is prose about what the axis measures. Folding them would cost the label.
    long_name = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        help_text="A human-readable name for the axis",
    )
    description = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        help_text="A free-form description of what the axis measures, e.g. 'distance from the coverslip'",
    )

    class Meta:
        """Meta options for the axis."""

        ordering = ["order"]
        unique_together = [
            ("coordinate_system", "order"),
            ("coordinate_system", "name"),
        ]
        constraints = [
            # A system carries at most one clock. Two TIME axes are otherwise legal --
            # they share an ordering rank, so nothing complains -- and the render-axis
            # derivation silently picks the first and drops the second. A partial unique
            # index, so the rule holds against a write that skips the validation.
            models.UniqueConstraint(
                fields=["coordinate_system"],
                condition=models.Q(type=enums.AxisTypeChoices.TIME.value),
                name="one_time_axis_per_coordinate_system",
            ),
        ]

    def __str__(self) -> str:
        """The axis' name and type."""
        return f"{self.name} ({self.type})"


class Transformation(Described, MadeWith, Assigned):
    """A directed edge of the coordinate graph: a map from ``input`` to ``output``.

    One table, discriminated by ``kind``, with the parameters in JSON -- the same
    shape as ``Layer``, and for the same reason. In GraphQL it is an interface
    whose concrete types unpack ``params`` into typed fields.

    **The converse of the layer's rule (RFC-8).** This row is the *sole carrier* of
    how two spaces relate: the map (``kind`` + ``params``), how well it is known
    (``validity``), what a derivation did to the values (``value_relation``), and -- through
    ``provenance`` -- every refinement it has been through. A view never keeps a copy of any of
    them -- ``Layer.affine_matrix`` and ``Layer.validity`` were exactly that, and
    two layers over one dataset were free to disagree about one registration. What a
    *path* says is derived from these rows and stored nowhere, which is why fixing one
    edge fixes every layer that looks through it.

    Two properties are read off this row rather than stored beside it, for the same
    reason ``CoordinateSystem.kind`` reads its owner FKs: whether the map can be undone
    (:func:`core.logic.graph.is_invertible`) and what it preserves
    (:func:`core.logic.graph.invariance_of` -- isometry, similarity, affine,
    diffeomorphic, nothing). A stored copy of either could contradict ``params``, and
    ``params`` would be right.

    **Direction is always forward: input to output.** Registration libraries
    routinely hand you the inverse map; normalize it at ingest rather than
    recording the direction, or half the graph will point the wrong way and
    nothing will tell you.

    **Not every edge is a map.** An ``UNMAPPABLE`` edge asserts the opposite: the
    two systems are related, and no point of either corresponds to a point of the
    other. It takes no parameters, is bound by no rank, and
    :func:`core.logic.graph.is_traversable` refuses it to every placement search --
    in both directions. It may not be a step of a SEQUENCE: a sequence one of whose
    steps maps nothing maps nothing, and would be better written as the one edge
    it is.

    **A composite edge is one row.** A SEQUENCE carries its ordered steps in ``steps``
    (each a ``kind`` and its ``params``, applied first to last) and a BY_DIMENSION its
    ``parts`` (each a ``kind``, its ``params`` and the axes it maps, side by side, as
    OME-NGFF's ``byDimension``); neither is a tree of rows. A step is not an
    edge -- it has no endpoints, no identity and no history of its own -- so every row
    of this table joins two systems, and a refinement writes the row a client reads.

    Two limits worth naming, because a reader will assume they were handled.
    Whether an edge can be walked *backwards* is decided by kind and rank
    (:func:`core.logic.graph.is_reverse_traversable`), which is metadata -- so a
    square but **singular** AFFINE (a projection written as a matrix, ``[1,1,0]``)
    is still offered for inversion. Only a determinant catches that, and one does:
    :func:`core.inputs.coords.assert_nonsingular_matrix` runs on every write, both
    through the input union and through :func:`core.logic.graph.assert_edge_values`,
    so the row cannot exist to be offered. The gap is closed one altitude down; this
    predicate stays kind-only on purpose. And a FIELD part has no closed-form inverse at
    any rank, which is why kind, and not rank alone, decides.
    """

    kind = TextChoicesField(
        choices_enum=enums.TransformKindChoices,
        default=enums.TransformKindChoices.IDENTITY.value,
        help_text="The kind of transformation, which fixes how `params` is interpreted",
    )
    name = models.TextField(
        null=True, blank=True, help_text="The name of the transformation"
    )

    input = models.ForeignKey(
        CoordinateSystem,
        on_delete=models.CASCADE,
        related_name="+",
        help_text="The coordinate system this transformation maps from",
    )
    input_id: int
    output = models.ForeignKey(
        CoordinateSystem,
        on_delete=models.CASCADE,
        related_name="+",
        help_text="The coordinate system this transformation maps to",
    )
    output_id: int

    # MAP_AXIS and BY_DIMENSION: which axes this edge acts on, by NAME. RFC-5's
    # transformation table says List[str] while its byDimension prose says
    # integer indices into the axes; the two contradict. Names are
    # self-documenting and survive a reordering, so we use names. On a BY_DIMENSION
    # they are its parts' axes, concatenated in part order: what the edge states.
    input_axes = models.JSONField(
        null=True,
        blank=True,
        help_text="(MAP_AXIS, BY_DIMENSION) The names of the input axes this edge acts on, e.g. ['z', 'y', 'x']",
    )
    output_axes = models.JSONField(
        null=True,
        blank=True,
        help_text="(MAP_AXIS, BY_DIMENSION) The names of the output axes this edge produces",
    )

    params = models.JSONField(
        default=dict,
        help_text="The transformation's parameters, keyed by kind: SCALE {'scale': [...]}, TRANSLATION {'translation': [...]}, AFFINE {'affine': [[...], ...]} (M x (N+1), rows outermost), UNMAPPABLE {'reason': '...'} (optional, purely descriptive). Empty on a BY_DIMENSION, whose maps are its parts",
    )
    # BY_DIMENSION only. Each part maps its own input axes onto its own output axes by one
    # kind -- IDENTITY, SCALE, TRANSLATION, AFFINE, ROTATION, or FIELD, whose map is an
    # array's values -- and the parts sit side by side, disjoint on both sides. An axis no
    # part names is one the edge says nothing about: nothing passes through implicitly.
    parts = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "(BY_DIMENSION) The parts, each {'kind', 'input_axes', 'output_axes', 'params'}; a FIELD part also names its array's system "
            "as 'field' (a pk, or 'self' when the input is its own field) and carries {'unit', 'min', 'max', 'values', 'spatial', 'dereference'} "
            "in its params. Empty for every other kind"
        ),
    )
    # SEQUENCE only. The ingest writes a stepped lens and a downsampled pyramid level as a
    # scale then a translation; nothing nested ever arrives from a client.
    steps = models.JSONField(
        default=list,
        blank=True,
        help_text="(SEQUENCE) The ordered steps, applied first to last, each {'kind': ..., 'params': {...}}. Empty for every other kind",
    )

    # An edge fact, deliberately: it used to be a column on the layer, where two layers
    # over one dataset carried two copies of how-known one registration is, free to
    # disagree -- and nothing ever wrote it. A layer's validity is now derived: the
    # weakest edge on its path to world.
    validity = TextChoicesField(
        choices_enum=enums.PlacementValidityChoices,
        default=enums.PlacementValidityChoices.VALIDATED.value,
        help_text=(
            "How much this map is actually known. VALIDATED is the default because most edges are derived "
            "by the server from shapes and slices -- exact by construction. A writer that merely reads "
            "metadata says INFERRED, one that records an authored registration says MANUAL, and an edge "
            "the server assumed says UNKNOWN"
        ),
    )
    frame_relation = TextChoicesField(
        choices_enum=enums.FrameRelationChoices,
        null=True,
        blank=True,
        help_text=(
            "Who this edge keeps, from the owners of its two ends: set on save, and again when an end's "
            "owner changes (a frame bound, an atlas made, `part_of` said). Null for a key"
        ),
    )

    value_relation = TextChoicesField(
        choices_enum=enums.ValueRelationChoices,  # pyright: ignore[reportCallIssue]
        null=True,
        blank=True,
        help_text=(
            "What the derivation this edge records did to the *values* -- the axis the spatial kind says "
            "nothing about: a threshold is spatially IDENTITY with CATEGORIZED values, a crop is "
            "value-IDENTICAL, a deconvolution TRANSFORMED. One derivation event, one row, two orthogonal "
            "statements -- never a parallel table. Null means unstated. Meaningful only on a derivation "
            "(cross-container fact) edge: a registration relates spaces, and values do not cross it"
        ),
    )
    origin = TextChoicesField(  # pyright: ignore[reportCallIssue]
        choices_enum=enums.OriginChoices,  # pyright: ignore[reportCallIssue]
        default=enums.OriginChoices.COMPUTED.value,  # pyright: ignore[reportArgumentType]
        help_text=(
            "On a derivation edge: whether a function made the child from this source (COMPUTED) or a person "
            "judged it looking at the source (JUDGED). Every derivation edge of one child says the same"
        ),
    )
    role = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        help_text="On a derivation edge: the part the source played, in the words of the app that says so (`traced_on`, `corrected`). Nothing here acts on it. Null when unsaid",
    )

    def field_of(self, part: dict) -> "CoordinateSystem | None":
        """The array whose values are a FIELD part's map: its linked system, or the input when it is its own.

        The one reader of the self convention: a label mask's pixels are the map of the space
        they index, so its part names ``'self'`` and no link row exists -- a self-dereference is
        a fact ABOUT the mask, which ``input``'s CASCADE removes with it, where a PROTECTed link
        would make the mask undeletable. A separate array (a times array, a warp) is linked
        through `TransformationField`, PROTECTed, so it cannot be deleted from under the edge.
        """
        field = part.get("field")
        if field is None:
            return None
        if field == "self":
            return self.input
        return CoordinateSystem.objects.get(pk=field)

    @property
    def part_list(self) -> tuple[dict, ...]:
        """The parts as stored; empty off a BY_DIMENSION."""
        return tuple(dict(part) for part in self.parts or [])

    @property
    def step_pairs(self) -> tuple[tuple[str, dict], ...]:
        """The steps as the ``(kind, params)`` pairs every composer reads; empty off a SEQUENCE."""
        return tuple(
            (str(step["kind"]), dict(step.get("params") or {}))
            for step in self.steps or []
        )

    # **Where along an axis this edge applies.** Null -- and almost always null -- for an edge
    # that holds everywhere, which is every edge the model had before this column.
    #
    # This is the one thing the graph could not say. `input_axes` and `output_axes` select axes
    # *by name*; nothing else on this row, and nothing in either composer, ever read a coordinate
    # **value** to choose parameters. So chromatic drift ("for c=2, translate by (0.3, 0.1)") and
    # per-timepoint drift correction -- the two most ordinary registration problems in the domain
    # -- could only be expressed as one Lens per channel or timepoint, each with its own system,
    # its own edge, and its own Layer. A hundred-frame drift correction was a hundred layers.
    #
    # A selector-scoped edge is a **partial** map: it is the map where the input coordinate along
    # `axis` equals `index`, and it says nothing anywhere else. Several of them over one axis are
    # one piecewise map, written as the several facts they are rather than as one row with a list
    # in it -- so refining the correction for one channel rewrites one row and moves one channel.
    #
    # **A discrete index, not a range or a continuous position.** `assert_edge_rank` refuses a
    # SPACE axis here and points at FIELD instead: "at x = 3.7" is not a case a piecewise-constant
    # map answers, and an array whose values are the map already answers it exactly. A range would
    # be the natural extension and is deliberately not built -- the shape below leaves room for it
    # without a second column.
    selector = models.JSONField(
        null=True,
        blank=True,
        help_text=(
            "Where along one axis this edge applies, as {'axis': 'c', 'index': 2}: the map holds where the input coordinate along that axis "
            "equals that index, and makes no claim elsewhere. Null for an edge that holds everywhere, which is the usual case. Several "
            "selector-scoped edges over one axis compose into a piecewise map. A path query only crosses one when it fixes that coordinate "
            "(`at`), because without it the answer genuinely depends on where you are"
        ),
    )

    # How many times this edge has been refined is *not* a column, though it is still a
    # field: `provenance` below writes a history row per save, so a counter beside it would
    # be a second record of one fact -- and the weaker of the two, because it says only that
    # something changed and every writer has to remember to keep it. Only
    # `updateTransformation` ever did, so any other write left a chain that had moved looking
    # as though it had not. `core.types.coords.Transformation.version` counts those rows for
    # one edge and `core.logic.graph.transform_version` counts them along a chain; both
    # answer what the column answered, and neither can be forgotten.

    # The mesh twin of `shapes`: a MESH_OBJECT source lands in its collection's vertex
    # space, and these two say which object there the data was computed from. A collection
    # *and* an id, because an object id is only unique within its collection's catalog, and
    # the objects are parquet rows, not rows here -- there is no object to point at. A record
    # of the act like `annotation`: nothing spatial reads it.
    mesh_collection = models.ForeignKey(
        "MeshCollection",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="object_derivation_edges",
        help_text="(MESH_OBJECT derivation) The collection whose object this data was computed from. Null on every other edge",
    )
    mesh_object = models.BigIntegerField(
        null=True,
        blank=True,
        help_text="(MESH_OBJECT derivation) Which object of `mesh_collection` this data was computed from: its id in the collection's object catalog",
    )

    # See CoordinateSystem.organization.
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization this transformation belongs to",
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="The user that created this transformation",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="The time this transformation was created"
    )

    provenance = ProvenanceField()

    class Meta(Described.Meta, MadeWith.Meta, Assigned.Meta):
        """Meta options for the transformation."""

        ordering = ["id"]
        indexes = [
            GinIndex(
                fields=["stored_descriptors"],
                name="transformation_desc_gin",
                opclasses=["jsonb_path_ops"],
            )
        ]

    def __str__(self) -> str:
        """The transformation's kind and endpoints."""
        return f"{self.kind}: {self.input_id} -> {self.output_id}"


class DerivationShape(models.Model):
    """One shape an edge into a drawing space names, and the label value it became.

    A crop to an ROI or an image straightened along a path was computed from pixels *and*
    a shape, and the shape is not a space: the edge lands in its collection's drawing space
    and these rows narrow it -- one row for a single shape, one per shape for a label map
    whose values are shapes (`label` set). One edge per collection, however many shapes.

    SET_NULL: deleting a shape leaves the row saying a deleted shape became that label.
    A record of the act: nothing spatial reads it.
    """

    transformation = models.ForeignKey(
        Transformation,
        on_delete=models.CASCADE,
        related_name="shapes",
        help_text="The derivation edge naming this shape",
    )
    annotation = models.ForeignKey(
        "Annotation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="derivation_shapes",
        help_text="The shape; null once it is deleted",
    )
    annotation_id: int | None
    label = models.BigIntegerField(
        null=True,
        blank=True,
        help_text="The label value this shape became in the derived data (a positive integer); null when the data was only computed along or within it",
    )

    class Meta:
        """Meta options for the member."""

        constraints = [
            models.UniqueConstraint(
                fields=["transformation", "annotation"],
                name="derivation_shape_annotation_unique",
            ),
            models.UniqueConstraint(
                fields=["transformation", "label"],
                name="derivation_shape_label_unique",
            ),
        ]

    def __str__(self) -> str:
        """The edge, the shape and its label."""
        return f"{self.transformation_id}: {self.annotation_id} -> {self.label}"


class TransformationField(models.Model):
    """One FIELD part's array, linked so it cannot be deleted from under the edge reading it.

    The array is a *node*, not a payload on the edge: data before it is a map -- a times
    array, a warp field, a label mask -- with its own lineage, provenance and placement, and
    its axes say what its numbers mean (no value axis: scalar; COORDINATE: positions;
    DISPLACEMENT: offsets). A part names it by pk in the edge's JSON; this row is what makes
    that reference a real, PROTECTed one, and what an index can find.

    A self field (a label mask, whose own pixels are the map) has no row: see
    `Transformation.field_of`.
    """

    transformation = models.ForeignKey(
        Transformation,
        on_delete=models.CASCADE,
        related_name="field_links",
        help_text="The edge whose part reads this array",
    )
    transformation_id: int
    field = models.ForeignKey(
        CoordinateSystem,
        on_delete=models.PROTECT,
        related_name="fields_of",
        help_text="The coordinate system of the array whose values are the part's map",
    )
    part = models.PositiveSmallIntegerField(
        help_text="The index of the part in the edge's `parts` that reads this array"
    )

    class Meta:
        """Meta options for the link."""

        constraints = [
            models.UniqueConstraint(
                fields=["transformation", "part"],
                name="transformation_field_part_unique",
            )
        ]

    def __str__(self) -> str:
        """The edge, the part and the array."""
        return f"{self.transformation_id}[{self.part}] -> {self.field_id}"


class MeshCollection(Described, MadeWith, Assigned, Keyed):
    """An immutable collection of meshes, addressed by store rather than by row.

    The collection resolves to a **Parquet store** and a schema; the client asks the
    datalayer for temporary read credentials and queries the Parquet directly (e.g.
    with DuckDB). It is the same upload path every other Parquet object in the
    system takes -- the client requests an upload grant, writes the object, and
    hands back the store id. A bare URL would sit outside the datalayer: nothing
    would grant read access to it, nothing would scope it to an organization, and
    nothing would clean it up.

    It deliberately exposes no ``meshes`` field: a paginated list would look
    natural, someone would build a UI on it, and it would end up walking tens of
    millions of Parquet rows through GraphQL to feed a render loop.

    **It has a coordinate system of its own** (``MeshCollection.coordinate_system``;
    ownership FKs are gone since RFC-9, so the space points at nothing back), and
    an edge relates that system to the
    dataset the meshes were extracted from. It used to *borrow* the dataset's
    intrinsic system, which forced the vertices to be exactly in that pixel grid
    and left the geometry nowhere to say otherwise -- extract from a
    half-resolution grid and the only honest options were to rewrite every vertex
    or to store a scale factor somewhere no query could find it. As an edge it is
    a fact like any other: an identity when the grids agree, a scale when they do
    not, and refinable without touching a vertex. The edge is *optional*: a mesh in
    some absolute space, belonging to no dataset, simply has none.
    """

    # No `version`: a collection is immutable, and its identity is its store; what changed between
    # two extractions is their provenance. No `spec_version` either: the store read it from the
    # manifest, and a second copy here could only disagree with the bytes (see `spec_version`).
    name = models.TextField(
        null=True,
        blank=True,
        help_text="What someone called this collection. Optional: a collection is identified by its store, and labelled by this or, failing that, by the store's key",
    )

    # Filing, not placement -- see the note on `ArrayDataset.folder`.
    folder = models.ForeignKey(
        "Folder",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mesh_collections",
        help_text="The folder this mesh collection is filed in. Organisational only -- it says nothing about where the meshes sit in space",
    )

    # cellSize is IN VOXELS, so that the octree aligns to the label grid it was
    # extracted from rather than to an arbitrary physical box.
    grid = models.JSONField(
        default=dict,
        help_text="The octree grid, as read from the store's manifest: {'cellSize': [128, 128, 64], 'levels': 3, 'sortKey': 'MORTON'}. cellSize is in voxels, one size per vertex component",
    )
    encoding = models.JSONField(
        default=dict,
        help_text="The geometry encoding, as read from the store's manifest: how positions, normals and indices are packed and compressed",
    )
    # **The collection is its store**: one fabriks prefix holding `fabriks.json`, both catalogs
    # and every octree level. `fill_info` reads that manifest at registration, so the grid and
    # the encoding above record what the writer wrote rather than what a caller retyped.
    #
    # **Required.** A collection with no store would be a row describing geometry nothing can
    # address. There is no state in which a collection exists and its bytes do not.
    store = models.ForeignKey(
        "datalayer.FabriksStore",
        on_delete=models.CASCADE,
        related_name="mesh_collections",
        help_text="The fabriks store holding this collection: one prefix with its manifest, both catalogs and every octree level. Its manifest is where the grid and the encoding come from",
    )
    provenance_metadata = models.JSONField(
        default=dict,
        help_text="How this collection was produced (the extraction run, its parameters and its inputs)",
    )

    coordinate_system = models.ForeignKey(
        "CoordinateSystem",
        on_delete=models.PROTECT,
        # Nullable in the database only because the `historical*` twin carries rows written
        # before this column existed, and a history row must be allowed to say "not
        # recorded". Every write path sets it, so a live row never has none.
        null=True,
        blank=True,
        related_name="mesh_collections",
        help_text="The coordinate system this collection's vertices are expressed in. An edge relates it to whatever the meshes were extracted from -- an identity when the grids agree, a scale when they do not",
    )

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization this mesh collection belongs to",
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="The user that created this mesh collection",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="The time this mesh collection was created"
    )

    provenance = ProvenanceField()

    comments = Comments()

    class Meta(Keyed.Meta):
        """Meta options for the mesh collection."""

        # No `unique_together` on (coordinate_system, version) any more: the system is
        # this collection's own, so the pair was unique by construction and the
        # constraint said nothing. What it used to mean -- one version per anchor --
        # is now a statement about the *anchor edge*, and the graph does not enforce
        # uniqueness on edges anywhere else either.
        ordering = ["-created_at"]
        indexes = [
            GinIndex(
                fields=["stored_descriptors"],
                name="mesh_coll_desc_gin",
                opclasses=["jsonb_path_ops"],
            ),
            # Newest first per organization: the `roots` walk reads it in order and stops early.
            models.Index(
                fields=["organization", "-created_at"], name="mesh_coll_org_newest_idx"
            ),
        ]

    @property
    def label(self) -> str:
        """What to call this collection in prose: its name, or its store's key."""
        return self.name or self.store.key

    @property
    def spec_version(self) -> str | None:
        """The mesh format version, read off the store's manifest and namespaced -- never stated twice."""
        return f"fabriks/{self.store.spec_version}" if self.store.spec_version else None

    def __str__(self) -> str:
        """The collection's label."""
        return f"MeshCollection {self.label}"


class NetworkCollection(Described, MadeWith, Assigned, Keyed):
    """An immutable collection of node/edge networks, addressed by store.

    The graph sibling of :class:`MeshCollection`: traced neurons, vessel trees, skeletons,
    connectomes, tracking graphs with divisions. Everything :class:`MeshCollection`'s docstring
    says about *why* a collection is a store rather than a row set applies here unchanged --
    it exposes no ``nodes`` field for the same reason, and it owns a coordinate system of its
    own with an edge relating it to whatever the network was traced out of.

    **What differs is what the encoding declares, and both differences matter to a reader.**

    ``encoding.edges`` gives the index arity. A konnektion blob is a segment list -- two indices
    per edge -- and a mesh blob is a triangle list. Nothing about the bytes distinguishes them:
    read at the wrong arity the length still divides, every index is still in range, and the
    picture is a plausible, wrong graph. That is why the two formats are two stores and two
    scalars rather than one with a flag.

    ``encoding.pruning`` and ``encoding.simplification`` say whether any level is a reduction of
    another. A mesh pyramid always coarsens; a network one often does not, because konnektion
    chooses its depth from the data and a traced arbor of a few thousand nodes gets a single
    level with nothing pruned and nothing straightened. ``NONE`` for both is the common case,
    and it is a statement rather than a silence.
    """

    # As on `MeshCollection`: no `version`, no `spec_version`; a name, optionally.
    name = models.TextField(
        null=True,
        blank=True,
        help_text="What someone called this collection. Optional: a collection is identified by its store, and labelled by this or, failing that, by the store's key",
    )

    folder = models.ForeignKey(
        "Folder",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="network_collections",
        help_text="The folder this network collection is filed in. Organisational only -- it says nothing about where the networks sit in space",
    )

    # cellSize is IN VOXELS, so that the octree aligns to the grid the network was traced in
    # rather than to an arbitrary physical box.
    grid = models.JSONField(
        default=dict,
        help_text="The octree grid, as read from the store's manifest: {'cellSize': [128, 128, 64], 'levels': 1, 'sortKey': 'MORTON'}. cellSize is in voxels, one size per position component. `levels: 1` is the common case, not a degenerate one",
    )
    encoding = models.JSONField(
        default=dict,
        help_text="The geometry encoding, as read from the store's manifest: how positions, edges, node ids, radii and ghosts are packed, and which coarsening operations ran",
    )
    store = models.ForeignKey(
        "datalayer.KonnektionStore",
        on_delete=models.CASCADE,
        related_name="network_collections",
        help_text="The konnektion store holding this collection: one prefix with its manifest, both catalogs and every octree level. Its manifest is where the grid and the encoding come from",
    )
    provenance_metadata = models.JSONField(
        default=dict,
        help_text="How this collection was produced (the tracing run, its parameters and its inputs)",
    )

    coordinate_system = models.ForeignKey(
        "CoordinateSystem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="network_collections",
        help_text="The coordinate system this collection's node positions are expressed in. An edge relates it to whatever the network was traced out of",
    )

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization this network collection belongs to",
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="The user that created this network collection",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="The time this network collection was created"
    )

    provenance = ProvenanceField()

    comments = Comments()

    class Meta(Described.Meta, MadeWith.Meta, Assigned.Meta, Keyed.Meta):
        """Meta options for the network collection."""

        ordering = ["-created_at"]
        indexes = [
            GinIndex(
                fields=["stored_descriptors"],
                name="network_coll_desc_gin",
                opclasses=["jsonb_path_ops"],
            ),
            # Newest first per organization: the `roots` walk reads it in order and stops early.
            models.Index(
                fields=["organization", "-created_at"],
                name="network_coll_org_newest_idx",
            ),
        ]

    @property
    def label(self) -> str:
        """What to call this collection in prose: its name, or its store's key."""
        return self.name or self.store.key

    @property
    def spec_version(self) -> str | None:
        """The network format version, read off the store's manifest and namespaced -- never stated twice."""
        return (
            f"konnektion/{self.store.spec_version}" if self.store.spec_version else None
        )

    def __str__(self) -> str:
        """The collection's label."""
        return f"NetworkCollection {self.label}"


class Fixture(Described, MadeWith, Assigned, Keyed):
    """A fixture -- a glTF scene of hardware around the sample -- addressed by its file.

    A coverslip, a dish, a holder, an objective housing: geometry somebody drew rather than
    measured, kept so a scene can show where the sample sits. It is not data and carries none:
    no ids to colour by, no octree to stream. One binary glTF (`.glb`) in a kulisse store is the
    whole of it, read in one request by the viewer.

    **It lives in a space of its own, and that space carries units.** A collection's vertices
    are in the pixel grid they were extracted from, so its axes are unitless and an edge states
    the scale. A fixture's vertices are already lengths -- glTF is metres by specification,
    and an exporter that wrote millimetres says so -- so its axes carry that unit, and an
    IDENTITY edge into a micrometre world converts by the units alone. A stated factor would be
    the same fact twice, free to disagree.

    Like a collection it may be derived from nothing (a coverslip belongs to no dataset), and
    it is placed by an ordinary registration edge from its space into a world.
    """

    name = models.TextField(
        null=True,
        blank=True,
        help_text="What someone called this model. Optional: a model is identified by its file, and labelled by this or, failing that, by the file's original name",
    )

    folder = models.ForeignKey(
        "Folder",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="fixtures",
        help_text="The folder this fixture is filed in. Organisational only -- it says nothing about where the model sits in space",
    )

    # **Required**, as a collection's store is: a model with no bytes is a row describing
    # geometry nothing can address.
    store = models.ForeignKey(
        "datalayer.KulisseStore",
        on_delete=models.CASCADE,
        related_name="fixtures",
        help_text="The kulisse store holding this model: one self-contained binary glTF, read and checked when its upload was finished",
    )
    bounds = models.JSONField(
        null=True,
        blank=True,
        default=None,
        help_text="The model's axis-aligned bounding box in its own space, as {'min': [x, y, z], 'max': [x, y, z]}, copied from its kulisse store at registration. Null when the file declares none",
    )
    provenance_metadata = models.JSONField(
        default=dict,
        help_text="How this model was produced (the CAD source, the exporter and its settings)",
    )

    coordinate_system = models.ForeignKey(
        "CoordinateSystem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="fixtures",
        help_text="The unit-carrying coordinate system this model's vertices are expressed in. A registration edge relates it to the world the model is placed in",
    )

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization this fixture belongs to",
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="The user that created this fixture",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="The time this fixture was created"
    )

    provenance = ProvenanceField()

    class Meta(Described.Meta, MadeWith.Meta, Assigned.Meta, Keyed.Meta):
        """Meta options for the fixture."""

        ordering = ["-created_at"]
        indexes = [
            GinIndex(
                fields=["stored_descriptors"],
                name="fixture_desc_gin",
                opclasses=["jsonb_path_ops"],
            ),
            models.Index(
                fields=["organization", "-created_at"], name="fixture_org_newest_idx"
            ),
        ]

    @property
    def label(self) -> str:
        """What to call this model in prose: its name, or its file's original name, or its key."""
        return self.name or self.store.original_file_name or self.store.key

    def __str__(self) -> str:
        """The model's label."""
        return f"Fixture {self.label}"
