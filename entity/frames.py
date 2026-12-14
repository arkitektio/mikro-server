"""Specimen frames: a specimen at one time, in 3D. Structures and reagents have none.

A frame has one owner at most: a specimen (`SpecimenFrame`), a setup (`core.SetupFrame`)
or an atlas. A specimen's main frame (`Entity.frame`) is one of its frames: the first bound,
unless another is made main. Its other frames are aligned when an edge path joins them to
the main one through its own frames only.
"""

from django.db import transaction

from core import enums as core_enums
from core import models as core_models
from entity import enums, models


def owner_of(frame: core_models.CoordinateSystem) -> str | None:
    """What else holds this frame, said for an error; None when free."""
    held = (
        models.SpecimenFrame.objects.filter(frame=frame)
        .select_related("entity")
        .first()
    )
    if held is not None:
        return f"the frame of '{held.entity.name}'"
    setup = (
        core_models.SetupFrame.objects.filter(frame=frame)
        .select_related("setup")
        .first()
    )
    if setup is not None:
        return f"the frame of the setup '{setup.setup.name}'"
    atlas = frame.atlases.first()  # type: ignore[attr-defined]
    if atlas is not None:
        return f"the frame of the atlas '{atlas.name}'"
    return None


def bind(
    entity: models.Entity,
    frame: core_models.CoordinateSystem,
    event: models.Event | None = None,
    main: bool = False,
) -> models.SpecimenFrame:
    """Bind a frame to a specimen; its first becomes its main one."""
    with transaction.atomic():
        return _bind(entity, frame, event, main)


def _bind(
    entity: models.Entity,
    frame: core_models.CoordinateSystem,
    event: models.Event | None,
    main: bool,
) -> models.SpecimenFrame:
    locked = (
        models.Entity.objects.select_for_update()
        .select_related("kind")
        .get(pk=entity.pk)
    )
    if locked.kind.category != enums.KindCategoryChoices.SPECIMEN.value:
        raise ValueError(
            f"'{locked.name}' is a {locked.kind.key}, not a specimen: a structure or reagent has "
            "no frame of its own, it is found in a specimen's"
        )
    held = models.SpecimenFrame.objects.filter(frame=frame).first()
    if held is not None and held.entity_id != locked.pk:
        raise ValueError(f"'{frame.name}' is already {owner_of(frame)}")
    if held is None:
        other = owner_of(frame)
        if other is not None:
            raise ValueError(f"'{frame.name}' is already {other}")
        held = models.SpecimenFrame.objects.create(
            organization_id=locked.organization_id,
            entity=locked,
            frame=frame,
            event=event,
        )
    elif event is not None and held.event_id not in (None, event.pk):
        raise ValueError(f"'{frame.name}' is already bound at another event")
    elif event is not None and held.event_id is None:
        held.event = event
        held.save(update_fields=["event"])
    if main or locked.frame_id is None:
        models.Entity.objects.filter(pk=locked.pk).update(frame=frame)
        entity.frame = frame
    return held


def unbind(binding: models.SpecimenFrame) -> None:
    """Unbind a frame; a main one passes to the specimen's earliest other frame."""
    with transaction.atomic():
        locked = models.Entity.objects.select_for_update().get(pk=binding.entity_id)
        frame_id = binding.frame_id
        binding.delete()
        if locked.frame_id == frame_id:
            rest = earliest(locked)
            models.Entity.objects.filter(pk=locked.pk).update(
                frame=rest.frame_id if rest else None
            )


def earliest(entity: models.Entity) -> models.SpecimenFrame | None:
    return (
        models.SpecimenFrame.objects.filter(entity=entity)
        .order_by("event__start", "pk")
        .first()
    )


def aligned(entity: models.Entity) -> set[int]:
    """The frames joined to its main frame by edges between its own frames, the main included."""
    if entity.frame_id is None:
        return set()
    own = set(
        models.SpecimenFrame.objects.filter(entity=entity).values_list(
            "frame_id", flat=True
        )
    )
    edges = core_models.Transformation.objects.filter(
        input_id__in=own, output_id__in=own
    ).exclude(kind=core_enums.TransformKindChoices.UNMAPPABLE.value)
    neighbours: dict[int, set[int]] = {}
    for a, b in edges.values_list("input_id", "output_id"):
        neighbours.setdefault(a, set()).add(b)
        neighbours.setdefault(b, set()).add(a)
    reached, frontier = {entity.frame_id}, [entity.frame_id]
    while frontier:
        frontier = [
            n for f in frontier for n in neighbours.get(f, ()) if n not in reached
        ]
        reached.update(frontier)
    return reached


def check_recategorized(kind: models.EntityKind, category: str) -> None:
    if category != enums.KindCategoryChoices.SPECIMEN.value and (
        models.SpecimenFrame.objects.filter(entity__kind=kind).exists()
    ):
        raise ValueError(f"{kind.key}s have frames: only a specimen kind's entities do")
