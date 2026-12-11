"""Every event, measurement and participation starts its history: one `+` row, as it is now."""

from django.db import migrations


def backfill(apps, schema_editor):
    for name, born in (
        ("ProtocolEvent", "created_at"),
        ("MeasurementEvent", "created_at"),
        ("Participant", "event__created_at"),
    ):
        Model = apps.get_model("entity", name)
        History = apps.get_model("entity", f"Historical{name}")
        own = {f.attname for f in Model._meta.concrete_fields}
        copied = [
            f.attname
            for f in History._meta.concrete_fields
            if f.attname in own and not f.attname.startswith("history_")
        ]
        recorded = set(History.objects.values_list("id", flat=True))
        History.objects.bulk_create(
            History(
                **{field: getattr(row, field) for field in copied},
                history_date=date,
                history_type="+",
                history_relation_id=row.pk,
            )
            for row, date in (
                (row, Model.objects.filter(pk=row.pk).values_list(born, flat=True)[0])
                for row in Model.objects.exclude(pk__in=recorded)
            )
        )


class Migration(migrations.Migration):
    dependencies = [("entity", "0041_editable_events")]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
