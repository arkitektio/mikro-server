"""Archiving a project: read-only and out of lists until it is explicitly unarchived.

Curators and admins may archive any project; its owner may too unless ``OWNERS_CAN_ARCHIVE``
is off. Both are recorded: koherent keeps the archive, stamped with who unarchived it.
"""

from typing import cast

import strawberry
from django.conf import settings
from kante.types import Info
from koherent import archive as koherent_archive
from koherent.models import Archive

from core.scoping import get_for_org
from entity import blinding, models, types
from mikro_server.contract import ADMIN, CURATOR


def assert_may_archive(info: Info, project: models.Project) -> None:
    """Raise unless the caller may archive or unarchive ``project``."""
    roles = getattr(info.context.request.membership, "roles", None) or []
    if ADMIN in roles or CURATOR in roles:
        return
    if getattr(settings, "OWNERS_CAN_ARCHIVE", True) and blinding.is_owner(
        info, project
    ):
        return
    raise PermissionError(
        "Only a curator or an admin can archive this project"
        + (", or its owner" if getattr(settings, "OWNERS_CAN_ARCHIVE", True) else "")
    )


@strawberry.input(
    description="Archive a project: read-only and out of lists until unarchived"
)
class ArchiveProjectInput:
    id: strawberry.ID
    reason: str | None = strawberry.field(
        default=None, description="Why: the work ended, the project moved, ..."
    )


def archive_project(info: Info, input: ArchiveProjectInput) -> types.Project:
    project = get_for_org(models.Project, info, pk=input.id)
    assert_may_archive(info, project)
    koherent_archive.archive(project, reason=input.reason or "")
    return cast(types.Project, project)


@strawberry.input(description="Unarchive a project: writable and listed again")
class UnarchiveProjectInput:
    id: strawberry.ID


def unarchive_project(info: Info, input: UnarchiveProjectInput) -> types.Project:
    project = get_for_org(models.Project, info, pk=input.id)
    assert_may_archive(info, project)
    if project.archive_id is None:  # pyright: ignore[reportAttributeAccessIssue]
        raise ValueError(f"Project {project.pk} is not archived")
    koherent_archive.unarchive(Archive.objects.get(pk=project.archive_id))  # pyright: ignore[reportAttributeAccessIssue]
    project.refresh_from_db()
    return cast(types.Project, project)
