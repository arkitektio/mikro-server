"""The labelling stored before labels lay on their anchors goes; `relabel_datasets` (setup) fills it again."""

from django.db import migrations


def forget(apps, schema_editor) -> None:  # noqa: ANN001 -- the migration signature
    apps.get_model("entity", "DatasetLabelling").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("entity", "0075_inferred_labels")]

    operations = [migrations.RunPython(forget, migrations.RunPython.noop)]
