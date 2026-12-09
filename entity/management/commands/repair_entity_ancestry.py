"""Make `EntityAncestry` what `part_of` says: add the rows a build without the table left out
(an entity made by the previous release after a rollback), drop any that disagree.

Only the database; safe beside a serving release and to run again -- the second run changes nothing.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from entity import ancestry


class Command(BaseCommand):
    help = "Rebuild the entity ancestry table from part_of: add missing rows, remove wrong ones."

    def handle(self, *args: object, **options: object) -> None:
        with transaction.atomic():
            added, removed = ancestry.rebuild()
        self.stdout.write(
            self.style.SUCCESS(
                f"Entity ancestry: {added} row(s) added, {removed} removed."
            )
        )
