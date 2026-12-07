"""Every protocol gets its first version, and every event pins the version its protocol has now."""

from django.db import migrations


def backfill(apps, schema_editor):
    Protocol = apps.get_model("entity", "Protocol")
    History = apps.get_model("entity", "HistoricalProtocol")
    own = {f.attname for f in Protocol._meta.concrete_fields}
    copied = [
        f.attname
        for f in History._meta.concrete_fields
        if f.attname in own and not f.attname.startswith("history_")
    ]
    for protocol in Protocol.objects.all():
        version = (
            History.objects.filter(id=protocol.pk)
            .order_by("-history_date", "-history_id")
            .first()
        )
        if version is None:
            version = History.objects.create(
                **{name: getattr(protocol, name) for name in copied},
                history_date=protocol.created_at,
                history_type="+",
                history_relation_id=protocol.pk,
            )
        for model in ("ProtocolEvent", "MeasurementEvent"):
            apps.get_model("entity", model).objects.filter(
                protocol_id=protocol.pk, protocol_version__isnull=True
            ).update(protocol_version=version)


class Migration(migrations.Migration):
    dependencies = [("entity", "0005_protocol_versions")]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
