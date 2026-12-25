"""What a file says of itself, written beside its bytes."""

from django.db import transaction
from django.utils import timezone

from core import models
from core.creation import CreationContext
from core.made import stamp


def write_file_metadata(
    *,
    file: models.File,
    series_identifier: str,
    format: str | None,
    metadata: dict,
    ctx: CreationContext,
) -> models.FileMetadata:
    """Write what one part of a file says, over what an earlier reading of it said.

    Anyone of the organization may: whoever converts a file reads the same bytes its
    uploader did, so a second reading corrects the first and takes nothing from it.
    """
    with transaction.atomic():
        # The file's row, so that two readings of a new part make one.
        models.File.objects.select_for_update(of=("self",)).get(pk=file.pk)
        row = models.FileMetadata.objects.filter(
            file=file, series_identifier=series_identifier
        ).first() or models.FileMetadata(file=file, series_identifier=series_identifier)
        row.format = format
        row.metadata = metadata
        row.read_at = timezone.now()
        row.organization = ctx.organization
        row.creator = ctx.user
        row.creator_client = None
        row.created_through = None
        row.created_through_by = None
        stamp(row)
        row.save()
    return row
