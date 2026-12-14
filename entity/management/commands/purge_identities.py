"""Erase every stored identity: what makes a server pseudonymised again."""

from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction

from entity import enums, models


class Command(BaseCommand):
    help = "Erase every stored identity (names, birth dates, addresses, identifiers); entities and data stay"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--yes", action="store_true", help="Really erase them")

    def handle(self, *args: object, **options: object) -> None:
        rows = models.EntityIdentity.objects.select_related("entity")
        count = rows.count()
        if not options["yes"]:
            self.stdout.write(
                f"{count} identities would be erased; again with --yes to erase them"
            )
            return
        with transaction.atomic():
            models.IdentityAccess.objects.bulk_create(
                models.IdentityAccess(
                    organization_id=row.entity.organization_id,
                    entity=row.entity,
                    action=enums.IdentityActionChoices.ERASE.value,
                    fields=["name", "birth_date", "address", "identifiers"],
                )
                for row in rows
            )
            rows.delete()
        self.stdout.write(f"Erased {count} identities")
