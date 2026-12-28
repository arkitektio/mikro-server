"""What data is about, through what it was made from: ``subjects``.

Only acquired data carries a MEASURES mention: a mask segmented out of an image, a table
measured on it, a crop written out of it say nothing of their own. They are about what their
source is about, so this walks ``lineage`` up from the data and gathers the MEASURES mentions
of every container on the way, nearest first, each with the container it was said of. A shape
measures nothing either: it lies on the images whose lenses it OVERLAPS, one hop up, wherever the
two are registered (a scene's collection has no edge to any image); its collection's own edges
are walked too. Nothing is stored: every read walks the edges.
"""

import dataclasses
import datetime
from collections.abc import Iterable

import kante
import strawberry
from asgiref.sync import sync_to_async
from django.db import connection
from django.db.models import Q
from graphql import OperationType
from kante.types import Info
from strawberry.dataloader import DataLoader

from core import models as core_models
from core.logic import lineage as lineage_logic
from core.logic.lineage import LineageNode
from core.logic.organization import organization_row
from core.types.lineage import LineageNodeKind, LineageRef, LineageRootInput
from core.utils import per_request
from entity import enums, logic, models
from entity.types import InstanceMention

#: How far up the walk goes at most: a crop of a deconvolution of a fusion is three.
MAX_UP = 8
#: Ancestors kept per walk; a lineage wider than this upward is a fusion of many tiles.
WALK_LIMIT = 200
WALK_FANOUT = 50
#: Shapes of a collection read to find the images under it, newest first.
SHAPES_READ = 20

#: The mention columns naming a container of each lineage kind. A mask label (segmentation)
#: MARKS rather than MEASURES, but a mention of either sits on its dataset.
_SOURCE_COLUMNS: dict[str, tuple[str, ...]] = {
    LineageNodeKind.DATASET.value: ("anchor__dataset_id", "segmentation__dataset_id"),
    LineageNodeKind.TABLE_DATASET.value: ("anchor__table_id",),
    LineageNodeKind.SPARSE_DATASET.value: ("anchor__sparse_id",),
    LineageNodeKind.SCALAR_DATASET.value: ("scalar_id",),
    LineageNodeKind.ANNOTATION.value: ("annotation_id",),
}


@kante.type(
    description="An entity some data is about: a MEASURES mention of the data itself, or (`depth` > 0) of something it was made from, named in `via`"
)
class Subject:
    mention: InstanceMention = strawberry.field(
        description="The MEASURES mention: the entity, which of its features, the measurement that acquired it"
    )
    depth: int = strawberry.field(
        description="0 when the data itself says it; else how many lineage hops up the container saying it is"
    )
    via: LineageRef | None = strawberry.field(
        description="The container the mention is of, when it is not the data itself: the image a mask was segmented from, the image a shape is drawn over"
    )


def source_of(mention: models.InstanceMention) -> tuple[str, int] | None:
    """The lineage node a mention is said from."""
    if mention.annotation_id is not None:
        return (LineageNodeKind.ANNOTATION.value, mention.annotation_id)
    if mention.scalar_id is not None:
        return (LineageNodeKind.SCALAR_DATASET.value, mention.scalar_id)
    anchor = mention.anchor or mention.segmentation
    if anchor is None:
        return None
    if anchor.dataset_id is not None:
        return (LineageNodeKind.DATASET.value, anchor.dataset_id)
    if anchor.table_id is not None:
        return (LineageNodeKind.TABLE_DATASET.value, anchor.table_id)
    if anchor.sparse_id is not None:
        return (LineageNodeKind.SPARSE_DATASET.value, anchor.sparse_id)
    return None


Node = tuple[str, int]
#: Walks already taken in one batch: (root, depth) -> the rows above it.
Walked = dict[tuple[Node, int], list[tuple[str, int, int]]]


def _walk_up(organization: int, root: Node, depth: int, walked: Walked) -> list:
    """The containers above ``root``, ``depth`` hops; each walk once per ``walked``."""
    if (root, depth) not in walked:
        with connection.cursor() as cursor:
            walked[(root, depth)], _ = lineage_logic._walk(
                cursor,
                root,
                down=False,
                depth=depth,
                limit=WALK_LIMIT,
                fanout=WALK_FANOUT,
                org=organization,
            )
    return walked[(root, depth)]


def _containers(
    info: Info,
    organization: int,
    start: Node,
    up: int,
    walked: Walked,
    shape: core_models.Annotation | None = None,
) -> dict[Node, int]:
    """Each container on the way up from ``start``, at its nearest depth; a shape's images one hop up."""
    kind, pk = start
    depths: dict[Node, int] = {start: 0}
    roots: list[tuple[Node, int]] = [(start, 0)]
    drawn: list[core_models.Annotation] = []
    if kind == lineage_logic.ANNOTATION:
        if shape is None:
            shape = (
                core_models.Annotation.objects.filter(
                    pk=pk, collection__organization=organization
                )
                .select_related("collection")
                .first()
            )
        if shape is None:
            return {}
        node = (LineageNodeKind.ANNOTATION_COLLECTION.value, shape.collection_id)
        depths[node] = 1
        roots.append((node, 1))
        drawn = [shape]
    elif kind == LineageNodeKind.ANNOTATION_COLLECTION.value:
        drawn = list(
            core_models.Annotation.objects.filter(
                collection_id=pk, collection__organization=organization
            )
            .select_related("collection")
            .order_by("-pk")[:SHAPES_READ]
        )
    for image in images_under(info, drawn):
        node = (LineageNodeKind.DATASET.value, image)
        if depths.get(node, 2) > 1:
            depths[node] = 1
            roots.append((node, 1))

    for root, offset in roots:
        for row_kind, row_pk, depth in _walk_up(
            organization, root, up - offset, walked
        ):
            key = (row_kind, row_pk)
            if key not in depths or depth + offset < depths[key]:
                depths[key] = depth + offset
    return depths


def _measures(organization: int, nodes: Iterable[Node]) -> list[models.InstanceMention]:
    """The MEASURES mentions said of any of ``nodes``: one query."""
    by_kind: dict[str, list[int]] = {}
    for row_kind, row_pk in nodes:
        by_kind.setdefault(row_kind, []).append(row_pk)
    sources = Q()
    for row_kind, pks in by_kind.items():
        for column in _SOURCE_COLUMNS.get(row_kind, ()):
            sources |= Q(**{f"{column}__in": pks})
    if not sources:
        return []
    return list(
        models.InstanceMention.objects.filter(
            sources,
            organization=organization,
            verb=enums.InstanceVerbChoices.MEASURES.value,
        ).select_related("anchor__dataset", "segmentation", "event")
    )


def subjects(info: Info, start: LineageRootInput, up: int = 4) -> list[Subject]:
    """The MEASURES mentions of ``start`` and of what it was made from, ``up`` hops, nearest first."""
    organization = organization_row(info.context.request.organization)
    up = max(0, min(up, MAX_UP))
    depths = _containers(
        info,
        organization.pk,
        (LineageNodeKind(start.kind).value, int(start.id)),
        up,
        {},
    )
    found = []
    for mention in _measures(organization.pk, depths):
        source = source_of(mention)
        if source is None or source not in depths:
            continue
        found.append((depths[source], source, mention))

    # The containers named in `via`, scoped and named like `lineage`'s nodes.
    named = {
        source: LineageNode(kind=source[0], pk=source[1], depth=depth)
        for depth, source, _ in found
        if depth > 0
    }
    lineage_logic.hydrate_nodes(named, organization)

    result = []
    for depth, source, mention in sorted(
        found, key=lambda entry: (entry[0], entry[2].created_at, entry[2].pk)
    ):
        via = None
        if depth > 0:
            node = named.get(source)
            if node is None:
                # Another organization's container: what it says is not ours to show.
                continue
            via = LineageRef(
                key=strawberry.ID(node.key),
                kind=LineageNodeKind(node.kind),
                id=strawberry.ID(str(node.pk)),
                name=node.name,
                derivation_key=node.derivation_key,
            )
        result.append(Subject(mention=mention, depth=depth, via=via))  # pyright: ignore[reportArgumentType]
    return result


def images_under(info: Info, shapes: Iterable[core_models.Annotation]) -> list[int]:
    """The datasets whose lenses the shapes OVERLAP: the images they lie on, wherever both are registered."""
    from core import enums as core_enums
    from core.logic import space_graph

    found: set[int] = set()
    for shape in shapes:

        def make(shape: core_models.Annotation = shape) -> set[int]:
            under = space_graph.lenses_related_to(
                info, shape, core_enums.AnnotationLensRelation.OVERLAPS
            )
            return set(
                core_models.ArrayLens.objects.filter(under).values_list(
                    "dataset_id", flat=True
                )
            )

        found |= per_request(info, f"subjects.images_under:{shape.pk}", make)
    return sorted(found)


@dataclasses.dataclass
class Under:
    """What a MARKS lies on: the images, and the nearest MEASURES of them or of what they were made from."""

    images: list[int]
    measures: list[models.InstanceMention]
    #: The images' rows, the caller's organization's, by id.
    datasets: list[core_models.ArrayDataset] = dataclasses.field(default_factory=list)
    #: The latest acquisition time among the measures; read in the batch, which may query.
    acquired_at: datetime.datetime | None = None

    @property
    def measurement(self) -> models.Event | None:
        """The latest measurement among them."""
        events = [m.event for m in self.measures if m.event is not None]
        dated = [e for e in events if e.start is not None]
        if dated:
            return max(dated, key=lambda e: (e.start, e.pk))
        return max(events, key=lambda e: e.pk) if events else None


def under_marks(info: Info, ids: list[int]) -> list[Under]:
    """What each MARKS lies on, for a page at once: one walk per image or collection, one MEASURES query."""
    organization = organization_row(info.context.request.organization).pk
    marks = models.InstanceMention.objects.filter(
        pk__in=ids, organization=organization
    ).select_related("annotation__collection", "segmentation")
    by_id = {m.pk: m for m in marks}
    walked: Walked = {}
    found: dict[int, tuple[list[int], dict[Node, int]]] = {}
    for mention in by_id.values():
        source = source_of(mention)
        if source is None:
            continue
        depths = _containers(
            info, organization, source, MAX_UP, walked, shape=mention.annotation
        )
        images = sorted(
            pk
            for (kind, pk), depth in depths.items()
            if kind == LineageNodeKind.DATASET.value
            and depth == (0 if source[0] == kind else 1)
        )
        found[mention.pk] = (images, depths)
    every = {node for _, depths in found.values() for node in depths}
    said: dict[Node, list[models.InstanceMention]] = {}
    for measure in _measures(organization, every):
        if (source := source_of(measure)) is not None:
            said.setdefault(source, []).append(measure)

    rows_by_id = core_models.ArrayDataset.objects.filter(
        pk__in={pk for images, _ in found.values() for pk in images},
        organization=organization,
    ).in_bulk()
    result = []
    for pk in ids:
        images, depths = found.get(int(pk), ([], {}))
        rows = [(d, m) for node, d in depths.items() for m in said.get(node, [])]
        nearest = min((d for d, _ in rows), default=0)
        measures = [m for d, m in rows if d == nearest]
        times = [t for t in (logic.acquired_at(m) for m in measures) if t]
        result.append(
            Under(
                images,
                measures,
                [rows_by_id[i] for i in images if i in rows_by_id],
                max(times, default=None),
            )
        )
    return result


def under_mark_loader(info: Info) -> "DataLoader[int, Under]":
    """The request's loader for `under_marks`: a page of marks is one batch. A mutation gets a fresh one."""

    async def load(keys: list[int]) -> list[Under]:
        return await sync_to_async(under_marks)(info, list(keys))

    store = getattr(info.context, "_loaders", None)
    operation = getattr(getattr(info, "operation", None), "operation", None)
    if store is None or operation != OperationType.QUERY:
        return DataLoader(load_fn=load)
    if "subjects.under_marks" not in store:
        store["subjects.under_marks"] = DataLoader(load_fn=load)
    return store["subjects.under_marks"]
