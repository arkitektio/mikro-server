"""The `part_of` tree as a table (`EntityAncestry`): every walk up or down is a join, never a loop.

An entity's rows are written once, when it is made, from its `part_of` chain; `part_of` is never
changed afterwards. A row for every ancestor and for itself (depth 0), so "it or what it is part
of" and "it or its parts" are one condition each. `rebuild` derives the whole table from
`part_of` again: what `repair_entity_ancestry` runs, and what migration 0030 ran first.
"""

from collections.abc import Iterable

from django.db import connection
from django.db.models import QuerySet

from entity import models

#: Deeper than this is a cycle, not an animal.
MAX_DEPTH = 32


def _tables() -> tuple[str, str]:
    quote = connection.ops.quote_name
    return (
        quote(models.EntityAncestry._meta.db_table),
        quote(models.Entity._meta.db_table),
    )


def write(entity_id: int) -> None:
    """The rows of one new entity: itself and each thing up its `part_of` chain."""
    ancestry, entity = _tables()
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            WITH RECURSIVE up(id, depth) AS (
                SELECT %s::bigint, 0
                UNION ALL
                SELECT e.part_of_id, up.depth + 1 FROM {entity} e
                JOIN up ON e.id = up.id
                WHERE e.part_of_id IS NOT NULL AND up.depth < %s
            )
            INSERT INTO {ancestry} (ancestor_id, descendant_id, depth)
            SELECT id, %s, depth FROM up
            ON CONFLICT (descendant_id, ancestor_id) DO NOTHING
            """,
            [entity_id, MAX_DEPTH, entity_id],
        )


#: Every (ancestor, descendant, depth) `part_of` implies, as SQL.
_IMPLIED = """
    WITH RECURSIVE up(descendant, ancestor, depth) AS (
        SELECT id, id, 0 FROM {entity}
        UNION ALL
        SELECT up.descendant, e.part_of_id, up.depth + 1 FROM {entity} e
        JOIN up ON e.id = up.ancestor
        WHERE e.part_of_id IS NOT NULL AND up.depth < {max_depth}
    )
    SELECT ancestor, descendant, depth FROM up
"""


def rebuild() -> tuple[int, int]:
    """Make the table what `part_of` implies: (rows added, rows removed). Nothing the second time."""
    ancestry, entity = _tables()
    implied = _IMPLIED.format(entity=entity, max_depth=MAX_DEPTH)
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            DELETE FROM {ancestry} a
            WHERE NOT EXISTS (
                SELECT 1 FROM ({implied}) i
                WHERE i.ancestor = a.ancestor_id AND i.descendant = a.descendant_id
                AND i.depth = a.depth
            )
            """
        )
        removed = cursor.rowcount
        cursor.execute(
            f"""
            INSERT INTO {ancestry} (ancestor_id, descendant_id, depth)
            SELECT ancestor, descendant, depth FROM ({implied}) i
            ON CONFLICT (descendant_id, ancestor_id) DO NOTHING
            """
        )
        added = cursor.rowcount
    return added, removed


def _ids(ids: "Iterable[int] | QuerySet") -> "list[int] | QuerySet":
    return ids if isinstance(ids, QuerySet) else [int(i) for i in ids]


def descendants(
    ids: "Iterable[int] | QuerySet",
    *,
    depth: int = MAX_DEPTH,
    itself: bool = True,
) -> QuerySet:
    """The ids of these entities' parts, transitively (and themselves): a subquery, never a list."""
    rows = models.EntityAncestry.objects.filter(
        ancestor_id__in=_ids(ids), depth__lte=depth
    )
    if not itself:
        rows = rows.filter(depth__gte=1)
    return rows.values("descendant_id")


def ancestors(
    ids: "Iterable[int] | QuerySet", *, depth: int = MAX_DEPTH, itself: bool = True
) -> QuerySet:
    """The ids of what these entities are part of, transitively (and themselves): a subquery."""
    rows = models.EntityAncestry.objects.filter(
        descendant_id__in=_ids(ids), depth__lte=depth
    )
    if not itself:
        rows = rows.filter(depth__gte=1)
    return rows.values("ancestor_id")
