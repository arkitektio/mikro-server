"""Atlas writes and region claims (RFC-14). Structures are rows of the structure table; the
server never reads them, so callers expand subtrees and hand over indices."""

import re
from collections.abc import Iterable

from django.db import IntegrityError, transaction
from django.db.models import Q
from kante.types import Info

from atlas import enums, models
from core import descriptors
from core import enums as core_enums
from core import models as core_models
from core.creation import CreationContext
from core.logic import coordinate_system as coordinate_system_logic
from core.logic import graph as graph_logic
from core.mutations._generic import assert_can_delete, creator_owner
from core.scoping import get_for_org
from entity import logic as entity_logic
from entity import models as entity_models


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


def key_of(reference: str | None) -> str | None:
    """The stable name a URI reference carries: `brainglobe:allen_mouse/v1.2` is `allen_mouse`; a plain key names none."""
    if not reference or ":" not in reference:
        return None
    return re.sub(r"/v[^/-]*", "", reference.split(":", 1)[1]).strip("/") or None


def create_atlas(
    info: Info,
    *,
    name: str,
    frame: str,
    structure_table: str | None,
    version: str | None = None,
    description: str | None = None,
    source: str | None = None,
    reference: str | None = None,
    species: str | None = None,
    key: str | None = None,
) -> models.Atlas:
    """A new atlas, or the one already holding ``reference``. ``key`` defaults to the reference's name."""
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
    try:
        with transaction.atomic():
            return models.Atlas.objects.create(
                organization=ctx.organization,
                name=name,
                key=key or key_of(reference),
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
    descriptors.restore(owner)  # its resolutions
    return volume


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


def _assert_index(table: core_models.TableDataset, index: int) -> None:
    """Within the INDEX column's footer range: the server does not read rows."""
    if index < 0:
        raise ValueError("A structure index is non-negative")
    column = table.columns.filter(
        role=core_enums.ColumnRoleChoices.COORDINATE.value, name=_index_axis(table)
    ).first()
    if column is None:
        return
    low, high = column.value_min, column.value_max
    if (low is not None and index < low) or (high is not None and index > high):
        raise ValueError(
            f"'{table.name}' has no structure {index}: its indices run {low}..{high}"
        )


def claim_structure(
    info: Info, *, dataset: str, atlas: str, index: int, name: str | None = None
) -> core_models.Transformation:
    """State that a dataset lies within structure ``index``; re-claiming rewrites the one claim edge."""
    ctx = CreationContext.from_info(info)
    data = get_for_org(core_models.ArrayDataset, info, pk=dataset)
    owner = get_for_org(models.Atlas, info, pk=atlas)
    table = owner.structure_table
    if table is None:
        raise ValueError(f"'{owner.name}' is a template: it has no structures")
    _assert_index(table, index)
    output = table.coordinate_system
    label = f"within {name or index}"
    parts = [
        {
            "kind": core_enums.PartKind.CONSTANT.value,
            "input_axes": [],
            "output_axes": [_index_axis(table)],
            "constant": [index],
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
            name=label,
            parts=parts,
            ctx=ctx,
        )
    assert_can_delete(info, existing, creator_owner, action="refine")
    stored, _ = graph_logic.assert_parts(
        parts, input_system=data.coordinate_system, output_system=output
    )
    existing.parts = stored
    existing.name = label
    # The provenance row this save writes is the edge's version bump.
    existing.save(update_fields=["parts", "name"])
    return existing


def claimed_indices(input_ids: Iterable[int], atlas: models.Atlas) -> list[int]:
    """The structure indices the claim edges out of these systems name in ``atlas``."""
    if atlas.structure_table is None:
        return []
    edges = core_models.Transformation.objects.filter(
        _constant_q(),
        input_id__in=list(input_ids),
        output_id=atlas.structure_table.coordinate_system_id,
    )
    return sorted(
        {
            index
            for edge in edges
            for part in graph_logic.constant_parts_of(edge)
            for index in part["params"]["constant"]
        }
    )


def claimed_dataset_ids(atlas: models.Atlas, indices: Iterable[int]) -> set[int]:
    """Datasets claimed within any of ``indices``: pass a subtree for "or below"."""
    wanted = {int(i) for i in indices}
    if atlas.structure_table is None or not wanted:
        return set()
    edges = core_models.Transformation.objects.filter(
        _constant_q(),
        output_id=atlas.structure_table.coordinate_system_id,
        organization_id=atlas.organization_id,
    )
    systems = {
        edge.input_id
        for edge in edges
        for part in graph_logic.constant_parts_of(edge)
        if set(part["params"]["constant"]) & wanted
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
