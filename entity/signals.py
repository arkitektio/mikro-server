"""What keeps the entity app's derived tables in step with their writers.

* `EntityAncestry`: written as an entity is made; `setPartOf` adds its rows itself, before the
  save whose receiver refreshes the labels of what is measured in or below it.
* `InferredLabel`: every input of a dataset's labelling refreshes the datasets it reaches, in the
  same transaction (`entity.inferred_labels`). Not on the way out of a dataset, an anchor, a kind or an
  organization: what would be refreshed is going too, and a label written then would outlive
  the collector that already chose what to delete.
"""

from collections.abc import Callable

from authentikate.models import Organization
from django.db.models import Model, QuerySet
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from core import models as core_models
from core.logic import frame_relation
from entity import ancestry, inferred_labels, models

#: The datasets a written or deleted row of one model reaches.
Reach = Callable[[Model], list[int]]


@receiver(post_save, sender=models.Entity)
def entity_saved(
    sender: type[models.Entity],
    instance: models.Entity,
    created: bool,
    raw: bool = False,
    **kwargs: object,
) -> None:
    if created:
        ancestry.write(instance.pk)
    elif not raw:
        # Its own columns (what a lot bears) count for every sample it was put on.
        inferred_labels.touch(inferred_labels.about([instance.pk]))


_GOING: tuple[type[Model], ...] = (
    core_models.ArrayDataset,
    # Its spokes go first, and it is still there to be labelled: its own delete refreshes.
    core_models.CoordinateAnchor,
    models.EntityKind,
    Organization,
)


def _going(origin: object, keep: type[Model] | None = None) -> bool:
    """Whether a delete cascades from a dataset, an anchor, a kind or an organization being deleted."""
    if origin is None:
        return False
    model = origin.model if isinstance(origin, QuerySet) else type(origin)
    return issubclass(model, _GOING) and model is not keep


def _connect(
    model: type[Model],
    reached: Reach,
    *,
    keep: type[Model] | None = None,
    on_create: bool = True,
) -> None:
    def saved(
        sender: type[Model],
        instance: Model,
        created: bool = False,
        raw: bool = False,
        **kw: object,
    ) -> None:
        if not raw and (on_create or not created):
            inferred_labels.touch(reached(instance))

    def deleted(
        sender: type[Model], instance: Model, origin: object = None, **kw: object
    ) -> None:
        if not _going(origin, keep):
            inferred_labels.touch(reached(instance))

    # weak=False: the receivers are closures, and nothing else holds on to them.
    post_save.connect(
        saved, sender=model, weak=False, dispatch_uid=f"labels-saved-{model.__name__}"
    )
    post_delete.connect(
        deleted,
        sender=model,
        weak=False,
        dispatch_uid=f"labels-deleted-{model.__name__}",
    )


def _spoke(instance: Model) -> list[int]:
    return inferred_labels.of_anchors([instance.anchor_id])  # pyright: ignore[reportAttributeAccessIssue]


def _anchor(instance: Model) -> list[int]:
    return [instance.dataset_id]  # pyright: ignore[reportAttributeAccessIssue]


def _participation(instance: Model) -> list[int]:
    # Gone, it no longer links its entity to the event: reach both sides.
    return sorted(
        {
            *inferred_labels.about([instance.entity_id]),  # pyright: ignore[reportAttributeAccessIssue]
            *inferred_labels.of_events([instance.event_id]),  # pyright: ignore[reportAttributeAccessIssue]
        }
    )


def _event(instance: Model) -> list[int]:
    # What its participants reach, and (a measurement) the datasets it acquired.
    measured = models.InstanceMention.objects.filter(
        event_id=instance.pk, anchor__dataset__isnull=False
    ).values_list("anchor__dataset_id", flat=True)
    return sorted({*inferred_labels.of_events([instance.pk]), *measured})


def _behaviour(instance: Model) -> list[int]:
    return inferred_labels.of_kinds([instance.kind_id, instance.target_id])  # pyright: ignore[reportAttributeAccessIssue]


def _kind(instance: Model) -> list[int]:
    return inferred_labels.of_kinds([instance.pk])


def _part(instance: Model) -> list[int]:
    return inferred_labels.of_part(instance)  # pyright: ignore[reportArgumentType]


for _model, _reach in (
    (core_models.ChannelLabel, _spoke),
    (core_models.Recording, _anchor),
    (models.InstanceMention, _spoke),
    (models.ClassMention, _spoke),
    (models.Participant, _participation),
    (models.Event, _event),
    (models.KindBehaviour, _behaviour),
):
    _connect(_model, _reach)
_connect(core_models.CoordinateAnchor, _anchor, keep=core_models.CoordinateAnchor)
# What a laser or a filter is sold as decides where its settings do not say. A new part is in no recording yet.
_connect(core_models.Part, _part, on_create=False)
# A new kind does nothing yet: what it does arrives as behaviours.
_connect(models.EntityKind, _kind, keep=models.EntityKind, on_create=False)


@receiver(post_save, sender=models.SpecimenFrame)
@receiver(post_delete, sender=models.SpecimenFrame)
def specimen_frame_handler(
    sender: type[models.SpecimenFrame], instance: models.SpecimenFrame, **kwargs: object
) -> None:
    """A frame's owner changed: the edges ending in it say again who they keep."""
    frame_relation.refresh([instance.frame_id])
