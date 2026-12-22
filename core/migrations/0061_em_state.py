import django.db.models.deletion
import django.db.models.fields.json
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0060_light_path_parts"),
    ]

    operations = [
        migrations.CreateModel(
            name="EmState",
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
                ("state", models.JSONField(default=dict)),
                (
                    "anchor",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="em",
                        to="core.coordinateanchor",
                    ),
                ),
            ],
            options={
                "indexes": [
                    models.Index(
                        django.db.models.fields.json.KeyTransform(
                            "instrument", "state"
                        ),
                        name="em_state_instrument",
                    )
                ],
            },
        ),
        migrations.AlterField(
            model_name="instrument",
            name="graph",
            field=models.JSONField(
                help_text="Its light path, or for MR, CT, EM and RIG its components, connections and groups"
            ),
        ),
        migrations.AlterField(
            model_name="instrument",
            name="modality",
            field=models.CharField(
                choices=[
                    ("OPTICAL", "Optical (a light path)"),
                    ("MR", "MR scanner"),
                    ("CT", "CT scanner"),
                    ("EM", "Electron microscope"),
                    ("RIG", "Electrophysiology rig"),
                ],
                default="OPTICAL",
                help_text="OPTICAL (a light path), MR, CT, EM or RIG (a component graph)",
                max_length=20,
            ),
        ),
    ]
