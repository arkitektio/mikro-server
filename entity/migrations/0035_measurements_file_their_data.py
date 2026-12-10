"""Every MEASURES mention is filed under a measurement; a measurement's start may be unknown.

Backfill: data measured without one gets one per piece of data, over its acquisition window.
"""

import django.db.models.deletion
from django.db import migrations, models

_CONTAINERS = ("dataset", "table", "sparse")


def _window(anchor, AcquisitionWindow):  # noqa: ANN001, ANN202
    spoke = AcquisitionWindow.objects.filter(anchor_id=anchor.pk).first()
    if spoke is not None:
        return spoke.start, spoke.end
    dataset = anchor.dataset
    if dataset is not None and dataset.acquisition_start is not None:
        return dataset.acquisition_start, dataset.acquisition_end
    return None, None


def file_measured_data(apps, schema_editor) -> None:  # noqa: ANN001
    InstanceMention = apps.get_model("entity", "InstanceMention")
    MeasurementEvent = apps.get_model("entity", "MeasurementEvent")
    AcquisitionWindow = apps.get_model("core", "AcquisitionWindow")
    groups: dict[tuple, list] = {}
    for mention in InstanceMention.objects.filter(
        verb="MEASURES", event__isnull=True
    ).select_related("anchor", "anchor__dataset"):
        if mention.scalar_id is not None:
            key = ("scalar", mention.scalar_id)
        else:
            anchor = mention.anchor
            key = next(
                (
                    (field, getattr(anchor, f"{field}_id"))
                    for field in _CONTAINERS
                    if getattr(anchor, f"{field}_id") is not None
                ),
                ("anchor", anchor.pk),
            )
        groups.setdefault(key, []).append(mention)
    for mentions in groups.values():
        spans = [_window(m.anchor, AcquisitionWindow) for m in mentions if m.anchor_id]
        starts = [s for s, _ in spans if s is not None]
        ends = [e or s for s, e in spans if (e or s) is not None]
        first = mentions[0]
        event = MeasurementEvent.objects.create(
            organization_id=first.organization_id,
            start=min(starts) if starts else None,
            end=max(ends) if ends else None,
            creator_id=first.creator_id,
        )
        InstanceMention.objects.filter(pk__in=[m.pk for m in mentions]).update(
            event=event
        )


class Migration(migrations.Migration):
    dependencies = [
        ("entity", "0034_entity_kind_pins"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="instancemention",
            name="only_measured_data_has_event_or_region",
        ),
        migrations.AlterField(
            model_name="instancemention",
            name="event",
            field=models.ForeignKey(
                blank=True,
                help_text="(MEASURES, always) The measurement that acquired the data",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="measured",
                to="entity.measurementevent",
            ),
        ),
        migrations.AlterField(
            model_name="measurementevent",
            name="start",
            field=models.DateTimeField(
                blank=True, help_text="When it began; null when no one knows", null=True
            ),
        ),
        migrations.RunPython(file_measured_data, migrations.RunPython.noop),
    ]
