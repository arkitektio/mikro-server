"""Give every top-level folder a name of its own within its organization.

The next migration makes top-level names unique per organization (default folders aside, as
every member's is called "Default"). Folders that already share one keep the oldest under its
name; each later one becomes "Name (2)", "Name (3)", ... -- the first free name, so nothing is
merged or lost. Alone in its migration: a data step beside the index the next one creates fails
on a populated hub.
"""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.models import Count

MAX_NAME = 200


def _numbered(name: str, n: int) -> str:
    suffix = f" ({n})"
    return name[: MAX_NAME - len(suffix)] + suffix


def rename_duplicates(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    folder_model = apps.get_model("core", "Folder")
    top_level = folder_model.objects.filter(parent__isnull=True, is_default=False)
    clashes = (
        top_level.values("organization_id", "name")
        .annotate(n=Count("id"))
        .filter(n__gt=1)
    )
    for clash in clashes:
        organization_id = clash["organization_id"]
        name = clash["name"]
        taken = set(
            top_level.filter(organization_id=organization_id).values_list(
                "name", flat=True
            )
        )
        later = top_level.filter(organization_id=organization_id, name=name).order_by(
            "created_at", "id"
        )[1:]
        n = 2
        for folder_id in later.values_list("id", flat=True):
            while _numbered(name, n) in taken:
                n += 1
            new_name = _numbered(name, n)
            taken.add(new_name)
            # `.update()`: no embedding, provenance or descriptor work inside a migration.
            folder_model.objects.filter(id=folder_id).update(name=new_name)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0027_annotation_index"),
    ]

    operations = [
        migrations.RunPython(rename_duplicates, reverse_code=migrations.RunPython.noop),
    ]
