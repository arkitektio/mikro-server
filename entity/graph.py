"""The neighbourhood of entities, events and the data about them: ``entityGraph``.

A breadth-first walk from an entity, an event or a project's members: what a thing is part
of and its parts, its relations, the events it took part in (and their other participants),
and the data mentioning it. Data is where it stops: a data node's key is ``lineage``'s, which
walks on from there. One batch of queries a hop; a node whose neighbours were left out (by
depth, ``fanout`` or ``limit``) says so in ``has_more``.
"""

import dataclasses
import datetime
from collections.abc import Callable, Iterable
from enum import Enum
from typing import Any

import kante
import strawberry
from django.db.models import F, QuerySet, Window
from django.db.models.functions import RowNumber
from kante.types import Info

from core.logic import lineage as lineage_logic
from core.logic.lineage import LineageNode
from core.logic.organization import organization_row
from core.scoping import get_for_org
from core.types.lineage import LineageNodeKind
from entity import blinding, enums, logic, models, relations
from entity.subjects import source_of
from entity.types import EntityKind

MAX_DEPTH = 6
MAX_LIMIT = 1000
MAX_FANOUT = 200

ENTITY = "entity"
EVENT = "event"


@strawberry.enum(description="What an entity graph starts from")
class EntityGraphRootKind(str, Enum):
    ENTITY = "ENTITY"
    EVENT = "EVENT"
    PROJECT = "PROJECT"


@strawberry.enum(
    description="What an entity graph node is: a thing, an event, or data (walk on with `lineage`)"
)
class EntityGraphNodeKind(str, Enum):
    ENTITY = "ENTITY"
    EVENT = "EVENT"
    DATA = "DATA"


@strawberry.enum(
    description="What an entity graph edge says: PART_OF (part to whole), RELATION (source to target), PARTICIPATES (entity to event), MENTIONS (entity to the data about it), MADE_FROM (what an event made to what it was made from: a slice to its brain, a pup to its parents). Leave PARTICIPATES out for things alone, made from things, without their events"
)
class EntityGraphEdgeKind(str, Enum):
    PART_OF = "PART_OF"
    RELATION = "RELATION"
    PARTICIPATES = "PARTICIPATES"
    MENTIONS = "MENTIONS"
    MADE_FROM = "MADE_FROM"


@strawberry.input(description="What an entity graph starts from")
class EntityGraphRootInput:
    kind: EntityGraphRootKind
    id: strawberry.ID = strawberry.field(
        description="Its ID; a project starts from its members"
    )


@kante.type(description="One entity, event or piece of data in an entity graph")
class EntityGraphNode:
    key: strawberry.ID = strawberry.field(
        description="`entity:<id>`, `event:<id>`, or a data node's `lineage` key (`dataset:<id>`): what edges name"
    )
    kind: EntityGraphNodeKind
    id: strawberry.ID
    name: str = strawberry.field(description="Its name; a coded entity's code")
    depth: int = strawberry.field(description="Hops from the nearest root")
    has_more: bool = strawberry.field(
        description="Whether a neighbour of it is left out (by depth, `fanout` or `limit`): root a walk here to continue. Never for data: walk on with `lineage`"
    )
    lineage_kind: LineageNodeKind | None = strawberry.field(
        description="(DATA) Its kind, as `lineage(start:)` takes it"
    )
    entity_kind: EntityKind | None = strawberry.field(description="(ENTITY) Its kind")
    coded: bool = strawberry.field(
        description="(ENTITY) Shown by its code: you are blind to a project it is in"
    )
    category: enums.EventCategory | None = strawberry.field(
        description="(EVENT) What happened"
    )
    start: datetime.datetime | None = strawberry.field(
        description="(EVENT) When it began"
    )
    end: datetime.datetime | None = strawberry.field(
        description="(EVENT) When it ended"
    )
    setup: strawberry.ID | None = strawberry.field(
        description="(EVENT) The setup it happened on"
    )
    setup_name: str | None = strawberry.field(
        description="(EVENT) Its setup's name: the vibratome, the confocal"
    )


@kante.type(description="One link in an entity graph")
class EntityGraphEdge:
    key: strawberry.ID
    kind: EntityGraphEdgeKind
    source: strawberry.ID = strawberry.field(
        description="A node key: the part, the relation's source, the participant, the entity mentioned"
    )
    target: strawberry.ID = strawberry.field(
        description="A node key: the whole, the relation's target, the event, the data"
    )
    label: str | None = strawberry.field(
        description="(RELATION) How the source relates"
    )
    inverse_label: str | None = strawberry.field(
        description="(RELATION) How the target reads it; null when it reads the same both ways"
    )
    relation_type: strawberry.ID | None = strawberry.field(
        description="(RELATION) Its type"
    )
    source_feature: str | None = strawberry.field(
        description="(RELATION) The source's feature it starts at; (MENTIONS) the feature mentioned"
    )
    target_feature: str | None = strawberry.field(
        description="(RELATION) The target's feature it ends at"
    )
    role: str | None = strawberry.field(description="(PARTICIPATES) The role")
    direction: enums.RoleDirection | None = strawberry.field(
        description="(PARTICIPATES) How the role takes part"
    )
    verb: enums.InstanceVerb | None = strawberry.field(
        description="(MENTIONS) MEASURES or MARKS"
    )
    event: strawberry.ID | None = strawberry.field(
        description="(RELATION) The event that shows it; (MENTIONS) the measurement that acquired it; (MADE_FROM) the event that made it"
    )
    source_role: str | None = strawberry.field(
        default=None,
        description="(MADE_FROM) the role of what it was made from; `role` is the made thing's",
    )


@kante.type(
    description="Entities, events and the data about them, around a start: `entityGraph`"
)
class EntityGraph:
    roots: list[strawberry.ID] = strawberry.field(
        description="The start's node keys: a project's members"
    )
    nodes: list[EntityGraphNode]
    edges: list[EntityGraphEdge] = strawberry.field(
        description="Every edge between two of `nodes`"
    )
    truncated: bool = strawberry.field(
        description="Whether the walk stopped at `limit`"
    )


@dataclasses.dataclass
class _Node:
    kind: str
    pk: int
    depth: int
    has_more: bool = False

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.pk}"


@dataclasses.dataclass
class _Edge:
    key: str
    kind: EntityGraphEdgeKind
    source: tuple[str, int]
    target: tuple[str, int]
    detail: dict = dataclasses.field(default_factory=dict)


def _capped(queryset: QuerySet, by: str, fanout: int) -> QuerySet:
    """At most ``fanout`` + 1 rows for each value of ``by``, oldest first: one more says some were left out."""
    return queryset.annotate(
        row_n=Window(RowNumber(), partition_by=[F(by)], order_by=F("pk").asc())
    ).filter(row_n__lte=fanout + 1)


class _Walk:
    def __init__(
        self,
        info: Info,
        *,
        include: set[EntityGraphEdgeKind],
        fanout: int,
        limit: int,
    ) -> None:
        self.organization = organization_row(info.context.request.organization)
        self.view = blinding.view_of(info)
        self.include = include
        self.fanout = fanout
        self.limit = limit
        self.nodes: dict[tuple[str, int], _Node] = {}
        self.edges: dict[str, _Edge] = {}
        self.truncated = False

    def add(self, key: tuple[str, int], depth: int) -> bool:
        """Take in a node; whether it is in (new or not), false once ``limit`` is reached."""
        if key in self.nodes:
            return True
        if len(self.nodes) >= self.limit:
            self.truncated = True
            return False
        self.nodes[key] = _Node(kind=key[0], pk=key[1], depth=depth)
        return True

    def hop(self, frontier: list[_Node], depth: int, *, grow: bool) -> list[_Node]:
        """The neighbours of ``frontier``: taken in at ``depth`` when ``grow``, else only edges among known nodes."""
        found: list[tuple[_Node, tuple[str, int], _Edge | None]] = []
        entities = [n.pk for n in frontier if n.kind == ENTITY]
        events = [n.pk for n in frontier if n.kind == EVENT]
        by_key = {(n.kind, n.pk): n for n in frontier}
        cut: set[tuple[str, int]] = set()

        def capped(rows: Iterable, kind: str, key: Callable[[Any], int]) -> Iterable:
            for row in rows:
                if row.row_n > self.fanout:
                    cut.add((kind, key(row)))
                    continue
                yield row

        org = self.organization
        if entities and EntityGraphEdgeKind.PART_OF in self.include:
            for pk, whole in models.Entity.objects.filter(
                pk__in=entities, organization=org, part_of__isnull=False
            ).values_list("pk", "part_of_id"):
                edge = _Edge(
                    f"partof:{pk}",
                    EntityGraphEdgeKind.PART_OF,
                    (ENTITY, pk),
                    (ENTITY, whole),
                )
                found.append((by_key[(ENTITY, pk)], (ENTITY, whole), edge))
            parts = _capped(
                models.Entity.objects.filter(part_of_id__in=entities, organization=org),
                "part_of_id",
                self.fanout,
            ).only("pk", "part_of_id")
            for part in capped(parts, ENTITY, lambda r: r.part_of_id):
                edge = _Edge(
                    f"partof:{part.pk}",
                    EntityGraphEdgeKind.PART_OF,
                    (ENTITY, part.pk),
                    (ENTITY, part.part_of_id),
                )
                found.append(
                    (by_key[(ENTITY, part.part_of_id)], (ENTITY, part.pk), edge)
                )

        if entities and EntityGraphEdgeKind.RELATION in self.include:
            shown = relations.shown_relations(
                models.Relation.objects.filter(organization=org)
            )
            for column, other in (
                ("source_id", "target_id"),
                ("target_id", "source_id"),
            ):
                rows = _capped(
                    shown.filter(**{f"{column}__in": entities}), column, self.fanout
                ).select_related("type")
                for relation in capped(rows, ENTITY, lambda r, c=column: getattr(r, c)):
                    edge = _Edge(
                        f"relation:{relation.pk}",
                        EntityGraphEdgeKind.RELATION,
                        (ENTITY, relation.source_id),
                        (ENTITY, relation.target_id),
                        dict(
                            label=relation.type.label,
                            inverse_label=relation.type.inverse_label,
                            relation_type=strawberry.ID(str(relation.type_id)),
                            source_feature=relation.source_feature,
                            target_feature=relation.target_feature,
                            event=strawberry.ID(str(relation.event_id))
                            if relation.event_id
                            else None,
                        ),
                    )
                    here = by_key[(ENTITY, getattr(relation, column))]
                    found.append((here, (ENTITY, getattr(relation, other)), edge))

        if (entities or events) and EntityGraphEdgeKind.PARTICIPATES in self.include:
            participants = models.Participant.objects.filter(organization=org).exclude(
                event_id__in=list(self.view.hidden_events)
            )
            for ids, column in ((entities, "entity_id"), (events, "event_id")):
                if not ids:
                    continue
                rows = _capped(
                    participants.filter(**{f"{column}__in": ids}), column, self.fanout
                )
                kind = ENTITY if column == "entity_id" else EVENT
                for p in capped(rows, kind, lambda r, c=column: getattr(r, c)):
                    if not self.view.shows(p.event_id, p.role):
                        continue
                    edge = _Edge(
                        f"participant:{p.pk}",
                        EntityGraphEdgeKind.PARTICIPATES,
                        (ENTITY, p.entity_id),
                        (EVENT, p.event_id),
                        dict(
                            role=p.role,
                            direction=enums.RoleDirection(p.direction)
                            if p.direction
                            else None,
                        ),
                    )
                    if kind == ENTITY:
                        found.append(
                            (by_key[(ENTITY, p.entity_id)], (EVENT, p.event_id), edge)
                        )
                    else:
                        found.append(
                            (by_key[(EVENT, p.event_id)], (ENTITY, p.entity_id), edge)
                        )

        if entities and EntityGraphEdgeKind.MADE_FROM in self.include:
            links = models.ParticipantSource.objects.filter(organization=org)
            for column in ("participant__entity_id", "source__entity_id"):
                rows = _capped(
                    links.filter(**{f"{column}__in": entities}), column, self.fanout
                ).select_related("participant", "source")
                for link in capped(
                    rows,
                    ENTITY,
                    lambda r, c=column: (
                        r.participant.entity_id
                        if c.startswith("participant")
                        else r.source.entity_id
                    ),
                ):
                    made, source = link.participant, link.source
                    if not (
                        self.view.shows(made.event_id, made.role)
                        and self.view.shows(source.event_id, source.role)
                    ):
                        continue
                    edge = _Edge(
                        f"made:{link.pk}",
                        EntityGraphEdgeKind.MADE_FROM,
                        (ENTITY, made.entity_id),
                        (ENTITY, source.entity_id),
                        dict(
                            role=made.role,
                            source_role=source.role,
                            event=strawberry.ID(str(made.event_id)),
                        ),
                    )
                    if column == "participant__entity_id":
                        found.append(
                            (
                                by_key[(ENTITY, made.entity_id)],
                                (ENTITY, source.entity_id),
                                edge,
                            )
                        )
                    else:
                        found.append(
                            (
                                by_key[(ENTITY, source.entity_id)],
                                (ENTITY, made.entity_id),
                                edge,
                            )
                        )

        if entities and EntityGraphEdgeKind.MENTIONS in self.include:
            rows = _capped(
                models.InstanceMention.objects.filter(
                    entity_id__in=entities, organization=org
                ),
                "entity_id",
                self.fanout,
            ).select_related("anchor", "segmentation")
            for mention in capped(rows, ENTITY, lambda r: r.entity_id):
                data = source_of(mention)
                if data is None:
                    continue
                edge = _Edge(
                    f"mention:{mention.pk}",
                    EntityGraphEdgeKind.MENTIONS,
                    (ENTITY, mention.entity_id),
                    data,
                    dict(
                        verb=enums.InstanceVerb(mention.verb),
                        source_feature=mention.feature,
                        event=strawberry.ID(str(mention.event_id))
                        if mention.event_id
                        else None,
                    ),
                )
                found.append((by_key[(ENTITY, mention.entity_id)], data, edge))

        for key in cut:
            by_key[key].has_more = True
        grown: list[_Node] = []
        for here, there, edge in found:
            if there not in self.nodes:
                if not grow or not self.add(there, depth):
                    here.has_more = True
                    continue
                if there[0] in (ENTITY, EVENT):
                    grown.append(self.nodes[there])
            if edge is not None:
                self.edges.setdefault(edge.key, edge)
        return grown


def walk(
    info: Info,
    roots: list[tuple[str, int]],
    *,
    depth: int,
    limit: int,
    fanout: int,
    include: set[EntityGraphEdgeKind],
) -> EntityGraph:
    """Breadth-first from ``roots``, ``depth`` hops; one more hop only links what is already in and marks ``has_more``."""
    state = _Walk(info, include=include, fanout=fanout, limit=limit)
    frontier = [state.nodes[key] for key in roots if state.add(key, 0)]
    for hop in range(1, depth + 1):
        if not frontier:
            break
        frontier = state.hop(frontier, hop, grow=True)
    if frontier:
        state.hop(frontier, depth + 1, grow=False)
    return _answer(state, roots)


def _answer(state: _Walk, roots: list[tuple[str, int]]) -> EntityGraph:
    org = state.organization
    by_kind: dict[str, list[int]] = {}
    for kind, pk in state.nodes:
        by_kind.setdefault(kind, []).append(pk)

    named: dict[tuple[str, int], EntityGraphNode] = {}
    entities = models.Entity.objects.filter(
        pk__in=by_kind.get(ENTITY, []), organization=org
    ).values_list("pk", "name", "kind_id")
    rows = list(entities)
    kinds = models.EntityKind.objects.in_bulk({kind for _, _, kind in rows})
    for pk, name, kind in rows:
        node = state.nodes[(ENTITY, pk)]
        code = state.view.codes.get(pk)
        named[(ENTITY, pk)] = _node(
            node,
            EntityGraphNodeKind.ENTITY,
            code if code is not None else name,
            entity_kind=kinds[kind],  # pyright: ignore[reportArgumentType]
            coded=code is not None,
        )
    for (
        pk,
        name,
        protocol,
        category,
        start,
        end,
        setup,
        setup_name,
    ) in models.Event.objects.filter(
        pk__in=by_kind.get(EVENT, []), organization=org
    ).values_list(
        "pk",
        "name",
        "protocol__name",
        "category",
        "start",
        "end",
        "setup_id",
        "setup__name",
    ):
        named[(EVENT, pk)] = _node(
            state.nodes[(EVENT, pk)],
            EntityGraphNodeKind.EVENT,
            name or protocol or str(category).title(),
            category=enums.EventCategory(category),
            start=start,
            end=end,
            setup=None if setup is None else strawberry.ID(str(setup)),
            setup_name=setup_name,
        )
    data = {
        key: LineageNode(kind=key[0], pk=key[1], depth=node.depth)
        for key, node in state.nodes.items()
        if key[0] not in (ENTITY, EVENT)
    }
    lineage_logic.hydrate_nodes(data, org)
    for key, found in data.items():
        named[key] = _node(
            state.nodes[key],
            EntityGraphNodeKind.DATA,
            found.name,
            lineage_kind=LineageNodeKind(key[0]),
        )

    edges = [
        EntityGraphEdge(
            key=strawberry.ID(edge.key),
            kind=edge.kind,
            source=strawberry.ID(f"{edge.source[0]}:{edge.source[1]}"),
            target=strawberry.ID(f"{edge.target[0]}:{edge.target[1]}"),
            **{name: edge.detail.get(name) for name in _DETAIL},
        )
        for edge in state.edges.values()
        if edge.source in named and edge.target in named
    ]
    return EntityGraph(
        roots=[
            strawberry.ID(f"{kind}:{pk}") for kind, pk in roots if (kind, pk) in named
        ],
        nodes=sorted(named.values(), key=lambda n: (n.depth, n.key)),
        edges=edges,
        truncated=state.truncated,
    )


_DETAIL = (
    "label",
    "inverse_label",
    "relation_type",
    "source_feature",
    "target_feature",
    "role",
    "direction",
    "verb",
    "event",
    "source_role",
)


def _node(
    node: _Node, kind: EntityGraphNodeKind, name: str, **detail: object
) -> EntityGraphNode:
    values: dict = dict(
        lineage_kind=None,
        entity_kind=None,
        coded=False,
        category=None,
        start=None,
        end=None,
        setup=None,
        setup_name=None,
    )
    values.update(detail)
    return EntityGraphNode(
        key=strawberry.ID(node.key),
        kind=kind,
        id=strawberry.ID(str(node.pk)),
        name=name,
        depth=node.depth,
        has_more=node.has_more and kind != EntityGraphNodeKind.DATA,
        **values,
    )


def entity_graph(
    info: Info,
    start: EntityGraphRootInput,
    depth: int = 2,
    limit: int = 300,
    fanout: int = 50,
    include: list[EntityGraphEdgeKind] | None = None,
) -> EntityGraph:
    """The entities, events and data around ``start``; see :func:`walk`."""
    if start.kind == EntityGraphRootKind.ENTITY:
        roots = [(ENTITY, get_for_org(models.Entity, info, id=start.id).pk)]
    elif start.kind == EntityGraphRootKind.EVENT:
        event = get_for_org(models.Event, info, id=start.id)
        if event.pk in blinding.view_of(info).hidden_events:
            raise PermissionError("You are blind to this event")
        roots = [(EVENT, event.pk)]
    else:
        project = get_for_org(models.Project, info, id=start.id)
        roots = [
            (ENTITY, pk)
            for pk in sorted(logic.project_entity_ids(project, inherited=False))
        ]
    return walk(
        info,
        roots,
        depth=max(0, min(depth, MAX_DEPTH)),
        limit=max(1, min(limit, MAX_LIMIT)),
        fanout=max(1, min(fanout, MAX_FANOUT)),
        include=set(include) if include else set(EntityGraphEdgeKind),
    )
