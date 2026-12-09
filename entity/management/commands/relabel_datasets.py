"""Store the channel facts of the datasets that have none yet; with `--all`, recompute every one.

The facts are refreshed by their writers in the same transaction (`entity.channel_facts`);
this fills the datasets labelled before the table existed, or by a build without it (a
rollback), and with `--all` repairs any drift. Only the database; safe beside a serving release
and to run again -- a dataset whose facts are what they compute to is not written.
"""

from django.core.management.base import BaseCommand, CommandParser

from entity import channel_facts, models


class Command(BaseCommand):
    help = "Store the channel facts of every dataset that has none (--all: recompute every dataset's)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--all",
            action="store_true",
            help="Recompute every dataset's facts, not only the missing ones",
        )

    def handle(self, *args: object, **options: object) -> None:
        wanted = channel_facts.candidates()
        held = set(models.DatasetLabelling.objects.values_list("dataset_id", flat=True))
        todo = wanted | held if options["all"] else wanted - held
        changed = channel_facts.refresh(todo)
        self.stdout.write(
            self.style.SUCCESS(
                f"Channel facts: {len(todo)} dataset(s) computed, {changed} written."
            )
        )
