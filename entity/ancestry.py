"""The `part_of` tree as a table (`EntityAncestry`): every walk up or down is a join, never a loop.

An entity's rows are written when it is made, from its `part_of` chain. `part_of` is set at
most once more, from nothing (`setPartOf`: a structure marked before anyone said what it is in),
and never moved, so the table only grows: `attach` adds what the new parent implies for the
entity and everything below it. A row for every ancestor and for itself (depth 0), so "it or
what it is part of" and "it or its parts" are one condition each. `rebuild` derives the whole
table from `part_of` again: what `repair_entity_tables` runs, and what migration 0030 ran first.
"""

from collections.abc import Iterable

from django.db import connection
from django.db.backends.utils import CursorWrapper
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


def _hold_chain(cursor: CursorWrapper, entity_id: int) -> None:
    """Key-share lock every thing up a new entity's chain, until the chain locked is the chain there is.

    `attach` locks the thing it hangs and its new parent for update, so a part made below
    either meanwhile waits here and then reads the chain that attach left. Read again after
    each wait: the thing at the top may have gained a parent while we waited for it.
    """
    _, entity = _tables()
    held: list[int] = []
    for _ in range(MAX_DEPTH):
        cursor.execute(
            f"""
            WITH RECURSIVE up(id, depth) AS (
                SELECT part_of_id, 1 FROM {entity} WHERE id = %s AND part_of_id IS NOT NULL
                UNION ALL
                SELECT e.part_of_id, up.depth + 1 FROM {entity} e
                JOIN up ON e.id = up.id
                WHERE e.part_of_id IS NOT NULL AND up.depth < %s
            )
            SELECT id FROM up ORDER BY id
            """,
            [entity_id, MAX_DEPTH],
        )
        chain = [row[0] for row in cursor.fetchall()]
        if chain == held:
            return
        cursor.execute(
            f"SELECT id FROM {entity} WHERE id = ANY(%s) ORDER BY id FOR KEY SHARE",
            [chain],
        )
        held = chain


def write(entity_id: int) -> None:
    """The rows of one new entity: itself and each thing up its `part_of` chain."""
    ancestry, entity = _tables()
    with connection.cursor() as cursor:
        _hold_chain(cursor, entity_id)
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


def attach(entity_id: int, parent_id: int) -> int:
    """The rows an entity that was part of nothing gains under ``parent_id``: every one of its parts, itself included, below the parent and everything the parent is in. Returns the rows added."""
    ancestry, _ = _tables()
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            INSERT INTO {ancestry} (ancestor_id, descendant_id, depth)
            SELECT up.ancestor_id, down.descendant_id, down.depth + 1 + up.depth
            FROM {ancestry} down, {ancestry} up
            WHERE down.ancestor_id = %s AND up.descendant_id = %s
            ON CONFLICT (descendant_id, ancestor_id) DO NOTHING
            """,
            [entity_id, parent_id],
        )
        return cursor.rowcount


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
