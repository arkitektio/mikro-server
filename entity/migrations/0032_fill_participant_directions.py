"""Give existing participants their role's direction, as the version their event followed declares it. Alone, as a data step."""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

#: Every protocol's implicit role (entity.logic.IMPLICIT_ROLE), unless it declares its own.
IMPLICIT = {"applied": "APPLIED"}


def fill(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    participant = apps.get_model("entity", "Participant")
    rows = participant.objects.filter(direction__isnull=True).values_list(
        "pk", "role", "event__protocol_version__roles", "event__protocol__roles"
    )
    for pk, role, pinned, current in rows.iterator():
        declared = pinned if pinned is not None else current or []
        directions = {**IMPLICIT, **{r["key"]: r.get("direction") for r in declared}}
        if directions.get(role):
            participant.objects.filter(pk=pk).update(direction=directions[role])


class Migration(migrations.Migration):
    dependencies = [("entity", "0031_participant_direction")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
