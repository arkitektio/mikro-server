"""The directed lineage around one container or file: :func:`core.logic.lineage.lineage`, as GraphQL."""

import datetime
from enum import Enum
from typing import TYPE_CHECKING, Annotated, cast

import kante
import strawberry
from asgiref.sync import sync_to_async
from kante.types import Info

from core import enums, scalars
from core.inputs.axes import AxisConstraintInput
from recordkit.filter_inputs import ReadFilterInput

if TYPE_CHECKING:
    from core.types.array_dataset import ArrayDataset, ArrayLens, SceneSnapshot
    from core.types.coords import LensPlacement


@strawberry.enum(
    description="What a lineage node is: one of the containers, a file, or a shape (a thing or a kind only in a delete's preflight). A shape is reached only by walking from one -- rooted at it, or from a shape made from it -- never fanned out to from its collection"
)
class LineageNodeKind(str, Enum):
    """The container keys of ``core.logic.graph.CONTAINERS``, plus ``file`` and ``annotation``. The values are those keys."""

    DATASET = "dataset"
    TABLE_DATASET = "tabledataset"
    SPARSE_DATASET = "sparsedataset"
    SCALAR_DATASET = "scalardataset"
    MESH_COLLECTION = "meshcollection"
    NETWORK_COLLECTION = "networkcollection"
    ANNOTATION_COLLECTION = "annotationcollection"
    FIXTURE = "fixture"
    FILE = "file"
    ANNOTATION = "annotation"
    #: Only in a delete's preflight: no lineage walk reaches one.
    ENTITY = "entity"
    ENTITY_KIND = "entitykind"
    #: Only in a lineage manifest: no lineage walk reaches one.
    LEVEL = "level"
    ANCHOR = "anchor"
    INSTRUMENT = "instrument"
    RECORDING = "recording"


@strawberry.enum(
    description="What a lineage edge records: a derivation (between containers, or from a shape to data computed along or within it), an ingest, an export, a shape made from a shape, or shapes a person judged on data (only where `judgedShapes` asks)"
)
class LineageEdgeKind(str, Enum):
    """A derivation edge, a file link in one of its two directions, or a shape -> shape link."""

    DERIVATION = "DERIVATION"
    INGEST = "INGEST"
    EXPORT = "EXPORT"
    SHAPE_DERIVATION = "SHAPE_DERIVATION"
    JUDGED_ON = "JUDGED_ON"


@strawberry.input(description="The node a lineage walk starts from")
class LineageRootInput:
    kind: LineageNodeKind = strawberry.field(description="What the root is")
    id: strawberry.ID = strawberry.field(description="Its ID")


@strawberry.input(
    description="One step of a path down the lineage: what a node further down must be. Every field set must hold; none set matches anything"
)
class LineageStepInput:
    app: str | None = strawberry.field(
        default=None,
        description="Made with this app (its identifier, e.g. 'openuc'): the app `lineage` names on a node, from its creation's provenance record",
    )
    action: str | None = strawberry.field(
        default=None,
        description="Made under a task running this action, by its hash: what `lineage` names on the edge into it (`action.hash`). A node made without a task, or under a token from before rekuest named actions, never matches",
    )
    kinds: list[LineageNodeKind] | None = strawberry.field(
        default=None, description="Of one of these kinds"
    )
    key: scalars.DerivationKey | None = strawberry.field(
        default=None,
        description="Created with this key: what its app called the output (`mask`). Roots carry `root`",
    )
    origin: enums.Origin | None = strawberry.field(
        default=None,
        description="Made from the step before it by a function (COMPUTED) or a person (JUDGED); a file's conversion is neither. A path asking for JUDGED anywhere also reaches the shapes judged on data, by their collection",
    )
    direct: bool = strawberry.field(
        default=False,
        description="The very next hop below the node the previous step matched (the root, for the first) rather than any number of hops below it, past nodes that match nothing",
    )


@strawberry.input(description="What narrows `roots`. A field left out does not narrow")
class RootFilter:
    owner: strawberry.ID | None = strawberry.field(
        default=None,
        description="Only what this user created, by their subject ID. Kinds that record no creator drop out",
    )
    collaboration: strawberry.ID | None = strawberry.field(
        default=None,
        description="Only what is in this collaboration, by its key: put in, or part of what was -- what `inCollaboration` lists. A file counts when it, or a series converted out of it, is in it",
    )
    created_after: datetime.datetime | None = strawberry.field(
        default=None, description="Only what was created at or after this moment"
    )
    created_before: datetime.datetime | None = strawberry.field(
        default=None, description="Only what was created at or before this moment"
    )
    acquired_after: datetime.datetime | None = strawberry.field(
        default=None,
        description="Only what was acquired, at least in part, at or after this moment -- the same overlap as `ArrayDatasetFilter.acquiredAfter`. A file is judged by the series converted out of it; kinds with no acquisition time drop out",
    )
    acquired_before: datetime.datetime | None = strawberry.field(
        default=None,
        description="Only what was acquired, at least in part, at or before this moment -- the same overlap as `ArrayDatasetFilter.acquiredBefore`. A file is judged by the series converted out of it; kinds with no acquisition time drop out",
    )
    search: str | None = strawberry.field(
        default=None,
        description="Only what is named with this text, anywhere in the name, ignoring case, or (array and table datasets) whose name and description mean something close to it. A file also matches by the name of a series converted out of it. An unnamed mesh or network collection never matches. Ranked instead of newest first: an exact match, then a prefix, then other textual matches by trigram similarity, then by meaning",
    )
    app: str | None = strawberry.field(
        default=None,
        description="Only what was made with this app (its identifier, e.g. 'openuc'): through one of its clients, by a task or not, as the creation's provenance record names it -- the app `lineage` names on a node",
    )
    derived: list[LineageStepInput] | None = strawberry.field(
        default=None,
        description="Only roots something was made from along these steps, in order: what `derivedLineage` would find from the root, walked 8 hops deep. Each root is walked until its first match, so a selective path over many roots costs a walk per root",
    )
    spec: list[enums.ArrayDatasetSpec] | None = strawberry.field(
        default=None,
        description="Only data satisfying every one of these specs, as `ArrayDatasetFilter.spec` reads them, e.g. [VOLUME, TIMESERIES]. A file is judged by the series converted out of it, and matches only when one series meets both this and the acquisition window; kinds that are not array data drop out",
    )
    axes: list[AxisConstraintInput] | None = strawberry.field(
        default=None,
        description="Only array data whose axes match every one of these, as `ArrayDatasetFilter.axes` reads them: [{type: SPACE, size: {gte: 512}, count: {gte: 2}}]. A file is judged by the series converted out of it, as for `spec`; kinds that are not array data drop out",
    )
    read: ReadFilterInput | None = strawberry.field(
        default=None,
        description="Only what was recorded like this, as `ArrayDatasetFilter.read` and `TableDatasetFilter.read` read it. A file is judged by the series converted out of it, as for `spec`. Array and table datasets answer; the other kinds drop out, and so does what nobody recorded",
    )


@kante.type(description="One narrowed axis of an array lens: its normalized slice")
class LineageSlice:
    axis: str = strawberry.field(description="The dataset axis it narrows")
    start: int = strawberry.field(description="The first index it keeps")
    stop: int = strawberry.field(description="The first index past the last it keeps")
    step: int = strawberry.field(description="Every how many it keeps")


@kante.type(description="One lens of a lineage node: a port data was computed from")
class LineageLens:
    id: strawberry.ID = strawberry.field(
        description="The lens' ID, as the lens queries and the lens' own structure take it"
    )
    label: str = strawberry.field(
        description="Its name, else what it selects (`y[0:32], c[1:2]`), else `Whole`. Its container is not repeated: the node already names it"
    )
    whole: bool = strawberry.field(
        description="Whether it selects all of its container"
    )
    shape: list[int] | None = strawberry.field(
        description="(array lens) How many positions it keeps along each of its dataset's axes, in the node's `axes` order. Null for any other kind of lens"
    )
    slices: list[LineageSlice] = strawberry.field(
        description="(array lens) What it narrows, one slice per narrowed axis in array order. Empty for the whole lens and any other kind"
    )


@kante.type(
    description="One axis of an array dataset in a lineage, at its full resolution"
)
class LineageAxis:
    name: str = strawberry.field(description="The axis' name, e.g. 'z', 'c' or 'tau'")
    type: enums.AxisType = strawberry.field(description="What it samples")
    size: int | None = strawberry.field(description="Its extent at level 0, if known")
    chunk: int | None = strawberry.field(
        description="The chunk extent along it: the store's inner chunk (the unit a reader decodes) where reported, else the level's chunk shape"
    )


@kante.type(
    description="The action a lineage step's task ran, as rekuest named it in the task's provenance token"
)
class LineageAction:
    id: strawberry.ID | None = strawberry.field(
        description="The action's id on the rekuest that issued the token: what `@rekuest/action` takes"
    )
    hash: str = strawberry.field(
        description="The action's hash: the same function on any rekuest instance. Group by this"
    )
    name: str | None = strawberry.field(
        description="The action's name when the task was assigned"
    )


@kante.type(
    description="The app a lineage node was made with: the client its creation was recorded under, and that client's app"
)
class LineageApp:
    identifier: str | None = strawberry.field(
        description="The app's identifier (e.g. 'openuc'). Null when the client was registered without a release"
    )
    version: str | None = strawberry.field(description="The app release's version")
    client_id: strawberry.ID = strawberry.field(
        description="The OAuth client id it wrote through: one installation of the app"
    )


@kante.type(description="One container or file in a lineage")
class LineageNode:
    key: strawberry.ID = strawberry.field(
        description="`<kind>:<id>`, unique within the lineage and stable across walks: what the edges' `source` and `target` name"
    )
    kind: LineageNodeKind = strawberry.field(description="What this node is")
    id: strawberry.ID = strawberry.field(
        description="Its ID, as its own query takes it"
    )
    name: str = strawberry.field(
        description="Its name; a mesh or network collection without one is named by its store's key"
    )
    derivation_key: scalars.DerivationKey | None = strawberry.field(
        description="What the app that made it calls this output (`mask`); `root` on a root. Null for a file, a shape and what carries none",
    )
    depth: int = strawberry.field(
        description="Hops from the root along the walk: positive downstream (made from the root), negative upstream (the root was made from it), 0 for the root. The nearest, when several paths reach it"
    )
    created_at: datetime.datetime | None = strawberry.field(
        description="When it was created"
    )
    task_id: strawberry.ID | None = strawberry.field(
        description="The task it was created through, if any: a rekuest task ID. Null for a mesh or network collection, which do not record one"
    )
    has_more_up: bool = strawberry.field(
        description="Whether it was made from something this answer leaves out -- past the depth bound, past the fan-out cap or past the limit. Walk again rooted here to continue"
    )
    has_more_down: bool = strawberry.field(
        description="Whether something made from it is left out of this answer, for the same reasons"
    )
    lenses: list[LineageLens] = strawberry.field(
        description="Its lenses, the ports its data is used through: the whole lens first, then every lens an edge in this answer leaves from, then the oldest of the rest up to a cap. Empty for a file"
    )
    lens_count: int = strawberry.field(
        description="How many lenses it has in all, which may be more than `lenses` lists"
    )
    axes: list[LineageAxis] = strawberry.field(
        description="(array dataset) Its axes in array order, with sizes and chunks at level 0. Empty for every other kind"
    )
    dtype: str | None = strawberry.field(
        description="(array dataset) The level-0 array's dtype, where the store reports one"
    )
    levels: int = strawberry.field(
        description="(array dataset) How many resolution levels it holds, level 0 included. 0 for every other kind"
    )
    app: LineageApp | None = strawberry.field(
        description="The app it was made with, from its creation's provenance record -- through a task or not (an upload names the app it came from). Null where that record or its client is gone"
    )
    creator: strawberry.ID | None = strawberry.field(
        description="The sub of the user it was made for, from the same record: the assigner of the task it was made through, else the user who wrote it"
    )
    steps: list[int] = strawberry.field(
        default_factory=list,
        description="(`derivedLineage`) The steps of the path it matched, counted from 1: empty for a node a path only passes through, and for every node of `lineage`",
    )
    origin: enums.Origin | None = strawberry.field(
        default=None,
        description="COMPUTED by a function or JUDGED by a person; a collection of drawn shapes is JUDGED. Null for what was brought in",
    )
    rests_on_judged: bool = strawberry.field(
        default=False,
        description="Whether it is JUDGED, or something it was made from is, any number of hops up -- past what this answer holds",
    )
    default_scene_id: strawberry.Private[int | None] = None

    @kante.field(
        description="The newest picture of the scene its whole lens nominates, as `ArrayDataset.latestSnapshot`. Null without one, and for what has no lens"
    )
    def snapshot(
        self, info: Info
    ) -> Annotated["SceneSnapshot", strawberry.lazy("core.types.array_dataset")] | None:
        from core.types.array_dataset import _scene_snapshot

        return _scene_snapshot(info, self.default_scene_id)


@kante.type(
    description="One role the lenses of a JUDGED_ON edge played, and for how many shapes. A role is its app's word, so two apps' are two entries"
)
class LineageJudgedRole:
    role: str | None = strawberry.field(
        description="`traced_on`, `visible`; null where none was said"
    )
    app: str | None = strawberry.field(
        description="The identifier of the app that said it"
    )
    shape_count: int = strawberry.field(description="How many of the child's shapes")


@kante.type(
    description="That one node was made from another. Always parent to child, the way provenance reads"
)
class LineageEdge:
    key: strawberry.ID = strawberry.field(
        description="Unique within the lineage and stable across walks"
    )
    kind: LineageEdgeKind = strawberry.field(
        description="A derivation between containers or out of a shape, an ingest from a file, an export to one, a shape made from a shape, or shapes judged on data"
    )
    source: strawberry.ID = strawberry.field(description="The parent's node key")
    target: strawberry.ID = strawberry.field(description="The child's node key")
    task_id: strawberry.ID | None = strawberry.field(
        description="The task that made this step, if any: a rekuest task ID. For a file link, the link's own task when it records one; otherwise, and for every derivation, the task that made the child"
    )
    transformation_kind: enums.TransformKind | None = strawberry.field(
        description="(DERIVATION) The kind of the edge's map. UNMAPPABLE where the lineage is recorded but no geometry survived"
    )
    value_relation: enums.ValueRelation | None = strawberry.field(
        description="What the step did to the values, if stated"
    )
    annotation_id: strawberry.ID | None = strawberry.field(
        description="(DERIVATION) The shape the child was computed along or within, if the derivation named one. Root a walk at it (`kind: ANNOTATION`) for the shape's own lineage"
    )
    label: int | None = strawberry.field(
        description="(DERIVATION from a shape) The label value the shape became in the child, when the child is a label map of shapes",
    )
    annotation_relation: enums.AnnotationRelation | None = strawberry.field(
        description="(SHAPE_DERIVATION) How the child shape was made from the parent shape"
    )
    origin: enums.Origin | None = strawberry.field(
        description="(DERIVATION, SHAPE_DERIVATION, JUDGED_ON) COMPUTED by a function or JUDGED by a person"
    )
    role: str | None = strawberry.field(
        description="(DERIVATION) The part the parent played, in the word of the app that made the child: `traced_on`, `corrected`"
    )
    shape_count: int | None = strawberry.field(
        description="(JUDGED_ON) How many of the child's shapes were judged on the parent"
    )
    judged_roles: list[LineageJudgedRole] = strawberry.field(
        description="(JUDGED_ON) What the parent was to those shapes, per role and app: traced on, or merely visible. A shape counts once per entry"
    )
    primary: bool = strawberry.field(
        description="(DERIVATION) Whether this is the child's primary parent: the first edge its creator declared, the one that places it"
    )
    action: LineageAction | None = strawberry.field(
        description="The action (function) its task ran. Null without a task, or for a task recorded before rekuest named actions in its tokens"
    )
    source_lens: strawberry.ID | None = strawberry.field(
        description="The parent's lens this step was computed from -- the one whose space a derivation lands in, the whole lens for an export -- always one of the parent's `lenses`. Null when the parent is a file"
    )


@kante.type(
    description=(
        "The directed lineage around one container or file: `up` hops of what it was made from and `down` hops of what was made from it, files included. Unlike "
        "`lineageGraph`, which returns the whole undirected derivation component, this never turns sideways -- a node's siblings appear once its parent is walked from"
    )
)
class Lineage:
    root: strawberry.ID = strawberry.field(description="The root's node key")
    nodes: list[LineageNode] = strawberry.field(
        description="Every node reached, the root included, nearest-upstream first"
    )
    edges: list[LineageEdge] = strawberry.field(
        description="Every edge between two of `nodes`"
    )
    truncated: bool = strawberry.field(
        description="Whether the walk stopped at `limit` before reaching its depth"
    )


@kante.type(description="An action the organization's tasks ran, and how often")
class CreatingAction:
    hash: str = strawberry.field(
        description="The action's hash, as `LineageStepInput.action` takes it"
    )
    name: str | None = strawberry.field(
        description="Its name when a task last ran it, if the token said"
    )
    count: int = strawberry.field(description="How many tasks ran it here")


@kante.type(
    description="A key an app release has created derived data with: one word of its vocabulary"
)
class DerivationKeyUse:
    app: str | None = strawberry.field(
        description="The app's identifier; null for data made through no known client"
    )
    release: str | None = strawberry.field(description="The app's release")
    key: scalars.DerivationKey = strawberry.field(description="The key")
    kinds: list[str] = strawberry.field(
        description="What it made under this key, by type name (`ArrayDataset`)"
    )
    actions: list[str] = strawberry.field(
        description="The actions whose tasks made it, by name; empty when made without a task"
    )
    count: int = strawberry.field(description="How many it made")


@kante.type(
    description="What a step of a lineage path can ask anywhere in the organization"
)
class LineageStepOptions:
    apps: list["CreatingApp"] = strawberry.field(
        description="The apps any of its data was made with, most first"
    )
    actions: list[CreatingAction] = strawberry.field(
        description="The actions its tasks ran, most first"
    )


@kante.type(
    description="An app the organization's data was made with, and how much of it"
)
class CreatingApp:
    identifier: str = strawberry.field(
        description="The app's identifier, as `RootFilter.app` takes it"
    )
    count: int = strawberry.field(
        description="How many it made: of what `roots` lists, or of the asked kind"
    )


@kante.type(description="One thing made from a `descendants` root, as a tile names it")
class DescendantNode:
    key: strawberry.ID = strawberry.field(
        description="`<kind>:<id>`, the same key `lineage` gives it"
    )
    kind: LineageNodeKind = strawberry.field(description="What it is")
    id: strawberry.ID = strawberry.field(
        description="Its ID, as its own query takes it"
    )
    name: str = strawberry.field(
        description="Its name; a mesh or network collection without one is named by its store's key"
    )
    depth: int = strawberry.field(description="Hops below the root, at its nearest")
    parent: strawberry.ID = strawberry.field(
        description="The key of what it was made from on its nearest path to the root -- the root's own key one hop down -- so the nodes read as a tree"
    )


@kante.type(
    description="What was made from one root: its descendants, without the edges, lenses or arrays `lineage` carries"
)
class Descendants:
    root: strawberry.ID = strawberry.field(description="The root's node key")
    nodes: list[DescendantNode] = strawberry.field(
        description="Everything made from the root within `down` hops, nearest first, each once"
    )
    more: bool = strawberry.field(
        description="Whether something made from it was left out -- past `down`, past `fanout` or past the shared `limit`. `lineage` rooted here walks on"
    )


@kante.type(
    description="A piece of parentless data: nothing it was made from is recorded, so it is where a lineage starts"
)
class RootNode:
    key: strawberry.ID = strawberry.field(
        description="`<kind>:<id>`, the same key `lineage` gives it"
    )
    kind: LineageNodeKind = strawberry.field(description="What it is")
    id: strawberry.ID = strawberry.field(
        description="Its ID, as its own query takes it"
    )
    name: str = strawberry.field(
        description="Its name; a mesh or network collection without one is named by its store's key"
    )
    created_at: datetime.datetime | None = strawberry.field(
        description="When it was created"
    )


@kante.type(description="A lineage node, named")
class LineageRef:
    key: strawberry.ID = strawberry.field(
        description="`<kind>:<id>`, the key `lineage` gives it"
    )
    kind: LineageNodeKind = strawberry.field(description="What it is")
    id: strawberry.ID = strawberry.field(
        description="Its ID, as its own query takes it"
    )
    name: str = strawberry.field(description="Its name")
    derivation_key: scalars.DerivationKey | None = strawberry.field(
        description="What the app that made it calls this output (`mask`); `root` on a root. Null for a file, a shape and what carries none",
    )


@kante.type(
    description="A value measured from data: the child of a MEASURED derivation edge -- a table of per-object intensities, a length, a count, a trace"
)
class MeasuredNode:
    key: strawberry.ID = strawberry.field(
        description="`<kind>:<id>`, the key `lineage` gives it"
    )
    kind: LineageNodeKind = strawberry.field(description="What it is")
    id: strawberry.ID = strawberry.field(
        description="Its ID, as its own query takes it"
    )
    name: str = strawberry.field(description="Its name")
    derivation_key: scalars.DerivationKey | None = strawberry.field(
        description="What the app that made it calls this output (`mask`); `root` on a root. Null for a file, a shape and what carries none",
    )
    root: strawberry.ID = strawberry.field(
        description="The key of the start it is listed under"
    )
    source: LineageRef = strawberry.field(
        description="What it was measured from: the start itself, or (`viaDerived`) something made from it"
    )

    @classmethod
    def of(cls, measured) -> "MeasuredNode":  # noqa: ANN001 -- core.logic.measured.Measured; the types module imports no logic
        def ref(node) -> LineageRef:  # noqa: ANN001
            return LineageRef(
                key=strawberry.ID(node.key),
                kind=LineageNodeKind(node.kind),
                id=strawberry.ID(str(node.pk)),
                name=node.name,
                derivation_key=node.derivation_key,
            )

        node = measured.node
        return cls(
            key=strawberry.ID(node.key),
            kind=LineageNodeKind(node.kind),
            id=strawberry.ID(str(node.pk)),
            name=node.name,
            derivation_key=node.derivation_key,
            root=strawberry.ID("{}:{}".format(*measured.root)),
            source=ref(measured.source),
        )


@kante.type(
    description="A source dataset and a dataset made from it along `derivedPairs`' steps: one training pair"
)
class DerivedPair:
    source: Annotated["ArrayDataset", strawberry.lazy("core.types.array_dataset")] = (
        strawberry.field(description="The dataset `sources` admitted")
    )
    derived: Annotated["ArrayDataset", strawberry.lazy("core.types.array_dataset")] = (
        strawberry.field(description="What the last step admitted, made from `source`")
    )
    source_lens: (
        Annotated["ArrayLens", strawberry.lazy("core.types.array_dataset")] | None
    ) = strawberry.field(
        description="The lens of `source` the first step was computed from -- a channel, a crop, or the whole dataset. Null when that hop was no derivation edge"
    )

    @strawberry.field(
        description="Where `derived`'s voxels land on `sourceLens` (the whole source when null), composed. Computed per pair: ask only when needed"
    )
    async def placement(
        self, info: Info
    ) -> Annotated["LensPlacement", strawberry.lazy("core.types.coords")] | None:
        from core import models
        from core.logic import space_graph
        from core.types.coords import LensPlacement

        # The fields hold the rows the resolver found; strawberry resolves them as types.
        source = cast("models.ArrayDataset", self.source)
        derived = cast("models.ArrayDataset", self.derived)
        source_lens = cast("models.ArrayLens | None", self.source_lens)

        def place() -> "LensPlacement | None":
            target = (
                source_lens
                or models.ArrayLens.objects.filter(dataset=source, slices=[])
                .order_by("pk")
                .first()
            )
            if target is None or derived.coordinate_system is None:
                return None
            return LensPlacement.of(
                space_graph.placement_onto(info, derived.coordinate_system, target)
            )

        return await sync_to_async(place)()
