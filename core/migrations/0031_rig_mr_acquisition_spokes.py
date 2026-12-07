import django.db.models.deletion
from django.db import migrations, models


def _spoke(name: str, related_name: str, column: str) -> migrations.CreateModel:
    return migrations.CreateModel(
        name=name,
        fields=[
            (
                "id",
                models.BigAutoField(
                    auto_created=True,
                    primary_key=True,
                    serialize=False,
                    verbose_name="ID",
                ),
            ),
            (column, models.JSONField(default=dict)),
            (
                "anchor",
                models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name=related_name,
                    to="core.coordinateanchor",
                ),
            ),
        ],
    )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0030_preferred_view_quad"),
    ]

    operations = [
        _spoke("RigState", "rig", "state"),
        _spoke("MrState", "mr", "state"),
        _spoke("AcquisitionMetadata", "acquisition_metadata", "metadata"),
    ]
