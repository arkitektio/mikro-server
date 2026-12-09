"""Record, once, the looks producers' scenes gave their datasets as `DefaultDisplay` spokes.

Until the default display became the authority, a dataset's look was read off the first scene
made over it (`core.logic.scene._declared_layers`). That rule is gone; this imports what it
said, so data staged before keeps its colours. Deliberately not part of the setup: run by hand,
once. Run again it imports only what has no default display yet -- an existing one is never
overwritten -- so a scene made since is not slipped back in as the authority unasked.

Source datasets only: a derived one inherits through its derivation (`declared_look`). Skipped:
a layer whose lens keeps several channels, and a bare grey layer without a tint, which is what
nobody choosing looks like.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction

from core import enums, models
from core.logic import graph as graph_logic
from core.logic import scene as scene_logic


def _kind(layer: models.Layer) -> str:
    return str(getattr(layer.kind, "value", layer.kind))


def _value(choice: object) -> object:
    return getattr(choice, "value", choice)


class Command(BaseCommand):
    help = "Import the looks producers' scenes gave their datasets as DefaultDisplay spokes (once; never overwrites)"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--dry-run", action="store_true", help="Report, write nothing"
        )

    def handle(self, *args: object, dry_run: bool = False, **options: object) -> None:
        written = skipped = datasets = derived = 0
        for dataset in models.ArrayDataset.objects.all().iterator():
            if graph_logic.derivation_edges(dataset):
                derived += 1
                continue
            declared = scene_logic._declared_layers(dataset)
            if not declared:
                continue
            datasets += 1
            axis = scene_logic._intensity_axis(dataset)
            for layer in declared:
                kind = _kind(layer)
                if kind == enums.LayerKind.INTENSITY.value:
                    lens = models.ArrayLens.objects.select_related("dataset").get(
                        pk=layer.lens_id
                    )
                    found = scene_logic.channel_of_lens(lens)
                    bare = (
                        layer.color is None
                        and _value(layer.colormap) == enums.ColorMap.GREY.value
                    )
                    if found is None or bare:
                        skipped += 1
                        continue
                    coordinates = scene_logic.display_coordinates(*found)
                    fields = {
                        "colormap": _value(layer.colormap),
                        "color": layer.color,
                        "clim_min": layer.clim_min,
                        "clim_max": layer.clim_max,
                        "gamma": layer.gamma,
                    }
                elif kind == enums.LayerKind.RGB.value and axis is not None:
                    channels = [
                        False
                        if lens_id is None
                        else scene_logic._channel_of(dataset, lens_id, axis)
                        for lens_id in (
                            layer.red_lens_id,
                            layer.green_lens_id,
                            layer.blue_lens_id,
                        )
                    ]
                    if any(channel is None or channel is False for channel in channels):
                        skipped += 1
                        continue
                    coordinates = {}
                    fields = {
                        "rgb": channels,
                        "clim_min": layer.clim_min,
                        "clim_max": layer.clim_max,
                        "white_balance": layer.white_balance,
                    }
                else:
                    continue

                if models.DefaultDisplay.objects.filter(
                    anchor__dataset=dataset, anchor__coordinates=coordinates
                ).exists():
                    skipped += 1
                    continue
                self.stdout.write(
                    f"  {dataset.pk} '{dataset.name}' {coordinates or 'whole'}: {fields}"
                )
                written += 1
                if dry_run:
                    continue
                with transaction.atomic():
                    anchor, _ = models.CoordinateAnchor.objects.get_or_create(
                        dataset=dataset, coordinates=coordinates
                    )
                    models.DefaultDisplay.objects.create(anchor=anchor, **fields)

        verb = "would write" if dry_run else "wrote"
        self.stdout.write(
            f"{datasets} source datasets with a producer scene, {derived} derived skipped: "
            f"{verb} {written} default displays, skipped {skipped}"
        )
        if not dry_run:
            self.stdout.write(
                f"refreshed the colours of {scene_logic.refresh_display_colors()} lenses"
            )
