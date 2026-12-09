"""What each channel carries and shows, stored (`ChannelFact`) so a dataset filter reads it in SQL.

`entity.labelling.compute` decides; this keeps its answer, for nobody in particular, beside the
dataset. Its inputs change, so whoever writes one refreshes the datasets it reaches **in the
same transaction** (the receivers in `entity/signals.py`): the facts commit with what they were
read from. `relabel_datasets` (setup) fills what was never computed and, with `--all`, repairs
drift. `channelLabelling` keeps computing live, per viewer; the stored facts serve the filter,
which hides a fact resting on a column its viewer is blind to (`ChannelFact.relied_on`).

Who an input reaches:

* an anchor, its label, its spectrum or its acquisition window, a mention on an anchor: that
  anchor's dataset;
* an entity, an event or a participation: the datasets measuring anything in or below the
  entities those events took part with (`about`);
* a kind's behaviours or its label: the datasets whose labelling went through it
  (`DatasetLabelling.kinds`) and those with a channel named like it (`naming`).
"""

import contextlib
import contextvars
from collections.abc import Iterable, Iterator

from django.db import connection, transaction
from django.db.models import Q

from core import models as core_models
from core.logic.channels import normalize
from entity import ancestry, enums, labelling, models

#: (channel, role, kind, evidence, relied_on): one stored fact, as compared.
Fact = tuple[int | None, str, int, str, tuple[int, ...]]

_pending: contextvars.ContextVar[set[int] | None] = contextvars.ContextVar(
    "channel_facts_pending", default=None
)

_FLUOROPHORE = enums.ChannelFactRoleChoices.FLUOROPHORE.value
_SHOWS = enums.ChannelFactRoleChoices.SHOWS.value


def _relied(own: list[labelling.Own], kinds: set[int]) -> tuple[int, ...]:
    """The entities whose own values name one of the fact's kinds: what a blind viewer cannot be shown it from."""
    return tuple(sorted({o.entity for o in own if o.names() & kinds}))


def facts_of(computed: labelling.Computed) -> list[Fact]:
    found: set[Fact] = set()
    for channel in computed.labelling.channels:
        for detected in channel.fluorophores:
            kinds = {detected.kind.pk}
            found.add(
                (
                    channel.index,
                    _FLUOROPHORE,
                    detected.kind.pk,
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
                    shown.source.value,
                    _relied(computed.own, kinds),
                )
            )
    return sorted(found, key=lambda f: (f[0] is None, f[0] or 0, *f[1:]))


def stored(dataset_id: int) -> list[Fact]:
    rows = models.ChannelFact.objects.filter(dataset_id=dataset_id).values_list(
        "channel", "role", "kind_id", "evidence", "relied_on"
    )
    found = {(c, r, k, e, tuple(sorted(rel))) for c, r, k, e, rel in rows}
    return sorted(found, key=lambda f: (f[0] is None, f[0] or 0, *f[1:]))


def refresh(dataset_ids: Iterable[int]) -> int:
    """Compute and store the facts of these datasets; how many changed.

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
            facts = facts_of(computed)
            kinds = sorted(computed.kinds)
            held = models.DatasetLabelling.objects.filter(dataset=dataset).first()
            if held is not None and sorted(held.kinds) == kinds and stored(pk) == facts:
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
                models.ChannelFact.objects.filter(labelling=held).delete()
            models.ChannelFact.objects.bulk_create(
                models.ChannelFact(
                    labelling=held,
                    dataset=dataset,
                    channel=channel,
                    role=role,
                    kind_id=kind,
                    evidence=evidence,
                    relied_on=list(relied),
                )
                for channel, role, kind, evidence, relied in facts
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
    ids = {int(pk) for pk in dataset_ids if pk is not None}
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


def about(entity_ids: Iterable[int | str]) -> list[int]:
    """The datasets measuring anything in or below these entities or what they took part in an event with."""
    given = [int(e) for e in entity_ids]
    events = models.Participant.objects.filter(entity_id__in=given).values("event_id")
    reached = set(given) | set(
        models.Participant.objects.filter(event_id__in=events).values_list(
            "entity_id", flat=True
        )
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


def naming(kinds: Iterable[models.EntityKind]) -> list[int]:
    """The datasets with a channel whose label names one of these kinds (`labelling._named`)."""
    words = sorted(
        {w for k in kinds for w in (normalize(k.key), normalize(k.label)) if w}
    )
    if not words:
        return []
    anchors = core_models.CoordinateAnchor._meta.db_table
    labels = core_models.ChannelLabel._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT DISTINCT a.dataset_id FROM {labels} l
            JOIN {anchors} a ON a.id = l.anchor_id
            WHERE a.dataset_id IS NOT NULL
              AND regexp_replace(lower(l.label), '[^a-z0-9]', '', 'g')
                  LIKE ANY (SELECT '%%' || w || '%%' FROM unnest(%s::text[]) w)
            """,
            [words],
        )
        return [row[0] for row in cursor.fetchall()]


def of_kinds(kind_ids: Iterable[int | str | None], *, named: bool = True) -> list[int]:
    """The datasets whose labelling went through these kinds, and (``named``) those with a channel named like one."""
    ids = [int(k) for k in kind_ids if k is not None]
    found = set(
        models.DatasetLabelling.objects.filter(kinds__overlap=ids).values_list(
            "dataset_id", flat=True
        )
    )
    if named:
        found |= set(naming(models.EntityKind.objects.filter(pk__in=ids)))
    return sorted(found)


def candidates() -> set[int]:
    """The datasets something could label: an anchor with a label, a spectrum or a mention."""
    anchors = core_models.CoordinateAnchor.objects.filter(dataset__isnull=False)
    mentioned = models.InstanceMention.objects.filter(anchor__isnull=False).values(
        "anchor_id"
    )
    classed = models.ClassMention.objects.filter(anchor__isnull=False).values(
        "anchor_id"
    )
    return set(
        anchors.filter(
            Q(channel_label__isnull=False)
            | Q(microscope__isnull=False)
            | Q(pk__in=mentioned)
            | Q(pk__in=classed)
        ).values_list("dataset_id", flat=True)
    )
