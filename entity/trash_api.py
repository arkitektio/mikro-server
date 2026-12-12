"""Deleting things and kinds as GraphQL: their preflights, and the trash they go into."""

import strawberry
from arkitekt_service.collaborations.guests import guest_of
from django.db.models import QuerySet
from kante.types import Info
from koherent import trash as koherent_trash
from koherent.models import Trash

from core.logic.deletion import Casualty
from core.scoping import get_for_org
from core.types.deletion import (
    CascadeCount,
    DeleteBlocker,
    DeleteCasualty,
    DeletePreflight,
)
from core.types.lineage import LineageNodeKind
from entity import deletion, models


def _key(kind: str, pk: object) -> strawberry.ID:
    return strawberry.ID(f"{kind}:{pk}")


def _casualty(c: Casualty) -> DeleteCasualty:
    return DeleteCasualty(
        key=_key(c.kind, c.pk),
        kind=LineageNodeKind(c.kind),
        id=strawberry.ID(str(c.pk)),
        name=c.name,
        depth=c.depth,
        parent=_key(*c.parent),
    )


def _as_type(flight: deletion.Flight) -> DeletePreflight:
    return DeletePreflight(
        target=_key(*flight.target),
        casualties=[_casualty(c) for c in flight.casualties],
        blockers=[
            DeleteBlocker(
                key=_key(b.kind, b.pk),
                kind=LineageNodeKind(b.kind),
                id=strawberry.ID(str(b.pk)),
                reason=b.reason,
            )
            for b in flight.blockers
        ],
        cascade_counts=[CascadeCount(label=l, count=n) for l, n in flight.counts],
        truncated=flight.truncated,
        needs_cascade=flight.needs_cascade,
        deletable=not flight.blockers and not flight.truncated,
    )


def preflight_delete_entity(info: Info, id: strawberry.ID) -> DeletePreflight:
    """What deleting a thing would take along: its parts and what points at them."""
    return _as_type(deletion.of_entity(info, get_for_org(models.Entity, info, pk=id)))


def preflight_delete_entity_kind(info: Info, id: strawberry.ID) -> DeletePreflight:
    """What deleting a kind would take along: its things, their parts, what labels it."""
    return _as_type(deletion.of_kind(info, get_for_org(models.EntityKind, info, pk=id)))


def _trashes(info: Info) -> QuerySet[Trash]:
    if guest_of(info) is not None:  # members only
        return Trash.objects.none()
    return Trash.objects.filter(
        organization=info.context.request.organization,
        root_type__app_label__in=["entity", "arkitekt_comments"],
    )


def _trash_of(info: Info, id: strawberry.ID) -> Trash:
    try:
        return _trashes(info).get(pk=id)
    except (Trash.DoesNotExist, ValueError):
        raise ValueError(f"No trash {id} here") from None


def trashes(info: Info) -> list[Trash]:
    """What the organization trashed, newest first."""
    return list(_trashes(info).order_by("-created_at"))


def restore_trash(info: Info, id: strawberry.ID) -> strawberry.ID:
    """Bring back everything one trashing took."""
    try:
        deletion.restore(_trash_of(info, id))
    except (koherent_trash.TrashConflict, koherent_trash.TrashOrphan) as error:
        raise ValueError(str(error)) from error
    return id


def purge_trash(info: Info, id: strawberry.ID) -> strawberry.ID:
    """Delete a trashing for good."""
    koherent_trash.purge(_trash_of(info, id))
    return id
