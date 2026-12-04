"""A folder's name is unique among its siblings, as in a file system.

Under a parent that is the ``only_one_folder_per_parent_and_name`` constraint. At the top level
it is unique per organization -- the space the top-level folder list shows -- by
``only_one_top_level_folder_per_organization_and_name``, which leaves default folders out:
every member has one, and all of them are called "Default".

The database holds the rule; this says it in a sentence first, so a client never reads an
IntegrityError, and maps the constraint back to the same sentence when a concurrent write
gets there between the check and the save.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from django.db import IntegrityError
from django.db.models import QuerySet
from kante.context import Organization

from core import models

FOLDER_NAME_CONSTRAINTS = (
    "only_one_folder_per_parent_and_name",
    "only_one_top_level_folder_per_organization_and_name",
)


def _where(parent: "models.Folder | None") -> str:
    return f"in '{parent.name}'" if parent else "at the top level"


def taken_message(name: str, parent: "models.Folder | None") -> str:
    return (
        f"A folder named '{name}' is already {_where(parent)}. "
        "Folder names are unique within their parent: choose another name."
    )


def siblings_named(
    organization: Organization,
    parent: "models.Folder | None",
    name: str,
) -> "QuerySet[models.Folder]":
    """The folders the rule compares a folder called ``name`` under ``parent`` with."""
    if parent is not None:
        return models.Folder.objects.filter(parent=parent, name=name)
    return models.Folder.objects.filter(
        organization=organization,
        parent__isnull=True,
        is_default=False,
        name=name,
    )


def assert_name_free(
    organization: Organization,
    parent: "models.Folder | None",
    name: str,
    *,
    folder: "models.Folder | None" = None,
) -> None:
    """Refuse ``name`` under ``parent`` when a sibling holds it.

    ``folder`` is the one being renamed or moved: it never collides with itself, and a
    default folder at the top level is outside the rule.
    """
    if folder is not None and folder.is_default and parent is None:
        return
    siblings = siblings_named(organization, parent, name)
    if folder is not None:
        siblings = siblings.exclude(pk=folder.pk)
    if siblings.exists():
        raise ValueError(taken_message(name, parent))


def assert_distinct_names(
    folders: Sequence["models.Folder"], parent: "models.Folder | None"
) -> None:
    """Refuse moving two folders of one name into the same place in one request."""
    seen: set[str] = set()
    for folder in folders:
        if folder.name in seen:
            raise ValueError(
                f"Two of the folders to move are named '{folder.name}', and names are unique "
                f"{_where(parent)}. Rename one first."
            )
        seen.add(folder.name)


def is_name_conflict(error: IntegrityError) -> bool:
    cause = error.__cause__
    diag = getattr(cause, "diag", None)
    return getattr(diag, "constraint_name", None) in FOLDER_NAME_CONSTRAINTS


@contextmanager
def refusing_taken_names(name: str, parent: "models.Folder | None") -> Iterator[None]:
    """Say a lost race on the name rule in the same sentence as the check before it."""
    try:
        yield
    except IntegrityError as error:
        if is_name_conflict(error):
            raise ValueError(taken_message(name, parent)) from error
        raise
