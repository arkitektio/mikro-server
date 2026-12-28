"""The directed lineage walk: from one container or file, what it came from and what came of it.

The sibling of :func:`core.logic.graph.lineage_graph`, which answers a different question.
That one hands back the whole undirected *component* -- standing on a derived dataset it
climbs to the raw image and comes back down every other branch of it -- one ORM round trip per
generation, and it knows only derivation edges. This one is what a lineage *viewer* asks:

- **Directed.** ``up`` hops of ancestors and ``down`` hops of descendants, never a sideways
  turn, so a node's siblings are only there once someone expands its parent.
- **Files are nodes.** A :class:`~core.models.FileLink` is the edge between a file and the
  container it was ingested into (SOURCE) or exported as (RENDITION). It is no part of the
  coordinate graph, which is why ``lineage_graph`` cannot see it.
- **One recursive CTE per direction**, so the round trips do not grow with depth.

**The recursion is index-driven from the frontier.** Every step starts at a frontier node and
reaches only through indexed foreign keys (container -> its systems -> ``Transformation`` by
``input_id``/``output_id`` -> the other end's container by ``coordinate_system_id``). Nothing
org-wide is ever materialized, so the walk costs what the lineage costs, whatever else the
organization holds. The outer ``LIMIT`` carries no ``ORDER BY``/``DISTINCT``, so Postgres stops
evaluating the recursion once it has enough rows rather than walking everything and
discarding it.

**Generated, never hand-written.** Every container fragment is built from
:data:`~core.logic.graph.CONTAINERS` and :data:`~core.logic.graph._KEYING_ORDER`, so the SQL
cannot drift from :func:`~core.logic.graph.container_map` and
:func:`~core.logic.graph.is_derivation_edge`; ``tests/test_lineage.py`` pins the parity.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterable
from functools import cache
from typing import TYPE_CHECKING, Any

from authentikate.models import App, Client, Release
from django.db import connection
from django.db.models import Count, Max

from core import enums, models, scalars
from core.logic.graph import _KEYING_ORDER, CONTAINERS, MODEL_BY_KEY, Container
from core.made import Keyed
from core.models.array_dataset import selection_label
from core.scoping import organization_path
from embeddings import engine
from embeddings.search import query_vector

if TYPE_CHECKING:
    from authentikate.models import Organization
    from django.db.backends.utils import CursorWrapper
    from django.db.models import QuerySet

#: The file's node key. A file has no coordinate system and keys to no container, so it is
#: named here rather than in ``CONTAINERS``.
FILE = "file"

#: A shape's node key. A shape is no container either: it lives in its collection's space,
#: so no edge keys to it. It is reached through its own lineage -- the shapes it was made
#: from and made into (``AnnotationSource``), and the data computed along or within it
#: (``DerivationShape``) -- and only ever walked from, never fanned out to from
#: its collection, which may hold thousands.
ANNOTATION = "annotation"

#: Every node kind that is no container, with the model its rows are.
NON_CONTAINER_MODELS: dict[str, type] = {
    FILE: models.File,
    ANNOTATION: models.Annotation,
}

#: How a hop was made: a derivation edge or a file link. Short tags, since they ride every
#: row of the recursion.
VIA_TRANSFORMATION = "T"
VIA_FILE_LINK = "F"
#: A shape made from a shape: an ``AnnotationSource`` row.
VIA_ANNOTATION_DERIVATION = "A"
#: Data computed along or within a shape: the same ``Transformation`` a ``T`` hop crosses
#: into the shape's collection, crossed from the shape instead, through its
#: ``DerivationShape`` row (the via id). Its own tag, so the two hops one edge makes are two
#: lineage edges and never one key, and the shapes of one batch edge are one edge each.
VIA_SHAPE_EDGE = "S"
#: Shapes a person judged on the data: an ``AnnotationSource`` lens row, one hop per collection
#: however many shapes it holds. Only where a walk asks (``judged``): it is what was looked at,
#: never a dependency, so deletes and measurements must not follow it. Sorts after ``T``, so a
#: derivation edge between the same two wins (:func:`_hops`).
VIA_JUDGED_ON = "U"

COLLECTION = "annotationcollection"
JUDGED = enums.OriginChoices.JUDGED.value


def model_of(kind: str) -> type:
    """The model a node kind's rows are."""
    model = NON_CONTAINER_MODELS.get(kind) or MODEL_BY_KEY.get(kind)
    if model is None:
        raise ValueError(
            f"No lineage starts at a {kind}: start at the data it belongs to"
        )
    return model


def node_pk(kind: str, raw: int | str | None) -> int | None:  # noqa: ARG001 -- every kind's pk is an integer
    """A node's pk as Python keys it: the walk carries every pk as text, and every kind's is an integer."""
    if raw is None:
        return None
    return int(raw)


def _as(kind: str, key: str, pk: str, cast: str = "bigint") -> str:
    """``pk`` as the type ``key``'s rows have, and NULL for every other kind.

    The walk carries pks as text: CASE is the one construct Postgres evaluates in order, so
    the cast runs only for the kind it belongs to, and the result is still a per-row value an
    FK index can be probed with.
    """
    return f"CASE WHEN {kind} = '{key}' THEN ({pk})::{cast} END"


MAX_DEPTH = 10
MAX_LIMIT = 1000
MAX_FANOUT = 200

#: Lenses listed per node. The whole lens and every lens an edge leaves from are always
#: listed; the rest fill up to this, oldest first. A dataset an agent has cut a crop out of
#: per annotation can hold hundreds, and a tile is not the place to list them.
MAX_LENSES = 16


def _q(name: str) -> str:
    return connection.ops.quote_name(name)


def _column(model: type, field: str) -> str:
    return model._meta.get_field(field).column


@dataclasses.dataclass(frozen=True)
class _Source:
    """One container table, as the SQL reads it: where its rows are, which space each lives in, whose node each is."""

    key: str
    #: FROM clause, aliased ``x`` (and ``l`` for a lens' base row).
    from_sql: str
    system: str
    root: str
    row_pk: str
    #: Position in ``_KEYING_ORDER``: a higher one wins a shared space.
    priority: int
    #: Whether its rows are lenses (``l`` the base row).
    lens: bool = False


def _source(container: Container, priority: int) -> _Source:
    model = container.model
    table = _q(model._meta.db_table)
    if issubclass(model, models.Lens):
        # Multi-table inheritance: the space is on the base row, the container FK on the child.
        base = _q(models.Lens._meta.db_table)
        ptr = _q(model._meta.pk.column)
        root = _q(_column(model, container.root_field.removesuffix("_id")))
        return _Source(
            key=container.key,
            from_sql=f"{base} l JOIN {table} x ON x.{ptr} = l.{_q('id')}",
            system=f"l.{_q(_column(models.Lens, 'coordinate_system'))}",
            root=f"x.{root}",
            row_pk=f"l.{_q('id')}",
            priority=priority,
            lens=True,
        )
    pk = _q(model._meta.pk.column)
    root = (
        f"x.{pk}"
        if container.root_field == "pk"
        else f"x.{_q(_column(model, container.root_field.removesuffix('_id')))}"
    )
    return _Source(
        key=container.key,
        from_sql=f"{table} x",
        system=f"x.{_q(_column(model, 'coordinate_system'))}",
        root=root,
        row_pk=f"x.{pk}",
        priority=priority,
    )


@cache
def _sources() -> tuple[_Source, ...]:
    return tuple(
        _source(container, priority) for priority, container in enumerate(_KEYING_ORDER)
    )


@cache
def _file_link_columns() -> tuple[tuple[str, str], ...]:
    """``(container key, FileLink column)`` for every container a file can be linked to."""
    key_by_model = {model: key for key, model in MODEL_BY_KEY.items()}
    return tuple(
        (key_by_model[field.related_model], _q(field.column))
        for field in models.FileLink._meta.fields
        if field.is_relation and field.related_model in key_by_model
    )


def _key_of(system_expr: str) -> str:
    """The container a space keys to: :func:`container_map` for one space, as a LATERAL subquery.

    The dataset wins a space it lives in; otherwise the container latest in ``_KEYING_ORDER``
    does, and inside one container the lowest row -- the rule ``container_map`` gets by
    iterating in that order with later writes winning and rows written highest pk first.
    No row is a world (``("system", pk)``), and the join drops it.
    """
    arms = " UNION ALL ".join(
        f"SELECT '{s.key}'::text AS kind, {s.root}::text AS pk, {s.priority} AS prio, {s.row_pk}::bigint AS row_pk "
        f"FROM {s.from_sql} WHERE {s.system} = {system_expr}"
        for s in _sources()
    )
    return f"SELECT k.kind, k.pk FROM ({arms}) k ORDER BY k.prio DESC, k.row_pk ASC LIMIT 1"


def _systems_of(kind: str, pk: str) -> str:
    """Every space a container's own data lives in: the systems ``container_q`` matches for its key."""
    return " UNION ALL ".join(
        f"SELECT {s.system} FROM {s.from_sql} WHERE {kind} = '{s.key}' AND {s.root} = {_as(kind, s.key, pk)}"
        for s in _sources()
    )


def _own_system_of(kind: str, pk: str) -> str:
    """The one space a container's own row lives in -- where its derivation edges start, as ``derivation_edges`` reads them."""
    arms = []
    for key, model in MODEL_BY_KEY.items():
        arms.append(
            f"SELECT x.{_q(_column(model, 'coordinate_system'))} FROM {_q(model._meta.db_table)} x WHERE {kind} = '{key}' AND x.{_q(model._meta.pk.column)} = {_as(kind, key, pk)}"
        )
    return " UNION ALL ".join(arms)


def _not_drawing_surface(kind: str, pk: str) -> str:
    """:func:`~core.logic.graph.drawing_surfaces` as a guard: this node is not a scene's drawing collection.

    Such a collection is drawn, not computed, so it is never a lineage child -- see
    :func:`~core.logic.graph.is_lineage_edge`, which the reporters use for the same rule.
    """
    model = models.AnnotationCollection
    key = next(container.key for container in CONTAINERS if container.model is model)
    return (
        f"NOT EXISTS (SELECT 1 FROM {_q(model._meta.db_table)} ac WHERE {kind} = '{key}' "
        f"AND ac.{_q(model._meta.pk.column)} = {_as(kind, key, pk)} AND ac.{_q(_column(model, 'scene'))} IS NOT NULL)"
    )


_T = _q(models.Transformation._meta.db_table)
_FL = _q(models.FileLink._meta.db_table)
_AD = _q(models.AnnotationSource._meta.db_table)
_DS = _q(models.DerivationShape._meta.db_table)
_AN = _q(models.Annotation._meta.db_table)


def _transformation_columns() -> dict[str, str]:
    return {
        name: _q(_column(models.Transformation, name))
        for name in ("input", "output", "kind", "organization", "parts")
    }


def _file_link_arm(n: str, *, from_file: bool, direction: str) -> list[str]:
    """The file-link hops out of ``n``: from a file to its containers, or from a container to its files."""
    file_col = _q(_column(models.FileLink, "file"))
    org = _q(_column(models.FileLink, "organization"))
    dir_col = _q(_column(models.FileLink, "direction"))
    arms = []
    for key, column in _file_link_columns():
        if from_file:
            arms.append(
                f"SELECT '{key}'::text, fl.{column}::text, '{VIA_FILE_LINK}'::text, fl.{_q('id')}::bigint FROM {_FL} fl "
                f"WHERE {n}.kind = '{FILE}' AND fl.{file_col} = {_as(f'{n}.kind', FILE, f'{n}.pk')} AND fl.{column} IS NOT NULL AND fl.{dir_col} = '{direction}' AND fl.{org} = %(org)s"
            )
        else:
            arms.append(
                f"SELECT '{FILE}'::text, fl.{file_col}::text, '{VIA_FILE_LINK}'::text, fl.{_q('id')}::bigint FROM {_FL} fl "
                f"WHERE {n}.kind = '{key}' AND fl.{column} = {_as(f'{n}.kind', key, f'{n}.pk')} AND fl.{dir_col} = '{direction}' AND fl.{org} = %(org)s"
            )
    return arms


def _shape_arms(n: str, *, down: bool) -> list[str]:
    """The hops out of a shape node, through the FK indexes from the shape.

    Down: the shapes made from it, and the containers whose derivation edge names it (what
    ``annotation_derived_containers`` reads). Up: the shapes it was made from. A source
    deleted since leaves its link with no source, and no hop.
    """
    shape = _as(f"{n}.kind", ANNOTATION, f"{n}.pk")
    child, source, org = (
        _q(_column(models.AnnotationSource, name))
        for name in ("child", "source", "organization")
    )
    if not down:
        return [
            (
                f"SELECT '{ANNOTATION}'::text, d.{source}::text, '{VIA_ANNOTATION_DERIVATION}'::text, d.{_q('id')}::bigint FROM {_AD} d "
                f"WHERE {n}.kind = '{ANNOTATION}' AND d.{child} = {shape} AND d.{source} IS NOT NULL AND d.{org} = %(org)s"
            )
        ]
    t = _transformation_columns()
    member, annotation = (
        _q(_column(models.DerivationShape, name))
        for name in ("transformation", "annotation")
    )
    computed_in = f"t.{t['input']}"
    return [
        (
            f"SELECT '{ANNOTATION}'::text, d.{child}::text, '{VIA_ANNOTATION_DERIVATION}'::text, d.{_q('id')}::bigint FROM {_AD} d "
            f"WHERE {n}.kind = '{ANNOTATION}' AND d.{source} = {shape} AND d.{org} = %(org)s"
        ),
        (
            f"SELECT c.kind, c.pk, '{VIA_SHAPE_EDGE}'::text, m.{_q('id')}::bigint FROM {_DS} m "
            f"JOIN {_T} t ON t.{_q('id')} = m.{member} "
            f"CROSS JOIN LATERAL ({_key_of(computed_in)}) c "
            f"WHERE {n}.kind = '{ANNOTATION}' AND m.{annotation} = {shape} AND t.{t['organization']} = %(org)s "
            f"AND {_not_drawing_surface('c.kind', 'c.pk')}"
        ),
    ]


def _lenses_of(kind: str, pk: str) -> str:
    """Every lens over a container."""
    return " UNION ALL ".join(
        f"SELECT {s.row_pk} FROM {s.from_sql} WHERE {kind} = '{s.key}' AND {s.root} = {_as(kind, s.key, pk)}"
        for s in _sources()
        if s.lens
    )


def _judged_arms(n: str, *, down: bool) -> list[str]:
    """The :data:`VIA_JUDGED_ON` hops: data to the collections of shapes judged on one of its
    lenses, and a collection or a shape back to that data. The via id is the first such row."""
    child, lens, org, row = (
        _q(_column(models.AnnotationSource, name))
        for name in ("child", "source_lens", "organization", "id")
    )
    collection, pk = (
        _q(_column(models.Annotation, name)) for name in ("collection", "id")
    )
    if down:
        return [
            (
                f"SELECT '{COLLECTION}'::text, a.{collection}::text, '{VIA_JUDGED_ON}'::text, min(d.{row})::bigint"
                f" FROM ({_lenses_of(f'{n}.kind', f'{n}.pk')}) sl(id)"
                f" JOIN {_AD} d ON d.{lens} = sl.id JOIN {_AN} a ON a.{pk} = d.{child}"
                f" WHERE d.{org} = %(org)s AND ({n}.kind, {n}.pk) <> ('{COLLECTION}', a.{collection}::text)"
                f" GROUP BY a.{collection}"
            )
        ]
    return [
        f"SELECT '{s.key}'::text, {s.root}::text, '{VIA_JUDGED_ON}'::text, min(d.{row})::bigint"
        f" FROM {s.from_sql} JOIN {_AD} d ON d.{lens} = {s.row_pk} JOIN {_AN} a ON a.{pk} = d.{child}"
        f" WHERE {n}.kind = '{kind}' AND a.{column} = {_as(f'{n}.kind', kind, f'{n}.pk')} AND d.{org} = %(org)s"
        f" AND ({n}.kind, {n}.pk) <> ('{s.key}', {s.root}::text) GROUP BY {s.root}"
        for s in _sources()
        if s.lens
        for kind, column in ((COLLECTION, collection), (ANNOTATION, pk))
    ]


def _step(n: str, *, down: bool, judged: bool = False) -> str:
    """Every hop out of the frontier row ``n`` in one direction, as ``(kind, pk, via, via_id)``.

    Down: the containers whose derivation edges land in one of ``n``'s spaces
    (:func:`derived_containers`), the containers a file was ingested into, the files a
    container was exported as. Up: the mirror (:func:`derivation_edges`). ``judged`` adds
    :func:`_judged_arms`.
    """
    t = _transformation_columns()
    source = enums.FileLinkDirectionChoices.SOURCE.value
    rendition = enums.FileLinkDirectionChoices.RENDITION.value
    # The edges first, through the FK index from the frontier's spaces, and fenced (`OFFSET 0`)
    # so the planner cannot pull the key lookups below the join: those run once per edge
    # actually touching the frontier, never once per candidate.
    via_column, systems = (
        (t["output"], _systems_of(f"{n}.kind", f"{n}.pk"))
        if down
        else (t["input"], _own_system_of(f"{n}.kind", f"{n}.pk"))
    )
    edges = (
        f"SELECT t.{_q('id')} AS id, t.{t['input']} AS i, t.{t['output']} AS o FROM (SELECT DISTINCT * FROM ({systems}) u) sys(id) "
        f"JOIN {_T} t ON t.{via_column} = sys.id "
        # A key (`graph.is_dereference`) is never lineage: it says which object a pixel is.
        # Containment, as `graph.dereference_q`: false, never NULL, on an edge with no such part.
        f"""WHERE NOT (t.{t["parts"]} @> '[{{"kind": "FIELD", "params": {{"dereference": true}}}}]'::jsonb) """
        f"""AND NOT (t.{t["parts"]} @> '[{{"kind": "CONSTANT"}}]'::jsonb) """
        f"AND t.{t['organization']} = %(org)s OFFSET 0"
    )
    if down:
        derivation = (
            f"SELECT c.kind, c.pk, '{VIA_TRANSFORMATION}'::text, e.id::bigint FROM ({edges}) e "
            f"CROSS JOIN LATERAL ({_key_of('e.i')}) c "
            f"CROSS JOIN LATERAL ({_key_of('e.o')}) p "
            f"WHERE (c.kind, c.pk) <> (p.kind, p.pk) AND (c.kind, c.pk) <> ({n}.kind, {n}.pk) "
            f"AND {_not_drawing_surface('c.kind', 'c.pk')}"
        )
        links = _file_link_arm(n, from_file=True, direction=source) + _file_link_arm(
            n, from_file=False, direction=rendition
        )
    else:
        derivation = (
            f"SELECT p.kind, p.pk, '{VIA_TRANSFORMATION}'::text, e.id::bigint FROM ({edges}) e "
            f"CROSS JOIN LATERAL ({_key_of('e.o')}) p "
            f"WHERE (p.kind, p.pk) <> ({n}.kind, {n}.pk) AND {_not_drawing_surface(f'{n}.kind', f'{n}.pk')}"
        )
        links = _file_link_arm(n, from_file=False, direction=source) + _file_link_arm(
            n, from_file=True, direction=rendition
        )
    arms = " UNION ALL ".join(
        f"({arm})"
        for arm in [
            derivation,
            *links,
            *_shape_arms(n, down=down),
            *(_judged_arms(n, down=down) if judged else []),
        ]
    )
    return f"SELECT st.kind, st.pk, st.via, st.via_id FROM ({arms}) st(kind, pk, via, via_id)"


def _hops(n: str, *, down: bool, limit: str, judged: bool = False) -> str:
    """One row per neighbour of ``n`` -- its lowest-id hop -- the first ``limit`` of them by hop.

    A child is one hop however many edges reach it: a dataset's grid is shared by the dataset,
    its level-0 array and its whole lens, and a fusion names one parent through two lenses.
    """
    return (
        f"SELECT h.kind, h.pk, h.via, h.via_id FROM (SELECT DISTINCT ON (st.kind, st.pk) st.kind, st.pk, st.via, st.via_id FROM ({_step(n, down=down, judged=judged)}) st"
        f" ORDER BY st.kind, st.pk, st.via, st.via_id) h ORDER BY h.via, h.via_id LIMIT {limit}"
    )


@cache
def _walk_sql(down: bool, judged: bool = False) -> str:
    """One direction of the walk. Rows are ``(kind, pk, depth)`` and the union is ``UNION``, not ``UNION ALL``.

    That is what bounds it. A dataset's grid is shared by the dataset, its level-0 array and its
    whole lens, and a fusion names one parent twice: per row, a child is one hop however many
    edges reach it (``DISTINCT ON``), and across rows, a node reached by two paths at one depth is
    one row, so a diamond does not double and a cycle cannot outrun ``nodes x depth``.
    """
    return (
        "WITH RECURSIVE walk(kind, pk, depth) AS ("
        " SELECT %(root_kind)s::text, %(root_pk)s::text, 0"
        " UNION"
        " SELECT s.kind, s.pk, n.depth + 1"
        " FROM walk n"
        f" CROSS JOIN LATERAL ({_hops('n', down=down, limit='%(fanout)s', judged=judged)}) s"
        " WHERE n.depth < %(depth)s AND (s.kind, s.pk) <> (%(root_kind)s::text, %(root_pk)s::text)"
        ") SELECT kind, pk, depth FROM walk LIMIT %(limit)s"
    )


@cache
def _neighbours_sql(judged: bool = False) -> str:
    """Every node's first ``fanout + 1`` hops in both directions: the edges among the kept nodes, and whether there is more."""
    return (
        "SELECT n.kind, n.pk, true, s.kind, s.pk, s.via, s.via_id FROM unnest(%(kinds)s::text[], %(pks)s::text[]) AS n(kind, pk)"
        f" CROSS JOIN LATERAL ({_hops('n', down=True, limit='%(probe)s', judged=judged)}) s"
        " UNION ALL "
        "SELECT n.kind, n.pk, false, s.kind, s.pk, s.via, s.via_id FROM unnest(%(kinds)s::text[], %(pks)s::text[]) AS n(kind, pk)"
        f" CROSS JOIN LATERAL ({_hops('n', down=False, limit='%(probe)s', judged=judged)}) s"
    )


@dataclasses.dataclass
class LineageLens:
    pk: int
    label: str
    whole: bool
    #: (array lens) How many positions it keeps along each of its dataset's axes, in array
    #: order. None for any other kind of lens, and while its dataset's shape is unknown.
    shape: list[int] | None = None
    #: (array lens) Its stored, normalized slices: ``{axis, start, stop, step}``, one per
    #: narrowed axis, in array order. Empty for the whole lens and every other kind.
    slices: list[dict] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class LineageAxis:
    name: str
    type: str
    size: int | None = None
    #: The chunk extent along it: the store's inner chunk (the unit a reader decodes) when
    #: the store reports one, else the level's own ``chunk_shape``.
    chunk: int | None = None


@dataclasses.dataclass
class LineageNode:
    kind: str
    pk: int
    depth: int
    name: str = ""
    #: What the app that made it calls this output; None where nothing carries one.
    derivation_key: scalars.DerivationKey | None = None
    #: The scene its whole lens nominates: what its picture is of.
    default_scene_id: int | None = None
    created_at: object = None
    task_id: str | None = None
    has_more_up: bool = False
    has_more_down: bool = False
    lenses: list[LineageLens] = dataclasses.field(default_factory=list)
    lens_count: int = 0
    #: (array dataset) Its axes at level 0, in array order, with their sizes and chunks.
    axes: list[LineageAxis] = dataclasses.field(default_factory=list)
    dtype: str | None = None
    #: (array dataset) Resolution levels it holds, level 0 included.
    levels: int = 0
    #: Who made it, from its creation history row: the app of the client that wrote it,
    #: that app's release, the client's OAuth id, and the user it was made for (a task's
    #: assigner, else the writing user). Recorded for
    #: every write, through a task or not. None where the row or the client is gone.
    app: str | None = None
    app_version: str | None = None
    client_id: str | None = None
    creator: str | None = None
    #: (:func:`derived`) The steps of the path it matched, counted from 1: none for a node
    #: a path only passes through, and more than one where two steps ask the same.
    steps: list[int] = dataclasses.field(default_factory=list)
    #: COMPUTED or JUDGED: a shape's own, a container's edges', a drawing collection's shapes'.
    #: None for what was brought in.
    origin: str | None = None
    #: It is judged, or something it was made from is (:func:`judgements`).
    rests_on_judged: bool = False

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.pk}"


@dataclasses.dataclass
class LineageEdge:
    via: str
    via_id: int
    parent: tuple[str, int]
    child: tuple[str, int]
    kind: str = "DERIVATION"
    task_id: str | None = None
    transformation_kind: str | None = None
    value_relation: str | None = None
    annotation_id: str | None = None
    #: (a shape's DERIVATION) The label value the shape became in the child, if one.
    label: int | None = None
    #: (SHAPE_DERIVATION) How the child shape came from the parent shape.
    annotation_relation: str | None = None
    #: (DERIVATION, SHAPE_DERIVATION, JUDGED_ON) COMPUTED or JUDGED.
    origin: str | None = None
    #: (DERIVATION) The part the parent played, in its app's word.
    role: str | None = None
    #: (JUDGED_ON) How many of the child's shapes were judged on the parent.
    shape_count: int | None = None
    #: (JUDGED_ON) ``(role, app, shapes)`` per role and the app that said it.
    judged_roles: list[tuple[str | None, str | None, int]] = dataclasses.field(
        default_factory=list
    )
    primary: bool = False
    #: The parent's lens this step was computed from: the one whose space a derivation lands
    #: in, the whole lens for an export. None when the parent is a file.
    source_lens: int | None = None
    #: The action its task ran (rekuest's id, hash and name), from the task's provenance
    #: token. None without a task, or for a task whose token predates the claims.
    action_id: str | None = None
    action_hash: str | None = None
    action_name: str | None = None

    @property
    def key(self) -> str:
        return f"{self.via}:{self.via_id}"


@dataclasses.dataclass
class Lineage:
    nodes: list[LineageNode]
    edges: list[LineageEdge]
    truncated: bool


@cache
def _assert_direct_scoping() -> None:
    """Every table the walk filters by organization must carry it directly, or the filter would be the wrong one."""
    for model in (
        models.Transformation,
        models.FileLink,
        models.File,
        models.AnnotationSource,
        *MODEL_BY_KEY.values(),
    ):
        if organization_path(model) != "organization":
            raise LookupError(
                f"{model.__name__} is not scoped by a direct organization FK; the lineage walk would not scope it"
            )


def _walk(
    cursor: CursorWrapper,
    root: tuple[str, int],
    *,
    down: bool,
    depth: int,
    limit: int,
    fanout: int,
    org: int,
    judged: bool = False,
) -> tuple[list[tuple], bool]:
    if depth <= 0:
        return [], False
    cursor.execute(
        _walk_sql(down, judged),
        {
            "root_kind": root[0],
            "root_pk": str(root[1]),
            "depth": depth,
            "limit": limit + 1,
            "fanout": fanout,
            "org": org,
        },
    )
    rows = [(kind, node_pk(kind, pk), depth) for kind, pk, depth in cursor.fetchall()]
    return rows[:limit], len(rows) > limit


def hydrate_nodes(
    nodes: dict[tuple[str, int], LineageNode], organization: Organization
) -> None:
    """One query per node kind present. A node another organization owns is dropped, never named."""
    by_kind: dict[str, list[int]] = {}
    for kind, pk in nodes:
        by_kind.setdefault(kind, []).append(pk)

    for kind, pks in by_kind.items():
        if kind == ANNOTATION:
            _hydrate_shapes(nodes, pks, organization)
            continue
        model = model_of(kind)
        query = model.objects.filter(pk__in=pks, organization=organization)
        has_task = any(field.name == "created_through" for field in model._meta.fields)
        has_store = not has_task and any(
            field.name == "store" for field in model._meta.fields
        )
        columns = ["id", "name", "created_at"]
        if has_task:
            columns.append("created_through__task_id")
        elif has_store:
            columns.append("store__key")
        if issubclass(model, Keyed):
            columns.append("key")
        rows = {row["id"]: row for row in query.values(*columns)}
        for pk in pks:
            row = rows.get(pk)
            if row is None:
                del nodes[(kind, pk)]
                continue
            node = nodes[(kind, pk)]
            node.name = row["name"] or row.get("store__key") or ""
            node.derivation_key = row.get("key")
            node.created_at = row["created_at"]
            node.task_id = row.get("created_through__task_id")


def _hydrate_shapes(
    nodes: dict[tuple[str, int], LineageNode],
    pks: list[int],
    organization: Organization,
) -> None:
    """The shape nodes: named, and scoped through their collection, which is where a shape's organization is.

    A shape records no creation time of its own, so ``created_at`` stays unset.
    """
    rows = {
        row["id"]: row
        for row in models.Annotation.objects.filter(
            pk__in=pks, collection__organization=organization
        ).values("id", "name", "origin", "created_through__task_id")
    }
    for pk in pks:
        row = rows.get(pk)
        if row is None:
            del nodes[(ANNOTATION, pk)]
            continue
        node = nodes[(ANNOTATION, pk)]
        node.name = row["name"] or ""
        node.origin = row["origin"]
        node.task_id = row["created_through__task_id"]


def _hydrate_creators(nodes: dict[tuple[str, int], LineageNode]) -> None:
    """Who made each node: its creation history row's client (and that client's app) and user.

    One query per node kind present, on the kind's provenance history table. Every write is
    recorded there with the client it came through, whether a task was behind it or not, so
    this names the app for uploads and hand-made data too. The newest creation row wins
    (an id is only ever created once, but a restored object is created again).

    The nodes are already scoped (:func:`hydrate_nodes`), so their history rows are too.
    """
    by_kind: dict[str, list[int]] = {}
    for kind, pk in nodes:
        by_kind.setdefault(kind, []).append(pk)

    for kind, pks in by_kind.items():
        model = model_of(kind)
        manager = getattr(model._meta, "simple_history_manager_attribute", None)
        if manager is None:
            continue
        history = getattr(model, manager).model
        rows = (
            history.objects.filter(id__in=pks, history_type="+")
            .order_by("id", "-history_date")
            .distinct("id")
            .values(
                "id",
                "client__client_id",
                "client__release__app__identifier",
                "client__release__version",
                "history_user__sub",
                "task__assigner__sub",
            )
        )
        for row in rows:
            node = nodes[(kind, row["id"])]
            node.app = row["client__release__app__identifier"]
            node.app_version = row["client__release__version"]
            node.client_id = row["client__client_id"]
            # Made through a task: the person who assigned it, not the account the agent
            # wrote with (a shared agent writes for many people).
            node.creator = row["task__assigner__sub"] or row["history_user__sub"]


def _hydrate_actions(edges: list[LineageEdge]) -> None:
    """The action behind each edge's task: one query on the provenance tasks, by task id.

    Run after every edge has its task (its own, or its child's), so the action is that of
    the task the edge names. A task is per organization and the edges are already scoped.
    """
    from koherent.models import Task

    task_ids = {edge.task_id for edge in edges if edge.task_id}
    if not task_ids:
        return
    actions = {
        row["task_id"]: row
        for row in Task.objects.filter(
            task_id__in=task_ids, action_hash__isnull=False
        ).values("task_id", "action_id", "action_hash", "action_name")
    }
    for edge in edges:
        row = actions.get(edge.task_id) if edge.task_id else None
        if row:
            edge.action_id = row["action_id"]
            edge.action_hash = row["action_hash"]
            edge.action_name = row["action_name"]


def _hydrate_arrays(nodes: dict[tuple[str, int], LineageNode]) -> None:
    """Every array dataset's axes, shape, chunks and dtype, from its level-0 array: two queries.

    The nodes are already scoped (:func:`hydrate_nodes` dropped what another organization
    owns), so their arrays and axes are too.
    """
    pks = [pk for kind, pk in nodes if kind == "dataset"]
    if not pks:
        return
    arrays: dict[int, list[dict]] = {}
    for row in models.DataArray.objects.filter(dataset_id__in=pks).values(
        "dataset_id",
        "dataset__coordinate_system_id",
        "level",
        "shape",
        "chunk_shape",
        "store__chunks",
        "store__dtype",
    ):
        arrays.setdefault(row["dataset_id"], []).append(row)
    systems = {
        pk: rows[0]["dataset__coordinate_system_id"]
        for pk, rows in arrays.items()
        if rows[0]["dataset__coordinate_system_id"]
    }
    axes: dict[int, list[dict]] = {}
    for row in (
        models.Axis.objects.filter(coordinate_system_id__in=set(systems.values()))
        .order_by("order")
        .values("coordinate_system_id", "name", "type")
    ):
        axes.setdefault(row["coordinate_system_id"], []).append(row)

    for pk, rows in arrays.items():
        node = nodes[("dataset", pk)]
        base = min(rows, key=lambda row: row["level"])
        shape = base["shape"] if isinstance(base["shape"], list) else []
        chunks = base["store__chunks"] or base["chunk_shape"] or []
        node.levels = len(rows)
        node.dtype = base["store__dtype"]
        node.axes = [
            LineageAxis(
                name=axis["name"],
                type=axis["type"],
                size=shape[index] if index < len(shape) else None,
                chunk=chunks[index]
                if isinstance(chunks, list) and index < len(chunks)
                else None,
            )
            for index, axis in enumerate(axes.get(systems.get(pk), []))
        ]


def _lens_shape(node: LineageNode, slices: list[dict]) -> list[int] | None:
    """An array lens' shape: its dataset's, narrowed by its normalized slices."""
    if not node.axes or any(axis.size is None for axis in node.axes):
        return None
    by_axis = {entry.get("axis"): entry for entry in slices}
    shape = []
    for axis in node.axes:
        entry = by_axis.get(axis.name)
        if entry is None:
            shape.append(axis.size)
        else:
            shape.append(
                len(
                    range(
                        entry.get("start") or 0,
                        axis.size if entry.get("stop") is None else entry["stop"],
                        entry.get("step") or 1,
                    )
                )
            )
    return shape


def _hydrate_lenses(
    nodes: dict[tuple[str, int], LineageNode],
    edges: list[LineageEdge],
    landed_in: dict[int, int],
    organization: Organization,
) -> None:
    """Every node's lenses, one query per container kind, and which of them each edge leaves from.

    A derivation lands in one of its parent's spaces: a sliced lens' own system, or the
    container's grid -- where its whole lens lives, and its levels, whose edges are the whole
    lens' too. An export is written from the whole container. ``landed_in`` is each derivation
    edge's output system, by edge id.
    """
    by_kind: dict[str, list[int]] = {}
    for kind, pk in nodes:
        if kind not in NON_CONTAINER_MODELS:
            by_kind.setdefault(kind, []).append(pk)

    rows_by_node: dict[tuple[str, int], list[dict]] = {}
    for kind, pks in by_kind.items():
        lens_model = models.Lens.KIND_BY_CONTAINER.get(MODEL_BY_KEY[kind])
        if lens_model is None:
            continue
        container = f"{lens_model.CONTAINER_FIELD}_id"
        selection = "slices" if issubclass(lens_model, models.ArrayLens) else "windows"
        query = lens_model.objects.filter(
            **{f"{container}__in": pks}, organization=organization
        ).order_by("id")
        for row in query.values(
            "id",
            "name",
            "coordinate_system_id",
            "default_scene_id",
            selection,
            container,
        ):
            rows_by_node.setdefault((kind, row[container]), []).append(
                {**row, "selection": row[selection] or []}
            )

    def whole_of(rows: list[dict]) -> dict | None:
        return next((row for row in rows if not row["selection"]), None)

    used: dict[tuple[str, int], set[int]] = {}
    for edge in edges:
        if edge.parent[0] in NON_CONTAINER_MODELS:
            continue
        rows = rows_by_node.get(edge.parent, [])
        landed = landed_in.get(edge.via_id) if edge.via == VIA_TRANSFORMATION else None
        there = [
            row
            for row in rows
            if landed is not None and row["coordinate_system_id"] == landed
        ]
        # A judged-on edge comes with its lens when its shapes share one.
        known = next((row for row in rows if row["id"] == edge.source_lens), None)
        # Two lenses in one space are the whole lens and nothing else: a sliced lens has its own.
        chosen = (
            known or whole_of(there) or (there[0] if there else None) or whole_of(rows)
        )
        if chosen is not None:
            edge.source_lens = chosen["id"]
            used.setdefault(edge.parent, set()).add(chosen["id"])

    for key, rows in rows_by_node.items():
        node = nodes[key]
        node.lens_count = len(rows)
        wanted = used.get(key, set())
        whole = whole_of(rows)
        node.default_scene_id = whole["default_scene_id"] if whole else None
        ordered = (
            ([whole] if whole else [])
            + [row for row in rows if row is not whole and row["id"] in wanted]
            + [row for row in rows if row is not whole and row["id"] not in wanted]
        )
        # Only an array lens selects by index slices; every other kind stores windows.
        sliced = key[0] == "dataset"
        node.lenses = [
            LineageLens(
                pk=row["id"],
                label=(row["name"] or "").strip()
                or (
                    "Whole"
                    if not row["selection"]
                    else selection_label(row["selection"])
                ),
                whole=not row["selection"],
                shape=_lens_shape(node, row["selection"]) if sliced else None,
                slices=list(row["selection"]) if sliced else [],
            )
            for row in ordered[: max(MAX_LENSES, 1 + len(wanted))]
        ]


def _holds_judged(pk_sql: str) -> str:
    """Whether the collection ``pk_sql`` reads holds a judged shape."""
    return (
        f"EXISTS (SELECT 1 FROM {_AN} ja WHERE ja.{_q(_column(models.Annotation, 'collection'))} = {pk_sql}"
        f" AND ja.{_q(_column(models.Annotation, 'origin'))} = '{JUDGED}')"
    )


@cache
def _judgements_sql() -> str:
    """Every hop above many nodes, as ``(kind, pk, child kind, child pk, judged)``; a seed has no child.

    A hop is judged when its edge is, when the shape it names is, or when it lands in a
    collection holding judged shapes and names none of them. No depth: ``UNION`` over a finite
    set of hops ends by itself.
    """
    t_in, t_org, t_origin = (
        _q(_column(models.Transformation, name))
        for name in ("input", "organization", "origin")
    )
    a_pk, a_origin = (_q(_column(models.Annotation, name)) for name in ("id", "origin"))
    m_edge, m_shape = (
        _q(_column(models.DerivationShape, name))
        for name in ("transformation", "annotation")
    )
    shape_judged = f"EXISTS (SELECT 1 FROM {_AN} ja WHERE ja.{a_pk} = {{pk}} AND ja.{a_origin} = '{JUDGED}')"
    seed = (
        f"CASE r.kind WHEN '{ANNOTATION}' THEN {shape_judged.format(pk=_as('r.kind', ANNOTATION, 'r.pk'))}"
        f" WHEN '{COLLECTION}' THEN {_holds_judged(_as('r.kind', COLLECTION, 'r.pk'))} ELSE false END"
    )
    hop = (
        f"CASE st.via WHEN '{VIA_TRANSFORMATION}' THEN"
        f" EXISTS (SELECT 1 FROM {_T} jt WHERE jt.{_q('id')} = st.via_id AND jt.{t_origin} = '{JUDGED}')"
        f" OR (st.kind = '{COLLECTION}' AND NOT EXISTS (SELECT 1 FROM {_DS} jm WHERE jm.{m_edge} = st.via_id)"
        f" AND {_holds_judged(_as('st.kind', COLLECTION, 'st.pk'))})"
        f" WHEN '{VIA_ANNOTATION_DERIVATION}' THEN {shape_judged.format(pk=_as('st.kind', ANNOTATION, 'st.pk'))}"
        " ELSE false END"
    )
    named = (
        f"SELECT '{ANNOTATION}'::text, m.{m_shape}::text, EXISTS (SELECT 1 FROM {_AN} ja WHERE ja.{a_pk} = m.{m_shape}"
        f" AND ja.{a_origin} = '{JUDGED}') FROM ({_own_system_of('n.kind', 'n.pk')}) sys(id)"
        f" JOIN {_T} t ON t.{t_in} = sys.id AND t.{t_org} = %(org)s"
        f" JOIN {_DS} m ON m.{m_edge} = t.{_q('id')} AND m.{m_shape} IS NOT NULL"
    )
    return (
        "WITH RECURSIVE walk(kind, pk, child_kind, child_pk, judged) AS ("
        f" SELECT r.kind, r.pk, NULL::text, NULL::text, {seed} FROM unnest(%(kinds)s::text[], %(pks)s::text[]) AS r(kind, pk)"
        " UNION"
        " SELECT s.kind, s.pk, n.kind, n.pk, s.judged FROM walk n CROSS JOIN LATERAL ("
        f"SELECT st.kind, st.pk, {hop} FROM ({_step('n', down=False)}) st UNION ALL {named}"
        ") s(kind, pk, judged) WHERE NOT n.judged"
        ") SELECT kind, pk, child_kind, child_pk, judged FROM walk LIMIT %(rows)s"
    )


@dataclasses.dataclass
class Judgements:
    #: Judged by themselves: a judged shape, a collection holding one.
    own: set[tuple[str, int]]
    #: Judged, or made from something that is, any number of hops up.
    resting: set[tuple[str, int]]
    #: The walk stopped short: a node not in ``resting`` may still rest on one.
    truncated: bool


def judgements(
    keys: Iterable[tuple[str, int]], *, organization: Organization
) -> Judgements:
    """Which of these nodes rest on something a person judged, in one round trip."""
    seeds = list(dict.fromkeys(keys))
    if not seeds:
        return Judgements(set(), set(), truncated=False)
    with connection.cursor() as cursor:
        cursor.execute(
            _judgements_sql(),
            {
                "kinds": [kind for kind, _ in seeds],
                "pks": [str(pk) for _, pk in seeds],
                "org": organization.pk,
                "rows": MAX_PATH_ROWS + 1,
            },
        )
        rows = cursor.fetchall()
    own: set[tuple[str, int]] = set()
    resting: set[tuple[str, int]] = set()
    children: dict[tuple[str, int], set[tuple[str, int]]] = {}
    for kind, pk, child_kind, child_pk, judged in rows[:MAX_PATH_ROWS]:
        node = (kind, int(pk))
        if child_kind is None:
            if judged:
                own.add(node)
                resting.add(node)
            continue
        child = (child_kind, int(child_pk))
        children.setdefault(node, set()).add(child)
        if judged:
            resting.add(child)
    queue = list(resting)
    while queue:
        for child in children.get(queue.pop(), ()):
            if child not in resting:
                resting.add(child)
                queue.append(child)
    return Judgements(own, resting, truncated=len(rows) > MAX_PATH_ROWS)


def judged_among(
    keys: Iterable[tuple[str, int]], *, organization: Organization
) -> set[tuple[str, int]]:
    """The nodes whose ``LineageNode.origin`` is JUDGED: a judged shape, a drawing collection holding one, a container whose edge says so."""
    by_kind: dict[str, set[int]] = {}
    for kind, pk in keys:
        by_kind.setdefault(kind, set()).add(pk)
    edges = models.Transformation.objects.filter(origin=JUDGED).values("input_id")
    out: set[tuple[str, int]] = set()
    for kind, pks in by_kind.items():
        if kind == FILE:
            continue
        rows = model_of(kind).objects.filter(pk__in=pks)
        if kind == ANNOTATION:
            held = rows.filter(origin=JUDGED)
        else:
            held = rows.filter(coordinate_system_id__in=edges)
        if kind == COLLECTION:
            drawn = set(
                models.Annotation.objects.filter(
                    collection_id__in=pks, origin=JUDGED
                ).values_list("collection_id", flat=True)
            )
            out |= {(kind, pk) for pk in drawn if is_root(kind, pk, organization.pk)}
        out |= {(kind, pk) for pk in held.values_list("pk", flat=True)}
    return out


def _hydrate_judged_on(edges: list[LineageEdge]) -> None:
    """Each judged-on edge's shape count and roles, and its lens when all its shapes share one."""
    asked = [edge for edge in edges if edge.via == VIA_JUDGED_ON]
    if not asked:
        return
    child, lens = (
        _q(_column(models.AnnotationSource, name)) for name in ("child", "source_lens")
    )
    collection, pk = (
        _q(_column(models.Annotation, name)) for name in ("collection", "id")
    )
    role, client = (
        _q(_column(models.AnnotationSource, name))
        for name in ("role", "creator_client")
    )
    c, r, p = (_q(model._meta.db_table) for model in (Client, Release, App))
    identifier = _q(_column(App, "identifier"))
    links = (
        " FROM unnest(%(at)s::int[], %(kinds)s::text[], %(pks)s::text[], %(child_kinds)s::text[], %(child_pks)s::text[])"
        " AS e(at, kind, pk, child_kind, child_pk)"
        f" CROSS JOIN LATERAL ({_lenses_of('e.kind', 'e.pk')}) sl(id)"
        f" JOIN {_AD} d ON d.{lens} = sl.id JOIN {_AN} a ON a.{pk} = d.{child}"
        f" AND (a.{collection} = {_as('e.child_kind', COLLECTION, 'e.child_pk')}"
        f" OR a.{pk} = {_as('e.child_kind', ANNOTATION, 'e.child_pk')})"
    )
    values = {
        "at": list(range(len(asked))),
        "kinds": [edge.parent[0] for edge in asked],
        "pks": [str(edge.parent[1]) for edge in asked],
        "child_kinds": [edge.child[0] for edge in asked],
        "child_pks": [str(edge.child[1]) for edge in asked],
    }
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT e.at, count(DISTINCT a.{pk}), count(DISTINCT d.{lens}), min(d.{lens}){links} GROUP BY e.at",
            values,
        )
        for at, shapes, lenses, first in cursor.fetchall():
            asked[at].shape_count = shapes
            asked[at].source_lens = first if lenses == 1 else None
        cursor.execute(
            f"SELECT e.at, d.{role}, p.{identifier}, count(DISTINCT a.{pk}){links}"
            f" LEFT JOIN {c} c ON c.{_q(_column(Client, 'id'))} = d.{client}"
            f" LEFT JOIN {r} r ON r.{_q(_column(Release, 'id'))} = c.{_q(_column(Client, 'release'))}"
            f" LEFT JOIN {p} p ON p.{_q(_column(App, 'id'))} = r.{_q(_column(Release, 'app'))}"
            f" GROUP BY e.at, d.{role}, p.{identifier} ORDER BY e.at, d.{role}, p.{identifier}",
            values,
        )
        for at, said, app, shapes in cursor.fetchall():
            asked[at].judged_roles.append((said, app, shapes))


def lineage(
    root: tuple[str, int],
    *,
    organization: Organization,
    up: int = 1,
    down: int = 3,
    limit: int = 300,
    fanout: int = 50,
    judged: bool = False,
) -> Lineage:
    """The directed lineage around ``root`` (a ``(container key | "file", pk)``), ``up`` hops of ancestors and ``down`` of descendants.

    A fixed number of round trips whatever the depth: the two walks, the neighbour pass, the
    edge detail, one per node kind present (names, then lenses), and two for the array
    datasets' axes, shapes and dtypes. ``truncated`` says the walk stopped at ``limit``; a node
    whose hops were cut off -- by depth, by ``fanout``, or by ``limit`` -- says so in
    ``has_more_up`` / ``has_more_down``, and asking again rooted there continues from it.
    ``judged`` also walks :data:`VIA_JUDGED_ON`.
    """
    _assert_direct_scoping()
    up, down = max(0, min(up, MAX_DEPTH)), max(0, min(down, MAX_DEPTH))
    limit, fanout = max(1, min(limit, MAX_LIMIT)), max(1, min(fanout, MAX_FANOUT))
    org = organization.pk
    root = (root[0], node_pk(root[0], root[1]))

    nodes: dict[tuple[str, int], LineageNode] = {
        root: LineageNode(kind=root[0], pk=root[1], depth=0)
    }
    with connection.cursor() as cursor:
        down_rows, down_cut = _walk(
            cursor,
            root,
            down=True,
            depth=down,
            limit=limit,
            fanout=fanout,
            org=org,
            judged=judged,
        )
        up_rows, up_cut = _walk(
            cursor,
            root,
            down=False,
            depth=up,
            limit=limit,
            fanout=fanout,
            org=org,
            judged=judged,
        )

        # Many paths can reach one node; it is drawn once, at its nearest.
        for rows, sign in ((down_rows, 1), (up_rows, -1)):
            for kind, pk, depth in rows:
                if depth == 0:
                    continue
                key = (kind, pk)
                node = nodes.get(key)
                if node is None:
                    nodes[key] = LineageNode(kind=kind, pk=pk, depth=sign * depth)
                elif abs(sign * depth) < abs(node.depth):
                    node.depth = sign * depth

        if len(nodes) > limit:
            # Both walks together may overshoot: keep the nearest, downstream first on a tie.
            kept = sorted(
                nodes.values(), key=lambda node: (abs(node.depth), node.depth < 0)
            )[:limit]
            nodes = {(node.kind, node.pk): node for node in kept}
            down_cut = True

    ordered_nodes, ordered_edges = _assemble(
        nodes, organization=organization, fanout=fanout, judged=judged
    )
    return Lineage(
        nodes=ordered_nodes, edges=ordered_edges, truncated=down_cut or up_cut
    )


def _assemble(
    nodes: dict[tuple[str, int], LineageNode],
    *,
    organization: Organization,
    fanout: int,
    judged: bool = False,
) -> tuple[list[LineageNode], list[LineageEdge]]:
    """The graph among ``nodes``: every edge between two of them, each node's and edge's detail.

    What :func:`lineage` and :func:`derived` draw once they know which nodes: the neighbour
    pass (the edges, and whether a node has neighbours left out), the edge detail, then one
    query per node kind present. Nodes come back nearest first, edges by hop.
    """
    org = organization.pk
    with connection.cursor() as cursor:
        cursor.execute(
            _neighbours_sql(judged),
            {
                "kinds": [kind for kind, _ in nodes],
                "pks": [str(pk) for _, pk in nodes],
                "probe": fanout + 1,
                "org": org,
            },
        )
        hops = [
            (
                kind,
                node_pk(kind, pk),
                downward,
                other_kind,
                node_pk(other_kind, other_pk),
                via,
                via_id,
            )
            for kind, pk, downward, other_kind, other_pk, via, via_id in cursor.fetchall()
        ]

    edges: dict[str, LineageEdge] = {}
    first_derivation: dict[tuple[str, int], int] = {}
    for kind, pk, downward, other_kind, other_pk, via, via_id in hops:
        here, there = (kind, pk), (other_kind, other_pk)
        if not downward and via == VIA_TRANSFORMATION:
            # Ordered by id, so the first up-hop by transformation is the primary parent.
            first_derivation.setdefault(here, via_id)
        if there not in nodes:
            node = nodes[here]
            if downward:
                node.has_more_down = True
            else:
                node.has_more_up = True
            continue
        parent, child = (here, there) if downward else (there, here)
        key = f"{via}:{via_id}"
        if key not in edges:
            edges[key] = LineageEdge(via=via, via_id=via_id, parent=parent, child=child)

    # A capped probe means more hops than were looked at, whether or not the ones seen were kept.
    counts: dict[tuple[tuple[str, int], bool], int] = {}
    for kind, pk, downward, *_ in hops:
        counts[((kind, pk), downward)] = counts.get(((kind, pk), downward), 0) + 1
    for (here, downward), count in counts.items():
        # A full probe may have stopped short: more hops than were looked at, kept or not.
        if count > fanout and here in nodes:
            if downward:
                nodes[here].has_more_down = True
            else:
                nodes[here].has_more_up = True

    hydrate_nodes(nodes, organization)
    edges = {
        key: edge
        for key, edge in edges.items()
        if edge.parent in nodes and edge.child in nodes
    }

    members = (
        {
            row["id"]: row
            for row in models.DerivationShape.objects.filter(
                pk__in=[e.via_id for e in edges.values() if e.via == VIA_SHAPE_EDGE]
            ).values("id", "transformation_id", "annotation_id", "label")
        }
        if any(edge.via == VIA_SHAPE_EDGE for edge in edges.values())
        else {}
    )
    transformation_ids = [
        edge.via_id for edge in edges.values() if edge.via == VIA_TRANSFORMATION
    ] + [row["transformation_id"] for row in members.values()]
    # A node's own edge even where its parent is left out: what says its origin.
    transformation_ids += list(first_derivation.values())
    link_ids = [edge.via_id for edge in edges.values() if edge.via == VIA_FILE_LINK]
    derivation_ids = [
        edge.via_id for edge in edges.values() if edge.via == VIA_ANNOTATION_DERIVATION
    ]
    transformations = (
        {
            row["id"]: row
            for row in models.Transformation.objects.filter(
                pk__in=transformation_ids, organization=organization
            ).values("id", "kind", "value_relation", "origin", "role", "output_id")
        }
        if transformation_ids
        else {}
    )
    # The one shape a T hop's edge names, where it names exactly one.
    edge_shapes: dict[int, list] = {}
    for row in models.DerivationShape.objects.filter(
        transformation_id__in=[
            e.via_id for e in edges.values() if e.via == VIA_TRANSFORMATION
        ]
    ).values("transformation_id", "annotation_id"):
        edge_shapes.setdefault(row["transformation_id"], []).append(
            row["annotation_id"]
        )
    links = (
        {
            row["id"]: row
            for row in models.FileLink.objects.filter(
                pk__in=link_ids, organization=organization
            ).values("id", "direction", "value_relation", "created_through__task_id")
        }
        if link_ids
        else {}
    )
    derivations = (
        {
            row["id"]: row
            for row in models.AnnotationSource.objects.filter(
                pk__in=derivation_ids, organization=organization
            ).values("id", "relation", "child__origin", "created_through__task_id")
        }
        if derivation_ids
        else {}
    )

    for edge in edges.values():
        if edge.via in (VIA_TRANSFORMATION, VIA_SHAPE_EDGE):
            member = members.get(edge.via_id, {}) if edge.via == VIA_SHAPE_EDGE else {}
            row = transformations.get(
                member.get("transformation_id") if member else edge.via_id, {}
            )
            edge.kind = "DERIVATION"
            edge.transformation_kind = row.get("kind")
            edge.value_relation = row.get("value_relation")
            edge.origin = row.get("origin")
            edge.role = row.get("role")
            # A shape hop names its shape; a T hop the one shape its edge names, if one.
            only = edge_shapes.get(edge.via_id, [])
            shape = (
                member.get("annotation_id")
                if member
                else (only[0] if len(only) == 1 else None)
            )
            edge.annotation_id = str(shape) if shape else None
            edge.label = member.get("label")
            # Who made the child is who made the edge: a derivation is written with its product.
            edge.task_id = nodes[edge.child].task_id
            # A shape is never what places data: the edge that does is the child's T hop.
            edge.primary = (
                edge.via == VIA_TRANSFORMATION
                and first_derivation.get(edge.child) == edge.via_id
            )
        elif edge.via == VIA_ANNOTATION_DERIVATION:
            row = derivations.get(edge.via_id, {})
            edge.kind = "SHAPE_DERIVATION"
            edge.annotation_relation = row.get("relation")
            edge.origin = row.get("child__origin")
            edge.task_id = (
                row.get("created_through__task_id") or nodes[edge.child].task_id
            )
        elif edge.via == VIA_JUDGED_ON:
            # No task: its shapes may come from many.
            edge.kind = "JUDGED_ON"
            edge.origin = JUDGED
        else:
            row = links.get(edge.via_id, {})
            edge.kind = (
                "INGEST"
                if row.get("direction") == enums.FileLinkDirectionChoices.SOURCE.value
                else "EXPORT"
            )
            edge.value_relation = row.get("value_relation")
            # The link's own task when it records one; otherwise whoever made the child -- a
            # converter writes the dataset (and its link) under one task, and not every writer
            # stamps the link row too.
            edge.task_id = (
                row.get("created_through__task_id") or nodes[edge.child].task_id
            )

    judgement = judgements(nodes, organization=organization)
    for key, node in nodes.items():
        node.rests_on_judged = key in judgement.resting
        if key in first_derivation:
            node.origin = transformations.get(first_derivation[key], {}).get("origin")
        elif key[0] == COLLECTION and key in judgement.own:
            node.origin = JUDGED

    _hydrate_judged_on(list(edges.values()))
    _hydrate_arrays(nodes)
    _hydrate_creators(nodes)
    _hydrate_actions(list(edges.values()))
    _hydrate_lenses(
        nodes,
        list(edges.values()),
        {pk: row["output_id"] for pk, row in transformations.items()},
        organization,
    )

    ordered_nodes = sorted(
        nodes.values(), key=lambda node: (node.depth, node.kind, node.pk)
    )
    ordered_edges = sorted(edges.values(), key=lambda edge: (edge.via, edge.via_id))
    return ordered_nodes, ordered_edges


#: Roots one ``descendants`` call takes: a page of tiles, not an organization.
MAX_ROOTS = 100


def is_root(kind: str, pk: int, organization_id: int) -> bool:
    """Whether a node starts its lineage: nothing above it but the files it was converted out of.

    A file is the bytes a lineage came in as, not its root: the series converted out of it are
    (:func:`conversions_sql`), and a file is never one. What a page asks before it offers
    :func:`derived` from here. One statement.
    """
    if kind == FILE:
        return False
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT NOT EXISTS (SELECT 1 FROM ({_step('n', down=False)}) up WHERE up.via <> '{VIA_FILE_LINK}' LIMIT 1)"
            " FROM (SELECT %(kind)s::text AS kind, %(pk)s::text AS pk) n",
            {"kind": kind, "pk": str(pk), "org": organization_id},
        )
        row = cursor.fetchone()
    return bool(row and row[0])


def conversions_sql(pk_sql: str) -> str:
    """The containers the file whose id ``pk_sql`` reads was converted into, as ``(kind, pk)``.

    Where a path from a file starts: the file is not the root of its lineage, its series are,
    so a path's first step is asked of what was made from them (:func:`is_root`).
    """
    return (
        f"SELECT h.kind, h.pk FROM (SELECT '{FILE}'::text AS kind, ({pk_sql})::text AS pk) n"
        f" CROSS JOIN LATERAL ({_step('n', down=True)}) h"
    )


#: Steps one path takes.
MAX_STEPS = 6
#: Rows one path walk may visit: a state is a node at a step, reached from a parent state.
MAX_PATH_ROWS = 20000
#: How deep `roots` walks below each root for ``RootFilter.derived``.
ROOT_PATH_DEPTH = 8


#: A row of the path walk: a node, as ``(kind, pk)``, and how many steps were met on the way.
_PathState = tuple[str, int, int]
#: Which of a step's fields are set: app, action, kinds, direct, key, origin.
StepShape = tuple[bool, bool, bool, bool, bool, bool]


@dataclasses.dataclass(frozen=True)
class PathStep:
    """One step of a path down the lineage (:func:`derived`): what a node further down must be.

    ``app`` is an app's identifier and ``action`` an action's hash, both read off the node's
    creation record (:func:`_creation_sql`) -- the app the lineage names on a node, and the
    action of the task that made it. ``kinds`` are node kinds. ``key`` is what the app called
    the output (a derived container's key). ``origin`` is the hop's into it: a file's
    conversion has none, and only JUDGED steps reach the shapes judged on data
    (:data:`VIA_JUDGED_ON`). Every field set must hold; none
    set matches anything. The node may lie any number of hops below the one the previous step
    matched (the root, for the first), past nodes that match nothing -- a file's conversion, a
    pyramid level -- unless ``direct``: then it is the very next hop.
    """

    app: str | None = None
    action: str | None = None
    kinds: tuple[str, ...] | None = None
    direct: bool = False
    key: str | None = None
    origin: str | None = None

    @property
    def shape(self) -> StepShape:
        """Which of its fields are set: the SQL's shape, so part of its cache key."""
        return (
            self.app is not None,
            self.action is not None,
            self.kinds is not None,
            self.direct,
            self.key is not None,
            self.origin is not None,
        )

    def params(self, index: int) -> dict[str, str | list[str]]:
        return {
            **({f"step{index}_app": self.app} if self.app is not None else {}),
            **({f"step{index}_action": self.action} if self.action is not None else {}),
            **({f"step{index}_key": self.key} if self.key is not None else {}),
            **({f"step{index}_origin": self.origin} if self.origin is not None else {}),
            **(
                {f"step{index}_kinds": list(self.kinds)}
                if self.kinds is not None
                else {}
            ),
        }


def crosses_judged(steps: Iterable[PathStep]) -> bool:
    """Whether a path walks :data:`VIA_JUDGED_ON`: only one that asks for judged data does."""
    return any(step.origin == JUDGED for step in steps)


def _hop_origin_sql(hop: str) -> str:
    """COMPUTED or JUDGED of the hop ``hop`` (with ``via`` and ``via_id``); NULL for a file link."""
    t_origin = _q(_column(models.Transformation, "origin"))
    row = _q("id")
    return (
        f"CASE {hop}.via"
        f" WHEN '{VIA_TRANSFORMATION}' THEN (SELECT o.{t_origin} FROM {_T} o WHERE o.{row} = {hop}.via_id)"
        f" WHEN '{VIA_SHAPE_EDGE}' THEN (SELECT o.{t_origin} FROM {_DS} m JOIN {_T} o"
        f" ON o.{row} = m.{_q(_column(models.DerivationShape, 'transformation'))} WHERE m.{row} = {hop}.via_id)"
        f" WHEN '{VIA_ANNOTATION_DERIVATION}' THEN (SELECT c.{_q(_column(models.Annotation, 'origin'))} FROM {_AD} d"
        f" JOIN {_AN} c ON c.{row} = d.{_q(_column(models.AnnotationSource, 'child'))} WHERE d.{row} = {hop}.via_id)"
        f" WHEN '{VIA_JUDGED_ON}' THEN '{JUDGED}' END"
    )


def _path_step_sql(index: int, shape: StepShape) -> str:
    """Whether the hop ``s`` (a node as ``(kind, pk)``) is what step ``index`` asks."""
    app, action, kinds, _direct, keyed, origin = shape
    clauses = []
    if origin:
        clauses.append(f"{_hop_origin_sql('s')} = %(step{index}_origin)s")
    if kinds:
        clauses.append(f"s.kind = ANY(%(step{index}_kinds)s::text[])")
    if keyed:
        arms = [
            f"(s.kind = '{kind}' AND EXISTS (SELECT 1 FROM {_q(model._meta.db_table)} k"
            f" WHERE k.{_q(model._meta.pk.column)} = {_as('s.kind', kind, 's.pk')}"
            f" AND k.key = %(step{index}_key)s))"
            for kind in MODEL_BY_KEY
            if issubclass(model := model_of(kind), Keyed)
        ]
        clauses.append(f"({' OR '.join(arms)})" if arms else "false")
    if app or action:
        arms = []
        for key in (*NON_CONTAINER_MODELS, *MODEL_BY_KEY):
            made = _creation_sql(
                model_of(key),
                _as("s.kind", key, "s.pk"),
                app=f"step{index}_app" if app else None,
                action=f"step{index}_action" if action else None,
            )
            if made is not None:
                arms.append(f"(s.kind = '{key}' AND {made})")
        clauses.append(f"({' OR '.join(arms)})" if arms else "false")
    return " AND ".join(clauses) or "true"


@cache
def _path_sql(shape: tuple[StepShape, ...], seed: str, judged: bool = False) -> str:
    """The walk down from ``seed`` (a ``SELECT`` of one ``(kind, pk)``) along a path of steps, as a ``WITH`` clause.

    A row is a state: a node, how many steps of the path are met on the way to it, and the
    state it was reached from. From every state a hop may *advance* (the node is what the next
    step asks) and may *stay* (the next step is not ``direct``), both at once: advancing at the
    first match would lose a later one -- under ``[A, direct B]``, ``A → A → B`` matches through
    the second ``A``. A state that met every step is a match and walks no further. ``UNION``
    keeps each ``(state, parent state, depth)`` once, so the walk is bounded by
    ``states x depth`` whatever the diamonds and cycles, as :func:`_walk_sql` is.
    """
    steps = len(shape)
    advance = " ".join(
        f"WHEN {index} THEN {_path_step_sql(index, step)}"
        for index, step in enumerate(shape)
    )
    staying = [str(index) for index, step in enumerate(shape) if not step[3]]
    stay = f"n.step IN ({', '.join(staying)})" if staying else "false"
    return (
        "WITH RECURSIVE walk(kind, pk, step, depth, parent_kind, parent_pk, parent_step) AS ("
        f" SELECT seed.kind, seed.pk, 0, 0, NULL::text, NULL::text, NULL::int FROM ({seed}) seed(kind, pk)"
        " UNION"
        " SELECT s.kind, s.pk, nx.step, n.depth + 1, n.kind, n.pk, n.step"
        " FROM walk n"
        f" CROSS JOIN LATERAL ({_hops('n', down=True, limit='%(fanout)s', judged=judged)}) s"
        f" CROSS JOIN LATERAL (SELECT n.step + 1 WHERE CASE n.step {advance} ELSE false END"
        f" UNION ALL SELECT n.step WHERE {stay}) nx(step)"
        f" WHERE n.step < {steps} AND n.depth < %(depth)s"
        ")"
    )


def _walk_path(
    root: tuple[str, int],
    path: tuple[PathStep, ...],
    *,
    organization: Organization,
    depth: int,
    fanout: int,
    judged: bool,
) -> tuple[dict[_PathState, int], dict[_PathState, set[_PathState]], bool]:
    """The path walk from ``root``: each state's nearest depth, its parent states, and whether it was cut short."""
    depth = max(1, min(depth, MAX_DEPTH))
    fanout = max(1, min(fanout, MAX_FANOUT))
    # From a file, the path starts at its series: they are the roots, a hop below it.
    from_file = root[0] == FILE
    sql = _path_sql(
        tuple(step.shape for step in path),
        conversions_sql("%(root_pk)s")
        if from_file
        else "SELECT %(root_kind)s::text, %(root_pk)s::text",
        judged,
    )
    params: dict[str, str | int | list[str]] = {
        "root_kind": root[0],
        "root_pk": str(root[1]),
        "depth": depth,
        "fanout": fanout,
        "org": organization.pk,
        "rows": MAX_PATH_ROWS + 1,
    }
    for index, step in enumerate(path):
        params.update(step.params(index))
    with connection.cursor() as cursor:
        cursor.execute(
            f"{sql} SELECT kind, pk, step, depth, parent_kind, parent_pk, parent_step FROM walk LIMIT %(rows)s",
            params,
        )
        rows = cursor.fetchall()
    truncated = len(rows) > MAX_PATH_ROWS

    parents: dict[_PathState, set[_PathState]] = {}
    nearest: dict[_PathState, int] = {}
    for kind, pk, step, hops, parent_kind, parent_pk, parent_step in rows[
        :MAX_PATH_ROWS
    ]:
        state = (kind, int(pk), step)
        hops += int(from_file)
        nearest[state] = min(hops, nearest.get(state, hops))
        if parent_kind is not None:
            parents.setdefault(state, set()).add(
                (parent_kind, int(parent_pk), parent_step)
            )
    return nearest, parents, truncated


@dataclasses.dataclass
class PathMatches:
    """What a path reached from one root, each with one way to it (the root first, the match last)."""

    trails: dict[tuple[str, int], list[tuple[str, int]]]
    truncated: bool


def path_matches(
    root: tuple[str, int],
    steps: list[PathStep],
    *,
    organization: Organization,
    depth: int = 8,
    fanout: int = 50,
) -> PathMatches:
    """The nodes :func:`derived` would mark as matching every step, without drawing the graph.

    Each comes with its nearest way down from the root. No steps matches the root itself.
    """
    _assert_direct_scoping()
    root = (root[0], int(root[1]))
    if not steps:
        return PathMatches(trails={root: [root]}, truncated=False)
    path = tuple(steps[:MAX_STEPS])
    nearest, parents, truncated = _walk_path(
        root,
        path,
        organization=organization,
        depth=depth,
        fanout=fanout,
        judged=crosses_judged(path),
    )
    trails: dict[tuple[str, int], list[tuple[str, int]]] = {}
    for state in sorted(
        (state for state in nearest if state[2] == len(path)), key=nearest.__getitem__
    ):
        # Up the nearest parents to the root: a lineage may cycle back through it, so stop
        # there, and never revisit a state.
        way, seen, start = [state], {state}, (root[0], root[1], 0)
        while way[-1] != start:
            up = [p for p in parents.get(way[-1], ()) if p not in seen]
            if not up:
                break
            way.append(min(up, key=lambda p: nearest.get(p, MAX_DEPTH)))
            seen.add(way[-1])
        trails.setdefault(
            (state[0], state[1]), [(kind, pk) for kind, pk, _ in reversed(way)]
        )
    return PathMatches(trails=trails, truncated=truncated)


def derived(
    root: tuple[str, int],
    steps: list[PathStep],
    *,
    organization: Organization,
    depth: int = 8,
    limit: int = 300,
    fanout: int = 50,
    judged: bool = False,
) -> Lineage:
    """What was made from ``root`` along a path: every node on a way down from it that meets ``steps`` in order.

    From a file, the way starts at the series converted out of it: they are the roots of its
    lineage, and a first step is asked of what was made from them (the file is drawn above).
    The graph :func:`lineage` draws, of only those nodes -- the root, each node a step matched
    (``LineageNode.steps``) and every node a way passes through between them -- with every edge
    among them. No steps is one step that matches anything: everything made from the root.
    ``depth`` bounds the whole way; ``limit`` the nodes drawn, nearest first, which sets
    ``truncated``, as does a walk that visited ``MAX_PATH_ROWS`` states. One walk, then what
    :func:`lineage` costs to draw. ``judged`` walks :data:`VIA_JUDGED_ON`, as a step asking
    for JUDGED does by itself.
    """
    _assert_direct_scoping()
    limit, fanout = max(1, min(limit, MAX_LIMIT)), max(1, min(fanout, MAX_FANOUT))
    path = tuple(steps[:MAX_STEPS]) or (PathStep(),)
    root = (root[0], int(root[1]))
    judged = judged or crosses_judged(path)
    nearest, parents, truncated = _walk_path(
        root,
        path,
        organization=organization,
        depth=depth,
        fanout=fanout,
        judged=judged,
    )

    # Every state a match was reached through: each was itself reached from the root.
    queue = [state for state in nearest if state[2] == len(path)]
    kept = set(queue)
    while queue:
        for parent in parents.get(queue.pop(), ()):
            if parent not in kept:
                kept.add(parent)
                queue.append(parent)

    nodes: dict[tuple[str, int], LineageNode] = {
        root: LineageNode(kind=root[0], pk=root[1], depth=0)
    }
    for kind, pk, step in kept:
        key = (kind, pk)
        node = nodes.setdefault(
            key, LineageNode(kind=kind, pk=pk, depth=nearest[(kind, pk, step)])
        )
        node.depth = min(node.depth, nearest[(kind, pk, step)])
        if step and any(
            parent[2] == step - 1 for parent in parents.get((kind, pk, step), ())
        ):
            node.steps = sorted({*node.steps, step})
    if len(nodes) > limit:
        # The nearest, so what is kept still hangs together: a node's way up is nearer.
        kept_nodes = sorted(
            nodes.values(), key=lambda node: (node.depth, node.kind, node.pk)
        )
        nodes = {(node.kind, node.pk): node for node in kept_nodes[:limit]}
        truncated = True

    ordered_nodes, ordered_edges = _assemble(
        nodes, organization=organization, fanout=fanout, judged=judged
    )
    return Lineage(nodes=ordered_nodes, edges=ordered_edges, truncated=truncated)


@cache
def _descendants_sql() -> str:
    """The downward walk from many roots at once, each row tagged with the root it was reached from.

    :func:`_walk_sql` seeded from ``unnest`` instead of one root, so a page of tiles costs one
    recursion rather than one per tile. The root rides every row, which keeps two roots'
    lineages apart even where they meet (a fusion of two series), and ``UNION`` still bounds
    each root's walk to ``nodes x depth``. Hops are probed at ``fanout + 1`` and the walk one
    hop past ``depth``, so the caller can tell a cut-off lineage from a finished one without
    a second pass.
    """
    return (
        "WITH RECURSIVE walk(root_kind, root_pk, kind, pk, depth, parent_kind, parent_pk) AS ("
        " SELECT r.kind, r.pk, r.kind, r.pk, 0, NULL::text, NULL::text FROM unnest(%(kinds)s::text[], %(pks)s::text[]) AS r(kind, pk)"
        " UNION"
        " SELECT n.root_kind, n.root_pk, s.kind, s.pk, n.depth + 1, n.kind, n.pk"
        " FROM walk n"
        f" CROSS JOIN LATERAL ({_hops('n', down=True, limit='%(probe)s')}) s"
        " WHERE n.depth <= %(depth)s AND (s.kind, s.pk) <> (n.root_kind, n.root_pk)"
        ") SELECT root_kind, root_pk, kind, pk, depth, parent_kind, parent_pk FROM walk WHERE depth > 0 LIMIT %(limit)s"
    )


@dataclasses.dataclass
class Descendants:
    root: tuple[str, int]
    #: Everything made from the root, nearest first, each once.
    nodes: list[LineageNode]
    #: Whether something made from it was left out: past ``down``, past ``fanout`` or past the limit.
    more: bool = False
    #: What each node was made from on its nearest path: the root for the first hop.
    parents: dict[tuple[str, int], tuple[str, int]] = dataclasses.field(
        default_factory=dict
    )


def descendants(
    roots: list[tuple[str, int]],
    *,
    organization: Organization,
    down: int = 3,
    limit: int = 500,
    fanout: int = 20,
) -> list[Descendants]:
    """What was made from each of ``roots``, ``down`` hops deep, in three round trips whatever the number of roots.

    The summary :func:`lineage` would give per root with ``up=0``, without its edges, lenses or
    arrays: what a page of tiles needs to say "these were made from this one". A root another
    organization owns answers nothing. ``limit`` is shared by all roots; a root whose walk it
    cut short says so in ``more``.
    """
    _assert_direct_scoping()
    down = max(1, min(down, MAX_DEPTH))
    limit, fanout = max(1, min(limit, MAX_LIMIT)), max(1, min(fanout, MAX_FANOUT))
    roots = list(dict.fromkeys((kind, node_pk(kind, pk)) for kind, pk in roots))[
        :MAX_ROOTS
    ]
    if not roots:
        return []

    # The roots are scoped like any node: one query per kind present.
    known = {root: LineageNode(kind=root[0], pk=root[1], depth=0) for root in roots}
    hydrate_nodes(known, organization)
    roots = [root for root in roots if root in known]
    if not roots:
        return []

    with connection.cursor() as cursor:
        cursor.execute(
            _descendants_sql(),
            {
                "kinds": [kind for kind, _ in roots],
                "pks": [str(pk) for _, pk in roots],
                "depth": down,
                "probe": fanout + 1,
                "limit": limit + 1,
                "org": organization.pk,
            },
        )
        rows = [
            (
                root_kind,
                node_pk(root_kind, root_pk),
                kind,
                node_pk(kind, pk),
                depth,
                parent_kind,
                node_pk(parent_kind, parent_pk) if parent_kind else None,
            )
            for root_kind, root_pk, kind, pk, depth, parent_kind, parent_pk in cursor.fetchall()
        ]
    truncated = len(rows) > limit
    rows = rows[:limit]

    found: dict[tuple[str, int], dict[tuple[str, int], LineageNode]] = {
        root: {} for root in roots
    }
    parents: dict[tuple[str, int], dict[tuple[str, int], tuple[str, int]]] = {
        root: {} for root in roots
    }
    more: dict[tuple[str, int], bool] = {root: truncated for root in roots}
    children: dict[tuple[tuple[str, int], tuple[str, int]], set] = {}
    for root_kind, root_pk, kind, pk, depth, parent_kind, parent_pk in rows:
        root, key = (root_kind, root_pk), (kind, pk)
        if depth > down:
            # The probe hop past the bound: there is more below.
            more[root] = True
            continue
        siblings = children.setdefault((root, (parent_kind, parent_pk)), set())
        if key not in siblings and len(siblings) >= fanout:
            # The probe hop past the fan-out cap: counted as more, not listed.
            more[root] = True
            continue
        siblings.add(key)
        node = found[root].get(key)
        if node is None:
            found[root][key] = LineageNode(kind=kind, pk=pk, depth=depth)
            parents[root][key] = (parent_kind, parent_pk)
        elif depth < node.depth:
            node.depth = depth
            parents[root][key] = (parent_kind, parent_pk)

    every = {key: node for nodes in found.values() for key, node in nodes.items()}
    hydrate_nodes(every, organization)
    return [
        Descendants(
            root=root,
            nodes=sorted(
                (
                    dataclasses.replace(every[key], depth=node.depth)
                    for key, node in found[root].items()
                    if key in every
                ),
                key=lambda node: (node.depth, node.kind, node.pk),
            ),
            more=more[root],
            parents=parents[root],
        )
        for root in roots
    ]


#: The kinds a home page lists as roots. An annotation collection is drawn rather than
#: brought in, so it is not one of them.
ROOT_KINDS = (
    FILE,
    "dataset",
    "tabledataset",
    "meshcollection",
    "sparsedataset",
    "networkcollection",
)


def created_with_apps(
    organization: Organization, kind: str | None = None
) -> list[tuple[str, int]]:
    """Every app the organization's data was made with, and how much: what an app filter offers.

    Without ``kind``, counted over what :func:`roots` lists (``RootFilter.app``) -- an
    analysis app that only ever derives data makes no roots, so offering it there would only
    ever filter to nothing. With ``kind``, over every live row of that kind (a list's
    ``createdWithApp``). Read off each row's creation provenance record, the record both
    filters read. Most first.
    """
    by_kind: dict[str, object] = {}
    if kind is None:
        _assert_direct_scoping()
        sql = _roots_sql(ROOT_KINDS)
        if sql is None:
            return []
        with connection.cursor() as cursor:
            # Every root: the window and the page are the whole of them.
            everything = 2**31 - 1
            cursor.execute(
                sql,
                {
                    "org": organization.pk,
                    "window": everything,
                    "offset": 0,
                    "limit": everything,
                },
            )
            for key, pk, _created in cursor.fetchall():
                by_kind.setdefault(key, []).append(node_pk(key, pk))  # type: ignore[union-attr]
    else:
        model = model_of(kind)
        if not _has_field(model, "organization"):
            return []
        by_kind[kind] = model.objects.filter(organization=organization).values("pk")

    counts: dict[str, int] = {}
    for key, pks in by_kind.items():
        model = model_of(key)
        manager = getattr(model._meta, "simple_history_manager_attribute", None)
        if manager is None:
            continue
        history = getattr(model, manager).model
        rows = (
            history.objects.filter(
                history_type="+", id__in=pks, client__release__app__isnull=False
            )
            .values("client__release__app__identifier")
            .annotate(count=Count("id", distinct=True))
        )
        for row in rows:
            app = row["client__release__app__identifier"]
            counts[app] = counts.get(app, 0) + row["count"]
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def path_step_options(
    organization: Organization,
) -> tuple[list[tuple[str, int]], list[tuple[str, str | None, int]]]:
    """What a path step can ask anywhere in the organization: the apps its data was made with
    (every kind, :func:`created_with_apps` per kind) and the actions its tasks ran, as
    ``(hash, latest name, tasks)``. Most first. What a picker offers where no one root's
    lineage is at hand (the home page's path).
    """
    from koherent.models import Task

    apps: dict[str, int] = {}
    for kind in (*NON_CONTAINER_MODELS, *MODEL_BY_KEY):
        for identifier, count in created_with_apps(organization, kind):
            apps[identifier] = apps.get(identifier, 0) + count
    actions = [
        (row["action_hash"], row["name"], row["count"])
        for row in Task.objects.filter(
            organization=organization, action_hash__isnull=False
        )
        .values("action_hash")
        .annotate(count=Count("id"), name=Max("action_name"))
        .order_by("-count", "action_hash")
    ]
    return sorted(apps.items(), key=lambda item: (-item[1], item[0])), actions


@dataclasses.dataclass(frozen=True)
class RootFilter:
    """What narrows :func:`roots`. Every field is optional; one left as ``None`` does not narrow.

    ``acquired_after`` / ``acquired_before`` draw the same overlap line as
    ``ArrayDatasetFilter.acquiredAfter`` / ``acquiredBefore``. Only an array dataset carries an
    acquisition window, so a file is judged by the series converted out of it, and every other
    kind drops out while either is set. ``spec`` works the same way, on
    ``ArrayDatasetFilter.spec``'s line (every one of them); a file's acquisition window and spec
    are read off one series, so a file matches only when one of its series meets both.
    ``collaboration`` is a collaboration's key: what is in it here, put in or part of what was
    -- the very rows ``inCollaboration`` lists -- and a file when it, or a series converted out
    of it, is.
    ``app`` is an app's identifier: what was made through one of its clients, task or not, as
    the row's creation provenance record names it (:func:`_created_with_app_sql`).
    ``search`` matches a name, ignoring case, anywhere in it; a file also matches by the name
    of a series converted out of it. A kind that carries an embedding also matches by meaning,
    and the result is ranked as ``embeddings.search.hybrid_search`` ranks, then newest first.
    ``derived`` keeps a root something was made from along these steps, in order: what
    :func:`derived` would find from it, walked ``ROOT_PATH_DEPTH`` hops deep -- a file from
    its series, as there.
    ``datasets`` is a set of array datasets the caller decided on (the entity app: what they
    are about, what a channel shows), kept lazy: it joins the statement as a subquery and is
    judged like ``spec`` -- a file by one of its series meeting it with the rest.
    ``tables`` is the same of table datasets, for what both can answer (how it was recorded):
    with it set tables stay beside the datasets; without, ``datasets`` rules them out.
    """

    owner: str | None = None
    collaboration: str | None = None
    created_after: object = None
    created_before: object = None
    acquired_after: object = None
    acquired_before: object = None
    spec: tuple[str, ...] | None = None
    search: str | None = None
    app: str | None = None
    datasets: QuerySet[models.ArrayDataset] | None = None
    tables: QuerySet[models.TableDataset] | None = None
    derived: tuple[PathStep, ...] | None = None

    @property
    def acquired(self) -> bool:
        return self.acquired_after is not None or self.acquired_before is not None


def _shape(filters: RootFilter) -> tuple[str, ...]:
    """Which of a filter's fields are set: the shape of the SQL, so its cache key."""
    return tuple(
        field.name
        for field in dataclasses.fields(filters)
        if getattr(filters, field.name) is not None
    )


def _has_field(model: type, name: str) -> bool:
    return any(field.name == name for field in model._meta.get_fields())


def _acquired_sql(alias: str, shape: tuple[str, ...]) -> str:
    """The overlap of ``alias``'s acquisition window with the asked one, on the derived columns."""
    clauses = []
    if "acquired_after" in shape:
        clauses.append(
            f"{alias}.{_q(_column(models.ArrayDataset, 'acquisition_end'))} >= %(acquired_after)s"
        )
    if "acquired_before" in shape:
        clauses.append(
            f"{alias}.{_q(_column(models.ArrayDataset, 'acquisition_start'))} <= %(acquired_before)s"
        )
    return " AND ".join(clauses)


def _name_sql(alias: str, model: type) -> str:
    """Whether ``alias``'s name holds the searched text, ignoring case (the pattern is built in :func:`roots`)."""
    return f"{alias}.{_q(_column(model, 'name'))} ILIKE %(search)s"


def _search_sql(key: str, model: type, semantic: bool) -> tuple[str, str, str, str]:
    """One arm's ``search`` as ``(match, rank, similarity, distance)``: the tiers of ``embeddings.search.hybrid_search``.

    A file has no embedding, so it matches by name only (its own or a converted series').
    """
    name = f"x.{_q(_column(model, 'name'))}"
    named = _name_sql("x", model)
    if key == FILE:
        named = f"({named} OR {_series_sql(f'x.{_q(model._meta.pk.column)}', _name_sql('d', models.ArrayDataset))})"
    rank = f"CASE WHEN {name} ILIKE %(search_exact)s THEN 0 WHEN {name} ILIKE %(search_prefix)s THEN 1 WHEN {named} THEN 2 ELSE 3 END"
    similarity = (
        f"CASE WHEN {named} THEN similarity({name}, %(search_text)s) ELSE 0 END"
    )
    if not (semantic and _has_field(model, "embedding")):
        return named, rank, similarity, "NULL::float8"
    # A NULL embedding gives a NULL distance, which is never below the threshold.
    distance = f"x.{_q(_column(model, 'embedding'))} <=> %(search_vector)s::vector"
    return f"({named} OR {distance} < %(search_threshold)s)", rank, similarity, distance


def _created_with_app_sql(model: type, pk_sql: str) -> str | None:
    """Whether the row whose id ``pk_sql`` reads was created through a client of the asked app.

    Read off the row's creation record in its provenance history (``history_type = '+'``),
    the same record the lineage's ``app`` names: every write is recorded with the client it
    came through, task or not, and a client belongs to a release of an app. The history's
    ``id`` (the row's own id) is indexed. ``None`` for a kind that keeps no history.
    """
    return _creation_sql(model, pk_sql, app="app")


def _creation_sql(
    model: type, pk_sql: str, *, app: str | None = None, action: str | None = None
) -> str | None:
    """Whether the row whose id ``pk_sql`` reads was created through the app named by the
    parameter ``app`` and/or under a task running the action whose hash the parameter
    ``action`` holds.

    Both are read off one record, the row's creation record in its provenance history: the
    client it came through (and that client's app), and the task it was made under (and the
    action that task ran, from its provenance token -- none for a write without a task, or
    by an issuer older than the claim). ``None`` for a kind that keeps no history.
    """
    from authentikate.models import App, Client, Release
    from koherent.models import Task

    manager = getattr(model._meta, "simple_history_manager_attribute", None)
    if manager is None:
        return None
    history = getattr(model, manager).model
    client, release, made_with, task = (
        Client._meta,
        Release._meta,
        App._meta,
        Task._meta,
    )
    joins, conditions = [], []
    if app is not None:
        joins += [
            f" JOIN {_q(client.db_table)} c ON c.{_q(client.pk.column)} = h.{_q(_column(history, 'client'))}",
            f" JOIN {_q(release.db_table)} r ON r.{_q(release.pk.column)} = c.{_q(_column(Client, 'release'))}",
            f" JOIN {_q(made_with.db_table)} a ON a.{_q(made_with.pk.column)} = r.{_q(_column(Release, 'app'))}",
        ]
        conditions.append(f"a.{_q(_column(App, 'identifier'))} = %({app})s")
    if action is not None:
        joins.append(
            f" JOIN {_q(task.db_table)} t ON t.{_q(task.pk.column)} = h.{_q(_column(history, 'task'))}"
        )
        conditions.append(f"t.{_q(_column(Task, 'action_hash'))} = %({action})s")
    return (
        f"EXISTS (SELECT 1 FROM {_q(history._meta.db_table)} h{''.join(joins)}"
        f" WHERE h.{_q(_column(history, 'id'))} = {pk_sql} AND h.history_type = '+'"
        f"{''.join(f' AND {condition}' for condition in conditions)})"
    )


#: Where :attr:`RootFilter.datasets` and ``tables`` go in the cached statement: their SQL is the
#: caller's, so it is put in after the cache (:func:`_with_rows`), never part of the cache key.
_DATASETS = "/*root-datasets*/"
_TABLES = "/*root-tables*/"


def _with_rows(
    sql: str, mark: str, rows: QuerySet[Any], prefix: str
) -> tuple[str, dict[str, object]]:
    """``sql`` with the subquery of ``rows`` at ``mark``, and its parameters, named as ``sql``'s are."""
    inner, values = rows.values("pk").query.sql_with_params()
    named: dict[str, object] = {}

    def name(found: re.Match[str]) -> str:
        if found.group(0) == "%%":
            return "%%"
        key = f"{prefix}_{len(named)}"
        named[key] = values[len(named)]
        return f"%({key})s"

    inner = re.sub(r"%%|%s", name, inner)
    if len(named) != len(values):
        raise ValueError(
            f"The subquery of the {prefix} does not bind each of its parameters once"
        )
    return sql.replace(mark, inner), named


def _spec_sql(alias: str) -> str:
    """Whether ``alias`` carries every asked spec: ``stored_spec`` contains them, as the list filter asks."""
    return (
        f"{alias}.{_q(_column(models.ArrayDataset, 'stored_spec'))} @> %(spec)s::jsonb"
    )


def _held_param(key: str) -> str:
    """The parameter carrying the ids of the ``key`` kind's rows in the asked collaboration."""
    return f"held_{key}"


def _in_collaboration_sql(key: str, pk_sql: str) -> str:
    """Whether the ``key`` kind's row whose id ``pk_sql`` reads is in the asked collaboration.

    The ids ride as a parameter, read by :func:`_held_ids` through the very condition
    ``inCollaboration`` filters by: what was put in, or is part of what was.
    """
    return f"{pk_sql} = ANY(%({_held_param(key)})s::bigint[])"


def _held_ids(
    kinds: tuple[str, ...], collaboration: str, organization: Organization
) -> dict[str, list[int]]:
    """For each kind, the ids of its rows in the collaboration ``collaboration`` (its key) here.

    What ``inCollaboration`` reads (``arkitekt_service.collaborations.filters``): one query per
    kind, so the roots' SQL keeps its shape whatever is in the collaboration. A file is judged by
    its converted series too, so asking for files reads the datasets as well.
    """
    from arkitekt_service.collaborations.filters import in_collaboration_q

    wanted = {*kinds, "dataset"} if FILE in kinds else set(kinds)
    held: dict[str, list[int]] = {}
    for key in wanted:
        model = models.File if key == FILE else MODEL_BY_KEY[key]
        held[_held_param(key)] = [
            int(pk)
            for pk in model._base_manager.filter(
                in_collaboration_q(model, collaboration, organization),
                organization=organization,
            ).values_list("pk", flat=True)
        ]
    return held


def _series_sql(x_pk: str, condition: str) -> str:
    """Whether a series converted out of the file ``x_pk`` names meets ``condition`` (on ``d``)."""
    link, dataset = models.FileLink._meta, models.ArrayDataset._meta
    return (
        f"EXISTS (SELECT 1 FROM {_q(link.db_table)} l"
        f" JOIN {_q(dataset.db_table)} d ON d.{_q(dataset.pk.column)} = l.{_q(_column(models.FileLink, 'dataset'))}"
        f" WHERE l.{_q(_column(models.FileLink, 'file'))} = {x_pk}"
        f" AND l.{_q(_column(models.FileLink, 'direction'))} = '{enums.FileLinkDirectionChoices.SOURCE.value}'"
        f" AND {condition})"
    )


def _root_arm_filters(
    key: str,
    model: type,
    shape: tuple[str, ...],
    semantic: bool = False,
    path: tuple[StepShape, ...] = (),
    judged: bool = False,
) -> list[str] | None:
    """The extra conditions on one kind's arm, or ``None`` when the filter rules the kind out."""
    pk = f"x.{_q(model._meta.pk.column)}"
    clauses = []
    if path:
        # The path walk seeded by this row; EXISTS stops at its first match.
        # A file is judged by its series, the roots of its lineage (:func:`is_root`).
        seed = (
            conversions_sql(pk) if key == FILE else f"SELECT '{key}'::text, {pk}::text"
        )
        walk = _path_sql(path, seed, judged)
        clauses.append(
            f"EXISTS ({walk} SELECT 1 FROM walk WHERE walk.step = {len(path)})"
        )
    if "owner" in shape:
        if not _has_field(model, "creator"):
            return None
        user = models.ArrayDataset._meta.get_field("creator").related_model._meta
        clauses.append(
            f"x.{_q(_column(model, 'creator'))} IN (SELECT u.{_q(user.pk.column)} FROM {_q(user.db_table)} u WHERE u.sub = %(owner)s)"
        )
    if "collaboration" in shape:
        held = _in_collaboration_sql(key, pk)
        if key == FILE:
            held = f"({held} OR {_series_sql(pk, _in_collaboration_sql('dataset', f'd.{_q(models.ArrayDataset._meta.pk.column)}'))})"
        clauses.append(held)
    if "search" in shape:
        clauses.append(_search_sql(key, model, semantic)[0])
    if "app" in shape:
        made = _created_with_app_sql(model, pk)
        if made is None:
            return None
        clauses.append(made)
    created = _q(_column(model, "created_at"))
    if "created_after" in shape:
        clauses.append(f"x.{created} >= %(created_after)s")
    if "created_before" in shape:
        clauses.append(f"x.{created} <= %(created_before)s")
    # What only an array dataset carries: a file is judged by one of its series meeting all of it.
    acquired = "acquired_after" in shape or "acquired_before" in shape
    if acquired or "spec" in shape or "datasets" in shape:
        if key == "dataset":
            on = "x"
        elif key == FILE:
            on = "d"
        elif (
            key == "tabledataset"
            and "tables" in shape
            and not (acquired or "spec" in shape)
        ):
            clauses.append(f"{pk} IN ({_TABLES})")
            return clauses
        else:
            return None
        series = [
            *([_acquired_sql(on, shape)] if acquired else []),
            *([_spec_sql(on)] if "spec" in shape else []),
            *(
                [f"{on}.{_q(models.ArrayDataset._meta.pk.column)} IN ({_DATASETS})"]
                if "datasets" in shape
                else []
            ),
        ]
        clauses.append(
            " AND ".join(series)
            if key == "dataset"
            else _series_sql(pk, " AND ".join(series))
        )
    return clauses


def _not_a_field_sql() -> str:
    """No edge's FIELD part reads the dataset ``x``'s own space as its array (a self field has no link, so a mask stays a root)."""
    links = _q(models.TransformationField._meta.db_table)
    field = _q(_column(models.TransformationField, "field"))
    system = _q(_column(models.ArrayDataset, "coordinate_system"))
    return f"NOT EXISTS (SELECT 1 FROM {links} f WHERE f.{field} = x.{system})"


@cache
def _roots_sql(
    kinds: tuple[str, ...],
    shape: tuple[str, ...] = (),
    semantic: bool = False,
    path: tuple[StepShape, ...] = (),
    judged: bool = False,
) -> str | None:
    """The newest nodes with no up-hop, across ``kinds``, as ``(kind, pk, created_at)``.

    "No up-hop" is :func:`_step` upward, the very hop the lineage walk takes, so a root here
    is exactly a node the lineage page draws with nothing above it: no derivation edge into
    another container, no file it was converted from; for a file, no container it was
    exported from. Each kind's arm stops at ``offset + limit`` of its newest roots, which is
    all the outer order can use. ``shape`` names the :class:`RootFilter` fields that are set;
    their values ride as parameters. ``None`` when the filter rules out every kind.
    With ``search`` the order is its ranking first (:func:`_search_sql`; ``semantic`` adds
    the vector leg), newest within a tie.
    """
    searched = "search" in shape
    arms = []
    for key in kinds:
        model = models.File if key == FILE else MODEL_BY_KEY[key]
        extra = _root_arm_filters(key, model, shape, semantic, path, judged)
        if extra is None:
            continue
        table = _q(model._meta.db_table)
        pk = _q(model._meta.pk.column)
        created = _q(_column(model, "created_at"))
        org = _q(_column(model, "organization"))
        if key == "dataset":
            # A dataset whose space is another edge's FIELD -- the frame times a movie is placed
            # by, a warp field -- is part of that placement, not data of its own: reached from
            # what it places, never listed beside it.
            extra = [*extra, _not_a_field_sql()]
        narrowed = "".join(f" AND {clause}" for clause in extra)
        ranking, ranked = "", ""
        if searched:
            _, rank, similarity, distance = _search_sql(key, model, semantic)
            ranking = f", {rank} AS srank, {similarity} AS ssim, {distance} AS sdist"
            ranked = "srank, ssim DESC, sdist NULLS LAST, "
        arms.append(
            f"(SELECT n.kind, n.pk, x.{created} AS created_at, x.{pk}::bigint AS sort{ranking} FROM {table} x"
            f" CROSS JOIN LATERAL (SELECT '{key}'::text AS kind, x.{pk}::text AS pk) n"
            f" WHERE x.{org} = %(org)s AND NOT EXISTS (SELECT 1 FROM ({_step('n', down=False)}) up LIMIT 1){narrowed}"
            f" ORDER BY {ranked}x.{created} DESC, x.{pk} DESC LIMIT %(window)s)"
        )
    if not arms:
        return None
    ranked = "r.srank, r.ssim DESC, r.sdist NULLS LAST, " if searched else ""
    return (
        f"SELECT r.kind, r.pk, r.created_at FROM ({' UNION ALL '.join(arms)}) r"
        f" ORDER BY {ranked}r.created_at DESC, r.kind, r.sort DESC OFFSET %(offset)s LIMIT %(limit)s"
    )


def roots(
    *,
    organization: Organization,
    kinds: list[str] | None = None,
    offset: int = 0,
    limit: int = 20,
    filters: RootFilter | None = None,
) -> list[LineageNode]:
    """The newest parentless data of an organization, whatever its kind: what a home page lists.

    With ``filters.search`` the best match comes first instead (see :class:`RootFilter`).

    Two round trips (and, with ``collaboration``, one per kind for what is in it): the
    walk-backed root test for every kind at once, then the names. A
    file's converted series and a dataset's mask are not roots -- they are reached from
    their parent -- and neither is a file exported from a dataset. ``filters`` narrows it by
    creator, collaboration, creation time and acquisition time; see :class:`RootFilter`.
    """
    _assert_direct_scoping()
    wanted = tuple(key for key in ROOT_KINDS if kinds is None or key in kinds)
    limit, offset = max(1, min(limit, MAX_LIMIT)), max(0, offset)
    filters = filters or RootFilter()
    shape = _shape(filters)
    params = {
        name: getattr(filters, name)
        for name in shape
        if name not in ("datasets", "tables", "derived")
    }
    semantic = False
    if filters.search is not None:
        needle = filters.search.strip()
        # A literal substring: the LIKE wildcards in what was typed match only themselves.
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.update(
            search=f"%{escaped}%",
            search_exact=escaped,
            search_prefix=f"{escaped}%",
            search_text=needle,
        )
        vector = query_vector(needle) if needle else None
        if vector is not None:
            semantic = True
            params.update(
                search_vector=str(vector), search_threshold=engine.distance_threshold()
            )
    path = tuple(step.shape for step in filters.derived or ())[:MAX_STEPS]
    for index, step in enumerate((filters.derived or ())[:MAX_STEPS]):
        params.update(step.params(index))
    if path:
        params.update(depth=ROOT_PATH_DEPTH, fanout=MAX_FANOUT)
    sql = (
        _roots_sql(
            wanted,
            shape,
            semantic,
            path,
            crosses_judged((filters.derived or ())[:MAX_STEPS]),
        )
        if wanted
        else None
    )
    if sql is None:
        return []
    if filters.datasets is not None:
        sql, inner = _with_rows(sql, _DATASETS, filters.datasets, "datasets")
        params.update(inner)
    if filters.tables is not None:
        sql, inner = _with_rows(sql, _TABLES, filters.tables, "tables")
        params.update(inner)
    if filters.spec is not None:
        params["spec"] = json.dumps(list(filters.spec))
    if filters.collaboration is not None:
        params.pop("collaboration")
        params.update(_held_ids(wanted, filters.collaboration, organization))
    with connection.cursor() as cursor:
        cursor.execute(
            sql,
            {
                **params,
                "org": organization.pk,
                "window": offset + limit,
                "offset": offset,
                "limit": limit,
            },
        )
        rows = cursor.fetchall()
    rows = [(kind, node_pk(kind, pk), created) for kind, pk, created in rows]
    nodes = {
        (kind, pk): LineageNode(kind=kind, pk=pk, depth=0, created_at=created)
        for kind, pk, created in rows
    }
    hydrate_nodes(nodes, organization)
    return [nodes[(kind, pk)] for kind, pk, _ in rows if (kind, pk) in nodes]


#: Sources one pairs walk may start from, and rows it may visit; past either it refuses.
MAX_PAIR_SOURCES = 10000
MAX_PAIR_ROWS = 200000


class PairsTooLarge(ValueError):
    """A pairs walk past its bounds: an error, since a cut-short training set is a wrong one."""


@cache
def _pairs_sql(steps: int) -> str:
    """The walk from many dataset roots down ``steps`` direct hops, each into the datasets its step admits.

    Every row carries its root and the edge of its first hop (the lens the way left the root
    by). Unlike :func:`_path_sql` a hop is never cut at a fan-out: a step admits by id
    (``step<i>_pks``) after the hop, so what the walk sees is what it returns.
    """
    admit = " ".join(
        f"WHEN {index} THEN {_as('s.kind', 'dataset', 's.pk')} = ANY(%(step{index}_pks)s::bigint[])"
        for index in range(steps)
    )
    return (
        "WITH RECURSIVE walk(root_pk, kind, pk, step, first_via) AS ("
        " SELECT r.pk, 'dataset'::text, r.pk, 0, NULL::bigint FROM unnest(%(roots)s::text[]) AS r(pk)"
        " UNION"
        " SELECT n.root_pk, s.kind, s.pk, n.step + 1, COALESCE(n.first_via, CASE WHEN s.via = "
        f"'{VIA_TRANSFORMATION}' THEN s.via_id END)"
        " FROM walk n"
        f" CROSS JOIN LATERAL ({_step('n', down=True)}) s"
        f" WHERE n.step < {steps} AND s.kind = 'dataset' AND CASE n.step {admit} ELSE false END"
        f") SELECT root_pk, pk, first_via FROM walk WHERE step = {steps} LIMIT %(rows)s"
    )


def derived_pairs(
    sources: list[int],
    steps: list[list[int]],
    *,
    organization: Organization,
) -> list[tuple[int, int, int | None]]:
    """``(source, derived, first edge)`` for every way from a source down one direct hop per step.

    ``steps[i]`` are the dataset ids step ``i`` admits. The first edge is the derivation the
    way left the source by (None when it was no edge). One statement; refuses rather than
    truncates (:class:`PairsTooLarge`).
    """
    _assert_direct_scoping()
    if not sources or not steps:
        return []
    if len(sources) > MAX_PAIR_SOURCES:
        raise PairsTooLarge(
            f"{len(sources)} sources; at most {MAX_PAIR_SOURCES}: narrow `sources`"
        )
    if len(steps) > MAX_STEPS:
        raise PairsTooLarge(f"{len(steps)} steps; at most {MAX_STEPS}")
    params: dict[str, str | int | list[str] | list[int]] = {
        "roots": [str(pk) for pk in sources],
        "rows": MAX_PAIR_ROWS + 1,
        "org": organization.pk,
    }
    for index, admitted in enumerate(steps):
        params[f"step{index}_pks"] = admitted
    with connection.cursor() as cursor:
        cursor.execute(_pairs_sql(len(steps)), params)
        rows = cursor.fetchall()
    if len(rows) > MAX_PAIR_ROWS:
        raise PairsTooLarge(
            f"more than {MAX_PAIR_ROWS} ways; narrow `sources` or the steps"
        )
    return sorted(
        {(int(root), int(pk), via) for root, pk, via in rows},
        key=lambda row: (row[0], row[1], row[2] is None, row[2] or 0),
    )
