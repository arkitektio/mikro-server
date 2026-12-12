"""Relations between entities: curated types, taken up by kinds as RELATES behaviours.

A relation type (Synapses onto, Littermate of) is curated: a label, an inverse label (unset,
it reads the same both ways) and the kinds it may point to. A kind takes it up as a RELATES
behaviour: with a target kind, the same for every one of its entities; without one, each of
its entities relates to entities of its own, stored here as relations.

A relation is shown while its source's kind relates that way. Taken away, the behaviour
archives its relations: hidden, kept, shown again when the kind takes it up again. An admin
deletes them for good.
"""

from collections.abc import Sequence

from django.db.models import Count, Exists, OuterRef, QuerySet
from kante.types import Info

from core.scoping import get_for_org
from entity import features, models

RELATES = "RELATES"


def _each(kind_ref: object, type_ref: object) -> Exists:
    return Exists(
        models.KindBehaviour.objects.filter(
            kind_id=kind_ref, relation_id=type_ref, type=RELATES, target__isnull=True
        )
    )


def shown_relations(queryset: QuerySet | None = None) -> QuerySet:
    """Relations whose source's kind relates that way, each its own: the ones not archived."""
    queryset = models.Relation.objects.all() if queryset is None else queryset
    return queryset.filter(_each(OuterRef("source__kind_id"), OuterRef("type_id")))


def _targets(type_: models.RelationType) -> set[int]:
    return set(type_.targets.values_list("pk", flat=True))  # pyright: ignore[reportAttributeAccessIssue]


def check_target_kind(type_: models.RelationType, kind: models.EntityKind) -> None:
    """Refused when the type points to other kinds."""
    allowed = _targets(type_)
    if allowed and kind.pk not in allowed:
        names = ", ".join(
            sorted(
                models.EntityKind.objects.filter(pk__in=allowed).values_list(
                    "label", flat=True
                )
            )
        )
        raise ValueError(f"{type_.label} points to {names}, not {kind.label}")


# --- types ----------------------------------------------------------------------------------


def _labelled(label: str, what: str) -> str:
    label = (label or "").strip()
    if not label:
        raise ValueError(
            f"A relation type needs its {what}: how one reads it, like `Synapses onto`"
        )
    return label


def create_type(
    info: Info,
    *,
    label: str,
    inverse_label: str | None,
    description: str | None,
    targets: Sequence[str],
) -> models.RelationType:
    organization = info.context.request.organization
    label = _labelled(label, "label")
    if models.RelationType.objects.filter(
        organization=organization, label__iexact=label
    ).exists():
        raise ValueError(f"There is a relation type `{label}`; use that one")
    type_ = models.RelationType.objects.create(
        organization=organization,
        label=label,
        inverse_label=(inverse_label or "").strip() or None,
        description=(description or "").strip() or None,
    )
    type_.targets.set([get_for_org(models.EntityKind, info, pk=t) for t in targets])  # pyright: ignore[reportAttributeAccessIssue]
    return type_


def update_type(
    info: Info,
    type_: models.RelationType,
    *,
    label: str | None = None,
    inverse_label: str | None = None,
    description: str | None = None,
    targets: Sequence[str] | None = None,
    clear_inverse: bool = False,
) -> models.RelationType:
    if label is not None:
        label = _labelled(label, "label")
        clash = models.RelationType.objects.filter(
            organization=type_.organization, label__iexact=label
        ).exclude(pk=type_.pk)
        if clash.exists():
            raise ValueError(f"There is another relation type `{label}`")
        type_.label = label
    if inverse_label is not None or clear_inverse:
        type_.inverse_label = (inverse_label or "").strip() or None
    if description is not None:
        type_.description = description.strip() or None
    type_.save()
    if targets is not None:
        kinds = [get_for_org(models.EntityKind, info, pk=t) for t in targets]
        if kinds:
            # Relations already made keep fitting: narrowing must not strand them.
            stranded = models.Relation.objects.filter(type=type_).exclude(
                target__kind__in=kinds
            )
            kept = models.KindBehaviour.objects.filter(
                relation=type_, target__isnull=False
            ).exclude(target__in=kinds)
            if stranded.exists() or kept.exists():
                raise ValueError(
                    f"Relations of `{type_.label}` already point to other kinds; it keeps pointing to them"
                )
        type_.targets.set(kinds)  # pyright: ignore[reportAttributeAccessIssue]
    return type_


def delete_type(type_: models.RelationType) -> None:
    if type_.behaviours.exists() or type_.relations.exists():  # pyright: ignore[reportAttributeAccessIssue]
        raise ValueError(
            f"Kinds or relations still use `{type_.label}`; take those away first"
        )
    if models.Relation.all_objects.filter(type=type_).exists():
        raise ValueError(
            f"Relations of `{type_.label}` are in the trash: purge or restore them first"
        )
    type_.delete()


# --- relations ------------------------------------------------------------------------------


def _feature(entity: models.Entity, key: str | None) -> str | None:
    if not key or key == features.GENERAL:
        return None
    features.feature_of(entity.kind, key)
    return key


def create(
    info: Info,
    *,
    type_id: str,
    source_id: str,
    target_id: str,
    source_feature: str | None = None,
    target_feature: str | None = None,
    event_id: str | None = None,
) -> models.Relation:
    type_ = get_for_org(models.RelationType, info, pk=type_id)
    source = get_for_org(models.Entity, info, pk=source_id)
    target = get_for_org(models.Entity, info, pk=target_id)
    if source.pk == target.pk:
        raise ValueError(f"{source.name} cannot relate to itself")
    if not models.KindBehaviour.objects.filter(
        kind_id=source.kind_id,
        relation=type_,
        type=RELATES,
        target__isnull=True,  # pyright: ignore[reportAttributeAccessIssue]
    ).exists():
        raise ValueError(
            f"{source.kind.label} does not relate by `{type_.label}`, each its own; add that behaviour to the kind first"
        )
    check_target_kind(type_, target.kind)
    event = get_for_org(models.Event, info, pk=event_id) if event_id else None
    found = dict(
        type=type_,
        source_feature=_feature(source, source_feature),
        target_feature=_feature(target, target_feature),
    )
    pairs = [(source, target)]
    if type_.inverse_label is None:
        # The same both ways: the pair either way round is the one relation.
        pairs.append((target, source))
    for a, b in pairs:
        if models.Relation.objects.filter(source=a, target=b, **found).exists():
            raise ValueError(
                f"{source.name} already {type_.label.lower()} {target.name}"
            )
    return models.Relation.objects.create(
        organization=info.context.request.organization,
        source=source,
        target=target,
        event=event,
        **found,
    )


def archived(kind: models.EntityKind) -> list[tuple[models.RelationType, int]]:
    """The relation types its entities have relations of, which it no longer relates by: with how many."""
    rows = (
        models.Relation.objects.filter(source__kind=kind)
        .exclude(_each(kind.pk, OuterRef("type_id")))
        .values("type_id")
        .annotate(n=Count("pk"))
    )
    counts = {r["type_id"]: r["n"] for r in rows}
    types = models.RelationType.objects.filter(pk__in=counts).order_by("label")
    return [(t, counts[t.pk]) for t in types]


def delete_archived(kind: models.EntityKind, type_: models.RelationType) -> int:
    """Delete the relations of a type its entities keep from when it related that way (admins)."""
    if models.KindBehaviour.objects.filter(
        kind=kind, relation=type_, type=RELATES, target__isnull=True
    ).exists():
        raise ValueError(
            f"{kind.label} still relates by `{type_.label}`; take that behaviour away first"
        )
    deleted, _ = models.Relation.objects.filter(source__kind=kind, type=type_).delete()
    return deleted
