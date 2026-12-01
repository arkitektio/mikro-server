"""Who made a row: the user, the client (an app's login), the task and its assigner.

Columns on the row itself, not read off its history, so a filter or a delete check is one join
and history pruning loses nothing. Stamped before the first save from the request's context
(:func:`stamp`); a value the call site passed wins. ``bulk_create`` skips ``pre_save``: call
:func:`stamp` on each instance first.
"""

from authentikate.models import Client
from authentikate.vars import get_client, get_user
from django.conf import settings
from django.db import models
from django.db.models.signals import pre_save
from django.dispatch import receiver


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

    class Meta:
        abstract = True


def stamp(instance: models.Model) -> None:
    """Fill what ``instance`` does not say about its making from the request's context."""
    from koherent.utils import get_or_create_task

    if getattr(instance, "creator_client_id", False) is None:
        instance.creator_client = get_client()
    if getattr(instance, "creator_id", False) is None:
        instance.creator = get_user()
    if (
        getattr(instance, "created_through_id", False) is None
        and getattr(instance, "created_through_by_id", False) is None
    ):
        task = get_or_create_task()
        if task is not None:
            instance.created_through = task
            instance.created_through_by_id = task.assigner_id


@receiver(pre_save, dispatch_uid="core.made.stamp")
def _stamp_on_create(
    sender: type[models.Model], instance: models.Model, raw: bool = False, **_: object
) -> None:
    if not raw and instance._state.adding and isinstance(instance, MadeWith):
        stamp(instance)


__all__ = ["Assigned", "Made", "MadeWith", "stamp"]
