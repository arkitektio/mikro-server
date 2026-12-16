"""Who made a row: the user, the client (an app's login), the task and its assigner.

Columns on the row itself, not read off its history, so a filter or a delete check is one join
and history pruning loses nothing. Stamped before the first save from the request's context
(:func:`stamp`); a value the call site passed wins. ``bulk_create`` skips ``pre_save``: call
:func:`stamp` on each instance first.
"""

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from authentikate.models import Client
from authentikate.protocols import UserModel
from authentikate.vars import get_client, get_user
from django.conf import settings
from django.db import models
from django.db.models.signals import pre_save
from django.dispatch import receiver

if TYPE_CHECKING:
    from koherent.models import Task


class MadeWith(models.Model):
    """The client a row was made through: its app, release and device."""

    creator_client = models.ForeignKey(
        Client,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The client (one login of an app) this was made through: its app, release and device",
    )
    creator_client_id: int | None

    class Meta:
        abstract = True


class Assigned(models.Model):
    """The task a row was made through, and who assigned it."""

    created_through = models.ForeignKey(
        "koherent.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_%(class)ss",
        help_text="The task this was made through, if any",
    )
    created_through_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_%(class)ss",
        help_text="The assigner of that task: who asked for it",
    )

    class Meta:
        abstract = True


class Made(MadeWith, Assigned):
    """All four: user, client, task and assigner."""

    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The user who made this",
    )

    class Meta(MadeWith.Meta, Assigned.Meta):
        abstract = True


class Keyed(models.Model):
    """A container a derivation made, named by what its app called the output."""

    key = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        db_index=True,
        help_text="What the app that made it calls this output (`mask`); null on a root",
    )

    class Meta:
        abstract = True


@runtime_checkable
class _Authored(Protocol):
    """A row with its own ``creator``, declared by ``Made`` or by the model itself."""

    creator_id: int | None
    creator: UserModel | None


@runtime_checkable
class _Tasked(Protocol):
    """A row with its own task columns, declared by ``Assigned`` or by the model itself."""

    created_through_id: int | None
    created_through: "Task | None"
    created_through_by_id: int | None


def stamp(instance: MadeWith) -> None:
    """Fill what ``instance`` does not say about its making from the request's context."""
    from koherent.utils import get_or_create_task

    if instance.creator_client_id is None:
        instance.creator_client = get_client()
    if isinstance(instance, _Authored) and instance.creator_id is None:
        instance.creator = get_user()
    if (
        isinstance(instance, _Tasked)
        and instance.created_through_id is None
        and instance.created_through_by_id is None
    ):
        task = get_or_create_task()
        if task is not None:
            instance.created_through = task
            instance.created_through_by_id = task.assigner_id  # pyright: ignore[reportAttributeAccessIssue]


@receiver(pre_save, dispatch_uid="core.made.stamp")
def _stamp_on_create(
    sender: type[models.Model], instance: models.Model, raw: bool = False, **_: object
) -> None:
    if not raw and instance._state.adding and isinstance(instance, MadeWith):
        stamp(instance)


__all__ = ["Assigned", "Keyed", "Made", "MadeWith", "stamp"]
