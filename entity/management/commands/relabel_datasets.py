"""Store the inferred labels of the datasets that have none yet; with `--all`, recompute every one.

They are refreshed by their writers in the same transaction (`entity.inferred_labels`);
this fills the datasets labelled before the table existed, or by a build without it (a
rollback), and with `--all` repairs any drift. Only the database; safe beside a serving release
and to run again -- a dataset whose labels are what they compute to is not written.
"""

from django.core.management.base import BaseCommand, CommandParser

from entity import inferred_labels, models


class Command(BaseCommand):
    help = "Store the inferred labels of every dataset that has none (--all: recompute every dataset's)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--all",
            action="store_true",
            help="Recompute every dataset's labels, not only the missing ones",
        )

    def handle(self, *args: object, **options: object) -> None:
        wanted = inferred_labels.candidates()
        held = set(models.DatasetLabelling.objects.values_list("dataset_id", flat=True))
        todo = wanted | held if options["all"] else wanted - held
        changed = inferred_labels.refresh(todo)
        self.stdout.write(
            self.style.SUCCESS(
                f"Inferred labels: {len(todo)} dataset(s) computed, {changed} written."
            )
        )
