import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """The recording takes the place of the facts, which no release has had."""

    dependencies = [
        ("core", "0063_facts"),
    ]

    operations = [
        migrations.DeleteModel(name="FactLookup"),
        migrations.DeleteModel(name="Fact"),
        migrations.DeleteModel(name="Recording"),
        migrations.CreateModel(
            name="RecordedWith",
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
                    "kind",
                    models.CharField(
                        help_text="What sort of instrument it is, and so what `content` holds: LIGHT_PATH",
                        max_length=20,
                    ),
                ),
                (
                    "content",
                    models.JSONField(
                        help_text="Its parts and how they were connected, without any setting"
                    ),
                ),
                (
                    "dataset",
                    models.OneToOneField(
                        help_text="The dataset it recorded",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="recorded_with",
                        to="core.arraydataset",
                    ),
                ),
                (
                    "parts",
                    models.ManyToManyField(
                        blank=True,
                        help_text="The hardware its elements are, by their identifiers",
                        related_name="recorded",
                        to="core.part",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="Recording",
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
                    "root",
                    models.JSONField(
                        blank=True,
                        help_text="The outermost block, with the others in it (`recordkit.blocks`). Null when nobody said what happened",
                        null=True,
                    ),
                ),
                (
                    "started_at",
                    models.DateTimeField(
                        blank=True,
                        help_text="When it began, which its times count from",
                        null=True,
                    ),
                ),
                (
                    "ended_at",
                    models.DateTimeField(
                        blank=True,
                        help_text="When it was over, as somebody said it",
                        null=True,
                    ),
                ),
                (
                    "stated",
                    models.JSONField(
                        blank=True,
                        default=list,
                        help_text="What the machine claims that is no part's setting (`recordkit.claims`)",
                    ),
                ),
                (
                    "dataset",
                    models.OneToOneField(
                        help_text="The dataset it is of",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="recording",
                        to="core.arraydataset",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="RecordingLookup",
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
                    "dataset",
                    models.ForeignKey(
                        help_text="Where the values are",
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="looked_up_by",
                        to="core.arraydataset",
                    ),
                ),
                (
                    "recording",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="lookups",
                        to="core.recording",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("recording", "dataset"), name="one_lookup_per_dataset"
                    )
                ],
            },
        ),
    ]
