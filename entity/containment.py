"""What a kind's things may hold: ``EntityKind.contains``, a curator's suggestion or rule.

The closure walks through the kinds it lists (Mouse → Hippocampus → Neuron), so a kind offers
the features of everything that may be inside it. A RULE makes the closure exhaustive: a thing
structure whose kind is not in it is refused as a part of anything below a ruling kind's thing;
specimens (a slice of the mouse) are not ruled. Things already in place are never re-checked.
"""

from collections.abc import Iterable

from django.utils import timezone

from entity import ancestry, enums, models

RULE = enums.RuleModeChoices.RULE.value


def closure(kind_ids: Iterable[int]) -> set[int]:
    """The kinds that may be inside things of ``kind_ids``, transitively (cycles end)."""
    seen: set[int] = set()
    frontier = set(kind_ids)
    while frontier:
        found = set(
            models.EntityKind.contains.through.objects.filter(
                from_entitykind_id__in=frontier
            ).values_list("to_entitykind_id", flat=True)
        )
        frontier = found - seen
        seen |= found
    return seen


def check(kind: models.EntityKind, parent: models.Entity) -> None:
    """Refuse structure ``kind`` inside ``parent`` when a ruling kind above it (``parent``'s included) does not hold it."""
    if kind.category != enums.KindCategoryChoices.STRUCTURE:
        return
    above = (
        models.Entity.objects.filter(
            pk__in=ancestry.ancestors([parent.pk], itself=True),
            kind__contains_mode=RULE,
        )
        .select_related("kind")
        .order_by("pk")
    )
    for ruling in above:
        if kind.pk not in closure([ruling.kind_id]):
            raise ValueError(
                f"{ruling.kind.label} rules what its things hold, and {kind.label} is not among it: '{ruling.name}' cannot hold one (a curator adds it to {ruling.kind.key}'s contains)"
            )


def offered(kind_ids: Iterable[int], ruling: Iterable[int]) -> set[int]:
    """What may be inside things of ``kind_ids``, held to every ``ruling`` kind's closure."""
    found = closure(kind_ids)
    for kind_id in ruling:
        found &= closure([kind_id])
    return found


def declare(
    kind: models.EntityKind, contains: list[models.EntityKind], mode: str
) -> None:
    """Set what ``kind``'s things may hold, and whether that is a suggestion or a rule."""
    if kind.category == enums.KindCategoryChoices.REAGENT:
        raise ValueError(f"{kind.key} is a reagent: reagents hold no structures")
    strays = [
        k.key for k in contains if k.category != enums.KindCategoryChoices.STRUCTURE
    ]
    if strays:
        raise ValueError(
            f"What a thing holds is structures; {', '.join(strays)} are not"
        )
    if mode == RULE and not contains:
        raise ValueError(f"A rule needs kinds: say what {kind.key}'s things may hold")
    kind.contains.set(contains)
    kind.contains_mode = mode
    kind.save(update_fields=["contains_mode"])


def add(kind: models.EntityKind, held: models.EntityKind) -> None:
    """Add one kind to what ``kind``'s things may hold; again is no change. Its mode stays."""
    if kind.category == enums.KindCategoryChoices.REAGENT:
        raise ValueError(f"{kind.key} is a reagent: reagents hold no structures")
    if held.category != enums.KindCategoryChoices.STRUCTURE:
        raise ValueError(f"What a thing holds is structures; {held.key} is not")
    kind.contains.add(held)


def remove(kind: models.EntityKind, held: models.EntityKind) -> None:
    """Take one kind out of what ``kind``'s things may hold; a rule keeps at least one."""
    if kind.contains_mode == RULE and set(
        kind.contains.values_list("pk", flat=True)
    ) == {held.pk}:
        raise ValueError(
            f"A rule needs kinds: {held.key} is the last {kind.key} holds (make it a suggestion first)"
        )
    kind.contains.remove(held)


OPEN = enums.ProposalStatusChoices.OPEN.value


def propose(
    kind: models.EntityKind,
    held: models.EntityKind,
    *,
    user: object,
    annotation: object | None = None,
    note: str | None = None,
) -> models.KindContainsProposal:
    """Say a kind's things hold ``held``, for a curator to decide; an open one already saying it is returned."""
    if kind.category == enums.KindCategoryChoices.REAGENT:
        raise ValueError(f"{kind.key} is a reagent: reagents hold no structures")
    if held.category != enums.KindCategoryChoices.STRUCTURE:
        raise ValueError(f"What a thing holds is structures; {held.key} is not")
    if kind.contains.filter(pk=held.pk).exists():
        raise ValueError(f"{kind.key} already holds {held.key}")
    found, _ = models.KindContainsProposal.objects.get_or_create(
        kind=kind,
        contains=held,
        status=OPEN,
        defaults={
            "organization_id": kind.organization_id,  # pyright: ignore[reportAttributeAccessIssue]
            "proposed_by": user,
            "annotation": annotation,
            "note": note,
        },
    )
    return found


def decide(
    proposal: models.KindContainsProposal, *, accept: bool, user: object
) -> models.KindContainsProposal:
    """Accept (the kind then holds it) or decline an open proposal."""
    if proposal.status != OPEN:
        raise ValueError(
            f"Proposal {proposal.pk} was already {proposal.status.lower()}"
        )
    if accept:
        add(proposal.kind, proposal.contains)
    proposal.status = (
        enums.ProposalStatusChoices.ACCEPTED
        if accept
        else enums.ProposalStatusChoices.DECLINED
    )
    proposal.decided_by = user  # pyright: ignore[reportAttributeAccessIssue]
    proposal.decided_at = timezone.now()
    proposal.save(update_fields=["status", "decided_by", "decided_at"])
    return proposal
