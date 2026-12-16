from django.db import migrations


class Migration(migrations.Migration):
    """A shape's sources: shapes, and (judged) the lenses it was looked at on."""

    dependencies = [
        ("core", "0048_derivation_key_required"),
    ]

    operations = [
        migrations.RenameModel("AnnotationDerivation", "AnnotationSource"),
    ]
