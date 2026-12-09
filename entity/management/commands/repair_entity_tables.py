"""Make the entity app's derived tables what their sources say: what a build without them (a
rollback) left out.

- `EntityAncestry` from `part_of`: missing rows added, wrong ones removed.
- `Participant.direction` from the version each event followed, where it is missing.

Only the database; safe beside a serving release and to run again -- the second run changes nothing.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from entity import ancestry, logic


class Command(BaseCommand):
    help = "Rebuild the entity ancestry from part_of and give participants their role's direction."

    def handle(self, *args: object, **options: object) -> None:
        with transaction.atomic():
            added, removed = ancestry.rebuild()
            directed = logic.fill_directions()
        self.stdout.write(
            self.style.SUCCESS(
                f"Entity ancestry: {added} row(s) added, {removed} removed. "
                f"Participant directions: {directed} filled."
            )
        )
