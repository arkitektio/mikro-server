"""Who an edge keeps, from the owners of its two ends: a specimen, a setup or an atlas.

An edge fact, stored on the edge (`Transformation.frame_relation`): set on save (`stamp`), and
set again (`refresh`) for the edges of a frame whose owner changes. Into an atlas is
NORMALIZING; data placed or derived is WITHIN; a registration with a frame no one owns is
UNKNOWN until it is bound. Core imports none of the owning apps: their rows are read through
relation names.
"""

from collections.abc import Iterable

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Q

from core import enums, models
from core.logic import graph as graph_logic

SPECIMEN, SETUP, ATLAS = "specimen", "setup", "atlas"
Owner = tuple[str, int]

#: What `owner` reads, for a resolver to prefetch on both ends of an edge.
PREFETCH = [
    f"{end}__{relation}"
    for end in ("input", "output")
    for relation in ("specimen_frame", "setup_frame", "atlases")
]


def owner(system: models.CoordinateSystem) -> Owner | None:
    """Whose frame this is; None for a space no one owns."""
    try:
        return (SPECIMEN, system.specimen_frame.entity_id)  # type: ignore[attr-defined]
    except ObjectDoesNotExist:
        pass
    try:
        return (SETUP, system.setup_frame.setup_id)  # type: ignore[attr-defined]
    except ObjectDoesNotExist:
        pass
    if list(system.atlases.all()):  # type: ignore[attr-defined]
        return (ATLAS, system.pk)
    return None


def _part_of(a: int, b: int) -> bool:
    """One specimen is part of the other (a slice of a brain)."""
    return models.CoordinateSystem.objects.filter(
        specimen_frame__entity_id=a,
        specimen_frame__entity__ancestor_links__ancestor_id=b,
    ).exists()


def classify(a: Owner, b: Owner) -> enums.FrameRelation:
    """Two owned frames."""
    if a == b:
        return enums.FrameRelation.WITHIN
    kinds = {a[0], b[0]}
    if kinds == {SPECIMEN}:
        related = _part_of(a[1], b[1]) or _part_of(b[1], a[1])
        return enums.FrameRelation.WITHIN if related else enums.FrameRelation.ACROSS
    if SPECIMEN in kinds and SETUP in kinds:
        return enums.FrameRelation.MOUNTING
    if ATLAS in kinds and kinds != {ATLAS}:
        return enums.FrameRelation.NORMALIZING
    return enums.FrameRelation.CROSSWALK


def is_data(system_id: int) -> bool:
    """Something lives in it (a dataset's grid, a lens, a collection), so it is no frame."""
    return graph_logic.container_map([system_id])[system_id][0] != "system"


def of_edge(
    edge: models.Transformation, input_is_data: bool | None = None
) -> enums.FrameRelation | None:
    """Into an atlas: NORMALIZING. Two owned frames: by their owners. A derivation, or data
    placed (its input is data): WITHIN. A registration with an unowned frame: UNKNOWN. A key: None."""
    if graph_logic.is_dereference(edge):
        return None
    a, b = owner(edge.input), owner(edge.output)
    atlases = [o for o in (a, b) if o is not None and o[0] == ATLAS]
    if len(atlases) == 1:
        return enums.FrameRelation.NORMALIZING
    if a is not None and b is not None:
        return classify(a, b)
    if edge.value_relation is not None:  # a derivation, whatever its input lives in
        return enums.FrameRelation.WITHIN
    if input_is_data is None:
        input_is_data = is_data(edge.input_id)
    return enums.FrameRelation.WITHIN if input_is_data else enums.FrameRelation.UNKNOWN


def of_path(
    systems: list[models.CoordinateSystem], edges: list[models.Transformation]
) -> enums.FrameRelation:
    """A path's: its first owned frame against its last (through a stage: two specimens).
    Short of two owned frames, UNKNOWN when an edge on it is, else WITHIN."""
    owned = [found for found in map(owner, systems) if found is not None]
    if len(owned) >= 2:
        return classify(owned[0], owned[-1])
    unknown = enums.FrameRelation.UNKNOWN.value
    if any(edge.frame_relation == unknown for edge in edges):
        return enums.FrameRelation.UNKNOWN
    return enums.FrameRelation.WITHIN


def stamp(edge: models.Transformation) -> None:
    """Set an edge's relation before it is saved."""
    relation = of_edge(edge)
    edge.frame_relation = (
        enums.FrameRelationChoices(relation.value) if relation else None
    )


def refresh(frame_ids: "list[int] | set[int]") -> None:
    """Set again the relation of every edge ending in these frames: their owner changed.
    An update, not a save: a new owner is no edit of the edge, and writes no history."""
    if not frame_ids:
        return
    edges = (
        models.Transformation.objects.filter(
            Q(input_id__in=frame_ids) | Q(output_id__in=frame_ids)
        )
        .select_related("input", "output")
        .prefetch_related(*PREFETCH)
    )
    _write(edges)


def refresh_all(batch: int = 2000) -> int:
    """Set every edge's relation again (a backfill, a repair); how many changed."""
    changed = 0
    last = 0
    while True:
        edges = list(
            models.Transformation.objects.filter(pk__gt=last)
            .order_by("pk")
            .select_related("input", "output")
            .prefetch_related(*PREFETCH)[:batch]
        )
        if not edges:
            return changed
        changed += _write(edges)
        last = edges[-1].pk


def _write(edges: "Iterable[models.Transformation]") -> int:
    """Update the edges whose relation changed, one query per value; how many."""
    edges = list(edges)
    keys = graph_logic.container_map({edge.input_id for edge in edges})
    by_value: dict[str | None, list[int]] = {}
    for edge in edges:
        relation = of_edge(edge, keys[edge.input_id][0] != "system")
        value = relation.value if relation else None
        if value != edge.frame_relation:
            by_value.setdefault(value, []).append(edge.pk)
    return sum(
        models.Transformation.objects.filter(pk__in=pks).update(frame_relation=value)
        for value, pks in by_value.items()
    )
