"""What was measured from data: the children of its MEASURED derivation edges.

A value measured from an image (a table of per-object intensities, a length, a count) is
the child of a derivation edge declared ``value_relation=MEASURED``. ``via_derived`` widens
the sources to everything made from the roots (a deconvolution, a crop, a mask), so a value
measured on a derived image is listed under the raw one too, with ``source`` saying where
it was actually measured. Nothing is stored: every read walks the edges.
"""

import dataclasses
from typing import TYPE_CHECKING, cast

from django.db import connection
from kante.context import Organization

from core import enums, models
from core.logic import lineage as lineage_logic
from core.logic.lineage import LineageNode

if TYPE_CHECKING:
    from authentikate.models import Organization as OrganizationRow

Key = tuple[str, int]

_MEASURED = enums.ValueRelationChoices.MEASURED.value


@dataclasses.dataclass
class Measured:
    root: Key
    #: The measured value: a scalar, a table, any container.
    node: LineageNode
    #: What it was measured from: the root, or something made from it.
    source: LineageNode


def _measured_edges(
    sources: list[Key], organization: Organization
) -> list[tuple[Key, Key]]:
    """``(child, parent)`` for every MEASURED edge out of one of ``sources``: their spaces, or (a shape) its member row."""
    q, column = lineage_logic._q, lineage_logic._column
    t = q(models.Transformation._meta.db_table)
    ds = q(models.DerivationShape._meta.db_table)
    t_in = q(column(models.Transformation, "input"))
    t_out = q(column(models.Transformation, "output"))
    t_rel = q(column(models.Transformation, "value_relation"))
    t_org = q(column(models.Transformation, "organization"))
    ds_edge = q(column(models.DerivationShape, "transformation"))
    ds_shape = q(column(models.DerivationShape, "annotation"))
    shapes = [pk for kind, pk in sources if kind == lineage_logic.ANNOTATION]
    containers = [
        (kind, pk) for kind, pk in sources if kind != lineage_logic.ANNOTATION
    ]
    measured = f"t.{t_rel} = %(measured)s AND t.{t_org} = %(org)s"
    sql = (
        f"SELECT c.kind, c.pk, p.kind, p.pk FROM {t} t "
        f"CROSS JOIN LATERAL ({lineage_logic._key_of(f't.{t_in}')}) c "
        f"CROSS JOIN LATERAL ({lineage_logic._key_of(f't.{t_out}')}) p "
        f"WHERE {measured} AND t.{t_out} IN ("
        "SELECT x.id FROM unnest(%(kinds)s::text[], %(pks)s::text[]) r(kind, pk) "
        f"CROSS JOIN LATERAL ({lineage_logic._systems_of('r.kind', 'r.pk')}) x(id))"
        " UNION "
        f"SELECT c.kind, c.pk, '{lineage_logic.ANNOTATION}', ds.{ds_shape}::text FROM {ds} ds "
        f"JOIN {t} t ON t.{q('id')} = ds.{ds_edge} "
        f"CROSS JOIN LATERAL ({lineage_logic._key_of(f't.{t_in}')}) c "
        f"WHERE {measured} AND ds.{ds_shape} = ANY(%(shapes)s::bigint[])"
    )
    with connection.cursor() as cursor:
        cursor.execute(
            sql,
            {
                "measured": _MEASURED,
                "org": organization.id,
                "kinds": [kind for kind, _ in containers],
                "pks": [str(pk) for _, pk in containers],
                "shapes": shapes,
            },
        )
        rows = cursor.fetchall()
    # The walk carries every pk as text; every kind's is an integer.
    return [
        ((kind, int(pk)), (parent_kind, int(parent_pk)))
        for kind, pk, parent_kind, parent_pk in rows
        if (kind, pk) != (parent_kind, parent_pk)
    ]


def measured_from(
    roots: list[Key],
    *,
    organization: Organization,
    via_derived: bool = True,
    down: int = 4,
) -> list[Measured]:
    """What was measured from each root (and, ``via_derived``, from what was made from it), nearest source first."""
    # The request's organization is the row the lineage walk scopes by.
    row = cast("OrganizationRow", organization)
    roots = list(dict.fromkeys(roots))[: lineage_logic.MAX_ROOTS]
    if not roots:
        return []
    # Every source, with the roots it stands for and its hops below them.
    sources: dict[Key, dict[Key, int]] = {root: {root: 0} for root in roots}
    if via_derived:
        for entry in lineage_logic.descendants(
            roots,
            organization=row,
            down=down,
            limit=lineage_logic.MAX_LIMIT,
            fanout=lineage_logic.MAX_FANOUT,
        ):
            for node in entry.nodes:
                sources.setdefault((node.kind, node.pk), {})[entry.root] = node.depth

    found: dict[tuple[Key, Key], tuple[int, Key]] = {}
    for child, parent in _measured_edges(list(sources), organization):
        for root, depth in sources.get(parent, {}).items():
            if child == root:
                continue
            best = found.get((root, child))
            if best is None or depth < best[0]:
                found[(root, child)] = (depth, parent)

    nodes = {
        key: LineageNode(kind=key[0], pk=key[1], depth=0)
        for (_, child), (_, parent) in found.items()
        for key in (child, parent)
    }
    # Scopes too: a node another organization owns is dropped.
    lineage_logic._hydrate_nodes(nodes, row)
    return [
        Measured(root=root, node=nodes[child], source=nodes[parent])
        for (root, child), (_, parent) in sorted(
            found.items(), key=lambda item: (item[1][0], item[0])
        )
        if child in nodes and parent in nodes
    ]
