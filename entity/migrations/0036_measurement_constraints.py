"""Every MEASURES mention has its measurement (0035 filed the old ones); only measured anchors name a region.

Apart from 0035: its backfill leaves deferred FK triggers that ALTER TABLE refuses in one transaction.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("entity", "0035_measurements_file_their_data"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="instancemention",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("event__isnull", False), ("verb", "MEASURES")),
                    models.Q(
                        models.Q(("verb", "MEASURES"), _negated=True),
                        ("event__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="a_measurement_files_its_data",
            ),
        ),
        migrations.AddConstraint(
            model_name="instancemention",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("region__isnull", True),
                    models.Q(("anchor__isnull", False), ("verb", "MEASURES")),
                    _connector="OR",
                ),
                name="only_measured_anchors_have_a_region",
            ),
        ),
    ]
