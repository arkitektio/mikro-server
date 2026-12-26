"""After the recorded facts left the anchors: anchors left saying nothing go, and so does what was found by them.

Here, and not in `core`, because an anchor with a mention is one that says something.
"""

from django.db import migrations


def forget_spectral(apps, schema_editor) -> None:  # noqa: ANN001 -- the migration signature
    """Drop the stored labelling with a fluorophore matched by wavelength; `relabel_datasets` fills what is missing."""
    apps.get_model("entity", "DatasetLabelling").objects.filter(
        facts__evidence="SPECTRUM"
    ).delete()


def drop_empty(apps, schema_editor) -> None:  # noqa: ANN001 -- the migration signature
    """Delete the anchors nothing hangs off."""
    CoordinateAnchor = apps.get_model("core", "CoordinateAnchor")
    empty = CoordinateAnchor.objects.all()
    # Asked of every model there is: a mention names its anchor, which does not know of it.
    for model in apps.get_models():
        for field in model._meta.concrete_fields:
            if field.remote_field and field.remote_field.model is CoordinateAnchor:
                rows = model.objects.filter(**{f"{field.name}__isnull": False})
                empty = empty.exclude(pk__in=rows.values(field.name))
    # Raw: nothing refers to them, so there is nothing to cascade to.
    empty._raw_delete(schema_editor.connection.alias)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0072_anchors_describe_values"),
        ("entity", "0070_kind_encodes"),
    ]

    operations = [
        migrations.RunPython(forget_spectral, migrations.RunPython.noop),
        migrations.RunPython(drop_empty, migrations.RunPython.noop),
    ]
