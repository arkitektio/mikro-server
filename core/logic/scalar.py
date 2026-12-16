"""Scalar datasets (RFC-13): one value, in a space of its own with no axes, derived by lineage."""

import dataclasses
import re
from collections.abc import Sequence

from django.db import connection, transaction
from kante.types import Info

from core import enums, models
from core.creation import CreationContext
from core.logic import coordinate_system as coordinate_system_logic
from core.logic import graph as graph_logic
from core.logic import lineage as lineage_logic
from core.scoping import for_org
from kanne_server.scalars import parse_unit

#: ``<namespace>/<name>``: an app's namespace, or ``org`` for what people enter, then the name.
KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]*/[A-Za-z0-9][A-Za-z0-9_.\-]*$")

#: The most scalars one call may record: each is four rows (dataset, space, edge per source).
MAX_BATCH = 1000


@dataclasses.dataclass(frozen=True)
class ScalarSpec:
    """One scalar as a client states it."""

    key: str
    magnitude: float | None = None
    unit: str | None = None
    code: str | None = None
    name: str | None = None
    supersedes: str | None = None
    #: `DerivedFromSpec`s; each must be UNMAPPABLE (a space with no axes maps nothing).
    derived_from: Sequence[object] = ()
    #: The same, when a person judged it looking at these: exclusive with ``derived_from``.
    judged_from: Sequence[object] | None = None
    provenance_metadata: dict | None = None

    @property
    def sources(self) -> Sequence[object]:
        return self.judged_from if self.judged_from is not None else self.derived_from

    @property
    def origin(self) -> str:
        return (
            enums.OriginChoices.JUDGED.value
            if self.judged_from is not None
            else enums.OriginChoices.COMPUTED.value
        )


def check(spec: ScalarSpec) -> ScalarSpec:
    """The spec with its unit as pint reads it; ``ValueError`` in prose otherwise."""
    if not KEY.match(spec.key):
        raise ValueError(
            f"A scalar key is '<namespace>/<name>' (`ais_suite/ais_length`, `org/cluster_count`), not {spec.key!r}"
        )
    if spec.derived_from and spec.judged_from is not None:
        raise ValueError(
            f"{spec.key!r} is computed (`derivedFrom`) or judged (`judgedFrom`), not both"
        )
    if spec.judged_from is not None and not spec.judged_from:
        raise ValueError(
            f"{spec.key!r} is judged on nothing: `judgedFrom` names what the person looked at (the shape, the lens)"
        )
    is_quantity = spec.magnitude is not None or spec.unit is not None
    if is_quantity == (spec.code is not None):
        raise ValueError(
            f"A scalar is a quantity (magnitude and unit) or a code, exactly one: {spec.key!r} gives {'both' if is_quantity else 'neither'}"
        )
    if is_quantity:
        if spec.magnitude is None or spec.unit is None:
            raise ValueError(
                f"A quantity has a magnitude and a unit: {spec.key!r} lacks its {'unit' if spec.unit is None else 'magnitude'}"
            )
        return dataclasses.replace(spec, unit=parse_unit(spec.unit))
    if not spec.code:
        raise ValueError(f"A code is not empty: {spec.key!r}")
    return spec


def _assert_unmappable(spec: ScalarSpec) -> None:
    unmappable = enums.TransformKind.UNMAPPABLE.value
    for entry in spec.sources:
        if entry.lower().transform.kind != unmappable:  # type: ignore[attr-defined]
            raise ValueError(
                f"A scalar's space has no axes, so its sources come without a `transform`: {spec.key!r} states one"
            )


def _superseded(info: Info, spec: ScalarSpec) -> "models.ScalarDataset | None":
    if spec.supersedes is None:
        return None
    old = for_org(models.ScalarDataset, info).filter(pk=spec.supersedes).first()
    if old is None:
        raise ValueError(
            f"No scalar {spec.supersedes} in this organization to supersede"
        )
    if old.key != spec.key:
        raise ValueError(
            f"Scalar {spec.supersedes} records {old.key!r}; a correction records what it corrects, not {spec.key!r}"
        )
    return old


def create_scalars(
    info: Info, specs: Sequence[ScalarSpec]
) -> list["models.ScalarDataset"]:
    """Record scalars in one transaction: each a row, its zero-axis space, and an edge per source."""
    if len(specs) > MAX_BATCH:
        raise ValueError(f"At most {MAX_BATCH} scalars per call, not {len(specs)}")
    specs = [check(spec) for spec in specs]
    for spec in specs:
        _assert_unmappable(spec)
    ctx = CreationContext.from_info(info)
    created = []
    with transaction.atomic():
        for spec in specs:
            scalar = models.ScalarDataset.objects.create(
                name=spec.name or spec.key,
                key=spec.key,
                magnitude=spec.magnitude,
                unit=spec.unit,
                code=spec.code,
                supersedes=_superseded(info, spec),
                creator=ctx.user,
                organization=ctx.organization,
                **ctx.provenance_kwargs(),
            )
            system = graph_logic.create_collection_system(
                name=f"{scalar.name}/scalar", axes=[], owner=scalar, ctx=ctx
            )
            coordinate_system_logic.write_derivation_edges(
                info,
                name=scalar.name,
                own_system=system,
                derived_from=spec.sources,
                ctx=ctx,
                origin=spec.origin,
            )
            created.append(scalar)
    return created


def scalar_ids_derived_from(kind: str, pk: str, organization_id: int) -> list[int]:
    """The scalars one hop below a lineage node: their edge lands in one of its spaces (or names the shape)."""
    q, column = lineage_logic._q, lineage_logic._column
    s = q(models.ScalarDataset._meta.db_table)
    t = q(models.Transformation._meta.db_table)
    s_cs = q(column(models.ScalarDataset, "coordinate_system"))
    t_in = q(column(models.Transformation, "input"))
    t_out = q(column(models.Transformation, "output"))
    if kind == lineage_logic.ANNOTATION:
        edge_ids = list(
            models.DerivationShape.objects.filter(annotation_id=pk).values_list(
                "transformation_id", flat=True
            )
        )
        if not edge_ids:
            return []
        where = f"t.{q('id')} = ANY(%(edges)s)"
    else:
        edge_ids = []
        where = f"t.{t_out} IN ({lineage_logic._systems_of('%(kind)s', '%(pk)s')})"
    sql = (
        f"SELECT DISTINCT s.{q('id')} FROM {s} s JOIN {t} t ON t.{t_in} = s.{s_cs} "
        f"WHERE {where}"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, {"kind": kind, "pk": str(pk), "edges": edge_ids})
        found = [row[0] for row in cursor.fetchall()]
    return list(
        models.ScalarDataset.objects.filter(
            pk__in=found, organization__pk=organization_id
        ).values_list("pk", flat=True)
    )
