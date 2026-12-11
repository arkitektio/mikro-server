"""Kinds are SPECIMEN, STRUCTURE or REAGENT: SUBJECT, REGION and OTHER kinds are dropped, with
their entities, what is part of them and what mentions them. A measurement names no region."""

from django.apps.registry import Apps
from django.db import migrations

DROPPED = ["SUBJECT", "REGION", "OTHER"]


def forwards(apps: Apps, schema_editor) -> None:
    def model(name: str):
        return apps.get_model("entity", name)

    kinds = model("EntityKind").objects.filter(category__in=DROPPED)
    ids = list(kinds.values_list("pk", flat=True))

    model("InstanceMention").objects.exclude(region=None).update(region=None)
    apps.get_model("atlas", "Atlas").objects.filter(species__in=ids).update(species=None)
    model("ClassMention").objects.filter(kind__in=ids).delete()
    model("KindBehaviour").objects.filter(target__in=ids).delete()

    roots = model("Entity").objects.filter(kind__in=ids).values_list("pk", flat=True)
    doomed = set(roots) | set(
        model("EntityAncestry")
        .objects.filter(ancestor__in=list(roots))
        .values_list("descendant_id", flat=True)
    )
    model("InstanceMention").objects.filter(entity__in=doomed).delete()
    model("Participant").objects.filter(entity__in=doomed).delete()
    model("Relation").objects.filter(source__in=doomed).delete()
    model("Relation").objects.filter(target__in=doomed).delete()
    entities = model("Entity").objects.filter(pk__in=doomed)
    entities.update(part_of=None)
    entities.delete()

    gone = {str(i) for i in ids}
    for name in ("Protocol", "HistoricalProtocol"):
        for row in model(name).objects.all():
            roles = row.roles or []
            for role in roles:
                role["kinds"] = [k for k in role.get("kinds") or [] if k not in gone]
                role["categories"] = [
                    c for c in role.get("categories") or [] if c not in DROPPED
                ]
            type(row).objects.filter(pk=row.pk).update(roles=roles)

    kinds.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("entity", "0044_choice_objects"),
        ("atlas", "0002_atlas_species"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
