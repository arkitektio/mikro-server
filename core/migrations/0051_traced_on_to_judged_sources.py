from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps


def judge_existing_shapes(
    apps: StateApps, schema_editor: BaseDatabaseSchemaEditor
) -> None:
    """A shape with no creating task was drawn by a person: JUDGED, its `traced_on` a lens source."""
    Annotation = apps.get_model("core", "Annotation")
    AnnotationSource = apps.get_model("core", "AnnotationSource")
    Annotation.objects.filter(created_through__isnull=True).update(origin="JUDGED")
    Annotation.objects.filter(created_through__isnull=False).update(origin="COMPUTED")
    traced = Annotation.objects.filter(traced_on__isnull=False).select_related(
        "collection"
    )
    AnnotationSource.objects.bulk_create(
        AnnotationSource(
            child_id=shape.pk,
            source_lens_id=shape.traced_on_id,
            organization_id=shape.collection.organization_id,
            creator_id=shape.creator_id,
            created_through_id=shape.created_through_id,
            created_through_by_id=shape.created_through_by_id,
        )
        for shape in traced
    )
    # A traced shape is a judgement, whoever's task drew it.
    Annotation.objects.filter(traced_on__isnull=False).update(origin="JUDGED")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0050_judged_origin"),
    ]

    operations = [
        migrations.RunPython(judge_existing_shapes, migrations.RunPython.noop),
    ]
