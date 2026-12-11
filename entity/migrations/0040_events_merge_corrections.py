"""Events become editable: each correction chain folds into its original, a retracted one is deleted."""

from django.db import migrations


def chains(Event):
    """Each original with its corrections, oldest first."""
    for root in Event.objects.filter(supersedes__isnull=True):
        chain = [root]
        while (newer := Event.objects.filter(supersedes=chain[-1]).first()) is not None:
            chain.append(newer)
        if len(chain) > 1:
            yield chain


def fold(apps, schema_editor):
    ProtocolEvent = apps.get_model("entity", "ProtocolEvent")
    MeasurementEvent = apps.get_model("entity", "MeasurementEvent")
    Participant = apps.get_model("entity", "Participant")
    Placement = apps.get_model("entity", "Placement")
    Relation = apps.get_model("entity", "Relation")
    InstanceMention = apps.get_model("entity", "InstanceMention")

    for chain in list(chains(ProtocolEvent)):
        root, head, ids = chain[0], chain[-1], [e.pk for e in chain]
        Placement.objects.filter(event_id__in=ids[1:]).update(event_id=root.pk)
        Placement.objects.filter(removal_event_id__in=ids[1:]).update(removal_event_id=root.pk)
        Relation.objects.filter(event_id__in=ids[1:]).update(event_id=root.pk)
        if head.retracts:
            Placement.objects.filter(event_id=root.pk).update(event_id=None)
            Placement.objects.filter(removal_event_id=root.pk).update(removal_event_id=None)
            Relation.objects.filter(event_id=root.pk).update(event_id=None)
            Participant.objects.filter(event_id__in=ids).delete()
            for event in reversed(chain):
                event.delete()
            continue
        for field in ("start", "end", "parameters", "note"):
            setattr(root, field, getattr(head, field))
        root.save(update_fields=["start", "end", "parameters", "note"])
        Participant.objects.filter(event_id__in=[root.pk, *ids[1:-1]]).delete()
        Participant.objects.filter(event_id=head.pk).update(event_id=root.pk)
        for event in reversed(chain[1:]):
            event.delete()

    # The data of a measurement points at its original; a correction may have filed more.
    for chain in list(chains(MeasurementEvent)):
        root, head, ids = chain[0], chain[-1], [e.pk for e in chain]
        if head.retracts:
            InstanceMention.objects.filter(event_id__in=ids).delete()
            for event in reversed(chain):
                event.delete()
            continue
        fields = ("name", "protocol_id", "protocol_version_id", "start", "end", "parameters", "note")
        for field in fields:
            setattr(root, field, getattr(head, field))
        root.save(update_fields=[f.removesuffix("_id") for f in fields])
        InstanceMention.objects.filter(event_id__in=ids[1:]).update(event_id=root.pk)
        for event in reversed(chain[1:]):
            event.delete()


class Migration(migrations.Migration):
    dependencies = [("entity", "0039_kind_orderable")]

    operations = [migrations.RunPython(fold, migrations.RunPython.noop)]
