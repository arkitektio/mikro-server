"""Structures are rows of the structure table: its `parent` column becomes PARENT, the copy goes."""

from django.db import migrations


def parent_columns(apps, schema_editor):
    Atlas = apps.get_model("atlas", "Atlas")
    Column = apps.get_model("core", "Column")
    TableDataset = apps.get_model("core", "TableDataset")
    tables = set(
        Atlas.objects.filter(structure_table__isnull=False).values_list(
            "structure_table_id", flat=True
        )
    )
    for table in TableDataset.objects.filter(pk__in=tables):
        flipped = Column.objects.filter(
            table=table, name="parent", role="ATTRIBUTE"
        ).update(role="PARENT")
        if flipped and "HIERARCHICAL" not in table.stored_spec:
            table.stored_spec = [*table.stored_spec, "HIERARCHICAL"]
            table.save(update_fields=["stored_spec"])


class Migration(migrations.Migration):
    dependencies = [
        ("atlas", "0003_templates"),
        ("core", "0042_frame_relation"),
    ]

    operations = [
        migrations.RunPython(parent_columns, migrations.RunPython.noop),
        migrations.RemoveIndex(
            model_name="atlasstructure", name="atlas_structure_tree_idx"
        ),
        migrations.RemoveConstraint(
            model_name="atlasstructure", name="one_structure_per_atlas_index"
        ),
        migrations.RemoveConstraint(
            model_name="atlasstructure", name="one_structure_per_atlas_acronym"
        ),
        migrations.DeleteModel(name="AtlasStructure"),
    ]
