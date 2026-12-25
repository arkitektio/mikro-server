import uuid
from typing import Annotated, Any, cast

import arkitekt_datalayer.mutations as datalayer_mutations
import arkitekt_datalayer.scalars as datalayer_scalars
import kante
import strawberry
import strawberry_django
from arkitekt_datalayer.datalayer import load_config
from arkitekt_service import rich_text
from arkitekt_service.collaborations import graphql as collaboration_types
from arkitekt_service.comments import graphql as comment_types
from arkitekt_service.graphql import (
    CollaborationGate,
    TelemetryExtension,
    annotate_schema,
)
from authentikate import models as ak_models
from authentikate.strawberry import AuthExtension, AuthSubscribeExtension
from authentikate.strawberry.extension import AuthentikateExtension
from django.db.models import Model, QuerySet
from kante.types import Info
from koherent import models as koherent_models
from koherent.strawberry.extension import KoherentExtension
from strawberry import ID as StrawberryID
from strawberry.schema.config import StrawberryConfig
from strawberry_django.fields.field import StrawberryDjangoField
from strawberry_django.optimizer import DjangoOptimizerExtension
from strawberry_django.pagination import OffsetPaginationInput

from atlas import mutations as atlas_mutations
from atlas import types as atlas_types
from chart import filters as chart_filters
from chart import mutations as chart_mutations
from chart import types as chart_types
from core import filters, models, mutations, order, queries, subscriptions, types
from core import scalars as core_scalars
from core.input_unions import unionElementOf
from core.inputs.coords import derived_from_union_types, transform_union_types
from core.inputs.file_link import file_link_union_types
from core.inputs.identification import identification_union_types
from core.logic import file_duplicates
from core.render.layer.constants import layer_render_node_types
from core.render.layer.inputs import color_by_union_types
from core.scoping import for_org, get_for_org
from core.types._shared import build_prescoped_queryset
from core.types.attribute_plans import sample_step_types
from core.types.auth import Trash
from core.types.coords import transformation_types
from core.types.layers import layer_types
from core.types.lenses import lens_types
from core.types.recording import recorded_block_types
from embeddings.strawberry import scalar_map as embedding_scalars
from emkit.inputs import hardware_union_types as em_hardware_union_types
from emkit.types import hardware_types as em_hardware_types
from entity import archive_mutations as entity_archive
from entity import design_mutations as entity_design
from entity import feature_options as entity_feature_options
from entity import filters as entity_filters
from entity import graph as entity_graph
from entity import identity_types
from entity import marking as entity_marking
from entity import models as entity_models
from entity import mutations as entity_mutations
from entity import roots as entity_roots
from entity import storage_mutations as entity_storage
from entity import subjects as entity_subjects
from entity import tags as entity_tags
from entity import trash_api as entity_trash
from entity import types as entity_types
from entity import vocabulary as entity_vocabulary
from entity.identity_types import IdentitySupport
from grid import filters as grid_filters
from grid import mutations as grid_mutations
from grid import types as grid_types
from kanne_server import scalars as kanne_scalars
from lightpath.constants import interface_types
from lightpath.inputs.types import element_union_types
from mikro_server.contract import (
    ADMIN,
    ANNOTATOR,
    CURATOR,
    CUSTODIAN,
    DELETE_OWN,
    EDITOR,
    IDENTITIES,
)
from mikro_server.logs import QuietErrorsSchema
from mikro_server.service import service as mikro_service
from mrkit.inputs import (
    hardware_union_types,
    step_union_types,
)
from mrkit.types import hardware_types, step_types
from optikit.path_unions import light_path_union_types
from recordkit import filter_inputs
from recordkit.inputs import recording_union_types
from visualization import mutations as visualization_mutations
from visualization import queries as visualization_queries

ID = Annotated[
    StrawberryID, strawberry.argument(description="The unique identifier of an object")
]


def field(scope: str = "mikro_read", **kwargs: Any) -> Any:  # noqa: ANN401 -- as strawberry_django.field: the value of `x: T = field()`
    "A field an app needs ``scope`` for (``mikro_read``, unless it says otherwise)."
    return strawberry_django.field(extensions=[AuthExtension(scopes=[scope])], **kwargs)


class CreatedByCallerField(StrawberryDjangoField):
    """A list field narrowed to rows the caller created -- the `my*` fields.

    A field class rather than a resolver, because a resolver makes strawberry_django drop the
    filters/ordering/pagination arguments. Organization scoping still comes from the type's
    ``get_queryset``, which the parent runs.
    """

    def get_queryset(
        self, queryset: QuerySet[Model], info: Info, **kwargs: Any
    ) -> QuerySet[Model]:
        # Narrow before the parent paginates: a sliced queryset can no longer be filtered.
        return super().get_queryset(
            queryset.filter(creator=info.context.request.user), info, **kwargs
        )


class ActiveListField(StrawberryDjangoField):
    """A list field leaving archived rows out, unless its ``archived`` filter asks for them."""

    def get_queryset(
        self, queryset: QuerySet[Model], info: Info, **kwargs: Any
    ) -> QuerySet[Model]:
        asked = getattr(kwargs.get("filters"), "archived", strawberry.UNSET)
        if asked in (None, strawberry.UNSET):
            queryset = queryset.filter(archive__isnull=True)
        return super().get_queryset(queryset, info, **kwargs)


class AnnotationByIdField(StrawberryDjangoField):
    """``annotation(id:)``, which also finds a shape by the UUID that was its id before 0017.

    A shape's pk was a UUID until migration 0017, and ids handed out then live on outside
    mikro (a task's args, a copied link, rekuest's records). A UUID is never an integer pk,
    so an id that parses as one is looked up as the shape's ``uuid`` instead.
    """

    def get_queryset(
        self, queryset: QuerySet[Model], info: Info, **kwargs: Any
    ) -> QuerySet[Model]:
        raw = kwargs.get("id")
        if raw not in (None, strawberry.UNSET) and not str(raw).isdigit():
            try:
                legacy = uuid.UUID(str(raw))
            except ValueError:
                pass  # neither: the pk filter below finds nothing
            else:
                queryset = queryset.filter(uuid=legacy)
                kwargs = {**kwargs, "id": strawberry.UNSET}
        return super().get_queryset(queryset, info, **kwargs)


def mutation(
    scope: str = "mikro_write",
    roles: list[str] | None = None,
    guests: bool = False,
    **kwargs: Any,
) -> Any:  # noqa: ANN401 -- the class attribute it becomes says its type
    """A write: an app needs ``scope`` for it, a member one of ``roles`` (``mikro_editor`` unless it says
    otherwise; ``mikro_admin`` holds every role).

    ``guests`` opens it to guests of the organization holding the roles in one of their collaborations:
    the resolver then checks its target is in such a collaboration (``require_in_collaboration``).
    """

    return strawberry_django.mutation(
        extensions=[
            AuthExtension(
                scopes=[scope], any_role_of=roles or [EDITOR], allow_scoped=guests
            )
        ],
        **kwargs,
    )


def lens_mutation(**kwargs: Any) -> Any:  # noqa: ANN401 -- the class attribute it becomes says its type
    """A mutation that answers the lens making a selection: a read, for whoever may see what it selects over.

    A lens is a function of its container and its selection. The row only gives that an id, and changes
    nothing anyone made.
    """
    return strawberry_django.mutation(
        extensions=[AuthExtension(scopes=["mikro_read"])], **kwargs
    )


def access_mutation(**kwargs: Any) -> Any:  # noqa: ANN401 -- the class attribute it becomes says its type
    """A mutation that hands out read credentials: a read, for whoever may see what it reads."""
    return kante.django_mutation(
        extensions=[AuthExtension(scopes=["mikro_read"])], **kwargs
    )


#: The collaborations of mikro's objects, which a guest of the organization is granted.
collaboration_api = collaboration_types.resolvers(
    fetch=lambda model, id, info: get_for_org(model, info, id=id)
)


def _moderates(info: Info) -> bool:
    roles = getattr(info.context.request.membership, "roles", None) or []
    return ADMIN in roles or CURATOR in roles


def _commented(model: type[Model], id: object, info: Info) -> Model:
    """What a comment is on; an entity's are withheld from a user blind to it, as its name is."""
    from entity import blinding

    found = get_for_org(model, info, id=id)
    if (
        isinstance(found, entity_models.Entity)
        and found.pk in blinding.view_of(info).codes
    ):
        raise PermissionError("Comments on a blinded entity are withheld")
    return found


def _visible_comments(info: Info, found: QuerySet[Any]) -> QuerySet[Any]:
    """A feed without the comments on entities the user is blind to: `_commented`'s rule, in SQL."""
    from django.contrib.contenttypes.models import ContentType

    from entity import blinding

    blind = blinding.view_of(info).codes
    if not blind:
        return found
    return found.exclude(
        content_type=ContentType.objects.get_for_model(entity_models.Entity),
        object_id__in=[str(pk) for pk in blind],
    )


#: Comments on what declares them (`comments = Comments()`); curators and admins moderate.
comment_api = comment_types.resolvers(
    fetch=_commented, moderates=_moderates, visible=_visible_comments
)
#: Whoever may comment: every member role.
COMMENTERS = [ANNOTATOR, EDITOR, CURATOR]


def upload_mutation(**kwargs: Any) -> Any:  # noqa: ANN401 -- the class attribute it becomes says its type
    """A mutation that hands out (or finishes) upload credentials: gated by ``datalayer.upload_roles``.

    Holding any one of the configured roles is enough. Read once, at schema build -- a change to
    the config takes a restart, like every other setting.
    """
    roles = load_config().upload_roles or [EDITOR]
    return kante.django_mutation(
        extensions=[AuthExtension(scopes=["mikro_write"], any_role_of=roles)], **kwargs
    )


def subscription(**kwargs: Any) -> strawberry.subscription:
    """A subscription: what it streams is read, so an app needs ``mikro_read`` for it."""
    return strawberry.subscription(
        extensions=[AuthSubscribeExtension(scopes=["mikro_read"])], **kwargs
    )


def describe_object(info: Info, identifier: str, id: ID) -> list[types.DescriptorValue]:
    declared = mikro_service.structure_for(identifier)
    if declared is None or not isinstance(declared.model, type):
        return []
    hosted = build_prescoped_queryset(
        info, declared.model.objects.filter(pk=id)
    ).first()
    if hosted is None:
        return []
    return [
        types.DescriptorValue(key=key, value=value)
        for key, value in declared.describe(hosted).items()
    ]


@strawberry.type
class Query:
    describe: list[types.DescriptorValue] = field(
        resolver=describe_object,
        description="The descriptors of one object by its structure's identifier, as a port's `requires` and a runtime formula read them. Empty for an unknown identifier, or an object the organization cannot see.",
    )

    tasks: list[types.Task] = field(
        description="List the Rekuest tasks under which objects were created or changed"
    )
    folders: list[types.Folder] = field(
        description="List folders (collections of images, files and tables)"
    )
    myfolders: list[types.Folder] = field(
        field_cls=CreatedByCallerField,
        description="List folders created by the current user",
    )

    scenes: list[types.Scene] = field(
        description="List scenes (compositions of layers over array datasets)"
    )
    scene: types.Scene = field(description="Get a single scene by ID")

    layers: list[types.Layer] = field(
        filters=filters.LayerFilter,
        ordering=order.LayerOrder,
        pagination=True,
        description="List layers placed in scenes (a heterogeneous list of layer kinds)",
    )
    layer: types.Layer = field(description="Get a single layer by ID")
    mesh_object: types.MeshObject = field(
        resolver=queries.mesh_object,
        description="One object of a mesh collection, by its id in the collection's object catalog: what was computed from that one surface (`derivedResidents`)",
    )
    preview_layer: types.Layer = field(
        resolver=queries.preview_layer,
        description=(
            "The layer a create mutation would make, built and not saved: every field resolves as it would on the saved layer -- `asAffine`, `pathToWorld`, the "
            "kind's render columns -- and nothing is written. Refused for exactly the reasons the create would refuse it. Its `id` is negative and names no row; "
            "keep it by sending the same input to the create. What a viewer draws while it stages a layer it has not decided to keep"
        ),
    )
    preview_scene: types.Scene = field(
        resolver=queries.preview_scene,
        description=(
            "The scene `createSceneFromCoordinateSystem` would make, built and not saved: the layers its policy would materialize from what lives in or is registered into the "
            "coordinate system, each resolving as it would on the saved scene -- its render columns, and its `asAffine` and `pathToWorld` into that coordinate system. Refused for "
            "exactly the reasons the create would refuse it. The scene's and the layers' ids are negative and name no rows, so `layers` takes no filters, ordering or pagination "
            "here; keep it by sending the same input to `createSceneFromCoordinateSystem`. No scene, layer or edge is written, and `defaultFor` nominates nothing. The lenses the "
            "layers draw through are real: a lens is one row per selection, shared by every scene, so a channel's lens is found or made as the create would. What a viewer draws "
            "of a space that is in no scene yet -- one side of a registration it has not decided to keep"
        ),
    )

    comments_for: list[comment_types.Comment] = field(
        resolver=comment_api.comments_for,
        description="The threads on an object (an entity, kind, event, protocol, project, dataset, annotation or collection), oldest first: comments answering none, each with its replies. `resolved` keeps open (false) or resolved (true) ones",
    )
    comments: list[comment_types.Comment] = field(
        resolver=comment_api.comments,
        description="Comments on every object you may see, replies included, newest first: what was said lately, each naming the object it is on",
    )
    comment_count: int = field(
        resolver=comment_api.comment_count,
        description="How many comments `comments` would list",
    )
    mentioning_me: list[comment_types.Comment] = field(
        resolver=comment_api.mentioning_me,
        description="The comments mentioning the caller, newest first",
    )
    collaborations: list[collaboration_types.Collaboration] = field(
        resolver=collaboration_api.collaborations,
        description="List the organization's collaborations: what a guest granted one sees of it (a guest: the collaborations granted to them)",
    )
    collaboration: collaboration_types.Collaboration = field(
        resolver=collaboration_api.collaboration,
        description="Get what mikro holds in a collaboration, by its key (lok's)",
    )
    collaborations_stats: collaboration_types.CollaborationStats = field(
        resolver=collaboration_api.collaborations_stats,
        description="Count the collaborations `collaborations` lists, and the objects in them",
    )

    charts: list[chart_types.Chart] = field(
        description="List charts (compositions of data laid out along one metric axis)"
    )
    chart: chart_types.Chart = field(description="Get a single chart by ID")

    chart_layers: list[chart_types.ChartLayer] = field(
        filters=chart_filters.ChartLayerFilter,
        ordering=chart_filters.ChartLayerOrder,
        pagination=True,
        description="List layers drawn in charts (a heterogeneous list of layer kinds)",
    )
    chart_layer: chart_types.ChartLayer = field(
        description="Get a single chart layer by ID"
    )

    grids: list[grid_types.Grid] = field(
        description="List grids (compositions laying out the members of one or two enumerating axes: a heatmap of genes against cells, a table's cells against channels)"
    )
    grid: grid_types.Grid = field(description="Get a single grid by ID")

    grid_layers: list[grid_types.GridLayer] = field(
        filters=grid_filters.GridLayerFilter,
        ordering=grid_filters.GridLayerOrder,
        pagination=True,
        description="List layers drawn in grids (a heterogeneous list of layer kinds)",
    )
    grid_layer: grid_types.GridLayer = field(
        description="Get a single grid layer by ID"
    )

    scalar_datasets: list[types.ScalarDataset] = field(
        description="List scalar datasets: single values (a quantity or a code), each derived from what it was computed from"
    )
    scalar_dataset: types.ScalarDataset = field(
        description="Get a single scalar dataset by ID"
    )

    entity_kinds: list[entity_types.EntityKind] = field(
        description="List the kinds of things (Animal, Cell, MAP2)"
    )
    entity_kind: entity_types.EntityKind = field(description="Get a kind by ID")
    kind_tags: list[entity_tags.KindTag] = field(
        resolver=entity_tags.kind_tags,
        description="The words kinds are filed under (`antibody`), most used first: what a protocol role can admit besides kinds",
    )
    entities: list[entity_types.Entity] = field(
        description="List entities: the things data is about and protocols happen to"
    )
    entity: entity_types.Entity = field(description="Get an entity by ID")
    identity_support: IdentitySupport = strawberry_django.field(
        resolver=entity_mutations.identity_support,
        extensions=[AuthExtension(scopes=["mikro_read"])],
        description="Whether this server stores identities (off: pseudonymised), and whether you may see them",
    )
    relation_types: list[entity_types.RelationType] = field(
        description="List relation types: the curated ways entities relate (Synapses onto, Littermate of)"
    )
    relation_type: entity_types.RelationType = field(
        description="Get a relation type by ID"
    )
    relations: list[entity_types.Relation] = field(
        description="List relations between entities; archived ones (their source's kind no longer relates that way) are left out"
    )
    measured_array_datasets: list[types.ArrayDataset] = field(
        filters=entity_filters.MeasuredArrayDatasetFilter,
        description="List array datasets, filtered also by what they are about: `about` takes an entity filter (what underwent which protocol with what applied, where it is stored, ...)",
    )
    storages: list[entity_types.Storage] = field(
        description="List storages: where things are kept (rooms, freezers, racks, boxes)"
    )
    storage: entity_types.Storage = field(description="Get a storage by ID")
    storage_types: list[entity_types.StorageType] = field(
        description="List storage types: templates for storage (`9×9 cryobox`)"
    )
    storage_type: entity_types.StorageType = field(
        description="Get a storage type by ID"
    )
    placements: list[entity_types.Placement] = field(
        description="List placements: where entities are (`current`) and were"
    )
    placement: entity_types.Placement = field(description="Get a placement by ID")
    instance_mentions: list[entity_types.InstanceMention] = field(
        description="List instance mentions: data about a thing (MEASURES) or showing where it is (MARKS)"
    )
    class_mentions: list[entity_types.ClassMention] = field(
        description="List class mentions: data showing a kind (LABELS) or one of it (CLASSIFIES)"
    )
    protocols: list[entity_types.Protocol] = field(description="List protocols")
    protocol: entity_types.Protocol = field(description="Get a protocol by ID")
    events: list[entity_types.Event] = field(
        description="List events: procedures done, measurements taken, and what happened on its own"
    )
    event: entity_types.Event = field(description="Get an event by ID")
    planned_events: list[entity_types.PlannedEvent] = field(
        description="The lab calendar: plans, soonest first unless ordered otherwise"
    )
    planned_event: entity_types.PlannedEvent = field(description="Get a plan by ID")
    setup_schedule = field(
        resolver=entity_types.setup_schedule,
        description="A setup's calendar from `start` to `end` (at most 92 days): when it is open, what takes it (plans, recorded events, blocks), and the free windows of at least `minimumMinutes`",
    )
    schedule_templates: list[entity_types.ScheduleTemplate] = field(
        description="Reusable experiment timelines"
    )
    schedule_template: entity_types.ScheduleTemplate = field(
        description="Get a schedule template by ID"
    )
    projects: list[entity_types.Project] = field(
        description="List projects: pieces of work and the entities they cover. Archived ones only with the `archived` filter",
        field_cls=ActiveListField,
    )
    project: entity_types.Project = field(description="Get a project by ID")
    kind_options = field(
        resolver=entity_feature_options.kind_options,
        description="The kinds a place (a dataset, a shape) may be a thing of, best first: what it is now, kinds linked lately from places like it, kinds of things made around its acquisition",
    )
    thing_options = field(
        resolver=entity_feature_options.thing_options,
        description="The things of one kind a place may be of, best first: what it is now, linked lately, made around its acquisition (nearest first), then the newest",
    )
    next_thing_name = field(
        resolver=entity_feature_options.next_thing_name,
        description="A name for a new thing of a kind: its label and the next number (`Sample 13`)",
    )
    feature_options = field(
        resolver=entity_feature_options.feature_options,
        description="The features of things a place (a dataset, a shape: its identifier and id) may link to, as `soma of Neuron 7`, matching every word typed",
    )
    kind_contains_proposals = field(
        resolver=entity_mutations.kind_contains_proposals,
        description="Proposals that a kind's things hold another kind, newest first; by default the open ones, which curators decide",
    )
    kind_features = field(
        resolver=entity_marking.kind_features,
        description="Features of kinds, each naming its kind: for a shape about to be drawn, those declared for it (`annotationKind`) of the structure kinds inside the specimen where it is drawn (`markableIn`)",
    )
    marking_options = field(
        resolver=entity_marking.marking_options,
        description="Before a shape is drawn: the features of the STRUCTUREs inside a sample whose kind declares them for a shape of `annotationKind` (a feature taking anything is not offered for it), as `soma of Neuron 7`, matching every word typed. The sample is `within`, or the one the data under `start` measures (the nearest, most specific; several are refused, naming them; none lists nothing). A feature whose linkables require descriptors is judged on what the shape will be: its kind, and the axes of its collection when `start` is a collection or a shape in one. Marked here (the collection's shapes), then marked lately, then newest; a feature that is ONE and marked is `taken` and last",
    )
    readout_table = field(
        resolver=entity_types.readout_table,
        description="A project's readout read now: one row per member (a slot's), one value per measure, with warnings where a value is missing or doubtful; TABLE columns come as each member's plan, whose rows are the table's rows. Values are worked out on every read; a blinded user reads it coded. Paged by member",
    )
    readout_values = field(
        resolver=entity_types.readout_values,
        description="What a readout column can read for the slot's members (up to 200 looked at): down `path`, the scalar keys and table columns found where it ends, and what its next step can ask; `inside` the data, the scalar keys of the shapes that are a kind's feature, and their count (MARKS). With how many members have each",
    )
    scalar_keys = field(
        resolver=entity_vocabulary.scalar_keys,
        description="The scalar keys in use in the organization, one option per key, unit and quantity-or-code, with how often, how often judged, which apps and which codes. Near `annotation` first (on it, on shapes that are the same kind's feature, in its collection), then most used. What a person picks a key from",
    )
    blinding_leaks = field(
        resolver=entity_types.blinding_leaks,
        description="(Its owner) Data about a project's members whose name holds a word of its condition -- a group's name, what decides it, what a blinded protocol recorded -- matched word by word: what to rename before a blinded user reads it",
    )
    preview_project_design = field(
        resolver=entity_design.preview_project_design,
        description="What a project design would do: how full each slot, how big each group, how many subjects unassigned or in conflict, or why it would be refused. Worked out and rolled back; nothing is saved",
    )
    channel_labelling = field(
        resolver=entity_types.channel_labelling,
        description="What each channel of a dataset shows, computed from its stains: its fluorophore (asserted, named or matched by spectrum) and where the reagents' bonds lead from it. Nothing is stored; a contradicting LABELS is reported",
    )
    lookup_kinds = field(
        resolver=entity_types.lookup_kinds,
        description="Search a public database (PubChem, UniProt, FPbase, Antibody Registry) for entries to name a kind by, with the facts they bring: structure, peaks, host and target. Nothing is stored",
    )
    atlases: list[atlas_types.Atlas] = field(
        description="List atlases: shared frames with their volumes and structure tables"
    )
    atlas: atlas_types.Atlas = field(description="Get an atlas by ID")
    preview_entity_atlas = field(
        resolver=atlas_mutations.preview_entity_atlas,
        description="An entity in its atlas, built and not saved: the atlas's template and annotation, the regions its tree's data claims lit, and that data drawn where it is placed in the frame",
    )
    suggested_atlases = field(
        resolver=atlas_mutations.suggested_atlases,
        description="Atlases of the species of what a dataset measures, or of an entity, found up its part_of chain; the one its subject's other data is registered in comes first",
    )

    # Unoptimized: the optimizer cannot follow a polymorphic interface to its kinds' own tables.
    lenses: list[types.Lens] = field(
        filters=filters.LensFilter,
        ordering=order.LensOrder,
        pagination=True,
        disable_optimization=True,
        description="List lenses: selections over array datasets (by slices) and over tables, sparse datasets, meshes, networks and annotation collections (by windows), a heterogeneous list of lens kinds",
    )
    lens: types.Lens = field(
        disable_optimization=True, description="Get a single lens of any kind by ID"
    )

    array_datasets: list[types.ArrayDataset] = field(
        description="List array datasets (N-dimensional arrays with named dimensions and anchored metadata)"
    )
    array_dataset: types.ArrayDataset = field(
        description="Get a single array dataset by ID"
    )

    data_arrays: list[types.DataArray] = field(
        description="List data arrays (the multiscale zarr arrays backing array datasets)"
    )
    data_array: types.DataArray = field(description="Get a single data array by ID")

    coordinate_anchors: list[types.CoordinateAnchor] = field(
        description="List coordinate anchors (the hubs pinning metadata spokes to coordinates of an array, table or sparse dataset)"
    )

    annotations: list[types.Annotation] = field(
        description="List annotations (human-drawn shapes, each in its collection's coordinate system)"
    )
    annotation: types.Annotation = field(
        description="Get a single annotation by ID (or by the UUID that was its ID before shapes got integer ids)",
        field_cls=AnnotationByIdField,
    )

    annotation_collections: list[types.AnnotationCollection] = field(
        description="List annotation collections (named sets of human-drawn shapes, each owning the coordinate system they are drawn in)"
    )
    annotation_collection: types.AnnotationCollection = field(
        description="Get a single annotation collection by ID"
    )

    nearest_annotations = field(
        resolver=queries.nearest_annotations,
        description="The k annotations of one collection nearest to a point, by cube distance between the point and each annotation's intrinsic bounding box (GiST-accelerated; 0 inside the box). Scoped to one collection because boxes only compare within one frame; the point is in the collection's nearest-intrinsic space, in its coordinate order",
    )

    coordinate_systems: list[types.CoordinateSystem] = field(
        description="List coordinate systems (the nodes of the RFC-5 coordinate graph)"
    )
    coordinate_system: types.CoordinateSystem = field(
        description="Get a single coordinate system by ID"
    )

    transformations: list[types.Transformation] = field(
        filters=filters.TransformationFilter,
        ordering=order.TransformationOrder,
        pagination=True,
        description="List transformations (the directed edges of the coordinate graph). Compose them client-side; the server never resolves a path to world, because the same dataset can sit in two scenes under two registrations",
    )
    transformation: types.Transformation = field(
        description="Get a single transformation by ID"
    )

    visualization_options = field(
        resolver=visualization_queries.visualization_options,
        description="Every space a lens could be shown in -- its own first, then the spaces it is registered into, nearest first -- with what it would be shown as in each (a chart, a grid, a scene) or why nothing can be, and which one `autoVisualize` takes when given the lens alone. Makes nothing",
    )

    coordinate_graph = field(
        resolver=queries.coordinate_graph,
        description="Walk the coordinate graph out from one system: every coordinate system it reaches and every edge between them. Reachability is undirected (an edge pointing into the system relates to it as much as one pointing out), the edges keep their true direction, and nothing is composed -- what the list queries cannot answer is 'which edges relate to *this* one', because relatedness is transitive and a filter is not",
    )

    lineage_graph = field(
        resolver=queries.lineage_graph,
        description="Walk the *derivation* edges out from one container and return its provenance component: everything this data was computed from, everything computed from it, transitively in both directions, and the edges between them. Distinct from `coordinateGraph`, which walks every edge touching a space -- a registration there drags in every other dataset registered into the same world, which is a neighbourhood rather than a lineage. Nodes are containers, not spaces: a dataset's grid, its levels and its lenses are one node in a provenance story. Kind-blind, so an UNMAPPABLE edge is included and is the point -- that is how a measurement table hangs off the mask it was measured from; filter on `kind` for the chain that actually places things. Root it at any container's coordinate system",
    )

    lineage = field(
        resolver=queries.lineage,
        description="The directed lineage around one container or file: `up` hops of what it was made from and `down` hops of what was made from it, with the tasks that made each step and the files it was ingested from or exported to. One recursive walk per direction, so the cost follows the lineage and not the organization. A node whose hops were cut off -- by depth, by `fanout` per node or by `limit` overall -- says so in `hasMoreUp`/`hasMoreDown`; walk again rooted there to continue. Unlike `lineageGraph` it never turns sideways: a node's siblings appear once its parent is walked from. `judgedShapes` adds what a person drew on the data: one JUDGED_ON edge per collection holding shapes judged on one of its lenses",
    )

    derived_lineage = field(
        resolver=queries.derived_lineage,
        description="What was made from one container or file along a path: the graph `lineage` draws (`up: 0`), of only the nodes on a way down from it that meets `steps` in order -- each step's matches (`LineageNode.steps`) and every node between them -- with every edge among them. A step matches a node any number of hops below the previous step's (unless `direct`), so a file's conversion or a pyramid level in between needs no step of its own. No steps: everything made from it. `depth` bounds the whole way, `limit` the nodes drawn (nearest first; `truncated` says so). `judgedShapes` as on `lineage`; a step asking for JUDGED implies it",
    )

    lineage_manifest = field(
        resolver=queries.lineage_manifest,
        description="What an export of some roots would vouch for: every node below them for `down` hops and everything above them, each with its statement and digest, and why any of it cannot be exported yet (bytes not hashed, a digest not final). Nothing is signed or stored",
    )
    trusted_hubs = field(
        resolver=queries.trusted_hubs,
        description="The hubs whose signed lineage this organization believes",
    )
    plan_import = field(
        resolver=queries.plan_import,
        description="Check a signed lineage envelope against the organization's trusted hubs and say, node by node, what is held here already (by the digest of its bytes, never by name), what is new and what is only named. Refused unless a pinned key of the hub it speaks for signed it. Nothing is imported",
    )
    lineage_exports = field(
        resolver=queries.lineage_exports,
        description="The organization's signed lineage exports, newest first",
    )
    derivation_keys = field(
        resolver=queries.derivation_keys,
        description="The keys apps created derived data with, per app release, with the kinds and actions behind each: the vocabulary a filter's or a lineage step's `key` names. Computed from the data on every read",
    )
    derived_pairs = field(
        resolver=queries.derived_pairs,
        description="Pairs of a source dataset and a dataset made from it -- an image and its segmentation, for training. From every dataset `sources` admits, one direct derivation hop per step, each into a dataset that step's filter admits (its app, its task, its segmentation...): the last step's datasets are the pairs. `pick` says what one source with several matches keeps. Refuses rather than cuts a pair short: too many sources or ways is an error",
    )

    roots = field(
        resolver=queries.roots,
        description="The newest parentless data, whatever its kind, newest first: what a home page lists. A root has no up-hop in `lineage` -- no derivation edge into another container and no file it was converted from; a file is one unless it was exported from a container. A file's converted series and a dataset's mask are not roots: they are reached from their parent, with `descendants`. Annotation collections are drawn rather than brought in and are never listed. `kinds` narrows it; the default is every other kind. `filters` narrows it further, by creator, collaboration, creation time and acquisition time; its `search` ranks by match instead of newest first",
    )

    measured_roots = field(
        resolver=entity_roots.measured_roots,
        description="`roots`, narrowed also by what the data is about: `filters.about` takes an entity filter (what the sample underwent, what was applied to it, where it is stored), `filters.channel` what a channel shows or detects. Only array data answers either -- a file by the series converted out of it -- so other kinds drop out while one is set",
    )

    subjects = field(
        resolver=entity_subjects.subjects,
        description="What some data is about, through what it was made from: the MEASURES mentions of `start` and of every container `up` hops up its lineage, nearest first, each with `depth` and the container it was said of (`via`). A mask, a table or a crop says nothing of its own and answers with its image's; a shape (or a collection, by its newest shapes) answers with what the images it OVERLAPS measure, one hop up, wherever both are registered. Computed on every read; nothing is stored",
    )

    entity_graph_unfold = field(
        resolver=entity_graph.entity_graph_unfold,
        description="Walk on from nodes of an entity graph a client shows (`keys`), with their own filters: the nodes in `exclude` (what it already draws) are not sent again nor take a place in `fanout`, but edges to them are",
    )
    entity_graph = field(
        resolver=entity_graph.entity_graph,
        description="The entities, events and data around an entity, an event or a project's members, `depth` hops: what each is part of and its parts, its relations, the events it took part in, what it was made from and into, the data mentioning it. `lineage` walks only down (its lifetime on) or up; `partners` and `events` narrow whom and through which events; CONTINUES (in `include`) chains each entity's events in time. Data ends the walk: its key is `lineage`'s, which walks on. Blinding holds: coded names, hidden events and withheld roles left out",
    )

    lineage_step_options = field(
        resolver=queries.lineage_step_options,
        description="What a step of a lineage path (`derivedLineage`, `RootFilter.derived`) can ask anywhere in the organization: the apps any of its data was made with and the actions its tasks ran, most first. Where a root is at hand, its own lineage says it more narrowly",
    )

    created_with_apps = field(
        resolver=queries.created_with_apps,
        description="The apps the organization's data was made with, most first, with how much each made. Without `kind`: over what `roots` lists (its parentless data), so an app that only derives data is not offered -- what `roots`' `filters.app` takes. With `kind`: over every row of that kind -- what that kind's list filter `createdWithApp` takes. Read off each row's creation provenance record (the client it was written through, task or not)",
    )

    measured = field(
        resolver=queries.measured,
        description="What was measured from each start: the children of its derivation edges declared MEASURED (a table of per-object intensities, a length, a count, a trace). With `viaDerived` (the default) also what was measured from anything made from it within `down` hops -- a deconvolution, a crop, a mask -- with `source` naming where. Computed on every read; nothing is stored",
    )
    descendants = field(
        resolver=queries.descendants,
        description="What was made from each of many containers or files, `down` hops deep, in one walk: a page of tiles asks once rather than once per tile. Kind-blind like `lineage` -- a table uploaded on its own is a root just as a converted series is -- but downstream only, and without the edges, lenses and arrays `lineage` carries. `limit` is shared by every root; `fanout` caps the hops per node. A root another organization owns answers nothing, so the result can be shorter than `starts`",
    )

    preflight_delete_array_dataset = field(
        resolver=queries.preflight_delete_array_dataset,
        description="What deleting this array dataset would cost, without deleting it: everything made from it (a plain delete is refused over it; `cascade: true` takes it along), what stops the delete, and what else goes with it",
    )
    preflight_delete_table_dataset = field(
        resolver=queries.preflight_delete_table_dataset,
        description="What deleting this table dataset would cost, without deleting it: everything made from it (a plain delete is refused over it; `cascade: true` takes it along), what stops the delete, and what else goes with it",
    )
    preflight_delete_sparse_dataset = field(
        resolver=queries.preflight_delete_sparse_dataset,
        description="What deleting this sparse dataset would cost, without deleting it: everything made from it (a plain delete is refused over it; `cascade: true` takes it along), what stops the delete, and what else goes with it",
    )
    preflight_delete_scalar_dataset = field(
        resolver=queries.preflight_delete_scalar_dataset,
        description="What deleting this scalar would cost, without deleting it: what was made from it, what stops the delete, and what else goes with it",
    )
    preflight_delete_mesh_collection = field(
        resolver=queries.preflight_delete_mesh_collection,
        description="What deleting this mesh collection would cost, without deleting it: everything made from it (a plain delete is refused over it; `cascade: true` takes it along), what stops the delete, and what else goes with it",
    )
    preflight_delete_network_collection = field(
        resolver=queries.preflight_delete_network_collection,
        description="What deleting this network collection would cost, without deleting it: everything made from it (a plain delete is refused over it; `cascade: true` takes it along), what stops the delete, and what else goes with it",
    )
    preflight_delete_annotation_collection = field(
        resolver=queries.preflight_delete_annotation_collection,
        description="What deleting this annotation collection (its shapes, and whatever was made from them elsewhere, count) would cost, without deleting it: everything made from it (a plain delete is refused over it; `cascade: true` takes it along), what stops the delete, and what else goes with it",
    )
    preflight_delete_fixture = field(
        resolver=queries.preflight_delete_fixture,
        description="What deleting this fixture would cost, without deleting it: everything made from it (a plain delete is refused over it; `cascade: true` takes it along), what stops the delete, and what else goes with it",
    )
    preflight_delete_file = field(
        resolver=queries.preflight_delete_file,
        description="What deleting this file (the series converted out of it count) would cost, without deleting it: everything made from it (a plain delete is refused over it; `cascade: true` takes it along), what stops the delete, and what else goes with it",
    )
    preflight_delete_annotation = field(
        resolver=queries.preflight_delete_annotation,
        description="What deleting this annotation (the shapes refined, converted, split or merged from it count) would cost, without deleting it: everything made from it (a plain delete is refused over it; `cascade: true` takes it along), what stops the delete, and what else goes with it",
    )
    preflight_delete_entity = field(
        resolver=entity_trash.preflight_delete_entity,
        description="What deleting this thing would take into the trash, without deleting it: its parts (transitively, nearest first), the mentions, participations, relations and placements of any of them, and what stops it. A plain delete is refused while it would take a part, mention, participation or relation along",
    )
    preflight_delete_entity_kind = field(
        resolver=entity_trash.preflight_delete_entity_kind,
        description="What deleting this kind would take into the trash, without deleting it: its things with their parts, the class mentions of it, its behaviours and identifiers, and what stops it (a kind that names it, an atlas of it). A plain delete is refused while anything is of it or labelled as it",
    )
    trashes: list[Trash] = field(
        resolver=entity_trash.trashes,
        description="What the organization trashed (things and kinds, with what went along), newest first",
    )
    preflight_delete_derived = field(
        resolver=queries.preflight_delete_derived,
        description="What `deleteDerived` would delete: everything made from this object, transitively, nearest first, with what would stop it and what else cascades. The object itself stays, so it is neither listed nor checked; `needsCascade` says whether anything was made from it at all",
    )

    attribute_plans = field(
        resolver=queries.attribute_plans,
        description="Every attribute plan reachable from one system: one per FIELD edge landing on a table, discovered across the fact component -- probe a source image and the plans of the instance mask derived from it come back, each carrying the `path` of steps from the probed system to its root. Registrations are never crossed (no scene, no world). A plan is instructions, never attributes -- map along the path, sample this array, look the value up in this parquet -- and takes no coordinate, so a client fetches it once and executes it per hover against the chunks it is already rendering. Cache it against the FIELD edge plus every path step (ids and versions); `maxDepth` bounds the discovery. Each plan is a chain of `hops`: the landing, then every declared reference reachable from it -- `Column.references` into another table, a matrix axis a table identifies, or the same axis walked into the matrix -- up to `maxJoinDepth` (default 1, at most 4; 0 is the landing alone), each bound from the hop before and executed by the client in order. `tables` keeps only the plans landing on those tables: several runs can key one source, and only the reader can say which it reads. The server reads no store and composes nothing",
    )

    row_plan = field(
        resolver=queries.row_plan,
        description=(
            "What a picked row of a table reaches -- a point of a chart of values: the row itself, then every hop the schema allows from it, as `attributePlans` describes "
            "its chain, plus REVERSE references (a cluster's member rows) and SAME_ROWS crossings (the PCA row of a measurement row). No sample: the picked row's INDEX "
            "value is the id. Instructions, never values, and no id argument, so fetch it once per table. Refused for a table not keyed by one INDEX column"
        ),
    )

    color_by_options = field(
        resolver=queries.color_by_options,
        description=(
            "Every column a mesh collection's objects can be coloured or filtered by: one entry per (joinPath, table, column), with the control its declared role admits. **The set this returns is "
            "exactly the set `createMeshLayer(colorBys:)` and `filterBys` accept** -- same reachability walk, same measure-vs-categorical rule -- which is what makes it an options query rather "
            "than a suggestion. Distinct from `attributePlans`, which answers a different question (how to execute a lookup per hover) over a different set: it walks the whole fact component and "
            "returns plans rooted at a source mask that mesh ids cannot execute, drops tables the write path accepts, and fails outright on a storeless array. Both pickers read these same options, "
            "because both branch on the same split. `joinPath` follows `references` from table to table -- pass an option's path back verbatim to select it. The columns' *values* are not here: a "
            "picker wanting a class list or a numeric range reads them from the parquet it already has an `accessGrant` for"
        ),
    )

    filter_by_options = field(
        resolver=queries.filter_by_options,
        description=(
            "Every column a mesh collection's objects can be filtered by -- **the same set `colorByOptions` returns**, under the name that reads right where a rule is being authored. One relation, "
            "one walk, two names: a colouring and a rule reach the same column through the same join and branch on the same measure-vs-categorical split, so two different sets would mean one of "
            "them was wrong. What differs is what a control *means*: MEASURE takes a `min`/`max` bound here and a colormap there. Same arguments, same `joinPath` to pass back, same invariant -- "
            "everything returned is something `createMeshLayer(filterBys:)` accepts"
        ),
    )

    annotation_color_by_options = field(
        resolver=queries.annotation_color_by_options,
        description="Everything an annotation layer over one collection can be coloured by: columns of tables the collection keys (`identifiedBy: {kind: ANNOTATION_COLLECTION}`), never tables keyed by what the shapes were drawn over. **Exactly the set `createAnnotationLayer(colorBys:)` accepts.** Searchable and pageable like `colorByOptions`",
    )
    network_color_by_options = field(
        resolver=queries.network_color_by_options,
        description=(
            "Everything a network layer over one collection can be coloured or filtered by. **The set this returns is exactly the set `createNetworkLayer(colorBys:)` and `filterBys` accept.** "
            "Two halves in one list: the GRAPH options first -- the per-node values the collection itself carries (Strahler order, degree, depth, component, a stored radius, a writer's own "
            "column), named by `graphAttribute` and always MEASURE -- then the COLUMN and SPARSE options from the shared reachability walk, rooted at depth zero so only tables keyed by this "
            "collection's **object** ids (via `createTableDataset(keyedBy: {kind: NETWORK_COLLECTION})`) are offered; the wider fact walk would offer the source image's mask-keyed tables, joins "
            "an object id cannot execute. Same arguments, same `joinPath` to pass back, same no-values rule as every other options query"
        ),
    )

    network_filter_by_options = field(
        resolver=queries.network_filter_by_options,
        description=(
            "Everything a network layer over one collection can be filtered by -- **the same set `networkColorByOptions` returns**, under the name that reads right where a rule is being "
            "authored. A GRAPH option is the one whose rule is per node: `min`/`max` bounds over Strahler order, degree or a radius hide individual nodes and segments, where a COLUMN or SPARSE "
            "rule keeps or drops whole objects. Everything returned is something `createNetworkLayer(filterBys:)` accepts"
        ),
    )

    label_color_by_options = field(
        resolver=queries.label_color_by_options,
        description=(
            "Every column a mask's objects can be coloured or filtered by: `colorByOptions` rooted on the lens a label layer renders instead of on a mesh collection, and the same answer for the "
            "same reason -- a mask's pixel values dereference into a table by exactly the FIELD edge a collection's ids do, so the walk, the measure-vs-categorical rule and the `joinPath` to pass "
            "back are one. **The set this returns is exactly the set `createLabelLayer(render: {colorBys: ...})` and `filterBys` accept.** The columns' *values* are not here: a picker wanting a "
            "class list or a numeric range reads them from the parquet it already has an `accessGrant` for"
        ),
    )

    label_filter_by_options = field(
        resolver=queries.label_filter_by_options,
        description=(
            "Every column a mask's objects can be filtered by -- **the same set `labelColorByOptions` returns**, under the name that reads right where a rule is being authored. One relation, one "
            "walk, two names, exactly as `filterByOptions` pairs with `colorByOptions` over a collection: what differs is what a control *means*, since MEASURE takes a `min`/`max` bound here and a "
            "colormap there. Everything returned is something `createLabelLayer(render: {filterBys: ...})` accepts"
        ),
    )

    mesh_collections: list[types.MeshCollection] = field(
        description="List mesh collections (immutable Parquet-backed mesh sets, each in a coordinate system of its own)"
    )
    mesh_collection: types.MeshCollection = field(
        description="Get a single mesh collection by ID"
    )
    network_collections: list[types.NetworkCollection] = field(
        description="List network collections (immutable Parquet-backed node/edge networks, each in a coordinate system of its own)"
    )
    network_collection: types.NetworkCollection = field(
        description="Get a single network collection by ID"
    )
    fixtures: list[types.Fixture] = field(
        description="List fixtures (binary glTF scenes of hardware around the sample, each in a unit-carrying coordinate system of its own)"
    )
    fixture: types.Fixture = field(description="Get a single fixture by ID")
    instruments: list[types.Instrument] = field(
        description="List instruments (microscope optics, MR and CT scanners, ephys rigs; each stored once by its content)"
    )
    instrument: types.Instrument = field(description="Get a single instrument by ID")
    setups: list[types.Setup] = field(
        description="List setups (instruments grouped as revisions of one physical setup)"
    )
    setup: types.Setup = field(description="Get a single setup by ID")
    parts: list[types.Part] = field(
        description="List parts (pieces of hardware by the key their converter gave them: lens types, detectors, lasers, stands)"
    )
    part: types.Part = field(description="Get a single part by ID")

    sparse_datasets: list[types.SparseDataset] = field(
        description="List sparse datasets (matrices over two enumerated axes, stored as anndata-spelled zarr groups)"
    )
    sparse_dataset: types.SparseDataset = field(
        description="Get a single sparse dataset by ID"
    )

    table_datasets: list[types.TableDataset] = field(
        description="List table datasets (Parquet-backed tables of scientific records: measurements, localizations, expression levels)"
    )
    table_dataset: types.TableDataset = field(
        description="Get a single table dataset by ID"
    )

    children = field(
        resolver=queries.children,
        description="List what a folder holds -- sub-folders, files and every container -- ordered across all of them at once, then paged",
    )
    children_counts = field(
        resolver=queries.children_counts,
        description="Count what `children` pages through with the same filter: the total and one count per kind",
    )

    scene_snapshots: list[types.SceneSnapshot] = field(
        description="List scene snapshots (pre-rendered pictures of a composition, for previewing it without compositing the layers)"
    )

    animations: list[types.Animation] = field(
        description="List animations (named camera tours through a scene)"
    )

    files: list[types.File] = field(
        description="List files (raw microscopy files such as .czi or .ome.tiff)"
    )
    myfiles: list[types.File] = field(
        field_cls=CreatedByCallerField,
        description="List files created by the current user",
    )

    permissions = field(
        resolver=queries.permissions,
        description="Get permissions for a specific object",
    )
    available_permissions = field(
        resolver=queries.available_permissions,
        description="Get available permissions for a specific identifier",
    )
    array_datasets_stats: types.ArrayDatasetStats = field(
        resolver=types.ArrayDatasetStatsResolver,
        description="Get statistics about array datasets: counts and time-bucketed series over the datasets of the current organization",
    )
    lenses_stats: types.LensStats = field(
        resolver=types.LensStatsResolver,
        description="Get statistics about lenses: counts and time-bucketed series over the lenses of the current organization",
    )
    coordinate_systems_stats: types.CoordinateSystemStats = field(
        resolver=types.CoordinateSystemStatsResolver,
        description="Get statistics about coordinate systems: counts and time-bucketed series over the coordinate systems of the current organization",
    )
    table_datasets_stats: types.TableDatasetStats = field(
        resolver=types.TableDatasetStatsResolver,
        description="Get statistics about table datasets: counts and time-bucketed series over the table datasets of the current organization",
    )
    sparse_datasets_stats: types.SparseDatasetStats = field(
        resolver=types.SparseDatasetStatsResolver,
        description="Get statistics about sparse datasets: counts and time-bucketed series over the sparse datasets of the current organization",
    )
    folders_stats: types.FolderStats = field(
        resolver=types.FolderStatsResolver,
        description="Get statistics about folders: counts and time-bucketed series over the folders of the current organization",
    )
    files_stats: types.FileStats = field(
        resolver=types.FileStatsResolver,
        description="Get statistics about files: counts and time-bucketed series over the files of the current organization",
    )
    annotations_stats: types.AnnotationStats = field(
        resolver=types.AnnotationStatsResolver,
        description="Get statistics about annotations: counts over the annotations of the current organization",
    )
    scenes_stats: types.SceneStats = field(
        resolver=types.SceneStatsResolver,
        description="Get statistics about scenes: counts over the scenes of the current organization",
    )
    charts_stats: chart_types.ChartStats = field(
        resolver=chart_types.ChartStatsResolver,
        description="Get statistics about charts: counts and time-bucketed series over the charts of the current organization",
    )
    grids_stats: grid_types.GridStats = field(
        resolver=grid_types.GridStatsResolver,
        description="Get statistics about grids: counts and time-bucketed series over the grids of the current organization",
    )

    @field(
        description="List the memberships of the current organization (excluding bots)"
    )
    def members(self, info: Info) -> list[types.Membership]:
        """Return all memberships for the current organization, excluding those with the 'bot' role."""
        return (
            ak_models.Membership.objects.filter(
                organization=info.context.request.organization
            )
            .exclude(roles__contains="bot")
            .distinct()
        )

    @field(description="Get a single Rekuest task by ID")
    def task(self, info: Info, id: ID) -> types.Task:
        return get_for_org(koherent_models.Task, info, id=id)

    @field(description="Get a single scene snapshot by ID")
    def scene_snapshot(self, info: Info, id: ID) -> types.SceneSnapshot:
        return get_for_org(models.SceneSnapshot, info, id=id)

    @field(description="Get a single animation by ID")
    def animation(self, info: Info, id: ID) -> types.Animation:
        return get_for_org(models.Animation, info, id=id)

    @field(description="Get a single file by ID")
    def file(self, info: Info, id: ID) -> types.File:
        return get_for_org(models.File, info, id=id)

    @field(
        description=(
            "The files of this organization that may already hold a file a client is about to upload: the same size and the same `sample` (the SHA-256 of the "
            "size and the first, middle and last 4 MiB -- `BigFileStore.sample`). A candidate, not a proof: a candidate whose `store.digest` is known can be compared "
            "with the client's own digest of the whole file. Oldest first"
        )
    )
    def file_candidates(
        self, info: Info, size: datalayer_scalars.ByteCount, sample: str
    ) -> list[types.File]:
        return cast(
            list[types.File],
            list(
                file_duplicates.candidates(
                    for_org(models.File, info), int(size), sample
                )
            ),
        )

    @field(
        description=(
            "The sets of files of this organization holding the same bytes (the same `store.digest` and size), most redundant bytes first. Files whose digest is "
            "still owed are in none: `digest_stores` records it"
        )
    )
    def file_duplicate_groups(
        self, info: Info, pagination: OffsetPaginationInput | None = None
    ) -> list[types.DuplicateFileGroup]:
        offset = (pagination.offset or 0) if pagination else 0
        limit = (
            pagination.limit
            if pagination and pagination.limit is not None and pagination.limit >= 0
            else None
        )
        return [
            types.DuplicateFileGroup(
                digest=group.digest,
                size=datalayer_scalars.ByteCount(group.size),
                files=cast(list[types.File], group.files),
                redundant_bytes=datalayer_scalars.ByteCount(group.redundant_bytes),
            )
            for group in file_duplicates.groups(
                for_org(models.File, info), offset=offset, limit=limit
            )
        ]

    @field(description="Get a single folder by ID")
    def folder(self, info: Info, id: ID) -> types.Folder:
        return get_for_org(models.Folder, info, id=id)


@strawberry.type
class Mutation:
    create_comment = mutation(
        roles=COMMENTERS,
        resolver=comment_api.create_comment,
        description="Comment on an object, or answer a comment on it: paragraphs and quotes of text, links, and mentions of people and objects",
    )
    update_comment = mutation(
        roles=COMMENTERS,
        resolver=comment_api.update_comment,
        description="Change a comment's body: its author's (curators and admins: anyone's)",
    )
    resolve_comment = mutation(
        roles=COMMENTERS,
        resolver=comment_api.resolve_comment,
        description="Resolve a comment, or reopen it (`resolved: false`)",
    )
    delete_comment = mutation(
        roles=COMMENTERS,
        resolver=comment_api.delete_comment,
        description="Trash a comment with its replies: its author's (curators and admins: anyone's); restorable until purged",
    )
    add_to_collaboration = mutation(
        scope="mikro_share",
        resolver=collaboration_api.add_to_collaboration,
        description="Put an object in a collaboration (lok's, by its key), with what it needs to be seen: a scene brings the data its layers draw. The first thing put in makes mikro's row of the collaboration",
    )
    add_many_to_collaboration = mutation(
        scope="mikro_share",
        resolver=collaboration_api.add_many_to_collaboration,
        description="Put several objects in a collaboration at once, each with what it needs to be seen; all or none. How a dataset goes in with what was derived from it",
    )
    share_workflow = mutation(
        scope="mikro_share",
        resolver=collaboration_api.share_workflow,
        description=(
            "Put what a workflow (its root task) created in mikro in a collaboration, as it is now: a whole goes in, its parts come along, and a part of something "
            "made before the workflow and not shared is left out and reported. `dryRun` only says what would be. What the workflow makes later is not in it: share it again"
        ),
    )
    remove_from_collaboration = mutation(
        scope="mikro_share",
        resolver=collaboration_api.remove_from_collaboration,
        description="Take an object out of a collaboration, with what it brought that nothing else there needs",
    )
    delete_collaboration = mutation(
        scope="mikro_share",
        resolver=collaboration_api.delete_collaboration,
        description="Take everything mikro holds in a collaboration (by its key) out of it: whoever was granted it sees nothing of it here any more. lok's collaboration and its grants stay",
    )

    request_media_upload = upload_mutation(
        description="Upload media and return a URL for access",
        resolver=datalayer_mutations.request_media_upload,
    )
    finish_media_upload = upload_mutation(
        description="Finalize a media upload after the client has written the object",
        resolver=datalayer_mutations.finish_media_upload,
    )
    refresh_media_upload = upload_mutation(
        description="Reissue upload credentials for a media upload still in flight, to the same key, so a write that outlives its credentials carries on. Only the uploader may, never for a finished store, and never past the upload's time limit",
        resolver=datalayer_mutations.refresh_media_upload,
    )
    request_media_access = access_mutation(
        description="Request temporary S3 read credentials for a media file",
        resolver=datalayer_mutations.request_media_access,
    )
    request_general_media_access = access_mutation(
        description="Request temporary S3 read credentials for media files in the organization",
        resolver=datalayer_mutations.request_general_media_access,
    )
    refresh_bigfile_upload = upload_mutation(
        description="Reissue upload credentials for a bigfile upload still in flight, to the same key, so a write that outlives its credentials carries on. Only the uploader may, never for a finished store, and never past the upload's time limit",
        resolver=datalayer_mutations.refresh_bigfile_upload,
    )

    request_bigfile_upload = upload_mutation(
        description="Request an upload grant for a big file store",
        resolver=datalayer_mutations.request_bigfile_upload,
    )
    finish_bigfile_upload = upload_mutation(
        description="Finalize a big file upload after the client has written the object",
        resolver=datalayer_mutations.finish_bigfile_upload,
    )
    request_bigfile_access = access_mutation(
        description="Request temporary S3 read credentials for a big file",
        resolver=datalayer_mutations.request_bigfile_access,
    )

    request_zarr_upload = upload_mutation(
        description="Request an upload grant for a Zarr store",
        resolver=datalayer_mutations.request_zarr_upload,
    )
    finish_zarr_upload = upload_mutation(
        description="Finalize a Zarr upload after the client has written the object",
        resolver=datalayer_mutations.finish_zarr_upload,
    )
    refresh_zarr_upload = upload_mutation(
        description=(
            "Reissue upload credentials for a Zarr store whose upload is still in flight. A grant's credentials expire, and clients hold the session token as a static credential, so a "
            "write large enough to outlive its session dies partway through. This returns a fresh session against the same prefix so the write can carry on. Refuses a store that is "
            "already populated -- that is an overwrite, not a resumption"
        ),
        resolver=datalayer_mutations.refresh_zarr_upload,
    )
    request_zarr_access = access_mutation(
        description="Request temporary S3 read credentials for a Zarr store",
        resolver=datalayer_mutations.request_zarr_access,
    )
    request_general_zarr_access = access_mutation(
        description="Request temporary S3 read credentials for Zarr files in the organization",
        resolver=datalayer_mutations.request_general_zarr_access,
    )

    request_sparse_upload = upload_mutation(
        description=(
            "Request an upload grant for a sparse store. The grant covers the whole prefix, so one request authorizes the group's metadata and all three of its arrays. It declares "
            "nothing about the matrix: the group states its encoding, shape and chunking, and the server reads them when the upload is finished"
        ),
        resolver=datalayer_mutations.request_sparse_upload,
    )
    finish_sparse_upload = upload_mutation(
        description=(
            "Finalize a sparse upload, which is when the group's own metadata is read. A missing encoding, a missing array, or an `indptr` whose length contradicts the declared shape "
            "are all refused here -- that is what an interrupted upload looks like, and catching it now beats a reader discovering it later"
        ),
        resolver=datalayer_mutations.finish_sparse_upload,
    )
    refresh_sparse_upload = upload_mutation(
        description=(
            "Reissue upload credentials for a sparse store whose upload is still in flight, for the reason `refreshZarrUpload` exists: three chunked arrays of a large matrix take "
            "long enough that a write can outlive its session token. Refuses a store that is already populated -- that is an overwrite, not a resumption"
        ),
        resolver=datalayer_mutations.refresh_sparse_upload,
    )
    request_sparse_access = access_mutation(
        description="Request temporary S3 read credentials for a sparse store. Covers the whole prefix, because a lookup needs `indptr` before it knows which range of `data` to fetch",
        resolver=datalayer_mutations.request_sparse_access,
    )
    refresh_fabriks_upload = upload_mutation(
        description="Reissue upload credentials for a fabriks upload still in flight, to the same key, so a write that outlives its credentials carries on. Only the uploader may, never for a finished store, and never past the upload's time limit",
        resolver=datalayer_mutations.refresh_fabriks_upload,
    )
    request_general_sparse_access = access_mutation(
        description="Request temporary S3 read credentials for sparse stores in the organization",
        resolver=datalayer_mutations.request_general_sparse_access,
    )

    request_fabriks_upload = upload_mutation(
        description="Request an upload grant for a fabriks store. The grant covers the whole prefix, so one request authorizes the manifest, both catalogs and every level",
        resolver=datalayer_mutations.request_fabriks_upload,
    )
    refresh_kulisse_upload = upload_mutation(
        description="Reissue upload credentials for a kulisse upload still in flight, to the same key, so a write that outlives its credentials carries on. Only the uploader may, never for a finished store, and never past the upload's time limit",
        resolver=datalayer_mutations.refresh_kulisse_upload,
    )
    finish_fabriks_upload = upload_mutation(
        description="Finalize a fabriks upload. This reads the store's `fabriks.json` and refuses a prefix that has none -- which is what an interrupted upload looks like, since the manifest is written last",
        resolver=datalayer_mutations.finish_fabriks_upload,
    )
    request_fabriks_access = access_mutation(
        description="Request temporary S3 read credentials covering a fabriks store's whole prefix",
        resolver=datalayer_mutations.request_fabriks_access,
    )
    request_general_fabriks_access = access_mutation(
        description="Request temporary S3 read credentials for fabriks stores in the organization",
        resolver=datalayer_mutations.request_general_fabriks_access,
    )
    refresh_konnektion_upload = upload_mutation(
        description="Reissue upload credentials for a konnektion upload still in flight, to the same key, so a write that outlives its credentials carries on. Only the uploader may, never for a finished store, and never past the upload's time limit",
        resolver=datalayer_mutations.refresh_konnektion_upload,
    )
    request_kulisse_upload = upload_mutation(
        description="Request an upload grant for a kulisse store: one device or scene model, a self-contained binary glTF",
        resolver=datalayer_mutations.request_kulisse_upload,
    )
    finish_kulisse_upload = upload_mutation(
        description="Finalize a kulisse upload. This reads the model's header and JSON chunk, records what it says (bounds, nodes, joints) and refuses a file that is not a self-contained glTF 2.0 model",
        resolver=datalayer_mutations.finish_kulisse_upload,
    )
    refresh_parquet_upload = upload_mutation(
        description="Reissue upload credentials for a parquet upload still in flight, to the same key, so a write that outlives its credentials carries on. Only the uploader may, never for a finished store, and never past the upload's time limit",
        resolver=datalayer_mutations.refresh_parquet_upload,
    )
    request_kulisse_access = access_mutation(
        description="Request temporary S3 read credentials for a kulisse model",
        resolver=datalayer_mutations.request_kulisse_access,
    )
    request_general_kulisse_access = access_mutation(
        description="Request temporary S3 read credentials for kulisse models in the organization",
        resolver=datalayer_mutations.request_general_kulisse_access,
    )
    request_konnektion_upload = upload_mutation(
        description="Request an upload grant for a konnektion store. The grant covers the whole prefix, so one request authorizes the manifest, both catalogs and every level",
        resolver=datalayer_mutations.request_konnektion_upload,
    )
    finish_konnektion_upload = upload_mutation(
        description="Finalize a konnektion upload. This reads the store's `konnektion.json` and refuses a prefix that has none -- which is what an interrupted upload looks like, since the manifest is written last",
        resolver=datalayer_mutations.finish_konnektion_upload,
    )
    request_konnektion_access = access_mutation(
        description="Request temporary S3 read credentials covering a konnektion store's whole prefix",
        resolver=datalayer_mutations.request_konnektion_access,
    )
    request_general_konnektion_access = access_mutation(
        description="Request temporary S3 read credentials for konnektion stores in the organization",
        resolver=datalayer_mutations.request_general_konnektion_access,
    )

    request_parquet_upload = upload_mutation(
        description="Request an upload grant for a Parquet store",
        resolver=datalayer_mutations.request_parquet_upload,
    )
    finish_parquet_upload = upload_mutation(
        description="Finalize a Parquet upload after the client has written the object",
        resolver=datalayer_mutations.finish_parquet_upload,
    )
    request_parquet_access = access_mutation(
        description="Request temporary S3 read credentials for a Parquet file",
        resolver=datalayer_mutations.request_parquet_access,
    )
    request_general_parquet_access = access_mutation(
        description="Request temporary S3 read credentials for Parquet files in the organization",
        resolver=datalayer_mutations.request_general_parquet_access,
    )

    # Create A Dataset
    create_array_dataset = mutation(
        resolver=mutations.create_array_dataset,
        description="Create a root dataset -- an acquisition or an import -- from array-like data with optional coordinate anchors and OME metadata. Data computed from other data goes through `createDerivedArrayDataset`",
    )
    create_derived_array_dataset = mutation(
        resolver=mutations.create_derived_array_dataset,
        description="Create a dataset computed from other data: named by its primary source and `key`, filed with that source, placed through its derivation edges. The only way to make a derived array dataset. A person's version (a mask corrected by hand) passes `judgedFrom` instead of `derivedFrom`; that needs `mikro_judge`",
    )
    update_array_dataset = mutation(
        resolver=mutations.update_array_dataset,
        description="Rename a dataset or redescribe it -- the whole of what is editable, and audited on `provenanceEntries`. Its arrays, axes and coordinate systems are fixed at creation; a recomputation is a new dataset",
    )
    state_recording = mutation(
        resolver=mutations.state_recording,
        description="Say how a dataset was recorded, or correct it: with what, what was held, repeated and read, and when. Not on data computed from other data: its source says it",
    )
    set_default_scene = mutation(
        resolver=mutations.set_default_scene,
        description="Nominate the scene to open for a dataset, and take its thumbnail from. Null clears it",
    )
    delete_array_dataset = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_array_dataset,
        description="Delete an existing array dataset",
    )
    create_phasor_histogram = mutation(
        resolver=mutations.create_phasor_histogram,
        description="Attach a phasor distribution (the 2D g/s density at one axis and harmonic) to a dataset, so a client can range a phasor overlay without reading the cube",
    )
    create_phasor_calibration = mutation(
        resolver=mutations.create_phasor_calibration,
        description="Attach an instrument-response correction to a dataset, taking a raw phasor to a calibrated one",
    )
    create_coordinate_anchor = mutation(
        resolver=mutations.create_coordinate_anchor,
        description=(
            "Attach metadata spokes to an array, table or sparse dataset after ingest: a microscope, rig, MRI or CT scanner or electron microscope state, OME or acquisition metadata, a value histogram, a channel label or a light path, "
            "pinned to some of its coordinates. Get-or-create on (container, coordinates): a second call at the same coordinates adds its spokes to the one anchor, and a spoke "
            "stated twice is replaced"
        ),
    )

    # A physical space is not a kind of thing (RFC-9): it is an ordinary
    # coordinate system with a transformation edge into it, so `createCoordinateSystem` plus
    # `createTransformation` -- or the `physicalSpace` sugar on `createArrayDataset` -- is the
    # whole story, and there is nothing left for a dedicated mutation pair to do.

    # A coordinate system: a space, built to be related to other spaces by edges and
    # adopted by scenes as their world.
    create_coordinate_system = mutation(
        resolver=mutations.create_coordinate_system,
        description="Create a SHARED coordinate system (an ownerless space) and, in one call, author the edges registering any number of sources (datasets, table datasets, mesh collections, coordinate systems) into it",
    )
    # Shared spaces only, both of them: every other system is named and removed by the
    # container it cascades with, and a shared space answers to nobody.
    update_coordinate_system = mutation(
        resolver=mutations.update_coordinate_system,
        description="Rename a shared coordinate system or anchor its clock. Shared spaces only -- an owned system's name is its container's business, and where data sits is an edge (updateTransformation), not a property of the space",
    )
    delete_coordinate_system = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_coordinate_system,
        description="Delete an unused shared coordinate system. Refused while any scene is rooted in it or any transformation edge touches it. This is the only door a shared space leaves through -- deleting a scene never deletes one. Other system kinds cascade with their owner and cannot be deleted directly",
    )
    clear_coordinate_system = mutation(
        scope=DELETE_OWN,
        resolver=mutations.clear_coordinate_system,
        description="Delete every registration INTO a shared space in one call, returning the deleted edge ids. The space, the scenes over it (their layers drop to UNREGISTERED) and the space's own claims into wider spaces all survive. Guarded by the space's creator: clearing a space is the space-owner's act",
    )
    delete_orphaned_coordinate_systems = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_orphaned_coordinate_systems,
        description="Delete every orphaned shared space in the organization -- no scene rooted in it, no edge touching it -- and return the deleted ids. The cleanup sweep for the no-garbage-collection policy: scene deletion never deletes a space, this call takes the leftovers back. Org admins sweep every orphan; anyone else sweeps only their own",
    )

    create_annotation = mutation(
        scope="mikro_annotate",
        roles=[EDITOR, ANNOTATOR],
        guests=True,
        resolver=mutations.create_annotation,
        description="Draw an annotation into a collection, or onto a scene (exactly one of the two). Drawing on a scene finds its annotation collection or mints it on first use: a coordinate system copying the world's axes, an identity registration into the world, and one annotation layer. A shape a person drew passes `judgedFrom` (the lenses looked at, or empty); that needs `mikro_judge`",
    )
    create_annotations = mutation(
        scope="mikro_annotate",
        roles=[EDITOR, ANNOTATOR],
        guests=True,
        resolver=mutations.create_annotations,
        description="Draw many annotations in one call, into a collection or onto a scene (exactly one of the two, same semantics as createAnnotation). The transform chain and version resolve once for the whole batch, and the rows insert in bulk",
    )
    update_annotation = mutation(
        scope="mikro_annotate",
        roles=[EDITOR, ANNOTATOR],
        resolver=mutations.update_annotation,
        description="Edit an annotation: name, kind, vectors, pins or styling. New vectors re-derive the bounding box against the current transform chain",
    )
    delete_annotation = mutation(
        scope="mikro_annotate",
        roles=[EDITOR, ANNOTATOR],
        resolver=mutations.delete_annotation,
        description="Delete an existing annotation",
    )
    trust_hub = mutation(
        roles=[ADMIN],
        resolver=mutations.trust_hub,
        description="Believe a hub: pin the keys its instances sign lineage with, replacing those pinned before. Get them from the hub itself; a bundle's own keys prove nothing",
    )
    untrust_hub = mutation(
        roles=[ADMIN],
        resolver=mutations.untrust_hub,
        description="Stop believing a hub",
    )
    commit_import = mutation(
        roles=[CURATOR],
        resolver=mutations.commit_import,
        description="Take in a signed bundle: check it against the trusted hubs, then make each node this organization does not hold from the stores uploaded for it, attached to what it was made from. A node already held by its bytes is attached to, never made twice. A node made must come out with the digest that was signed, or nothing is imported. For now only single-level array datasets are made; the rest is reported as skipped",
    )
    export_lineage = mutation(
        roles=[CURATOR],
        resolver=mutations.export_lineage,
        description="Sign the lineage of some roots with this instance's key and log it: a manifest of every node by digest, in a DSSE envelope. Refused while any node's bytes are not hashed or a digest is not final. A signed claim that this instance recorded this, not a backup",
    )
    delete_derived = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_derived,
        description="Delete everything made from one object -- derived data, data computed within a shape, shapes refined or converted from it, series converted out of a file, files exported from a dataset, transitively -- and keep the object. Every row is held to its own owner and delete guards before anything goes; one refusal deletes nothing. Answers the `<kind>:<id>` keys deleted; nothing made from it deletes nothing (`preflightDeleteDerived` lists what it takes)",
    )

    create_annotation_collection = mutation(
        resolver=mutations.create_annotation_collection,
        description="Create an annotation collection explicitly, in a coordinate system of its own, optionally derived from the system the shapes are drawn over. The common path -- drawing on a scene -- goes through createAnnotation instead, which mints the scene's collection on first use",
    )
    create_derived_annotation_collection = mutation(
        resolver=mutations.create_derived_annotation_collection,
        description="Create an annotation collection computed from other data: named by its primary source and `key`, filed with that source, placed through its derivation edges. The only way to make a derived annotation collection; `createAnnotationCollection` makes roots. A person's version (a mask corrected by hand) passes `judgedFrom` instead of `derivedFrom`; that needs `mikro_judge`",
    )
    delete_annotation_collection = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_annotation_collection,
        description="Delete an annotation collection. Its coordinate system, its annotations and its layers cascade with it",
    )

    # Lens

    create_lens = lens_mutation(
        resolver=mutations.create_lens,
        description="The array lens making a selection over a dataset by slices: the one that exists for that selection, or a new one with its coordinate system and its edge back into the dataset's grid",
    )
    create_table_lens = lens_mutation(
        resolver=mutations.create_table_lens,
        description="The lens keeping these windows of a table dataset's columns -- a coordinate (a region of space) or a numeric measurement (a gate, `area >= 50`): the one that exists, or a new one. It lives in the table's own space",
    )
    create_sparse_lens = lens_mutation(
        resolver=mutations.create_sparse_lens,
        description="The lens keeping these windows of a sparse dataset's axes: the one that exists, or a new one. A subset of positions, never a re-indexing",
    )
    create_fixture_lens = lens_mutation(
        resolver=mutations.create_fixture_lens,
        description="The lens keeping these windows of a fixture's own space -- a clip box: the one that exists, or a new one",
    )
    create_mesh_lens = lens_mutation(
        resolver=mutations.create_mesh_lens,
        description="The lens keeping these windows of a mesh collection's own space: the one that exists, or a new one",
    )
    create_network_lens = lens_mutation(
        resolver=mutations.create_network_lens,
        description="The lens keeping these windows of a network collection's own space: the one that exists, or a new one",
    )
    create_annotation_lens = lens_mutation(
        resolver=mutations.create_annotation_lens,
        description="The lens keeping these windows of an annotation collection's drawing space: the one that exists, or a new one",
    )
    set_position_label = mutation(
        resolver=mutations.set_position_label,
        description=(
            "Name the positions a lens pins (a channel, a frame), or remove the name: how a lens is named. The name sits at the coordinate anchor of those positions, beside what ingest "
            "recorded there, and every lens pinning them -- this one, its crops, the sub-lens a scene draws the channel through -- is called by it (`Lens.name`). A crop is named by the "
            "annotation it was cut to, a container by its own name"
        ),
    )
    set_default_display = mutation(
        resolver=mutations.set_default_display,
        description=(
            "Set how a channel is drawn unless a layer says otherwise -- from fields, or from an intensity layer ('make this the default') -- or remove it by naming "
            "a lens and no field. It sits at the channel's coordinate anchor; every intensity layer created over the channel without a colour, and data derived from it, reads it"
        ),
    )
    set_lens_default_scene = mutation(
        resolver=mutations.set_lens_default_scene,
        description="Nominate the scene to open for a lens, and take its thumbnail from. Null clears it. On an unsliced lens this writes its dataset's nomination: the lens is the dataset, looked at whole",
    )
    delete_lens = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_lens,
        description="Delete a lens of any kind. Refused while a layer draws through it, and for a container's whole lens",
    )

    create_scene = mutation(
        resolver=mutations.create_scene,
        description="Create a new scene over a world coordinate system: an adopted existing system, or an ordinary SHARED one created for it (never owned by the scene -- it outlives it)",
    )
    # There is no `createSceneFromDataset`. It used to mint a world whose axes copied the
    # dataset's physical space and author an identity edge into it -- a third space that was a
    # copy of the second, and an edge that existed only to justify it. A dataset already has
    # coordinate systems: its pixel grid, and any physical space it is registered into. Stage
    # one of those with the mutation below.
    create_scene_from_coordinate_system = mutation(
        resolver=mutations.create_scene_from_coordinate_system,
        description="Bootstrap a renderable scene over an existing coordinate system: a shared space (its registered sources become layers, up to the policy's nchildren) or an owned system such as a dataset's intrinsic grid or a physical space (the container's own data becomes the layer). The scene adopts the system as its world; no edges are authored. This is how a dataset is staged -- pass `intrinsicSystem` to render in pixels, or a physical space it is registered into to render at physical scale",
    )
    create_scene_from_lens = mutation(
        resolver=mutations.create_scene_from_lens,
        description="Bootstrap a renderable scene showing one lens of any kind: a crop, a sub-volume or the whole array as one layer per channel; a window over a table as a point or track layer; a window over a mesh, network or annotation collection as that layer. Composes in the dataset's intrinsic grid, or the container's own space, unless `world` names another space the lens reaches",
    )
    update_scene = mutation(
        resolver=mutations.update_scene,
        description="Set a scene's viewer preferences: how a client should open it",
    )
    reorder_layers = mutation(
        resolver=mutations.reorder_layers,
        description="Restack a scene's layers: pass all of them, back to front, and each one's `order` becomes its position. A list that misses a layer or names another scene's is refused",
    )
    clear_scene = mutation(
        scope=DELETE_OWN,
        resolver=mutations.clear_scene,
        description="Delete every layer of a scene, keeping the scene itself. A pure view-state reset: no coordinate system, registration or dataset is touched, and other scenes over the same space never notice",
    )
    delete_scene = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_scene,
        description="Delete an existing scene",
    )

    create_chart = mutation(
        resolver=chart_mutations.create_chart,
        description="Create a chart over a world: values drawn as position. The world is an existing space or one created from `axis`; along-axis layers (traces, series, marks) are laid along its one metric, unit-carrying axis, value layers (scatters, histograms) draw the rows placed in it at the values of their columns. One chart may hold both",
    )
    create_chart_from_coordinate_system = mutation(
        resolver=chart_mutations.create_chart_from_coordinate_system,
        description="Bootstrap a chart over an existing coordinate system, drawing every array, table and annotation collection already laid along its axis. Authors no edges",
    )
    update_chart = mutation(
        resolver=chart_mutations.update_chart,
        description="Rename or re-describe a chart. Its world is fixed",
    )
    delete_chart = mutation(
        scope=DELETE_OWN,
        resolver=chart_mutations.delete_chart,
        description="Delete a chart and its layers. The data they drew and the chart's world are untouched",
    )
    create_trace_chart_layer = mutation(
        resolver=chart_mutations.create_trace_chart_layer,
        description="Draw an array as a trace in a chart: a lens with one metric axis free, laid along the chart's axis by the graph, and optionally one CHANNEL or INDEX axis free as one line per position",
    )
    create_series_chart_layer = mutation(
        resolver=chart_mutations.create_series_chart_layer,
        description="Draw a table as a series in a chart: one numeric column as the value, against the coordinate column the graph lays along the chart's axis",
    )
    create_annotation_chart_layer = mutation(
        resolver=chart_mutations.create_annotation_chart_layer,
        description="Draw an annotation collection's marks in a chart, or make a new drawing surface for the chart when no collection is named",
    )
    create_table_plot = mutation(
        resolver=chart_mutations.create_table_plot,
        description="Plot a table's columns in one call: a chart over the table's space and one POINTS or DISTRIBUTION layer drawing its rows at the values of the named columns. One transaction",
    )
    create_points_chart_layer = mutation(
        resolver=chart_mutations.create_points_chart_layer,
        description="Draw a table lens' rows as points in a chart: placed in its world (whose rows), each drawn at the values of two columns (a scatter), or three for depth",
    )
    create_distribution_chart_layer = mutation(
        resolver=chart_mutations.create_distribution_chart_layer,
        description="Summarise the values of one column of a table lens' rows in a chart: a histogram or a box, over every row or once per value of a grouping column such as a condition",
    )
    update_chart_layer = mutation(
        resolver=chart_mutations.update_chart_layer,
        description="Restyle a chart layer of any kind: name, visibility, order, opacity, colour and its look",
    )
    update_trace_chart_layer = mutation(
        resolver=chart_mutations.update_trace_chart_layer,
        description="Retune a trace: draw another array lens along the chart's axis, or restyle it",
    )
    update_series_chart_layer = mutation(
        resolver=chart_mutations.update_series_chart_layer,
        description="Retune a series: read another value column or table lens against the chart's axis, or restyle it",
    )
    update_points_chart_layer = mutation(
        resolver=chart_mutations.update_points_chart_layer,
        description="Retune a points layer: plot other columns or another table lens' rows, or restyle it",
    )
    update_distribution_chart_layer = mutation(
        resolver=chart_mutations.update_distribution_chart_layer,
        description="Retune a distribution: summarise another column, regroup or rebin it, switch between histogram and box, or restyle it",
    )
    delete_chart_layer = mutation(
        scope=DELETE_OWN,
        resolver=chart_mutations.delete_chart_layer,
        description="Delete a chart layer. Deletes nothing it drew",
    )

    create_grid = mutation(
        resolver=grid_mutations.create_grid,
        description="Create a grid over an existing space whose one or two enumerating axes (INDEX, CHANNEL, CATEGORY) are its rows and columns: members in order, a value as each cell's colour",
    )
    create_grid_from_coordinate_system = mutation(
        resolver=grid_mutations.create_grid_from_coordinate_system,
        description="Bootstrap a grid over an existing space, drawing each sparse matrix and array covering its axes as a heatmap and each table as cells. Authors no edges",
    )
    update_grid = mutation(
        resolver=grid_mutations.update_grid,
        description="Rename or re-describe a grid. Its world is fixed",
    )
    delete_grid = mutation(
        scope=DELETE_OWN,
        resolver=grid_mutations.delete_grid,
        description="Delete a grid and its layers. The data they drew and the grid's world are untouched",
    )
    create_heatmap_grid_layer = mutation(
        resolver=grid_mutations.create_heatmap_grid_layer,
        description="Draw an array or a sparse matrix in a grid: one cell per position along the grid's axes, coloured by the value there -- genes against cells",
    )
    create_cells_grid_layer = mutation(
        resolver=grid_mutations.create_cells_grid_layer,
        description="Draw a table's rows in a grid: one cell per row at its position along the grid's axes, coloured by a numeric column -- a long-form table's mean per cell and channel",
    )
    update_grid_layer = mutation(
        resolver=grid_mutations.update_grid_layer,
        description="Restyle a grid layer. View state only",
    )
    delete_grid_layer = mutation(
        scope=DELETE_OWN,
        resolver=grid_mutations.delete_grid_layer,
        description="Delete a grid layer. Deletes nothing it drew",
    )

    create_scalar_dataset = mutation(
        resolver=mutations.create_scalar_dataset,
        description="Record one value (a quantity or a code) in a space of its own with no axes, derived from what it was computed from. A value a person states (`org/cluster_count`) passes `judgedFrom` instead; that needs `mikro_judge`",
    )
    create_scalar_datasets = mutation(
        resolver=mutations.create_scalar_datasets,
        description="Record many scalars in one transaction",
    )
    delete_scalar_dataset = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_scalar_dataset,
        description="Delete a scalar. One a correction supersedes is kept while the correction stands",
    )

    ensure_entity_kind = mutation(
        resolver=entity_mutations.ensure_entity_kind,
        description="The kind of this key, made on first ask",
    )
    update_entity_kind = mutation(
        resolver=entity_mutations.update_entity_kind,
        description="Relabel, redescribe or recategorize a kind",
    )
    pin_entity_kind = mutation(
        resolver=entity_mutations.pin_entity_kind,
        description="Pin a kind to your home, or unpin it",
    )
    add_kind_feature = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.add_kind_feature,
        description="Add one feature to a kind (curators): a new part to link to, taking what it says may link to it",
    )
    set_kind_contains = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.set_kind_contains,
        description="Declare which structure kinds a kind's things may hold (curators), as a suggestion (offered first) or a rule (nothing else may be part of them)",
    )
    add_kind_contains = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.add_kind_contains,
        description="Add one kind to what a kind's things may hold (curators); again is no change, the mode stays",
    )
    remove_kind_contains = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.remove_kind_contains,
        description="Take one kind out of what a kind's things may hold (curators); a rule keeps at least one",
    )
    propose_kind_contains = mutation(
        resolver=entity_mutations.propose_kind_contains,
        description="Say a kind's things hold another kind (anyone), for a curator to accept or decline; an open proposal saying the same is returned. Meanwhile a SUGGESTION kind takes the structure, a RULE kind refuses it until accepted",
    )
    accept_kind_contains_proposal = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.accept_kind_contains_proposal,
        description="Accept an open proposal (curators): the kind then holds the proposed kind",
    )
    decline_kind_contains_proposal = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.decline_kind_contains_proposal,
        description="Decline an open proposal (curators)",
    )
    set_kind_features = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.set_kind_features,
        description="Declare a kind's features (curators): the parts links name, what may be each, and how many",
    )
    delete_kind_attribute = mutation(
        roles=[ADMIN],
        resolver=entity_mutations.delete_kind_attribute,
        description="Delete an archived column of a kind and every value of it (admins): what archiving keeps",
    )
    create_relation_type = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.create_relation_type,
        description="Declare a relation type (curators): a way entities relate, its inverse and the kinds it may point to",
    )
    update_relation_type = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.update_relation_type,
        description="Relabel a relation type or change the kinds it may point to (curators)",
    )
    delete_relation_type = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.delete_relation_type,
        description="Delete a relation type no kind and no relation uses (curators)",
    )
    create_relation = mutation(
        resolver=entity_mutations.create_relation,
        description="Relate one entity to another by a type its kind relates by, each its own",
    )
    delete_relation = mutation(
        scope=DELETE_OWN,
        resolver=entity_mutations.delete_relation,
        description="Delete a relation",
    )
    delete_kind_relations = mutation(
        roles=[ADMIN],
        resolver=entity_mutations.delete_kind_relations,
        description="Delete the relations a kind's entities keep of a type it no longer relates by (admins): what archiving keeps",
    )
    delete_entity_kind = mutation(
        scope=DELETE_OWN,
        resolver=entity_mutations.delete_entity_kind,
        description="Trash a kind; refused while anything is of it or labelled as it unless `cascade`, which takes those along (see `preflightDeleteEntityKind`). Restorable until purged",
    )
    create_entity = mutation(
        resolver=entity_mutations.create_entity,
        description="Create an entity; with a `reference`, return the one holding it",
    )
    update_entity = mutation(
        resolver=entity_mutations.update_entity,
        description="Rename or redescribe an entity, or set its frame",
    )
    bind_specimen_frame = mutation(
        resolver=entity_mutations.bind_specimen_frame,
        description="Bind a frame to a specimen at an event; structures and reagents have none",
    )
    unbind_specimen_frame = mutation(
        resolver=entity_mutations.unbind_specimen_frame,
        description="Unbind a frame from its specimen",
    )
    set_reference = mutation(
        resolver=entity_mutations.set_reference,
        description="Give an entity its code, once (a study code, never a patient number)",
    )
    issue_barcodes = mutation(
        resolver=entity_mutations.issue_barcodes,
        description="Give entities of BARCODED kinds their codes, for their labels; one that has a reference keeps it",
    )
    set_identity = mutation(
        scope=IDENTITIES,
        roles=[CUSTODIAN],
        resolver=entity_mutations.set_identity,
        description="Store who an IDENTIFIABLE entity is: a custodian, where identities are stored; logged",
    )
    erase_identity = mutation(
        scope=IDENTITIES,
        roles=[CUSTODIAN],
        resolver=entity_mutations.erase_identity,
        description="Forget who an entity is; it and its data stay, pseudonymous",
    )
    set_part_of = mutation(
        resolver=entity_mutations.set_part_of,
        description="Say what a thing that is part of nothing is in; it and its parts go below it. Said once: a thing already in something is never moved, and a thing cannot be in its own part",
    )
    delete_entity = mutation(
        scope=DELETE_OWN,
        resolver=entity_mutations.delete_entity,
        description="Trash a thing; refused while it has parts, mentions, participations or relations unless `cascade`, which takes them along (see `preflightDeleteEntity`). Restorable until purged",
    )
    create_storage_type = mutation(
        resolver=entity_storage.create_storage_type,
        description="Declare a storage type: a template (`9×9 cryobox`) whose layout and conditions a storage copies",
    )
    update_storage_type = mutation(
        resolver=entity_storage.update_storage_type,
        description="Change a storage type; storages made from it keep what they copied",
    )
    delete_storage_type = mutation(
        scope=DELETE_OWN,
        resolver=entity_storage.delete_storage_type,
        description="Delete a storage type; storages made from it keep their layout",
    )
    create_storage = mutation(
        resolver=entity_storage.create_storage,
        description="Create a storage (a freezer, a rack, a box), in a parent and at its slot if given",
    )
    update_storage = mutation(
        resolver=entity_storage.update_storage,
        description="Rename a storage or change its layout or conditions; a layout must keep every occupied slot",
    )
    delete_storage = mutation(
        scope=DELETE_OWN,
        resolver=entity_storage.delete_storage,
        description="Delete a storage; refused while it holds anything",
    )
    move_storage = mutation(
        resolver=entity_storage.move_storage,
        description="Move a storage into another, at a slot (a box to another rack), or to the top of the tree",
    )
    place_entity = mutation(
        resolver=entity_storage.place_entity,
        description="Put an entity in a storage, at a slot; where it was is closed, so a move is one call",
    )
    remove_from_storage = mutation(
        resolver=entity_storage.remove_from_storage,
        description="Take an entity out of storage: its placement is closed, its history kept",
    )
    swap_placements = mutation(
        resolver=entity_storage.swap_placements,
        description="Two stored entities trade places in one transaction",
    )
    create_instance_mention = mutation(
        resolver=entity_mutations.create_instance_mention,
        description="Say data is about a thing (MEASURES) or shows where it is (MARKS)",
    )
    create_class_mention = mutation(
        resolver=entity_mutations.create_class_mention,
        description="Say data shows a kind (LABELS) or one of it (CLASSIFIES)",
    )
    mention_labels = mutation(
        resolver=entity_mutations.mention_labels,
        description="Mention a whole mask's labels: instance labels MARK entities, semantic ones CLASSIFY kinds",
    )
    move_instance_mention = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.move_instance_mention,
        description="Re-point an instance mention to another thing or feature (curators), checked as if made there; its id and provenance stay",
    )
    move_class_mention = mutation(
        roles=[CURATOR],
        resolver=entity_mutations.move_class_mention,
        description="Re-point a class mention to another kind or feature (curators), checked as if made there; its id and provenance stay",
    )
    delete_instance_mention = mutation(
        scope=DELETE_OWN,
        resolver=entity_mutations.delete_instance_mention,
        description="Delete an instance mention",
    )
    delete_class_mention = mutation(
        scope=DELETE_OWN,
        resolver=entity_mutations.delete_class_mention,
        description="Delete a class mention",
    )
    create_protocol = mutation(
        resolver=entity_mutations.create_protocol,
        description="Create a protocol, or a new version of one",
    )
    delete_protocol = mutation(
        scope=DELETE_OWN,
        resolver=entity_mutations.delete_protocol,
        description="Delete a protocol no event cites",
    )
    record_event = mutation(
        resolver=entity_mutations.record_event,
        description="Record a procedure (its participants and the entities it brought out), a measurement (the data it acquired, and of what) or an occurrence",
    )
    update_event = mutation(
        resolver=entity_mutations.update_event,
        description="Edit an event in place; its history keeps what it was",
    )
    delete_event = mutation(
        scope=DELETE_OWN,
        resolver=entity_mutations.delete_event,
        description="Delete an event, its participations and the mentions filing data under it; its history keeps them",
    )
    create_planned_event = mutation(
        resolver=entity_mutations.create_planned_event,
        description="Plan an event on the lab calendar, or a repeat of them",
    )
    update_planned_event = mutation(
        resolver=entity_mutations.update_planned_event,
        description="Edit an open plan; the plans after it move with it",
    )
    set_planned_event_status = mutation(
        resolver=entity_mutations.set_planned_event_status,
        description="Skip, cancel or reopen a plan",
    )
    delete_planned_event = mutation(
        scope=DELETE_OWN,
        resolver=entity_mutations.delete_planned_event,
        description="Delete a plan",
    )
    create_schedule_template = mutation(
        resolver=entity_mutations.create_schedule_template,
        description="Make a reusable experiment timeline",
    )
    update_schedule_template = mutation(
        resolver=entity_mutations.update_schedule_template,
        description="Edit a schedule; plans made from it stay",
    )
    delete_schedule_template = mutation(
        scope=DELETE_OWN,
        resolver=entity_mutations.delete_schedule_template,
        description="Delete a schedule; plans made from it stay",
    )
    apply_schedule = mutation(
        resolver=entity_mutations.apply_schedule,
        description="Plan a schedule's steps for each of these entities",
    )
    record_stock_check = mutation(
        resolver=entity_mutations.record_stock_check,
        description="Record how much of a counted entity is there: its stock estimate starts again from it",
    )
    delete_stock_check = mutation(
        scope=DELETE_OWN,
        resolver=entity_mutations.delete_stock_check,
        description="Delete a stock check",
    )
    update_protocol = mutation(
        resolver=entity_mutations.update_protocol,
        description="Edit a protocol; the save is its next version, and recorded events keep theirs",
    )
    create_project = mutation(
        resolver=entity_mutations.create_project,
        description="Create a project, with the entities it starts with",
    )
    update_project = mutation(
        resolver=entity_mutations.update_project,
        description="Rename or redescribe a project",
    )
    add_to_project = mutation(
        resolver=entity_mutations.add_to_project,
        description="Add entities to a project; their parts come along",
    )
    remove_from_project = mutation(
        resolver=entity_mutations.remove_from_project,
        description="Take entities out of a project; the entities stay",
    )
    pin_project = mutation(
        resolver=entity_mutations.pin_project,
        description="Pin a project to your home, or unpin it",
    )
    set_project_readout = mutation(
        resolver=entity_mutations.set_project_readout,
        description="Set what a project's members are read by: its readout's rows and measures, as a new version (unless nothing changed). Its owner only",
    )
    record_readout_export = mutation(
        resolver=entity_mutations.record_readout_export,
        description="Say a table is what a project's readout read (its version, how many members): what an export does once it has written the table. Refused to anyone blind to the project",
    )
    design_project = mutation(
        resolver=entity_design.design_project,
        description="Make a project or change its design in one go: name, layout (slots that decide what may be in it, and whom a rule brings in), groups (sorted by recorded events), members to add, users to keep blind",
    )
    blind_project = mutation(
        resolver=entity_design.blind_project,
        description="Keep users blind to a project's groups: they see its members by code, not the events that sorted them. Its owner only",
    )
    unblind_project = mutation(
        resolver=entity_design.unblind_project,
        description="Lift the blinding for some users, or for everyone; each lifting is recorded. Its owner only",
    )
    restore_trash = mutation(
        scope=DELETE_OWN,
        resolver=entity_trash.restore_trash,
        description="Bring back everything one trashing took; refused while a live row took one of its keys, or what it points at is in another trash",
    )
    purge_trash = mutation(
        roles=[ADMIN],
        resolver=entity_trash.purge_trash,
        description="Admins: delete a trashing for good, before the trash empties itself",
    )
    archive_project = mutation(
        roles=[EDITOR, CURATOR],
        resolver=entity_archive.archive_project,
        description="Archive a project: read-only and out of lists until unarchived. Curators, admins and (unless this mikro says otherwise) its owner",
    )
    unarchive_project = mutation(
        roles=[EDITOR, CURATOR],
        resolver=entity_archive.unarchive_project,
        description="Unarchive a project: writable and listed again; the archive keeps who did it",
    )
    delete_project = mutation(
        scope=DELETE_OWN,
        resolver=entity_mutations.delete_project,
        description="Delete a project; its entities stay",
    )
    create_atlas = mutation(
        resolver=atlas_mutations.create_atlas,
        description="Create an atlas over a structure table; with a `reference`, return the one holding it",
    )
    create_entity_atlas_scene = mutation(
        resolver=atlas_mutations.create_entity_atlas_scene,
        description="Save an entity's atlas view (`previewEntityAtlas`) as a scene",
    )
    update_atlas = mutation(
        resolver=atlas_mutations.update_atlas,
        description="Rename or redescribe an atlas",
    )
    delete_atlas = mutation(
        scope=DELETE_OWN,
        resolver=atlas_mutations.delete_atlas,
        description="Delete an atlas",
    )
    add_atlas_volume = mutation(
        resolver=atlas_mutations.add_atlas_volume,
        description="Add a template or annotation volume to an atlas",
    )
    remove_atlas_volume = mutation(
        scope=DELETE_OWN,
        resolver=atlas_mutations.remove_atlas_volume,
        description="Remove a volume from its atlas",
    )
    claim_atlas_structure = mutation(
        resolver=atlas_mutations.claim_atlas_structure,
        description="Claim a dataset lies within an atlas structure (a row of its table): a CONSTANT key from its space into the structure space",
    )

    auto_visualize = mutation(
        resolver=visualization_mutations.auto_visualize,
        description="Show a coordinate system or a lens as whichever composition fits it: a chart over a space with exactly one metric, unit-carrying axis, a grid over two enumerating axes, a scene over any other space with a time or space axis. Bootstrapped from what already resides in the space; authors no edges",
    )

    # The coordinate graph. Registration used to be a 4x4 matrix on the layer, where
    # two layers over one dataset carried two copies of one fact; it is now an edge.
    create_transformation = mutation(
        resolver=mutations.create_transformation,
        description="Create one edge of the coordinate graph, mapping an input coordinate system to an output one. This is where registration lives",
    )
    update_transformation = mutation(
        resolver=mutations.update_transformation,
        description="Refine a transformation's parameters, bumping its version",
    )
    delete_transformation = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_transformation,
        description="Delete an existing transformation",
    )
    delete_registration = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_registration,
        description="Un-register a source from a space by naming the source and the space rather than the edge. Deletes every edge from the source's space into that one -- rivals are allowed, so there is no single edge to mean -- and returns their ids. An UNMAPPABLE declaration is not a placement and is never matched",
    )

    create_mesh_collection = mutation(
        resolver=mutations.create_mesh_collection,
        description="Register an immutable mesh collection against a coordinate system",
    )
    create_derived_mesh_collection = mutation(
        resolver=mutations.create_derived_mesh_collection,
        description="Create a mesh collection computed from other data: named by its primary source and `key`, filed with that source, placed through its derivation edges. The only way to make a derived mesh collection; `createMeshCollection` makes roots. A person's version (a mask corrected by hand) passes `judgedFrom` instead of `derivedFrom`; that needs `mikro_judge`",
    )
    delete_mesh_collection = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_mesh_collection,
        description="Delete an existing mesh collection",
    )
    create_network_collection = mutation(
        resolver=mutations.create_network_collection,
        description="Register an immutable network collection from an uploaded konnektion store, in a coordinate system of its own",
    )
    create_derived_network_collection = mutation(
        resolver=mutations.create_derived_network_collection,
        description="Create a network collection computed from other data: named by its primary source and `key`, filed with that source, placed through its derivation edges. The only way to make a derived network collection; `createNetworkCollection` makes roots. A person's version (a mask corrected by hand) passes `judgedFrom` instead of `derivedFrom`; that needs `mikro_judge`",
    )
    delete_network_collection = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_network_collection,
        description="Delete an existing network collection",
    )
    create_instrument = mutation(
        resolver=mutations.create_instrument,
        description="Store an instrument by its content -- its parts, and what goes between them, whatever sort of machine it is -- so that datasets can be `recordedWith` it: the existing one when the same was stored before",
    )
    ensure_instrument = mutation(
        resolver=mutations.ensure_instrument,
        description="Store an instrument -- a microscope's optics, alternatives included -- by its content: the existing one when the same optics were stored before. Name it from an optikit state by its `ref`",
    )
    ensure_device_instrument = mutation(
        resolver=mutations.ensure_device_instrument,
        description="Store an MR, CT, EM or rig instrument -- its components, wiring and groups -- by its content: the existing one when the same hardware was stored before. Name it from an mr, ct, em or rig state by its `ref`",
    )
    ensure_mr_instrument = mutation(
        resolver=mutations.ensure_mr_instrument,
        description="Store an MR scanner in typed parts -- magnet, gradients, coils, or CUSTOM -- by its content: the existing one when the same hardware was stored before. Name it from an mr state by its `ref`, and its parts from the pulse train's steps",
    )
    ensure_em_instrument = mutation(
        resolver=mutations.ensure_em_instrument,
        description="Store an electron microscope in typed parts -- source, lenses, apertures, energy filter, detectors, stage, or CUSTOM -- by its content: the existing one when the same hardware was stored before. Name it from an em state by its `ref`",
    )
    create_setup = mutation(
        resolver=mutations.create_setup,
        description="Make a setup -- a physical setup whose instruments are revisions of each other, e.g. 'Prisma, room 0.12' -- and group instruments in it",
    )
    update_setup = mutation(
        resolver=mutations.update_setup,
        description="Rename or describe a setup",
    )
    bind_setup_frame = mutation(
        resolver=mutations.bind_setup_frame,
        description="Make a space a setup's own frame (its stage, its bore)",
    )
    unbind_setup_frame = mutation(
        resolver=mutations.unbind_setup_frame,
        description="Make a space no longer a setup's frame",
    )
    set_instrument_setup = mutation(
        resolver=mutations.set_instrument_setup,
        description="Put an instrument in a setup as a revision, move it to another, or take it out. Its ref stays",
    )
    ensure_part = mutation(
        resolver=mutations.ensure_part,
        description="Describe a part as the calling app knows it: makes it, or updates the fields sent. An older release than the one that last described it changes nothing, nor does any release change what a person entered",
    )
    update_part = mutation(
        resolver=mutations.update_part,
        description="Describe a part as a person knows it: the fields sent win over its app from then on. `unpin` hands them back",
    )
    set_setup_parts = mutation(
        resolver=mutations.set_setup_parts,
        description="Say which parts a setup has or had, and when: every dataset taken with one while it was there is the setup's",
    )
    merge_parts = mutation(
        resolver=mutations.merge_parts,
        description="Merge parts found to be one piece of hardware: they become aliases of one, and every lookup follows. Keys, instruments and refs stay",
    )
    unmerge_part = mutation(
        resolver=mutations.unmerge_part,
        description="Take a part out of the one it was merged into: it stands for itself again",
    )
    merge_setups = mutation(
        resolver=mutations.merge_setups,
        description="Merge setups: every revision moves into one, the emptied setups are deleted",
    )
    set_setup_hours = mutation(
        resolver=mutations.set_setup_hours,
        description="Set when a setup can be booked: weekly hours on its own clock, in an IANA zone",
    )
    clear_setup_hours = mutation(
        resolver=mutations.clear_setup_hours,
        description="Drop a setup's hours: it can be booked at any time",
    )
    create_setup_block = mutation(
        resolver=mutations.create_setup_block,
        description="Block a setup for a time: maintenance, a service visit, another facility's booking. Plans booked then are warned, not refused",
    )
    delete_setup_block = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_setup_block,
        description="Take a setup's block away",
    )
    delete_setup = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_setup,
        description="Delete a setup. Its instruments stay, ungrouped",
    )
    update_instrument = mutation(
        resolver=mutations.update_instrument,
        description="Name an instrument, e.g. 'LSM 980, room 2.14'. The name is a label: its ref and optics stay",
    )
    create_fixture = mutation(
        resolver=mutations.create_fixture,
        description="Register a fixture -- a coverslip, a dish, a holder -- from an uploaded binary glTF, in a unit-carrying coordinate system of its own",
    )
    create_derived_fixture = mutation(
        resolver=mutations.create_derived_fixture,
        description="Create a fixture computed from other data: named by its primary source and `key`, filed with that source, placed through its derivation edges. The only way to make a derived fixture; `createFixture` makes roots. A person's version (a mask corrected by hand) passes `judgedFrom` instead of `derivedFrom`; that needs `mikro_judge`",
    )
    delete_fixture = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_fixture,
        description="Delete an existing fixture",
    )
    create_sparse_dataset = mutation(
        resolver=mutations.create_sparse_dataset,
        description=(
            "Create a sparse dataset from one uploaded sparse store, which holds the matrix in one or more layouts. A sparse matrix is a grid of numbers with no row labels and no "
            "column labels, so **every axis says what its positions are** through its own `identifiedBy` -- a source whose own contents are the ids (which authors a FIELD edge, and "
            "is what makes the matrix reachable from a layer over that source), or the table whose rows they are (which authors a foreign key and no edge). Carried on the axis, "
            "identified-exactly-once is a property of the input rather than a rule this enforces. Nothing about the matrix itself is declared: the spec, the shape, each layout's "
            "encoding and its chunking were read from the store when its upload was finished, and are checked against these axes rather than taken from them"
        ),
    )
    create_derived_sparse_dataset = mutation(
        resolver=mutations.create_derived_sparse_dataset,
        description="Create a sparse dataset computed from other data: named by its primary source and `key`, filed with that source, placed through its derivation edges. The only way to make a derived sparse dataset; `createSparseDataset` makes roots. A person's version (a mask corrected by hand) passes `judgedFrom` instead of `derivedFrom`; that needs `mikro_judge`",
    )
    update_sparse_dataset = mutation(
        resolver=mutations.update_sparse_dataset,
        description="Rename a sparse dataset or redescribe it -- the whole of what is editable. Its stores, axes and coordinate system are fixed at creation; a recomputation is a new dataset",
    )
    delete_sparse_dataset = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_sparse_dataset,
        description="Delete an existing sparse dataset",
    )

    create_table_dataset = mutation(
        resolver=mutations.create_table_dataset,
        description="Create a table dataset from a Parquet store. Its declared coordinate columns become the axes of a coordinate system it owns, which lets a localization table be placed in a scene; a table with no coordinate columns is a measurement table whose rows enumerate objects and whose lineage edge is UNMAPPABLE",
    )
    create_derived_table_dataset = mutation(
        resolver=mutations.create_derived_table_dataset,
        description="Create a table dataset computed from other data: named by its primary source and `key`, filed with that source, placed through its derivation edges. The only way to make a derived table dataset; `createTableDataset` makes roots. A person's version (a mask corrected by hand) passes `judgedFrom` instead of `derivedFrom`; that needs `mikro_judge`",
    )
    state_table_recording = mutation(
        resolver=mutations.state_table_recording,
        description="Say how a table was recorded, or correct it: the events of an event camera, a list of photons. Not on a table computed from other data: its source says it",
    )
    update_table_dataset = mutation(
        resolver=mutations.update_table_dataset,
        description="Rename a table dataset or redescribe it -- the whole of what is editable. Its store, columns and coordinate system are fixed at creation; a recomputation is a new table",
    )
    set_column_summary = mutation(
        resolver=mutations.set_column_summary,
        description="Keep what you computed over a table's column (its histogram, its distinct values) on the column, so the next reader need not scan the table. A summary set again replaces the earlier one",
    )
    delete_table_dataset = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_table_dataset,
        description="Delete an existing table dataset",
    )

    create_layer = mutation(
        resolver=mutations.create_layer,
        description="Create a general image layer: array (lens) data rendered through a composable render graph. The kind for a layer that actually composites -- several channels together, an authored transfer curve, a tint, per-channel opacity. For a recipe of fixed shape, createIntensityLayer, createRgbLayer, createVolumeLayer and createPhasorLayer make a layer of that kind, whose settings are fields rather than a tree",
    )
    delete_layer = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_layer,
        description="Delete an existing layer",
    )
    update_layer = mutation(
        resolver=mutations.update_layer,
        description="Update a general image layer's lens, scene, compositing settings and render graph. Refuses every other kind, naming the mutation that does write its settings -- a layer's kind is fixed for the life of the row",
    )
    create_rgb_layer = mutation(
        resolver=mutations.create_rgb_layer,
        description="Create an RGB layer: three channels of a lens as the red, green and blue components of one picture -- a photograph, a brightfield slide -- sharing one pair of contrast limits. Its own kind rather than a three-channel render graph, because as a graph it is indistinguishable from three fluorescence markers somebody tinted red, green and blue, which is the commoner reading. Never inferred from that shape: a bootstrapped scene reaches this kind only on evidence ingest recorded -- channels labelled red, green and blue, or arrays read out of a PNG -- so state it here for a photograph that arrived with neither",
    )
    update_rgb_layer = mutation(
        resolver=mutations.update_rgb_layer,
        description="Update an RGB layer's channel indices, contrast limits and compositing settings. A patch: what is not sent keeps its current value",
    )
    create_intensity_layer = mutation(
        resolver=mutations.create_intensity_layer,
        description="Create an intensity layer: one channel of a lens through one colormap -- or one solid RGBA tint, for a colour that is a measured fact rather than a choice -- with contrast limits and gamma. The fluorescence workhorse, and its own kind -- its settings are fields, not a render graph, because there is nothing here to composite",
    )
    update_intensity_layer = mutation(
        resolver=mutations.update_intensity_layer,
        description="Update an intensity layer's channel, colormap or tint, contrast limits, gamma, projection and compositing settings. A patch: what is not sent keeps its current value",
    )
    create_label_layer = mutation(
        resolver=mutations.create_label_layer,
        description="Create a label layer that renders an instance / segmentation map -- an array whose values are discrete object ids. Its own layer kind, not an image layer: ids take a hashed colour, a transparent background value and an optional `colorBy` over the table they key into, and none of an image's contrast limits, gamma or colormaps",
    )
    update_label_layer = mutation(
        resolver=mutations.update_label_layer,
        description="Update a label layer's render settings -- the selection, contour, hashing seed or `colorBy`. A patch: what is not sent keeps its current value",
    )
    create_volume_layer = mutation(
        resolver=mutations.create_volume_layer,
        description="Create a single-channel layer rendered as a 3D volume projection (MIP / attenuated-MIP / volume / isosurface). Returns an IntensityLayer with `projectionMode` set, not a kind of its own: a projection collapses z, it does not composite anything, so it is a setting on one channel. Update it with updateIntensityLayer",
    )
    create_phasor_layer = mutation(
        resolver=mutations.create_phasor_layer,
        description="Create a phasor layer, reducing one axis of a lens to a phasor and coloring each pixel by it: a lifetime overlay over a FLIM (microtime) cube, or a spectral one over a hyperspectral cube. For a phasor composited *with* an ordinary intensity channel, use createLayer with a PhasorNode in the graph",
    )
    update_phasor_layer = mutation(
        resolver=mutations.update_phasor_layer,
        description="Update a phasor layer's axis, harmonic, color transfer and compositing settings. A patch: what is not sent keeps its current value, except `transfer`, which replaces the whole transfer when given",
    )
    create_vector_layer = mutation(
        resolver=mutations.create_vector_layer,
        description="Create a vector layer, drawing a vector-valued lens -- an optical flow, a deformation field, an orientation map -- as glyphs sampled from the grid. The lens must carry a DISPLACEMENT value axis of 2 or 3 positions; which axis that is is derived from the axes, never chosen here. What the layer carries is view state: a glyph style, a sampling stride, a magnitude scale and a magnitude colormap window",
    )
    update_vector_layer = mutation(
        resolver=mutations.update_vector_layer,
        description="Update a vector layer's glyph style, sampling stride, magnitude scale, colormap window and compositing settings. A patch: what is not sent keeps its current value",
    )
    create_annotation_layer = mutation(
        resolver=mutations.create_annotation_layer,
        description="Create a layer that renders an annotation collection's drawn shapes in a scene. The explicit path for a second scene: the collection's system must already be registered into that scene's world",
    )
    create_point_layer = mutation(
        resolver=mutations.create_point_layer,
        description="Create a layer that renders a point cloud (e.g. SMLM localisations, centroids) from columns of a table",
    )
    update_point_layer = mutation(
        resolver=mutations.update_point_layer,
        description="Retune a point layer after creation -- above all, switch or republish its colour picker.",
    )
    create_track_layer = mutation(
        resolver=mutations.create_track_layer,
        description="Create a layer that renders trajectories from columns of a table, grouped by a track id",
    )
    update_track_layer = mutation(
        resolver=mutations.update_track_layer,
        description="Retune a track layer after creation -- its line width, its colouring column and the compositing it takes part in.",
    )
    create_mesh_layer = mutation(
        resolver=mutations.create_mesh_layer,
        description="Create a layer that renders a 3D mesh (surface reconstruction / isosurface) in a scene",
    )
    update_annotation_layer = mutation(
        resolver=mutations.update_annotation_layer,
        description="Retune how an annotation layer is drawn: its colour picker over the tables the collection keys, and its compositing. A patch -- an omitted field keeps its value",
    )
    update_mesh_layer = mutation(
        resolver=mutations.update_mesh_layer,
        description="Retune how a mesh layer is drawn: its material, wireframe, compositing, and which table column colours its objects. A patch -- an omitted field keeps its value",
    )
    create_fixture_layer = mutation(
        resolver=mutations.create_fixture_layer,
        description="Create a layer that renders a fixture in a scene",
    )
    update_fixture_layer = mutation(
        resolver=mutations.update_fixture_layer,
        description="Retune how a fixture layer is drawn: its material override, wireframe and compositing. A patch -- an omitted field keeps its value",
    )
    create_network_layer = mutation(
        resolver=mutations.create_network_layer,
        description="Create a layer that renders a node/edge network -- a traced arbor, a vessel tree, a connectome -- in a scene",
    )
    update_network_layer = mutation(
        resolver=mutations.update_network_layer,
        description="Retune how a network layer is drawn: its colour, its widths, whether direction and nodes are drawn, and the compositing it takes part in. A patch -- an omitted field keeps its value",
    )

    attach_unstructured_meta = mutation(
        resolver=mutations.attach_unstructured_meta,
        description="Attach free-form metadata to a file. For what the file says of itself, use `setFileMetadata`",
    )

    link_file = mutation(
        resolver=mutations.link_file,
        description="Record a link between a file and the data it encodes, after both already exist",
    )
    unlink_file = mutation(
        scope=DELETE_OWN,
        resolver=mutations.unlink_file,
        description="Delete a file link",
    )
    from_file_like = mutation(
        resolver=mutations.from_file_like,
        description="Create a file from file-like data",
    )
    delete_file = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_file,
        description="Delete an existing file",
    )
    update_file = mutation(
        resolver=mutations.update_file,
        description="Rename a file. Only the record changes: the stored bytes keep their key",
    )

    set_file_metadata = mutation(
        resolver=mutations.set_file_metadata,
        description="Keep what a file, or one image in it, says of itself beside its bytes. Read again, it is replaced",
    )

    # Folder
    create_folder = mutation(
        resolver=mutations.create_folder,
        description="Create a new folder to organize data",
    )
    ensure_folder = mutation(
        resolver=mutations.ensure_folder,
        description="Create a new folder to organize data",
    )
    update_folder = mutation(
        resolver=mutations.update_folder, description="Update folder metadata"
    )
    revert_folder = mutation(
        resolver=mutations.revert_folder,
        description="Revert folder to a previous version",
    )
    pin_folder = mutation(
        resolver=mutations.pin_folder, description="Pin a folder for quick access"
    )
    delete_folder = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_folder,
        description="Delete an existing folder",
    )
    put_folders_in_folder = mutation(
        resolver=mutations.put_folders_in_folder,
        description="Add folders as children of another folder",
    )
    release_folders_from_folder = mutation(
        resolver=mutations.release_folders_from_folder,
        description="Remove folders from being children of another folder",
    )
    put_files_in_folder = mutation(
        resolver=mutations.put_files_in_folder, description="Add files to a folder"
    )
    release_files_from_folder = mutation(
        resolver=mutations.release_files_from_folder,
        description="Remove files from a folder",
    )
    # Re-filing for the four containers. Without these a container could be filed once, at
    # creation, and never moved -- `folder` was on the create inputs and nowhere else.
    # Releasing unfiles and deletes nothing, the same statement `on_delete=SET_NULL` makes.
    put_array_datasets_in_folder = mutation(
        resolver=mutations.put_array_datasets_in_folder,
        description="File array datasets in a folder",
    )
    release_array_datasets_from_folder = mutation(
        resolver=mutations.release_array_datasets_from_folder,
        description="Unfile array datasets from a folder. They are not deleted, only unfiled",
    )
    put_table_datasets_in_folder = mutation(
        resolver=mutations.put_table_datasets_in_folder,
        description="File table datasets in a folder",
    )
    release_table_datasets_from_folder = mutation(
        resolver=mutations.release_table_datasets_from_folder,
        description="Unfile table datasets from a folder. They are not deleted, only unfiled",
    )
    put_mesh_collections_in_folder = mutation(
        resolver=mutations.put_mesh_collections_in_folder,
        description="File mesh collections in a folder",
    )
    release_mesh_collections_from_folder = mutation(
        resolver=mutations.release_mesh_collections_from_folder,
        description="Unfile mesh collections from a folder. They are not deleted, only unfiled",
    )
    put_fixtures_in_folder = mutation(
        resolver=mutations.put_fixtures_in_folder,
        description="File fixtures in a folder",
    )
    release_fixtures_from_folder = mutation(
        resolver=mutations.release_fixtures_from_folder,
        description="Unfile fixtures from a folder. They are not deleted, only unfiled",
    )
    put_annotation_collections_in_folder = mutation(
        resolver=mutations.put_annotation_collections_in_folder,
        description="File annotation collections in a folder",
    )
    release_annotation_collections_from_folder = mutation(
        resolver=mutations.release_annotation_collections_from_folder,
        description="Unfile annotation collections from a folder. They are not deleted, only unfiled",
    )

    # SceneSnapshot
    create_scene_snapshot = mutation(
        resolver=mutations.create_scene_snapshot,
        description="Adopt an uploaded media file as a pre-rendered picture of a scene",
    )
    delete_scene_snapshot = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_scene_snapshot,
        description="Delete an existing scene snapshot",
    )
    pin_scene_snapshot = mutation(
        resolver=mutations.pin_scene_snapshot,
        description="Pin a scene snapshot for quick access",
    )

    # Animation
    create_animation = mutation(
        resolver=mutations.create_animation,
        description="Author a named camera tour of a scene",
    )
    update_animation = mutation(
        resolver=mutations.update_animation,
        description="Re-author a camera tour: rename it, or replace its stops",
    )
    delete_animation = mutation(
        scope=DELETE_OWN,
        resolver=mutations.delete_animation,
        description="Delete an existing camera tour",
    )


@strawberry.type
class Subscription:
    files = subscription(
        resolver=subscriptions.files, description="Subscribe to real-time file updates"
    )
    annotations = subscription(
        resolver=subscriptions.annotations,
        description="Follow one annotation collection: an event for every annotation drawn into it, edited or deleted. Carries changes only -- read the collection's current annotations with the `annotations` query first",
    )
    layers = subscription(
        resolver=subscriptions.layers,
        description="Follow one scene: an event for every layer added to it, edited or removed. Carries changes only -- read the scene's current layers first",
    )
    array_datasets = subscription(
        resolver=subscriptions.array_datasets,
        description="Follow the array datasets of one folder, or of the whole organization when no folder is given: an event for every one created, edited or deleted",
    )
    table_datasets = subscription(
        resolver=subscriptions.table_datasets,
        description="Follow the table datasets of one folder, or of the whole organization when no folder is given: an event for every one created, edited or deleted",
    )
    scenes = subscription(
        resolver=subscriptions.scenes,
        description="Follow the organization's scenes: an event for every one created, edited or deleted",
    )
    lenses = subscription(
        resolver=subscriptions.lenses,
        description=(
            "Follow the lenses of one container -- given by its kind and its id -- or of the whole organization when neither is given: an event for every selection made, renamed or "
            "deleted, the whole lens a new container is born with included. Carries changes only -- read the container's current lenses first"
        ),
    )


class Schema(QuietErrorsSchema, kante.Schema):
    """kante.Schema, logging expected resolver errors as one line and bugs with a traceback (see logs.py)."""


schema = Schema(
    query=Query,
    subscription=Subscription,
    mutation=Mutation,
    extensions=[
        TelemetryExtension,
        # `only` optimization off, the rest on. It narrows the SELECT to the columns the
        # selection set names, which drops `kind` -- the column every discriminated
        # interface (Layer, Transformation) resolves its concrete type by. `is_type_of`
        # then reads a deferred field, Django refreshes it from the database, and that
        # happens on the event loop thread: "you cannot call this from an async context".
        # Column pruning saves bytes; select_related and prefetch_related save round
        # trips, and those are what the coordinate graph needs.
        DjangoOptimizerExtension(enable_only_optimization=False),
        AuthentikateExtension,
        # A guest of the organization is handed only what is in their collaborations.
        CollaborationGate,
        KoherentExtension,
    ],
    types=[
        *interface_types,
        *element_union_types,
        *step_types,
        *step_union_types,
        *light_path_union_types,
        *recording_union_types,
        *filter_inputs.filter_union_types,
        *recorded_block_types,
        *hardware_types,
        *hardware_union_types,
        *em_hardware_types,
        *em_hardware_union_types,
        *layer_render_node_types,
        *layer_types,
        *lens_types,
        *chart_types.chart_layer_types,
        *grid_types.grid_layer_types,
        *transformation_types,
        *transform_union_types,
        *derived_from_union_types,
        *color_by_union_types,
        *file_link_union_types,
        *identification_union_types,
        *sample_step_types,
    ],
    # The union member inputs above are referenced by no field: they are published for
    # codegen, and the directive on each says which flat union input it belongs to.
    schema_directives=[unionElementOf],
    config=StrawberryConfig(
        scalar_map={
            **core_scalars.SCALAR_MAP,
            **datalayer_scalars.SCALAR_MAP,
            **kanne_scalars.SCALAR_MAP,
            **embedding_scalars,
            **rich_text.SCALAR_MAP,
            **identity_types.SCALAR_MAP,
            **filter_inputs.SCALAR_MAP,
        }
    ),
)

# Which structure each type is (`@identified`), and, behind the gate, that mikro lets guests in.
annotate_schema(schema, mikro_service)
