import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0064_recording")]

    operations = [
        migrations.CreateModel(
            name="ValueMeaning",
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
                (
                    "quantity",
                    models.CharField(
                        choices=[
                            ("MAGNITUDE", "Magnitude"),
                            ("PHASE", "Phase"),
                            ("REAL", "Real part"),
                            ("IMAGINARY", "Imaginary part"),
                            ("FIELD_MAP", "Field map"),
                            ("VELOCITY", "Velocity"),
                            ("ATTENUATION", "Attenuation"),
                        ],
                        help_text="What they are of",
                        max_length=32,
                    ),
                ),
                (
                    "unit",
                    models.CharField(
                        blank=True,
                        help_text="Their unit, as the source spells it. Null: they have none, or nobody said",
                        max_length=100,
                        null=True,
                    ),
                ),
                (
                    "anchor",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="meaning",
                        to="core.coordinateanchor",
                    ),
                ),
            ],
        ),
    ]
