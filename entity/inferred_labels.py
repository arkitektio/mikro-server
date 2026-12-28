"""What each channel detects and shows, stored on its anchor (`InferredLabel`) so a dataset filter reads it in SQL.

`entity.labelling.compute` decides; this keeps its answer, for nobody in particular, beside the
dataset. Its inputs change, so whoever writes one refreshes the datasets it reaches **in the
same transaction** (the receivers in `entity/signals.py`): the labels commit with what they were
read from. `relabel_datasets` (setup) fills what was never computed and, with `--all`, repairs
drift. `channelLabelling` keeps computing live, per viewer; the stored labels serve the filter,
which hides one resting on a column its viewer is blind to (`InferredLabel.relied_on`).
A channel nobody said anything about is given its anchor here.

Who an input reaches:

* an anchor, its label, a mention on an anchor, a recording: that one's dataset;
* an entity, an event or a participation: the datasets measuring anything in or below the
  entities those events took part with (`about`);
* a kind's behaviours or its label: the datasets whose labelling went through it
  (`DatasetLabelling.kinds`);
* a part of an instrument: the datasets recorded with it that measure an entity.
"""

import contextlib
import contextvars
from collections.abc import Iterable, Iterator

from django.db import transaction
from django.db.models import Q

from core import models as core_models
from core.logic.instrument import part_dataset_ids
from entity import ancestry, enums, labelling, models

#: (channel, role, kind, state, evidence, relied_on): one label, as compared.
Label = tuple[int | None, str, int, str | None, str, tuple[int, ...]]

#: The dataset being refreshed: an anchor made for its labels is no news to it.
_refreshing: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "inferred_labels_refreshing", default=None
)

_pending: contextvars.ContextVar[set[int] | None] = contextvars.ContextVar(
    "inferred_labels_pending", default=None
)

_FLUOROPHORE = enums.InferredLabelRoleChoices.FLUOROPHORE.value
_SHOWS = enums.InferredLabelRoleChoices.SHOWS.value


def _relied(own: list[labelling.Own], kinds: set[int]) -> tuple[int, ...]:
    """The entities whose own values name one of the label's kinds: what a blind viewer cannot be shown it from."""
    return tuple(sorted({o.entity for o in own if o.names() & kinds}))


def _in_order(found: Iterable[Label]) -> list[Label]:
    return sorted(
        found, key=lambda f: (f[0] is None, f[0] or 0, *f[1:3], f[3] or "", *f[4:])
    )


def labels_of(computed: labelling.Computed) -> list[Label]:
    found: set[Label] = set()
    for channel in computed.labelling.channels:
        for detected in channel.fluorophores:
            kinds = {detected.kind.pk}
            found.add(
                (
                    channel.index,
                    _FLUOROPHORE,
                    detected.kind.pk,
                    detected.state.key if detected.state else None,
                    detected.source.value,
                    _relied(computed.own, kinds),
                )
            )
        for shown in channel.shows:
            kinds = {shown.kind.pk, *(k.pk for k in shown.path)}
            if shown.via is not None:
                kinds.add(shown.via.pk)
            found.add(
                (
                    channel.index,
                    _SHOWS,
                    shown.kind.pk,
                    None,
                    shown.source.value,
                    _relied(computed.own, kinds),
                )
            )
    return _in_order(found)


def stored(dataset_id: int) -> list[Label]:
    rows = models.InferredLabel.objects.filter(
        labelling__dataset_id=dataset_id
    ).values_list(
        "anchor__coordinates", "role", "kind_id", "state", "evidence", "relied_on"
    )
    return _in_order(
        {(at.get("c"), r, k, s, e, tuple(sorted(rel))) for at, r, k, s, e, rel in rows}
    )


def _anchors(
    dataset: core_models.ArrayDataset,
    computed: labelling.Computed,
    channels: set[int | None],
) -> dict[int | None, core_models.CoordinateAnchor]:
    """The anchor of each of these channels, made where nobody said anything about it yet."""
    token = _refreshing.set(dataset.pk)
    try:
        return {
            c.index: c.anchor
            or core_models.CoordinateAnchor.objects.create(
                dataset=dataset, coordinates={} if c.index is None else {"c": c.index}
            )
            for c in computed.labelling.channels
            if c.index in channels
        }
    finally:
        _refreshing.reset(token)


def refresh(dataset_ids: Iterable[int]) -> int:
    """Compute and store the labels of these datasets; how many changed.

    Each under its dataset's row lock, in pk order: two writers refreshing one dataset take
    turns, and the second reads what the first committed.
    """
    changed = 0
    for pk in sorted(set(dataset_ids)):
        with transaction.atomic():
            dataset = (
                core_models.ArrayDataset.objects.select_for_update()
                .filter(pk=pk)
                .first()
            )
            if dataset is None:
                continue
            computed = labelling.compute(dataset)
            labels = labels_of(computed)
            kinds = sorted(computed.kinds)
            held = models.DatasetLabelling.objects.filter(dataset=dataset).first()
            if (
                held is not None
                and sorted(held.kinds) == kinds
                and stored(pk) == labels
            ):
                continue
            if held is None:
                held = models.DatasetLabelling.objects.create(
                    dataset=dataset,
                    organization_id=dataset.organization_id,  # pyright: ignore[reportAttributeAccessIssue]
                    kinds=kinds,
                )
            else:
                held.kinds = kinds
                held.save(update_fields=["kinds", "computed_at"])
                models.InferredLabel.objects.filter(labelling=held).delete()
            anchors = _anchors(dataset, computed, {label[0] for label in labels})
            models.InferredLabel.objects.bulk_create(
                models.InferredLabel(
                    labelling=held,
                    anchor=anchors[channel],
                    role=role,
                    kind_id=kind,
                    state=state,
                    evidence=evidence,
                    relied_on=list(relied),
                )
                for channel, role, kind, state, evidence, relied in labels
            )
            changed += 1
    return changed


@contextlib.contextmanager
def batched() -> Iterator[None]:
    """Refresh what the writes inside reach once, at the end (still in the caller's transaction)."""
    if _pending.get() is not None:
        yield
        return
    token = _pending.set(set())
    try:
        yield
        pending = _pending.get() or set()
    finally:
        _pending.reset(token)
    refresh(pending)


def touch(dataset_ids: Iterable[int | None]) -> None:
    """These datasets' inputs changed: refresh them now, or at the end of the batch."""
    ids = {int(pk) for pk in dataset_ids if pk is not None} - {_refreshing.get()}
    if not ids:
        return
    pending = _pending.get()
    if pending is not None:
        pending |= ids
    else:
        refresh(ids)


def of_anchors(anchor_ids: Iterable[int | None]) -> list[int]:
    return list(
        core_models.CoordinateAnchor.objects.filter(
            pk__in=[a for a in anchor_ids if a is not None], dataset__isnull=False
        ).values_list("dataset_id", flat=True)
    )


def about(entity_ids: Iterable[int | str | None]) -> list[int]:
    """The datasets measuring anything in or below these entities or what they took part in an event with."""
    given = [int(e) for e in entity_ids if e is not None]
    events = models.Participant.objects.filter(entity_id__in=given).values("event_id")
    reached = set(given) | set(
        models.Participant.objects.filter(
            event_id__in=events, entity__isnull=False
        ).values_list("entity_id", flat=True)
    )
    if not reached:
        return []
    return list(
        models.InstanceMention.objects.filter(
            verb=enums.InstanceVerbChoices.MEASURES,
            anchor__dataset__isnull=False,
            entity_id__in=ancestry.descendants(sorted(reached)),
        )
        .values_list("anchor__dataset_id", flat=True)
        .distinct()
    )


def of_events(event_ids: Iterable[int | None]) -> list[int]:
    """The datasets an event's participants reach."""
    return about(
        models.Participant.objects.filter(
            event_id__in=[e for e in event_ids if e is not None]
        ).values_list("entity_id", flat=True)
    )


def of_kinds(kind_ids: Iterable[int | str | None]) -> list[int]:
    """The datasets whose labelling went through these kinds."""
    ids = [int(k) for k in kind_ids if k is not None]
    return sorted(
        models.DatasetLabelling.objects.filter(kinds__overlap=ids).values_list(
            "dataset_id", flat=True
        )
    )


def of_part(part: core_models.Part) -> list[int]:
    """The datasets recorded with a part that measure an entity: only there does light decide something."""
    return sorted(
        models.InstanceMention.objects.filter(
            verb=enums.InstanceVerbChoices.MEASURES,
            anchor__dataset__in=part_dataset_ids(part),
        )
        .values_list("anchor__dataset_id", flat=True)
        .distinct()
    )


def candidates() -> set[int]:
    """The datasets something could label: an anchor with a label or a mention."""
    anchors = core_models.CoordinateAnchor.objects.filter(dataset__isnull=False)
    mentioned = models.InstanceMention.objects.filter(anchor__isnull=False).values(
        "anchor_id"
    )
    classed = models.ClassMention.objects.filter(anchor__isnull=False).values(
        "anchor_id"
    )
    return set(
        anchors.filter(
            Q(channel_label__isnull=False) | Q(pk__in=mentioned) | Q(pk__in=classed)
        ).values_list("dataset_id", flat=True)
    )
