"""Atlas writes and the structure tree walk (RFC-14)."""

import dataclasses
import re
from collections.abc import Iterable

from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from kante.types import Info

from atlas import enums, models
from core import enums as core_enums
from core import models as core_models
from core.creation import CreationContext
from core.logic import coordinate_system as coordinate_system_logic
from core.logic import graph as graph_logic
from core.mutations._generic import assert_can_delete, creator_owner
from core.scoping import get_for_org
from entity import logic as entity_logic
from entity import models as entity_models

#: Allen's tree is 13 deep.
MAX_TREE_DEPTH = 32

_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclasses.dataclass(frozen=True)
class StructureRow:
    index: int
    acronym: str
    name: str
    color: str | None = None
    parent: int | None = None


def assert_structure_table(table: core_models.TableDataset) -> None:
    """A structure table's one coordinate is an INDEX column: that axis is the structure space."""
    coordinates = table.columns_by_role(core_enums.ColumnRoleChoices.COORDINATE.value)
    if (
        len(coordinates) != 1
        or coordinates[0].axis_type != core_enums.AxisTypeChoices.INDEX.value
    ):
        raise ValueError(
            f"'{table.name}' is not a structure table: it needs exactly one coordinate column, of axis type INDEX (the structure index)"
        )


def _check_rows(rows: list[StructureRow]) -> None:
    if not rows:
        raise ValueError("An atlas needs its structures")
    indices = [row.index for row in rows]
    twice = sorted({i for i in indices if indices.count(i) > 1})
    if twice:
        raise ValueError(f"Structure indices {twice[:10]} appear more than once")
    acronyms = [row.acronym for row in rows]
    twice_acronyms = sorted({a for a in acronyms if acronyms.count(a) > 1})
    if twice_acronyms:
        raise ValueError(f"Acronyms {twice_acronyms[:10]} appear more than once")
    known = set(indices)
    orphans = sorted({row.parent for row in rows if row.parent is not None} - known)
    if orphans:
        raise ValueError(f"Parents {orphans[:10]} are not structures of this atlas")
    bad = [row.color for row in rows if row.color and not _COLOR.match(row.color)]
    if bad:
        raise ValueError(f"Colours are #rrggbb, got {bad[:5]}")
    parent_of = {row.index: row.parent for row in rows}
    for start in indices:
        seen, current = {start}, parent_of[start]
        while current is not None:
            if current in seen:
                raise ValueError(f"Structure {start} is its own ancestor")
            seen.add(current)
            current = parent_of[current]


def create_atlas(
    info: Info,
    *,
    name: str,
    frame: str,
    structure_table: str | None,
    structures: list[StructureRow],
    version: str | None = None,
    description: str | None = None,
    source: str | None = None,
    reference: str | None = None,
    species: str | None = None,
) -> models.Atlas:
    """A new atlas with its structures, or the one already holding ``reference``."""
    ctx = CreationContext.from_info(info)
    space = get_for_org(core_models.CoordinateSystem, info, pk=frame)
    if (
        core_models.CoordinateSystem.objects.filter(pk=space.pk)
        .filter(Q(specimen_frame__isnull=False) | Q(setup_frame__isnull=False))
        .exists()
    ):
        raise ValueError(
            f"'{space.name}' is a specimen's or setup's frame, not an atlas's"
        )
    table = (
        get_for_org(core_models.TableDataset, info, pk=structure_table)
        if structure_table
        else None
    )
    if table is None and structures:
        raise ValueError("Structures need a structure table to index them")
    kind = get_for_org(entity_models.EntityKind, info, pk=species) if species else None

    app = None
    if reference is not None:
        reference, app = coordinate_system_logic.resolve_reference(
            reference, ctx.app_identifier
        )
        existing = models.Atlas.objects.filter(
            organization=ctx.organization, reference=reference, reference_app=app
        ).first()
        if existing is not None:
            return _same_atlas(existing, space, table)

    if table is not None:
        assert_structure_table(table)
        _check_rows(structures)
    try:
        with transaction.atomic():
            atlas = models.Atlas.objects.create(
                organization=ctx.organization,
                name=name,
                version=version,
                description=description,
                source=source,
                frame=space,
                structure_table=table,
                reference=reference,
                reference_app=app,
                species=kind,
                creator=ctx.user,
            )
            _write_structures(atlas, structures)
            return atlas
    except IntegrityError:
        if reference is None:
            raise
        existing = models.Atlas.objects.get(
            organization=ctx.organization, reference=reference, reference_app=app
        )
        return _same_atlas(existing, space, table)


def _same_atlas(
    existing: models.Atlas,
    frame: core_models.CoordinateSystem,
    table: core_models.TableDataset | None,
) -> models.Atlas:
    if existing.frame_id != frame.pk or existing.structure_table_id != (
        table.pk if table else None
    ):
        raise ValueError(
            f"Atlas {existing.pk} holds the reference {existing.reference!r} over another frame or structure table"
        )
    return existing


def _write_structures(atlas: models.Atlas, rows: list[StructureRow]) -> None:
    created = models.AtlasStructure.objects.bulk_create(
        [
            models.AtlasStructure(
                organization_id=atlas.organization_id,
                atlas=atlas,
                index=row.index,
                acronym=row.acronym,
                name=row.name,
                color=row.color,
            )
            for row in rows
        ]
    )
    by_index = {structure.index: structure for structure in created}
    children = []
    for row in rows:
        if row.parent is not None:
            child = by_index[row.index]
            child.parent = by_index[row.parent]
            children.append(child)
    models.AtlasStructure.objects.bulk_update(children, ["parent"], batch_size=1000)


def add_volume(
    info: Info,
    *,
    atlas: str,
    dataset: str,
    role: str,
    resolution: float | None = None,
) -> models.AtlasVolume:
    """Add a template or an annotation volume. An annotation must already key the structure table."""
    owner = get_for_org(models.Atlas, info, pk=atlas)
    data = get_for_org(core_models.ArrayDataset, info, pk=dataset)
    if role == enums.VolumeRoleChoices.ANNOTATION.value:
        if owner.structure_table is None:
            raise ValueError(
                f"'{owner.name}' is a template: it has no structures to annotate"
            )
        keys = core_models.Transformation.objects.filter(
            graph_logic.dereference_q(),
            graph_logic.field_part_q(),
            input_id=data.coordinate_system_id,
            output_id=owner.structure_table.coordinate_system_id,
        )
        if not keys.exists():
            raise ValueError(
                f"'{data.name}' does not key '{owner.structure_table.name}'. Write its label key first: a BY_DIMENSION with a FIELD part from the volume onto the table's INDEX axis, the volume as its own field"
            )
    volume, _ = models.AtlasVolume.objects.update_or_create(
        atlas=owner,
        dataset=data,
        defaults=dict(
            organization_id=owner.organization_id, role=role, resolution=resolution
        ),
    )
    return volume


def structure_tree(
    ids: Iterable[int], *, down: bool, depth: int = MAX_TREE_DEPTH
) -> set[int]:
    """``ids`` and every structure below them (``down``) or above them."""
    start = list({int(i) for i in ids})
    if not start:
        return set()
    table = connection.ops.quote_name(models.AtlasStructure._meta.db_table)
    step = (
        f"SELECT s.id, t.d + 1 FROM {table} s JOIN t ON s.parent_id = t.id WHERE t.d < %s"
        if down
        else f"SELECT s.parent_id, t.d + 1 FROM {table} s JOIN t ON s.id = t.id "
        "WHERE s.parent_id IS NOT NULL AND t.d < %s"
    )
    sql = (
        f"WITH RECURSIVE t(id, d) AS (SELECT unnest(%s::bigint[]), 0 UNION {step}) "
        "SELECT DISTINCT id FROM t"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, [start, min(depth, MAX_TREE_DEPTH)])
        return {row[0] for row in cursor.fetchall()}


# --- region claims: a CONSTANT key from a dataset's space into the structure space ------------


def _constant_q() -> Q:
    return Q(parts__contains=[{"kind": core_enums.PartKind.CONSTANT.value}])


def _index_axis(table: core_models.TableDataset) -> str:
    axes = [
        axis.name
        for axis in table.coordinate_system.axes.all()
        if axis.type == core_enums.AxisTypeChoices.INDEX.value
    ]
    if len(axes) != 1:
        raise ValueError(f"'{table.name}' has no single INDEX axis to key")
    return axes[0]


def claim_structure(
    info: Info, *, dataset: str, structure: str
) -> core_models.Transformation:
    """State that a dataset lies within a structure; re-claiming rewrites the one claim edge."""
    ctx = CreationContext.from_info(info)
    data = get_for_org(core_models.ArrayDataset, info, pk=dataset)
    target = get_for_org(models.AtlasStructure, info, pk=structure)
    table = target.atlas.structure_table
    output = table.coordinate_system
    parts = [
        {
            "kind": core_enums.PartKind.CONSTANT.value,
            "input_axes": [],
            "output_axes": [_index_axis(table)],
            "constant": [target.index],
        }
    ]
    existing = (
        core_models.Transformation.objects.filter(
            _constant_q(), input_id=data.coordinate_system_id, output=output
        )
        .order_by("pk")
        .first()
    )
    if existing is None:
        return graph_logic.build_registration_edge(
            input_system=data.coordinate_system,
            output_system=output,
            kind=core_enums.TransformKindChoices.BY_DIMENSION.value,
            name=f"within {target.acronym}",
            parts=parts,
            ctx=ctx,
        )
    assert_can_delete(info, existing, creator_owner, action="refine")
    stored, _ = graph_logic.assert_parts(
        parts, input_system=data.coordinate_system, output_system=output
    )
    existing.parts = stored
    existing.name = f"within {target.acronym}"
    # The provenance row this save writes is the edge's version bump.
    existing.save(update_fields=["parts", "name"])
    return existing


def claimed_structures(
    input_ids: Iterable[int], atlas: models.Atlas | None = None
) -> list[models.AtlasStructure]:
    """The structures the claim edges out of these systems name."""
    edges = core_models.Transformation.objects.filter(
        _constant_q(), input_id__in=list(input_ids)
    )
    if atlas is not None:
        if atlas.structure_table is None:
            return []
        edges = edges.filter(output_id=atlas.structure_table.coordinate_system_id)
    wanted: dict[int, set[int]] = {}
    for edge in edges:
        for part in graph_logic.constant_parts_of(edge):
            wanted.setdefault(edge.output_id, set()).update(part["params"]["constant"])
    found: list[models.AtlasStructure] = []
    for output_id, indices in wanted.items():
        found += models.AtlasStructure.objects.filter(
            atlas__structure_table__coordinate_system_id=output_id, index__in=indices
        )
    return found


def claimed_dataset_ids(
    structure: models.AtlasStructure, *, below: bool = True, coarser: bool = False
) -> set[int]:
    """Datasets claimed within ``structure`` (or below it); ``coarser`` adds claims above it."""
    ids = {structure.pk}
    if below:
        ids |= structure_tree([structure.pk], down=True)
    if coarser:
        ids |= structure_tree([structure.pk], down=False)
    indices = set(
        models.AtlasStructure.objects.filter(pk__in=ids).values_list("index", flat=True)
    )
    edges = core_models.Transformation.objects.filter(
        _constant_q(),
        output_id=structure.atlas.structure_table.coordinate_system_id,
        organization_id=structure.organization_id,
    )
    systems = {
        edge.input_id
        for edge in edges
        for part in graph_logic.constant_parts_of(edge)
        if set(part["params"]["constant"]) & indices
    }
    return set(
        core_models.ArrayDataset.objects.filter(
            coordinate_system_id__in=systems
        ).values_list("pk", flat=True)
    )


def atlases_for_entities(
    organization_id: int, entity_ids: Iterable[int]
) -> list[models.Atlas]:
    """Atlases of the species of these entities or what they are part of; the most used by
    the same subjects' data first (claims and edges into the frame), then by name."""
    above = entity_logic.ancestor_ids(entity_ids)
    if not above:
        return []
    found = entity_models.Entity.objects.filter(pk__in=above)
    candidates = list(
        models.Atlas.objects.filter(
            organization_id=organization_id,
            species_id__in=found.values_list("kind_id", flat=True),
        ).select_related("structure_table")
    )
    if len(candidates) < 2:
        return candidates
    roots = found.filter(part_of__isnull=True).values_list("pk", flat=True)
    family = entity_logic.descendant_ids(roots)
    systems = set(
        entity_models.InstanceMention.objects.filter(
            verb="MEASURES", entity_id__in=family, anchor__dataset__isnull=False
        ).values_list("anchor__dataset__coordinate_system_id", flat=True)
    )
    targets = {
        a.pk: {a.frame_id}
        | ({a.structure_table.coordinate_system_id} if a.structure_table else set())
        for a in candidates
    }
    outputs = list(
        core_models.Transformation.objects.filter(
            input_id__in=systems,
            output_id__in=set().union(*targets.values()),
        ).values_list("output_id", flat=True)
    )
    used = {pk: sum(o in ids for o in outputs) for pk, ids in targets.items()}
    return sorted(candidates, key=lambda a: (-used[a.pk], a.name, a.version or ""))


def atlases_for_dataset(dataset: core_models.ArrayDataset) -> list[models.Atlas]:
    """Atlases for what the dataset measures (see :func:`atlases_for_entities`)."""
    measured = entity_models.InstanceMention.objects.filter(
        verb="MEASURES", anchor__dataset=dataset
    ).values_list("entity_id", flat=True)
    return atlases_for_entities(dataset.organization_id, measured)
