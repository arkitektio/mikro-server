"""The neighbourhood of entities, events and the data about them: ``entityGraph``.

A breadth-first walk from an entity, an event or a project's members: what a thing is part
of and its parts, its relations, the events it took part in (and their other participants),
what it was made from and into, and the data mentioning it. Data is where it stops: a data
node's key is ``lineage``'s, which walks on from there. One batch of queries a hop; a node
whose neighbours were left out (by depth, ``fanout`` or ``limit``) says so in ``has_more``,
and how many of each edge kind in ``more``. ``entityGraphUnfold`` walks on from nodes a
client already shows.
"""

import dataclasses
import datetime
from collections.abc import Callable
from enum import Enum
from typing import Any

import kante
import strawberry
from django.db.models import Count, F, Q, QuerySet, Window
from django.db.models.functions import RowNumber
from kante.types import Info

from core.logic import lineage as lineage_logic
from core.logic.lineage import LineageNode
from core.logic.organization import organization_row
from core.scoping import get_for_org
from core.types.lineage import LineageNodeKind
from entity import blinding, enums, logic, models, relations
from entity.subjects import source_of
from entity.types import EntityKind, Protocol

MAX_DEPTH = 6
MAX_LIMIT = 1000
MAX_FANOUT = 200

ENTITY = "entity"
EVENT = "event"

Key = tuple[str, int]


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
    description="What an entity graph edge says: PART_OF (part to whole), RELATION (source to target), PARTICIPATES (entity to event), MENTIONS (entity to the data about it), MADE_FROM (what an event made to what it was made from: a slice to its brain, a pup to its parents), CONTINUES (one event of an entity's life to its next; only when asked for in `include`)"
)
class EntityGraphEdgeKind(str, Enum):
    PART_OF = "PART_OF"
    RELATION = "RELATION"
    PARTICIPATES = "PARTICIPATES"
    MENTIONS = "MENTIONS"
    MADE_FROM = "MADE_FROM"
    CONTINUES = "CONTINUES"


#: What a walk follows when `include` is left out.
DEFAULT_INCLUDE = frozenset(EntityGraphEdgeKind) - {EntityGraphEdgeKind.CONTINUES}


@strawberry.enum(
    description="Which way PART_OF and MADE_FROM are followed: DOWN (its parts, what was made from it: its lifetime on), UP (what it is part of and made from), BOTH"
)
class EntityGraphLineage(str, Enum):
    UP = "UP"
    DOWN = "DOWN"
    BOTH = "BOTH"


@strawberry.input(description="What an entity graph starts from")
class EntityGraphRootInput:
    kind: EntityGraphRootKind
    id: strawberry.ID = strawberry.field(
        description="Its ID; a project starts from its members"
    )


@strawberry.input(
    description="Which partners a walk reaches: the participants an event leads to, and the other end of a MADE_FROM. Every set field must hold"
)
class EntityGraphPartnerFilter:
    roles: list[str] | None = strawberry.field(
        default=None, description="Only in these roles: `primary`, `slice`"
    )
    directions: list[enums.RoleDirection] | None = strawberry.field(
        default=None,
        description="Only so: THROUGH and OUT leave out the reagents put in",
    )
    categories: list[enums.KindCategory] | None = strawberry.field(
        default=None, description="Only entities of kinds of these categories"
    )
    kinds: list[strawberry.ID] | None = strawberry.field(
        default=None, description="Only entities of these kinds"
    )


@strawberry.input(
    description="Which events a walk goes through: participations, MADE_FROM and mentions of other events are left out"
)
class EntityGraphEventFilter:
    categories: list[enums.EventCategory] | None = None
    from_: datetime.datetime | None = strawberry.field(
        default=None,
        name="from",
        description="Only events from then on (an event without a start, by when it was recorded)",
    )
    to: datetime.datetime | None = strawberry.field(
        default=None, description="Only events before then"
    )


@kante.type(
    description="How many neighbours of one edge kind a node has that are not drawn"
)
class EntityGraphMore:
    kind: EntityGraphEdgeKind
    count: int
    role: str | None = strawberry.field(
        default=None,
        description="(an event's PARTICIPATES) The role they are left out of: one entry per role, a role none of whose participants were sent included",
    )
    direction: enums.RoleDirection | None = strawberry.field(
        default=None, description="(an event's PARTICIPATES) How that role takes part"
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
        description="Whether a neighbour of it is left out (by depth, `fanout` or `limit`): unfold it to continue. Never for data: walk on with `lineage`"
    )
    more: list[EntityGraphMore] = strawberry.field(
        description="(has more) how many of each edge kind are left out: `+12 PARTICIPATES`"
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
    protocol: Protocol | None = strawberry.field(
        description="(EVENT) The protocol it followed: its name, its symbol"
    )


@kante.type(description="One link in an entity graph")
class EntityGraphEdge:
    key: strawberry.ID
    kind: EntityGraphEdgeKind
    source: strawberry.ID = strawberry.field(
        description="A node key: the part, the relation's source, the participant, the entity mentioned, the earlier event"
    )
    target: strawberry.ID = strawberry.field(
        description="A node key: the whole, the relation's target, the event, the data, the next event"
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
    entity: strawberry.ID | None = strawberry.field(
        default=None, description="(CONTINUES) The entity whose life it is"
    )


@kante.type(
    description="Entities, events and the data about them, around a start: `entityGraph`"
)
class EntityGraph:
    roots: list[strawberry.ID] = strawberry.field(
        description="The start's node keys: a project's members, the nodes unfolded"
    )
    nodes: list[EntityGraphNode]
    edges: list[EntityGraphEdge] = strawberry.field(
        description="Every edge between two of `nodes`; an unfold's may end at a node it was told to `exclude`"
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
    source: Key
    target: Key
    detail: dict = dataclasses.field(default_factory=dict)


#: What a left-out count is of: an edge kind, and for an event's participants their role and direction.
_More = tuple[EntityGraphEdgeKind, str | None, str | None]


@dataclasses.dataclass(frozen=True)
class _Side:
    """One way an edge kind is followed: from ``here`` nodes, by ``column``, to ``other`` (None: data, read off each row); no ``make``: a life (CONTINUES)."""

    edge: EntityGraphEdgeKind
    here: str
    column: str
    rows: QuerySet
    other: str | None
    make: Callable[[Any], "_Edge | None"] | None
    other_kind: str = ENTITY
    related: tuple[str, ...] = ()


def _get(row: Any, path: str) -> Any:  # noqa: ANN401 -- a model row or a value off it
    for part in path.split("__"):
        row = getattr(row, part)
    return row


def _capped(queryset: QuerySet, by: str, fanout: int) -> QuerySet:
    """At most ``fanout`` + 1 rows for each value of ``by``, oldest first: one more says some were left out."""
    return queryset.annotate(
        row_n=Window(RowNumber(), partition_by=[F(by)], order_by=F("pk").asc())
    ).filter(row_n__lte=fanout + 1)


def _part_edge(entity: Any) -> _Edge:  # noqa: ANN401 -- a model row
    return _Edge(
        f"partof:{entity.pk}",
        EntityGraphEdgeKind.PART_OF,
        (ENTITY, entity.pk),
        (ENTITY, entity.part_of_id),
    )


def _relation_edge(relation: Any) -> _Edge:  # noqa: ANN401 -- a model row
    return _Edge(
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
            event=strawberry.ID(str(relation.event_id)) if relation.event_id else None,
        ),
    )


def _participation_edge(p: Any) -> _Edge:  # noqa: ANN401 -- a model row
    return _Edge(
        f"participant:{p.pk}",
        EntityGraphEdgeKind.PARTICIPATES,
        (ENTITY, p.entity_id),
        (EVENT, p.event_id),
        dict(
            role=p.role,
            direction=enums.RoleDirection(p.direction) if p.direction else None,
        ),
    )


def _made_edge(link: Any) -> _Edge:  # noqa: ANN401 -- a model row
    made, source = link.participant, link.source
    return _Edge(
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


def _mention_edge(mention: Any) -> _Edge | None:  # noqa: ANN401 -- a model row
    data = source_of(mention)
    if data is None:
        return None
    return _Edge(
        f"mention:{mention.pk}",
        EntityGraphEdgeKind.MENTIONS,
        (ENTITY, mention.entity_id),
        data,
        dict(
            verb=enums.InstanceVerb(mention.verb),
            source_feature=mention.feature,
            event=strawberry.ID(str(mention.event_id)) if mention.event_id else None,
        ),
    )


@dataclasses.dataclass(frozen=True)
class Filters:
    lineage: EntityGraphLineage = EntityGraphLineage.BOTH
    partners: EntityGraphPartnerFilter | None = None
    events: EntityGraphEventFilter | None = None

    def partners_q(self, prefix: str) -> Q:
        """The partner filter, on participations reached by ``prefix``."""
        f, q = self.partners, Q()
        if f is None:
            return q
        if f.roles:
            q &= Q(**{f"{prefix}role__in": f.roles})
        if f.directions:
            q &= Q(**{f"{prefix}direction__in": [d.value for d in f.directions]})
        if f.categories:
            categories = [c.value for c in f.categories]
            q &= Q(**{f"{prefix}entity__kind__category__in": categories})
        if f.kinds:
            q &= Q(**{f"{prefix}entity__kind_id__in": list(f.kinds)})
        return q

    def events_q(self, prefix: str) -> Q:
        """The event filter, on events reached by ``prefix``."""
        f, q = self.events, Q()
        if f is None:
            return q
        if f.categories:
            q &= Q(**{f"{prefix}category__in": [c.value for c in f.categories]})
        for bound, op in ((f.from_, "gte"), (f.to, "lt")):
            if bound is not None:
                q &= Q(**{f"{prefix}start__{op}": bound}) | Q(
                    **{
                        f"{prefix}start__isnull": True,
                        f"{prefix}created_at__{op}": bound,
                    }
                )
        return q

    def follows(self, way: EntityGraphLineage) -> bool:
        return self.lineage in (way, EntityGraphLineage.BOTH)


def _sides(
    organization: object,
    view: blinding.View,
    include: set[EntityGraphEdgeKind],
    filters: Filters,
) -> list[_Side]:
    """Each way the walk follows an edge: its rows scoped, blinded and filtered."""
    kinds = EntityGraphEdgeKind
    up, down = EntityGraphLineage.UP, EntityGraphLineage.DOWN
    sides: list[_Side] = []
    if kinds.PART_OF in include:
        entities = models.Entity.objects.filter(organization=organization)
        if filters.follows(up):
            wholes = entities.filter(part_of__isnull=False)
            sides.append(
                _Side(kinds.PART_OF, ENTITY, "pk", wholes, "part_of_id", _part_edge)
            )
        if filters.follows(down):
            sides.append(
                _Side(kinds.PART_OF, ENTITY, "part_of_id", entities, "pk", _part_edge)
            )
    if kinds.RELATION in include:
        shown = relations.shown_relations(
            models.Relation.objects.filter(organization=organization)
        )
        for column, other in (("source_id", "target_id"), ("target_id", "source_id")):
            sides.append(
                _Side(
                    kinds.RELATION,
                    ENTITY,
                    column,
                    shown,
                    other,
                    _relation_edge,
                    related=("type",),
                )
            )
    participants = (
        models.Participant.objects.filter(
            organization=organization, entity__isnull=False
        )
        .exclude(event_id__in=list(view.hidden_events))
        .exclude(blinding.withheld_q(view))
        .filter(filters.events_q("event__"))
    )
    if kinds.PARTICIPATES in include:
        sides.append(
            _Side(
                kinds.PARTICIPATES,
                ENTITY,
                "entity_id",
                participants,
                "event_id",
                _participation_edge,
                other_kind=EVENT,
            )
        )
        sides.append(
            _Side(
                kinds.PARTICIPATES,
                EVENT,
                "event_id",
                participants.filter(filters.partners_q("")),
                "entity_id",
                _participation_edge,
            )
        )
    if kinds.CONTINUES in include:
        sides.append(
            _Side(
                kinds.CONTINUES,
                ENTITY,
                "entity_id",
                participants,
                "event_id",
                None,
                other_kind=EVENT,
                related=("event",),
            )
        )
    if kinds.MADE_FROM in include:
        links = (
            models.ParticipantSource.objects.filter(
                organization=organization,
                participant__entity__isnull=False,
                source__entity__isnull=False,
            )
            .exclude(participant__event_id__in=list(view.hidden_events))
            .exclude(blinding.withheld_q(view, "participant__"))
            .exclude(blinding.withheld_q(view, "source__"))
            .filter(filters.events_q("participant__event__"))
        )
        for way, column, other, partner in (
            (up, "participant__entity_id", "source__entity_id", "source__"),
            (down, "source__entity_id", "participant__entity_id", "participant__"),
        ):
            if filters.follows(way):
                sides.append(
                    _Side(
                        kinds.MADE_FROM,
                        ENTITY,
                        column,
                        links.filter(filters.partners_q(partner)),
                        other,
                        _made_edge,
                        related=("participant", "source"),
                    )
                )
    if kinds.MENTIONS in include:
        mentions = models.InstanceMention.objects.filter(organization=organization)
        if filters.events is not None:
            mentions = mentions.filter(
                Q(event__isnull=True) | filters.events_q("event__")
            )
        sides.append(
            _Side(
                kinds.MENTIONS,
                ENTITY,
                "entity_id",
                mentions,
                None,
                _mention_edge,
                related=("anchor", "segmentation"),
            )
        )
    return sides


class _Walk:
    def __init__(
        self,
        info: Info,
        *,
        include: set[EntityGraphEdgeKind],
        fanout: int,
        limit: int,
        filters: Filters,
        known: set[Key],
    ) -> None:
        self.organization = organization_row(info.context.request.organization)
        self.view = blinding.view_of(info)
        self.fanout = fanout
        self.limit = limit
        self.known = known
        self.nodes: dict[Key, _Node] = {}
        self.edges: dict[str, _Edge] = {}
        self.more: dict[Key, dict[_More, int]] = {}
        self.truncated = False
        self.sides = _sides(self.organization, self.view, include, filters)

    def add(self, key: Key, depth: int) -> bool:
        """Take in a node; whether it is in (new or not), false once ``limit`` is reached."""
        if key in self.nodes:
            return True
        if len(self.nodes) >= self.limit:
            self.truncated = True
            return False
        self.nodes[key] = _Node(kind=key[0], pk=key[1], depth=depth)
        return True

    def _rows(self, side: _Side, ids: list[int], only: set[Key] | None) -> QuerySet:
        """A side's rows from these nodes: to ``only`` those (uncapped), else past the known ones, capped."""
        rows = side.rows.filter(**{f"{side.column}__in": ids})
        if side.other is not None:
            if only is not None:
                to = [pk for kind, pk in only if kind == side.other_kind]
                rows = rows.filter(**{f"{side.other}__in": to})
            else:
                known = [pk for kind, pk in self.known if kind == side.other_kind]
                if known:
                    rows = rows.exclude(**{f"{side.other}__in": known})
        if side.related:
            rows = rows.select_related(*side.related)
        return rows if only is not None else _capped(rows, side.column, self.fanout)

    def hop(
        self,
        frontier: list[_Node],
        depth: int,
        *,
        grow: bool,
        only: set[Key] | None = None,
    ) -> list[_Node]:
        """The neighbours of ``frontier``: taken in at ``depth`` when ``grow``, else only edges among known nodes.

        With ``only``, just the edges to those nodes: an unfold's links to what the client shows.
        """
        found: list[tuple[_Node, Key, _Edge | None]] = []
        by_key = {(n.kind, n.pk): n for n in frontier}
        ids = {
            kind: [n.pk for n in frontier if n.kind == kind] for kind in (ENTITY, EVENT)
        }
        cut: set[Key] = set()
        for side in self.sides:
            if not ids[side.here]:
                continue
            if only is not None and (side.other is None or side.make is None):
                continue
            lives: dict[int, list] = {}
            for row in self._rows(side, ids[side.here], only):
                here_pk = _get(row, side.column)
                if only is None and row.row_n > self.fanout:
                    cut.add((side.here, here_pk))
                    continue
                here = by_key[(side.here, here_pk)]
                if side.make is None:
                    lives.setdefault(here_pk, []).append(row)
                    found.append((here, (EVENT, row.event_id), None))
                    continue
                edge = side.make(row)
                if edge is None:
                    continue
                there = (
                    (side.other_kind, _get(row, side.other))
                    if side.other is not None
                    else edge.target
                )
                found.append((here, there, edge))
            for entity, rows in lives.items():
                found.extend(
                    (by_key[(ENTITY, entity)], edge.target, edge)
                    for edge in _life(entity, rows)
                )

        for key in cut:
            by_key[key].has_more = True
        grown: list[_Node] = []
        for here, there, edge in found:
            if there in self.known:
                if edge is not None:
                    self.edges.setdefault(edge.key, edge)
                continue
            if there not in self.nodes:
                if not grow or not self.add(there, depth):
                    here.has_more = True
                    continue
                if there[0] in (ENTITY, EVENT):
                    grown.append(self.nodes[there])
            if edge is not None:
                self.edges.setdefault(edge.key, edge)
        return grown

    def count_more(self) -> None:
        """For each node with more: how many neighbours of each edge kind it has, less those drawn; an event's participants per role."""
        waiting = [
            n for n in self.nodes.values() if n.has_more and n.kind in (ENTITY, EVENT)
        ]
        if not waiting:
            return
        total: dict[Key, dict[_More, int]] = {}
        for side in self.sides:
            pks = [n.pk for n in waiting if n.kind == side.here]
            if side.make is None or not pks:
                continue
            by_role = (
                side.here == EVENT and side.edge == EntityGraphEdgeKind.PARTICIPATES
            )
            columns = (side.column, "role", "direction") if by_role else (side.column,)
            counted = (
                side.rows.filter(**{f"{side.column}__in": pks})
                .order_by()
                .values(*columns)
                .annotate(n=Count("pk"))
            )
            for row in counted:
                per = total.setdefault((side.here, row[side.column]), {})
                more = (
                    (side.edge, row["role"], row["direction"] or None)
                    if by_role
                    else (side.edge, None, None)
                )
                per[more] = per.get(more, 0) + row["n"]
        drawn: dict[Key, dict[_More, int]] = {}
        for edge in self.edges.values():
            for end in {edge.source, edge.target}:
                more: _More = (edge.kind, None, None)
                if end[0] == EVENT and edge.kind == EntityGraphEdgeKind.PARTICIPATES:
                    direction = edge.detail.get("direction")
                    more = (
                        edge.kind,
                        edge.detail.get("role"),
                        direction.value if direction is not None else None,
                    )
                per = drawn.setdefault(end, {})
                per[more] = per.get(more, 0) + 1
        for key, per in total.items():
            shown = drawn.get(key, {})
            left = {more: n - shown.get(more, 0) for more, n in per.items()}
            self.more[key] = {more: n for more, n in left.items() if n > 0}


def _life(entity: int, rows: list) -> list[_Edge]:
    """An entity's events in time order, each to the next: CONTINUES."""
    life = sorted(rows, key=lambda r: (r.event.start or r.event.created_at, r.event_id))
    return [
        _Edge(
            f"continues:{entity}:{a.event_id}:{b.event_id}",
            EntityGraphEdgeKind.CONTINUES,
            (EVENT, a.event_id),
            (EVENT, b.event_id),
            dict(entity=strawberry.ID(f"{ENTITY}:{entity}")),
        )
        for a, b in zip(life, life[1:], strict=False)
        if a.event_id != b.event_id
    ]


def walk(
    info: Info,
    roots: list[Key],
    *,
    depth: int,
    limit: int,
    fanout: int,
    include: set[EntityGraphEdgeKind],
    filters: Filters | None = None,
    known: set[Key] | None = None,
) -> EntityGraph:
    """Breadth-first from ``roots``, ``depth`` hops; one more hop only links what is already in and marks ``has_more``.

    ``known`` nodes (what a client already shows) are never sent nor walked through, but edges to them are.
    """
    state = _Walk(
        info,
        include=include,
        fanout=fanout,
        limit=limit,
        filters=filters or Filters(),
        known=(known or set()) - set(roots),
    )
    frontier = [state.nodes[key] for key in roots if state.add(key, 0)]
    for hop in range(1, depth + 1):
        if not frontier:
            break
        frontier = state.hop(frontier, hop, grow=True)
    if frontier:
        state.hop(frontier, depth + 1, grow=False)
    if state.known:
        walked = [n for n in state.nodes.values() if n.kind in (ENTITY, EVENT)]
        state.hop(walked, depth + 1, grow=False, only=state.known)
    state.count_more()
    return _answer(state, roots)


def _answer(state: _Walk, roots: list[Key]) -> EntityGraph:
    org = state.organization
    by_kind: dict[str, list[int]] = {}
    for kind, pk in state.nodes:
        by_kind.setdefault(kind, []).append(pk)

    named: dict[Key, EntityGraphNode] = {}
    entities = models.Entity.objects.filter(
        pk__in=by_kind.get(ENTITY, []), organization=org
    ).values_list("pk", "name", "kind_id")
    rows = list(entities)
    kinds = models.EntityKind.objects.in_bulk({kind for _, _, kind in rows})
    for pk, name, kind in rows:
        code = state.view.codes.get(pk)
        named[(ENTITY, pk)] = _node(
            state,
            (ENTITY, pk),
            EntityGraphNodeKind.ENTITY,
            code if code is not None else name,
            entity_kind=kinds[kind],  # pyright: ignore[reportArgumentType]
            coded=code is not None,
        )
    events = list(
        models.Event.objects.filter(
            pk__in=by_kind.get(EVENT, []), organization=org
        ).values_list(
            "pk",
            "name",
            "protocol_id",
            "category",
            "start",
            "end",
            "setup_id",
            "setup__name",
        )
    )
    protocols = models.Protocol.objects.in_bulk({row[2] for row in events if row[2]})
    for pk, name, protocol_id, category, start, end, setup, setup_name in events:
        protocol = protocols.get(protocol_id)
        named[(EVENT, pk)] = _node(
            state,
            (EVENT, pk),
            EntityGraphNodeKind.EVENT,
            name or (protocol.name if protocol else None) or str(category).title(),
            protocol=protocol,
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
            state,
            key,
            EntityGraphNodeKind.DATA,
            found.name,
            lineage_kind=LineageNodeKind(key[0]),
        )

    def drawn(end: Key) -> bool:
        return end in named or end in state.known

    edges = [
        EntityGraphEdge(
            key=strawberry.ID(edge.key),
            kind=edge.kind,
            source=strawberry.ID(f"{edge.source[0]}:{edge.source[1]}"),
            target=strawberry.ID(f"{edge.target[0]}:{edge.target[1]}"),
            **{name: edge.detail.get(name) for name in _DETAIL},
        )
        for edge in state.edges.values()
        if drawn(edge.source)
        and drawn(edge.target)
        and (edge.source in named or edge.target in named)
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
    "entity",
)


def _node(
    state: _Walk, key: Key, kind: EntityGraphNodeKind, name: str, **detail: object
) -> EntityGraphNode:
    node = state.nodes[key]
    values: dict = dict(
        lineage_kind=None,
        entity_kind=None,
        coded=False,
        category=None,
        start=None,
        end=None,
        setup=None,
        setup_name=None,
        protocol=None,
    )
    values.update(detail)
    has_more = node.has_more and kind != EntityGraphNodeKind.DATA
    more = sorted(
        state.more.get(key, {}).items(),
        key=lambda item: (item[0][0].value, item[0][1] or "", item[0][2] or ""),
    )
    return EntityGraphNode(
        key=strawberry.ID(node.key),
        kind=kind,
        id=strawberry.ID(str(node.pk)),
        name=name,
        depth=node.depth,
        has_more=has_more,
        more=[
            EntityGraphMore(
                kind=e,
                count=n,
                role=role,
                direction=enums.RoleDirection(direction) if direction else None,
            )
            for (e, role, direction), n in more
        ]
        if has_more
        else [],
        **values,
    )


def _bounded(depth: int, limit: int, fanout: int) -> dict:
    return dict(
        depth=max(0, min(depth, MAX_DEPTH)),
        limit=max(1, min(limit, MAX_LIMIT)),
        fanout=max(1, min(fanout, MAX_FANOUT)),
    )


def _event_root(info: Info, id: object) -> Key:
    event = get_for_org(models.Event, info, id=id)
    if event.pk in blinding.view_of(info).hidden_events:
        raise PermissionError("You are blind to this event")
    return (EVENT, event.pk)


def _key(raw: object) -> Key:
    kind, _, pk = str(raw).partition(":")
    if not kind or not pk.isdigit():
        raise ValueError(f"`{raw}` is no node key: `entity:5`, `event:3`")
    return kind, int(pk)


def entity_graph(
    info: Info,
    start: EntityGraphRootInput,
    depth: int = 2,
    limit: int = 300,
    fanout: int = 50,
    include: list[EntityGraphEdgeKind] | None = None,
    lineage: EntityGraphLineage = EntityGraphLineage.BOTH,
    partners: EntityGraphPartnerFilter | None = None,
    events: EntityGraphEventFilter | None = None,
) -> EntityGraph:
    """The entities, events and data around ``start``; see :func:`walk`."""
    if start.kind == EntityGraphRootKind.ENTITY:
        roots = [(ENTITY, get_for_org(models.Entity, info, id=start.id).pk)]
    elif start.kind == EntityGraphRootKind.EVENT:
        roots = [_event_root(info, start.id)]
    else:
        project = get_for_org(models.Project, info, id=start.id)
        roots = [
            (ENTITY, pk)
            for pk in sorted(logic.project_entity_ids(project, inherited=False))
        ]
    return walk(
        info,
        roots,
        **_bounded(depth, limit, fanout),
        include=set(include) if include else set(DEFAULT_INCLUDE),
        filters=Filters(lineage=lineage, partners=partners, events=events),
    )


def entity_graph_unfold(
    info: Info,
    keys: list[strawberry.ID],
    exclude: list[strawberry.ID] | None = None,
    depth: int = 1,
    limit: int = 300,
    fanout: int = 50,
    include: list[EntityGraphEdgeKind] | None = None,
    lineage: EntityGraphLineage = EntityGraphLineage.BOTH,
    partners: EntityGraphPartnerFilter | None = None,
    events: EntityGraphEventFilter | None = None,
) -> EntityGraph:
    """Walk on from nodes a client shows; what it ``exclude``s is not sent again, nor counted against ``fanout``."""
    roots: list[Key] = []
    for raw in keys:
        kind, pk = _key(raw)
        if kind == ENTITY:
            roots.append((ENTITY, get_for_org(models.Entity, info, id=pk).pk))
        elif kind == EVENT:
            roots.append(_event_root(info, pk))
        else:
            raise ValueError(
                f"`{raw}` is data: walk on from it with `lineage`; only entities and events unfold"
            )
    return walk(
        info,
        roots,
        **_bounded(depth, limit, fanout),
        include=set(include) if include else set(DEFAULT_INCLUDE),
        filters=Filters(lineage=lineage, partners=partners, events=events),
        known={_key(raw) for raw in exclude or []},
    )
