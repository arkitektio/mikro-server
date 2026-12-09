"""What carries a kind: it, what bears it, what bears that, ... -- covalently, through BEARS.

A lot of goat anti-chicken 488 carries Alexa 488 because its kind bears it; a lot whose own
`bears` column names a conjugate carries what that conjugate carries. Both are subqueries the
outer statement plans, never id lists: a filter asking "stained with Alexa 488" stays one query.
"""

from django.db.models.expressions import RawSQL

from entity import models

_KINDS = models.EntityKind._meta.db_table
_BEHAVIOURS = models.KindBehaviour._meta.db_table
_ENTITIES = models.Entity._meta.db_table

#: The kinds carrying %s, itself included. UNION, not UNION ALL: a cycle ends.
_CLOSURE = f"""
WITH RECURSIVE carrier(id) AS (
    SELECT %s::bigint
    UNION
    SELECT b.kind_id FROM {_BEHAVIOURS} b
    JOIN carrier ON b.target_id = carrier.id
    WHERE b.type = 'BEARS' AND b.attribute IS NULL
)
"""


def kinds(kind: int) -> RawSQL:
    """The ids of the kinds carrying ``kind``, itself included."""
    return RawSQL(_CLOSURE + "SELECT id FROM carrier", (kind,))


def own(kind: int, hidden: list[int]) -> RawSQL:
    """The ids of the entities whose own BEARS column names a kind carrying ``kind``; never those in ``hidden``."""
    return RawSQL(
        _CLOSURE
        + f"""
        SELECT e.id FROM {_ENTITIES} e
        JOIN {_BEHAVIOURS} b
          ON b.kind_id = e.kind_id AND b.type = 'BEARS' AND b.attribute IS NOT NULL
        WHERE jsonb_typeof(e.attributes -> b.attribute) = 'array'
          AND NOT (e.id = ANY(%s))
          AND EXISTS (
            SELECT 1 FROM jsonb_array_elements_text(e.attributes -> b.attribute) named
            WHERE named IN (SELECT id::text FROM carrier)
          )
        """,
        (kind, hidden),
    )


def blinded_bearers(
    hidden: dict[int, frozenset[str]],
    organization: object,
    types: tuple[str, ...] = ("BEARS",),
) -> list[int]:
    """Of the entities a viewer is blind to some columns of, those blind to a column their kind marks for one of ``types``."""
    if not hidden:
        return []
    columns: dict[int, set[str]] = {}
    for kind, column in models.KindBehaviour.objects.filter(
        type__in=types, attribute__isnull=False, kind__organization=organization
    ).values_list("kind_id", "attribute"):
        columns.setdefault(kind, set()).add(column)
    rows = models.Entity.objects.filter(pk__in=list(hidden)).values_list(
        "pk", "kind_id"
    )
    return [pk for pk, kind in rows if columns.get(kind, set()) & hidden[pk]]
