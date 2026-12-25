"""Factories for the delete and pin mutations that every entity repeats.

Only the resolver bodies are generated — each entity keeps its own GraphQL
input type (so the schema is unchanged) and its hand-written create/ensure
mutations with explicit field mapping.

Deletion is guarded: a caller may only delete a row they own (its ``creator``
or its ``created_through_by`` assigner) unless they hold the ``admin`` role in
the organization. Ownership is expressed per model by an explicit ``owner``
callable that returns the user ids allowed to delete the item; passing
``owner=None`` keeps the historical org-scope-only behaviour (used for shared
catalog resources like instruments that have no per-user owner).

The app is held apart from the user: it deletes only what it made itself unless it holds
``mikro_delete_other`` (:func:`foreign_rows`), whoever the user is.
"""

import json
from collections.abc import Callable, Iterable
from typing import TypeAlias

import strawberry
from arkitekt_datalayer import storage
from authentikate.catch_alls import catch_alls
from authentikate.settings import get_settings
from django.db import transaction
from django.db.models import Model
from kante.types import Info

from core import enums, scoping
from core.logic import compositions as compositions_logic
from core.logic import deletion as deletion_logic
from mikro_server.contract import ADMIN, DELETE_OTHER, JUDGE

#: Who may delete a row: the user ids an owner function returns for it.
Owner: TypeAlias = Callable[[Model], Iterable[int | None]]


def parse_json_object(value: str | None, field: str) -> dict:
    """Parse a JSON-object string a client sent, and say so when it is not what it claims to be.

    The columns are JSONFields, so the string must be a JSON *object*. It is an easy
    field to get wrong -- OME metadata is classically XML, and an empty upload is a string of
    whitespace -- and a bare `json.loads` reports every one of those the same way:
    "Expecting value: line 1 column 1 (char 0)", with no hint that it was talking about this
    field rather than, say, the zarr metadata read a few lines earlier.
    """
    if value is None or value.strip() == "":
        return {}

    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        head = value.strip()[:80]
        hint = (
            " It looks like XML; OME-XML must be converted to JSON before it is sent."
            if head.startswith("<")
            else ""
        )
        raise ValueError(
            f"{field} is not valid JSON ({exc}).{hint} It starts: {head!r}"
        ) from exc

    if not isinstance(parsed, dict):
        raise ValueError(
            f"{field} must be a JSON object, not a {type(parsed).__name__}."
        )

    return parsed


def user_is_org_admin(info: Info) -> bool:
    """True if the request user holds mikro's admin role in the active organization."""
    membership = info.context.request.membership
    return ADMIN in (getattr(membership, "roles", None) or [])


def assert_can_delete(
    info: Info, item: Model, owner: Owner, *, action: str = "delete"
) -> None:
    """Raise unless the request user may delete ``item`` -- or do ``action`` to it.

    Allowed if the user is an org admin, or their id is among the owner ids
    ``owner(item)`` returns (the item's creator and/or assigner, possibly
    resolved through a parent row). An edit that rewrites what other people's
    rows rest on (an edge's map) is held to the same owners as its delete.
    """
    if user_is_org_admin(info):
        return
    user_id = info.context.request.user.id
    allowed = {owner_id for owner_id in owner(item) if owner_id is not None}
    if user_id not in allowed:
        raise PermissionError(f"Only the creator or assignee can {action} this")


def holds_scope(info: Info, scope: str) -> bool:
    """Whether the request's app holds ``scope``, judged as ``AuthExtension`` judges it."""
    if not get_settings().enforce_scopes:
        return True
    held = info.context.request.get_extension("token").scopes
    catch_all = catch_alls().scope
    return scope in held or (catch_all is not None and catch_all in held)


def client_app(info: Info) -> str | None:
    """The identifier of the app the request comes from, if its token names one."""
    return info.context.request.get_extension("token").client_app


def apps_of(rows: Iterable[Model]) -> dict[tuple[type[Model], object], str | None]:
    """The app each row was made with, keyed ``(type, pk)``; None when its client names none or it records no client."""
    rows = list(rows)
    wanted: dict[type[Model], set[object]] = {}
    for row in rows:
        if hasattr(row, "creator_client_id"):
            wanted.setdefault(type(row), set()).add(row.pk)
    made: dict[tuple[type[Model], object], str | None] = {}
    for model, pks in wanted.items():
        made.update(
            ((model, pk), app)
            for pk, app in model.objects.filter(pk__in=pks).values_list(
                "pk", "creator_client__release__app__identifier"
            )
        )
    return {(type(row), row.pk): made.get((type(row), row.pk)) for row in rows}


def foreign_rows(info: Info, rows: Iterable[Model]) -> list[tuple[Model, str | None]]:
    """The rows the request's app may not delete, each with the app it was made with.

    Without ``mikro_delete_other`` an app deletes only what it made itself: a row made with
    another app, or whose making no record names, is foreign. Empty when it holds the scope.
    """
    rows = list(rows)
    if not rows or holds_scope(info, DELETE_OTHER):
        return []
    app = client_app(info)
    made = apps_of(rows)
    return [
        (row, made[(type(row), row.pk)])
        for row in rows
        if app is None or made[(type(row), row.pk)] != app
    ]


def assert_app_may_judge(info: Info, origin: str) -> None:
    """Raise unless the request's app may store a JUDGED write: it needs ``mikro_judge``.

    Without it a pipeline could label its own output a person's judgement.
    """
    if origin == enums.OriginChoices.JUDGED.value and not holds_scope(info, JUDGE):
        app = client_app(info)
        by = f"The app '{app}'" if app else "This app"
        raise PermissionError(
            f"{by} may not store a person's judgement (`judgedFrom`): that needs the `{JUDGE}` scope"
        )


def app_refusal(row: Model, made: str | None) -> str:
    by = f"with the app '{made}'" if made else "with no app on record"
    return f"{type(row).__name__} {row.pk} was made {by}: deleting it needs the `{DELETE_OTHER}` scope"


def assert_app_may_delete(info: Info, *rows: Model) -> None:
    """Raise unless the request's app may delete every one of ``rows`` (see :func:`foreign_rows`).

    The scope limits the app, not the user: an org admin's app is held to it too.
    """
    for row, made in foreign_rows(info, rows):
        raise PermissionError(app_refusal(row, made))


def self_owner(item: Model) -> tuple[int | None, int | None]:
    """Owner ids for a model carrying its own creator (and assigner, where it records one)."""
    return (item.creator_id, getattr(item, "created_through_by_id", None))


def creator_owner(item: Model) -> tuple[int | None]:
    """Owner ids for a model that has a creator but no task assigner.

    The coordinate graph is the case: a ``ProvenanceField`` records who changed a
    system or an edge, but neither model carries the ``created_through_by`` column
    ``self_owner`` reads -- so passing them to ``self_owner`` raises AttributeError
    for exactly the callers the guard exists to check, and passes silently for the
    org admins it waves through.
    """
    return (item.creator_id,)


def make_delete(
    model: type[Model],
    input_type: type,
    owner: Owner | None = None,
    delete: Callable[[Model], None] | None = None,
    lineage_kind: str | None = None,
) -> Callable[..., strawberry.ID]:
    """Build a delete resolver: fetch org-scoped by id, guard ownership, delete.

    ``owner`` is an explicit callable returning the user ids allowed to delete
    the fetched item; when ``None`` the delete is only org-scoped (shared
    resources with no per-user owner). ``delete`` is how the row goes -- ``item.delete()``
    unless the model takes something private with it, as a crop takes its own space.

    A row that must not be deleted *at all*, whoever asks -- the PROTECT half, where
    ``owner`` is the permission half -- is refused by the guards registered for its model
    (:func:`core.logic.compositions.register_delete_guard`). They run after the ownership
    check, so a caller who may not delete the row hears that first rather than learning
    what else references it.

    ``lineage_kind`` names the row's node kind in the ``lineage`` walk, for every model something
    can be made from: such a delete follows lineage (:mod:`core.logic.deletion`) -- refused while
    anything made from the row stands, unless the input's ``cascade`` asks to take it along.
    """

    def resolve(info: Info, input: input_type) -> strawberry.ID:
        parsed = input.to_pydantic()
        item = scoping.get_for_org(model, info, id=parsed.id)
        assert_app_may_delete(info, item)
        if owner is not None:
            assert_can_delete(info, item, owner)
        compositions_logic.assert_deletable(item)
        if lineage_kind is not None:
            deletion_logic.delete_with_lineage(
                info,
                item,
                lineage_kind,
                cascade=parsed.cascade,
                owner=owner,
                delete=delete,
            )
            return parsed.id
        with transaction.atomic():
            # Collected *before* the delete, because the cascade has to still be walkable, and
            # flagged after it, so a delete that raises flags nothing. The bytes themselves are
            # not touched here: no request does S3 work, and a store outliving its data by a
            # few minutes is right when the alternative is destroying bytes inside a
            # transaction that might roll back. `purge_orphaned_stores` collects them.
            orphaned = storage.stores_orphaned_by(item)
            if delete is None:
                item.delete()
            else:
                delete(item)
            storage.flag_orphaned(orphaned)
        return parsed.id

    resolve.__name__ = f"delete_{model.__name__.lower()}"
    return resolve


def make_pin(
    model: type[Model], input_type: type, return_type: type
) -> Callable[..., Model]:
    """Build a pin resolver toggling the request user on the pinned_by M2M."""

    def resolve(info: Info, input: input_type) -> return_type:
        parsed = input.to_pydantic()
        item = scoping.get_for_org(model, info, id=parsed.id)
        if parsed.pin:
            item.pinned_by.add(info.context.request.user)
        else:
            item.pinned_by.remove(info.context.request.user)
        return item

    resolve.__name__ = f"pin_{model.__name__.lower()}"
    return resolve
