"""Write what recordings are searched by where it is missing; with `--all`, write every one anew.

The list beside a recording is written with it (`core.logic.recording_search`). This fills those of
recordings made before the table was there, or by a build without it (a rollback), and with `--all`
makes every one again: after a change to what is searched (`recordkit.search`), or to repair drift.
Only the database; safe beside a serving release and to run again.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from core import models
from core.logic import recording as recording_logic


class Command(BaseCommand):
    help = "Write what recordings are searched by where it is missing (--all: of every recording)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--all",
            action="store_true",
            help="Write every recording's anew, not only the missing ones",
        )

    def handle(self, *args: object, **options: Any) -> None:
        todo = models.Recording.objects.select_related(
            "dataset", "table", "instrument"
        ).order_by("pk")
        if not options["all"]:
            todo = todo.filter(found_by__isnull=True)
        written = 0
        for recording in todo.iterator():
            recording_logic.index(recording)
            written += 1
        self.stdout.write(
            self.style.SUCCESS(f"{written} recording(s) can be searched now.")
        )
