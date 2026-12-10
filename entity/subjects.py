"""What data is about, through what it was made from: ``subjects``.

Only acquired data carries a MEASURES mention: a mask segmented out of an image, a table
measured on it, a crop written out of it say nothing of their own. They are about what their
source is about, so this walks ``lineage`` up from the data and gathers the MEASURES mentions
of every container on the way, nearest first, each with the container it was said of. A shape
measures nothing either: it lies in its collection, which is drawn over an image, so a shape is
walked from its collection, one hop up. Nothing is stored: every read walks the edges.
"""

import kante
import strawberry
from django.db import connection
from django.db.models import Q
from kante.types import Info

from core import models as core_models
from core.logic import lineage as lineage_logic
from core.logic.lineage import LineageNode
from core.logic.organization import organization_row
from core.types.lineage import LineageNodeKind, LineageRef, LineageRootInput
from entity import enums, models
from entity.types import InstanceMention

#: How far up the walk goes at most: a crop of a deconvolution of a fusion is three.
MAX_UP = 8
#: Ancestors kept per walk; a lineage wider than this upward is a fusion of many tiles.
WALK_LIMIT = 200
WALK_FANOUT = 50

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


def _source_of(mention: models.InstanceMention) -> tuple[str, int] | None:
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


def subjects(info: Info, start: LineageRootInput, up: int = 4) -> list[Subject]:
    """The MEASURES mentions of ``start`` and of what it was made from, ``up`` hops, nearest first."""
    organization = organization_row(info.context.request.organization)
    up = max(0, min(up, MAX_UP))
    kind = LineageNodeKind(start.kind).value
    pk = int(start.id)

    #: Each container on the way up, at its nearest depth.
    depths: dict[tuple[str, int], int] = {(kind, pk): 0}
    walks: list[tuple[tuple[str, int], int]] = [((kind, pk), 0)]
    if kind == lineage_logic.ANNOTATION:
        collection = (
            core_models.Annotation.objects.filter(
                pk=pk, collection__organization=organization
            )
            .values_list("collection_id", flat=True)
            .first()
        )
        if collection is None:
            return []
        node = (LineageNodeKind.ANNOTATION_COLLECTION.value, collection)
        depths[node] = 1
        walks.append((node, 1))

    with connection.cursor() as cursor:
        for root, offset in walks:
            rows, _ = lineage_logic._walk(
                cursor,
                root,
                down=False,
                depth=up - offset,
                limit=WALK_LIMIT,
                fanout=WALK_FANOUT,
                org=organization.pk,
            )
            for row_kind, row_pk, depth in rows:
                key = (row_kind, row_pk)
                if key not in depths or depth + offset < depths[key]:
                    depths[key] = depth + offset

    by_kind: dict[str, list[int]] = {}
    for row_kind, row_pk in depths:
        by_kind.setdefault(row_kind, []).append(row_pk)
    sources = Q()
    for row_kind, pks in by_kind.items():
        for column in _SOURCE_COLUMNS.get(row_kind, ()):
            sources |= Q(**{f"{column}__in": pks})
    if not sources:
        return []

    found = []
    for mention in models.InstanceMention.objects.filter(
        sources,
        organization=organization,
        verb=enums.InstanceVerbChoices.MEASURES.value,
    ).select_related("anchor", "segmentation"):
        source = _source_of(mention)
        if source is None or source not in depths:
            continue
        found.append((depths[source], source, mention))

    # The containers named in `via`, scoped and named like `lineage`'s nodes.
    named = {
        source: LineageNode(kind=source[0], pk=source[1], depth=depth)
        for depth, source, _ in found
        if depth > 0
    }
    lineage_logic._hydrate_nodes(named, organization)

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
            )
        result.append(Subject(mention=mention, depth=depth, via=via))  # pyright: ignore[reportArgumentType]
    return result
