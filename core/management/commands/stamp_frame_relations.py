"""Set every edge's `frame_relation` from its ends' owners: the backfill, and a repair."""

from django.core.management.base import BaseCommand

from core.logic import frame_relation


class Command(BaseCommand):
    help = "Set every transformation's frame_relation from the owners of its two ends"

    def handle(self, *args: object, **options: object) -> None:
        changed = frame_relation.refresh_all()
        self.stdout.write(f"{changed} edge(s) changed")
