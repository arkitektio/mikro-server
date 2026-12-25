"""Copy what files said of themselves from the datasets made of them to the files.

Until ``setFileMetadata`` a converter kept a file's header at an anchor of each dataset it
made (``omeMetadata``, ``acquisitionMetadata``). This writes those headers to the files the
datasets name as their source. Nothing is taken from the datasets, and a part of a file that
has metadata already keeps it, so it may run twice.

    python manage.py metadata_to_files          # says what it would write
    python manage.py metadata_to_files --write
"""

from argparse import ArgumentParser
from collections.abc import Iterator

from django.core.management.base import BaseCommand
from django.db import transaction

from core import enums, models


def _documents() -> Iterator[tuple[models.CoordinateAnchor, str | None, dict]]:
    """Every header kept at a dataset's anchor, with its format; the source's own over the OME one."""
    for row in models.AcquisitionMetadata.objects.select_related("anchor__dataset"):
        yield row.anchor, row.format, row.metadata
    for row in models.OmeMetadata.objects.select_related("anchor__dataset"):
        # `format` is what several converters wrote into the document itself.
        said = row.metadata.get("format") if isinstance(row.metadata, dict) else None
        yield row.anchor, said if isinstance(said, str) else "ome", row.metadata


class Command(BaseCommand):
    """Copy headers kept at datasets' anchors to the files the datasets were made of."""

    help = "Copy file headers kept at datasets' anchors to their source files"

    def add_arguments(self, parser: ArgumentParser) -> None:
        """`--write`, without which nothing is."""
        parser.add_argument("--write", action="store_true")

    def handle(self, *args: object, **options: object) -> None:
        """Work out one header per part of a file, the newest dataset's, and write the missing ones."""
        found: dict[tuple[int, str], models.FileMetadata] = {}
        homeless = 0
        for anchor, format, metadata in _documents():
            dataset = anchor.dataset
            # Two sources, and the header does not say which of them it is of.
            links = (
                list(
                    dataset.file_links.filter(
                        direction=enums.FileLinkDirectionChoices.SOURCE.value
                    )[:2]
                )
                if dataset is not None
                else []
            )
            if dataset is None or len(links) != 1 or not metadata:
                homeless += 1
                continue
            key = (links[0].file_id, links[0].series_identifier)
            if key in found and found[key].read_at >= dataset.created_at:
                continue
            found[key] = models.FileMetadata(
                file_id=key[0],
                series_identifier=key[1],
                format=format,
                metadata=metadata,
                read_at=dataset.created_at,
                organization_id=dataset.organization_id,
                creator_id=dataset.creator_id,
                creator_client_id=dataset.creator_client_id,
                created_through_id=dataset.created_through_id,
                created_through_by_id=dataset.created_through_by_id,
            )
        kept = set(
            models.FileMetadata.objects.values_list("file_id", "series_identifier")
        )
        rows = [row for key, row in found.items() if key not in kept]
        if options["write"]:
            with transaction.atomic():
                models.FileMetadata.objects.bulk_create(rows, ignore_conflicts=True)
        self.stdout.write(
            f"{'Wrote' if options['write'] else 'Would write'} {len(rows)} headers to {len({row.file_id for row in rows})} files; "
            f"{len(found) - len(rows)} were there already, {homeless} have no one source file"
        )
