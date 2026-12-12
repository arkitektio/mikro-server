"""A lens row records its kind in its own `kind` column; django-polymorphic's content type goes."""

from django.apps.registry import Apps
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

#: The kind tables, by model name, and the `LensKind` value each row of them is.
KINDS = {
    "arraylens": "ARRAY",
    "tablelens": "TABLE",
    "sparselens": "SPARSE",
    "meshlens": "MESH",
    "networklens": "NETWORK",
    "annotationlens": "ANNOTATION",
    "fixturelens": "FIXTURE",
}


def kinds_from_content_types(
    apps: Apps, schema_editor: BaseDatabaseSchemaEditor
) -> None:
    Lens = apps.get_model("core", "Lens")
    ContentType = apps.get_model("contenttypes", "ContentType")
    for content_type in ContentType.objects.filter(app_label="core", model__in=KINDS):
        Lens.objects.filter(polymorphic_ctype=content_type).update(
            kind=KINDS[content_type.model]
        )


def content_types_from_kinds(
    apps: Apps, schema_editor: BaseDatabaseSchemaEditor
) -> None:
    Lens = apps.get_model("core", "Lens")
    ContentType = apps.get_model("contenttypes", "ContentType")
    for model, kind in KINDS.items():
        content_type, _ = ContentType.objects.get_or_create(
            app_label="core", model=model
        )
        Lens.objects.filter(kind=kind).update(polymorphic_ctype=content_type)


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("core", "0038_part"),
    ]

    operations = [
        migrations.AddField(
            model_name="lens",
            name="kind",
            field=models.CharField(
                default="",
                editable=False,
                help_text="Which kind's table holds the rest of it: a LensKind value, set on save",
                max_length=20,
            ),
            preserve_default=False,
        ),
        migrations.RunPython(kinds_from_content_types, content_types_from_kinds),
        migrations.RemoveIndex(model_name="lens", name="lens_org_kind_idx"),
        migrations.RemoveField(model_name="lens", name="polymorphic_ctype"),
        migrations.AddIndex(
            model_name="lens",
            index=models.Index(
                fields=["organization", "kind"], name="lens_org_kind_idx"
            ),
        ),
    ]
