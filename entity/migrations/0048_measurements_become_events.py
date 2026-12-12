"""Every measurement becomes a MEASUREMENT event (a new id), with its history; its data follows it."""

from django.db import migrations


def move(apps, schema_editor):
    Measurement = apps.get_model("entity", "MeasurementEvent")
    Event = apps.get_model("entity", "Event")
    History = apps.get_model("entity", "HistoricalMeasurementEvent")
    EventHistory = apps.get_model("entity", "HistoricalEvent")
    Mention = apps.get_model("entity", "InstanceMention")

    def copied(model, to) -> list[str]:
        own = {f.attname for f in to._meta.concrete_fields}
        return [f.attname for f in model._meta.concrete_fields if f.attname in own]

    fields = [f for f in copied(Measurement, Event) if f != "id"]
    moved: dict[int, int] = {}
    for row in Measurement.objects.order_by("pk"):
        event = Event.objects.create(
            **{f: getattr(row, f) for f in fields}, category="MEASUREMENT"
        )
        # `created_at` is auto_now_add: set it back after the insert.
        Event.objects.filter(pk=event.pk).update(created_at=row.created_at)
        moved[row.pk] = event.pk

    # A deleted measurement's history takes an id no event will ever have.
    gone = set(History.objects.values_list("id", flat=True)) - set(moved)
    with schema_editor.connection.cursor() as cursor:
        for pk in sorted(gone):
            cursor.execute("SELECT nextval(pg_get_serial_sequence('entity_event', 'id'))")
            moved[pk] = cursor.fetchone()[0]

    history_fields = [
        f
        for f in copied(History, EventHistory)
        if f not in ("history_id", "id", "history_relation_id")
    ]
    EventHistory.objects.bulk_create(
        EventHistory(
            **{f: getattr(row, f) for f in history_fields},
            id=moved[row.id],
            history_relation_id=moved[row.history_relation_id],
            category="MEASUREMENT",
        )
        for row in History.objects.order_by("history_id")
    )
    for old, new in moved.items():
        Mention.objects.filter(event_id=old).update(measured_in_id=new)


class Migration(migrations.Migration):
    dependencies = [("entity", "0047_one_event_schema")]

    operations = [migrations.RunPython(move, migrations.RunPython.noop)]
