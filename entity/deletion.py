"""Deleting a thing or a kind: what it takes along, and the one trashing that takes it.

A delete trashes (koherent): the root and everything a delete of it cascades to go into one
`Trash`, restorable until purged. Without `cascade` it is refused while it would take a part, a
mention, a participation or a relation along (a kind: a thing of it or a class mention).
"""

import dataclasses

from arkitekt_service.comments.models import Comment
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Q
from kante.types import Info
from koherent import trash as koherent_trash
from koherent.models import Trash

from atlas import models as atlas_models
from core.logic.deletion import Blocker, Casualty
from core.mutations._generic import app_refusal, foreign_rows
from entity import inferred_labels, models

ENTITY = "entity"
KIND = "entitykind"
#: The most things one delete takes along; past it, delete in parts.
MAX_TAKEN = 5000
#: What a plain delete refuses over, by its count's label.
NEEDS_CASCADE = {
    "instance mention",
    "class mention",
    "participation",
    "unknown participant",
    "relation",
}


@dataclasses.dataclass
class Flight:
    """What deleting one thing or kind would take along, and what stops it."""

    target: tuple[str, int]
    casualties: list[Casualty]
    counts: list[tuple[str, int]]
    blockers: list[Blocker]
    truncated: bool

    @property
    def needs_cascade(self) -> bool:
        return bool(self.casualties) or any(
            label in NEEDS_CASCADE for label, _ in self.counts
        )


def _things(
    start: dict[int, tuple[str, int]], seen: set[int]
) -> tuple[list[Casualty], bool]:
    """``start`` (thing → what takes it along) and their parts, transitively, nearest first."""
    found: list[Casualty] = []
    depth, frontier = 1, start
    while frontier:
        rows = models.Entity.objects.filter(pk__in=frontier).values_list("pk", "name")
        for pk, name in rows.order_by("pk"):
            if pk in seen:
                continue
            if len(found) >= MAX_TAKEN:
                return found, True
            seen.add(pk)
            found.append(
                Casualty(
                    kind=ENTITY, pk=pk, name=name, depth=depth, parent=frontier[pk]
                )
            )
        frontier = {
            pk: (ENTITY, parent)
            for pk, parent in models.Entity.objects.filter(
                part_of_id__in=[c.pk for c in found if c.depth == depth]
            ).values_list("pk", "part_of_id")
            if pk not in seen
        }
        depth += 1
    return found, False


def _counts(ids: list[int]) -> list[tuple[str, int]]:
    return [
        (
            "instance mention",
            models.InstanceMention.objects.filter(entity_id__in=ids).count(),
        ),
        ("participation", models.Participant.objects.filter(entity_id__in=ids).count()),
        (
            "relation",
            models.Relation.objects.filter(
                Q(source_id__in=ids) | Q(target_id__in=ids)
            ).count(),
        ),
        ("placement", models.Placement.objects.filter(entity_id__in=ids).count()),
        ("comment", _comments(models.Entity, ids)),
    ]


def _comments(model: type, ids: list[int]) -> int:
    return Comment.objects.filter(
        content_type=ContentType.objects.get_for_model(model),
        object_id__in=[str(i) for i in ids],
    ).count()


def _foreign(info: Info, rows: list) -> list[Blocker]:
    return [
        Blocker(
            kind=KIND if isinstance(row, models.EntityKind) else ENTITY,
            pk=row.pk,
            reason=app_refusal(row, made),
        )
        for row, made in foreign_rows(info, rows)
    ]


def of_entity(info: Info, entity: models.Entity) -> Flight:
    """What deleting ``entity`` takes along: its parts, and what points at any of them."""
    parts, truncated = _things(
        {
            pk: (ENTITY, entity.pk)
            for pk in models.Entity.objects.filter(part_of=entity).values_list(
                "pk", flat=True
            )
        },
        {entity.pk},
    )
    ids = [entity.pk, *(c.pk for c in parts)]
    return Flight(
        target=(ENTITY, entity.pk),
        casualties=parts,
        counts=[(label, n) for label, n in _counts(ids) if n],
        blockers=_foreign(
            info, [entity, *models.Entity.objects.filter(pk__in=ids[1:])]
        ),
        truncated=truncated,
    )


def of_kind(info: Info, kind: models.EntityKind) -> Flight:
    """What deleting ``kind`` takes along: its things (with their parts), what labels it, its behaviours."""
    things, truncated = _things(
        {
            pk: (KIND, kind.pk)
            for pk in models.Entity.objects.filter(kind=kind).values_list(
                "pk", flat=True
            )
        },
        set(),
    )
    ids = [c.pk for c in things]
    counts = [
        ("class mention", models.ClassMention.objects.filter(kind=kind).count()),
        *_counts(ids),
        (
            "unknown participant",
            models.Participant.objects.filter(kind=kind).count(),
        ),
        ("behaviour", models.KindBehaviour.objects.filter(kind=kind).count()),
        ("identifier", models.KindIdentifier.objects.filter(kind=kind).count()),
        ("kind comment", _comments(models.EntityKind, [kind.pk])),
    ]
    blockers = [
        *(
            Blocker(
                kind=KIND,
                pk=b.kind_id,  # pyright: ignore[reportAttributeAccessIssue]
                reason=f"{b.kind.label} names it ({b.type}): take that off {b.kind.key} first",
            )
            for b in models.KindBehaviour.objects.filter(
                Q(target=kind) | Q(promoter=kind) | Q(needs__contains=[kind.pk])
            )
            .exclude(kind=kind)
            .select_related("kind")
        ),
        *(
            Blocker(
                kind=KIND,
                pk=kind.pk,
                reason=f"The atlas '{a.name}' is of it (its species): delete or change that first",
            )
            for a in atlas_models.Atlas.objects.filter(species=kind)
        ),
        *_foreign(info, [kind, *models.Entity.objects.filter(pk__in=ids)]),
    ]
    return Flight(
        target=(KIND, kind.pk),
        casualties=things,
        counts=[(label, n) for label, n in counts if n],
        blockers=blockers,
        truncated=truncated,
    )


def _refuse(flight: Flight, name: str, cascade: bool) -> None:
    if flight.blockers:
        reasons = "; ".join(dict.fromkeys(b.reason for b in flight.blockers[:5]))
        raise PermissionError(f"'{name}' cannot be deleted: {reasons}")
    if flight.truncated:
        raise ValueError(
            f"'{name}' takes more than {MAX_TAKEN} things along: delete its parts first"
        )
    if flight.needs_cascade and not cascade:
        noun = "parts" if flight.target[0] == ENTITY else "things of it"
        held = [f"{len(flight.casualties)} {noun}"] if flight.casualties else []
        held += [
            f"{n} {label}s" for label, n in flight.counts if label in NEEDS_CASCADE
        ]
        raise ValueError(
            f"'{name}' still has {', '.join(held)}: pass `cascade: true` to trash them with it"
        )


def _reached(entity_ids: list[int], kind_ids: list[int]) -> set[int]:
    """The datasets whose inferred labels read these things or kinds."""
    return {
        *inferred_labels.about(entity_ids),
        *inferred_labels.of_kinds(kind_ids),
    }


def _trash(root: models.Entity | models.EntityKind, flight: Flight) -> Trash:
    ids = [c.pk for c in flight.casualties]
    if isinstance(root, models.Entity):
        ids.append(root.pk)
        kinds = []
    else:
        kinds = [root.pk]
    with inferred_labels.batched(), transaction.atomic():
        # Read before: once trashed, what reached them is hidden.
        reached = _reached(ids, kinds)
        made = koherent_trash.trash(root)
        inferred_labels.touch(reached)
    return made


def trash_entity(info: Info, entity: models.Entity, *, cascade: bool) -> Trash:
    """Trash ``entity`` with everything it takes along; refused as :func:`of_entity` says."""
    flight = of_entity(info, entity)
    _refuse(flight, entity.name, cascade)
    return _trash(entity, flight)


def trash_kind(info: Info, kind: models.EntityKind, *, cascade: bool) -> Trash:
    """Trash ``kind`` with its things, their parts and what labels it; refused as :func:`of_kind` says."""
    flight = of_kind(info, kind)
    _refuse(flight, kind.key, cascade)
    return _trash(kind, flight)


def restore(trash: Trash) -> None:
    """Bring a trashing back, and the inferred labels that read what it held."""
    ids = list(
        models.Entity.all_objects.filter(trash=trash).values_list("pk", flat=True)
    )
    kinds = list(
        models.EntityKind.all_objects.filter(trash=trash).values_list("pk", flat=True)
    )
    with inferred_labels.batched(), transaction.atomic():
        koherent_trash.restore(trash)
        inferred_labels.touch(_reached(ids, kinds))
