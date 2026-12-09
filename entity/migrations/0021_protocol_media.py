"""The pictures a protocol's document shows, linked so they outlive edits and are never purged."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("datalayer", "0002_bigfile_digest"),
        ("entity", "0020_kind_refs_by_id"),
    ]

    operations = [
        migrations.CreateModel(
            name="ProtocolMedia",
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
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "protocol",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="media_links",
                        to="entity.protocol",
                    ),
                ),
                (
                    "store",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="protocol_links",
                        to="datalayer.mediastore",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("protocol", "store"),
                        name="one_link_per_protocol_picture",
                    )
                ],
            },
        ),
    ]
