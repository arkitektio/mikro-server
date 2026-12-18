"""Key the containers migration 0048 left `backfill-pending`: the setup job runs it."""

from django.core.management.base import BaseCommand

from core.logic import derivation_key


class Command(BaseCommand):
    help = "Key containers from before derivation keys: root, or backfill-<action>-<n>"

    def handle(self, *args: object, **options: object) -> None:
        keyed = derivation_key.backfill()
        self.stdout.write(f"{keyed} container(s) keyed")
