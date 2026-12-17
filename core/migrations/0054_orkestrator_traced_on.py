from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps
from django.db.models import OuterRef, Subquery


def say_who_and_how(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """A source was stated by the app that drew its shape; Orkestrator's lens was the one it traced on."""
    Annotation = apps.get_model("core", "Annotation")
    AnnotationSource = apps.get_model("core", "AnnotationSource")
    AnnotationSource.objects.filter(creator_client__isnull=True).update(
        creator_client_id=Subquery(
            Annotation.objects.filter(pk=OuterRef("child_id")).values(
                "creator_client_id"
            )[:1]
        )
    )
    AnnotationSource.objects.filter(
        source_lens__isnull=False,
        role__isnull=True,
        creator_client__in=apps.get_model("authentikate", "Client").objects.filter(
            release__app__identifier="live.arkitekt.orkestrator"
        ),
    ).update(role="traced_on")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0053_annotation_source_role"),
    ]

    operations = [
        migrations.RunPython(say_who_and_how, migrations.RunPython.noop),
    ]
