"""Measurements are events now: their data points there, and their own table goes."""

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [("entity", "0048_measurements_become_events")]

    operations = [
        migrations.RemoveConstraint(
            model_name="instancemention", name="a_measurement_files_its_data"
        ),
        migrations.RemoveField(model_name="instancemention", name="event"),
        migrations.RenameField("instancemention", "measured_in", "event"),
        migrations.AlterField(
            model_name="instancemention",
            name="event",
            field=models.ForeignKey(
                blank=True,
                help_text="(MEASURES, always) The measurement that acquired the data",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="measured",
                to="entity.event",
            ),
        ),
        migrations.AddConstraint(
            model_name="instancemention",
            constraint=models.CheckConstraint(
                condition=Q(verb="MEASURES", event__isnull=False)
                | (~Q(verb="MEASURES") & Q(event__isnull=True)),
                name="a_measurement_files_its_data",
            ),
        ),
        migrations.DeleteModel(name="HistoricalMeasurementEvent"),
        migrations.DeleteModel(name="MeasurementEvent"),
        migrations.AddIndex(
            model_name="event",
            index=models.Index(fields=["category", "start"], name="event_category_idx"),
        ),
        migrations.AddConstraint(
            model_name="event",
            constraint=models.CheckConstraint(
                condition=Q(end__isnull=True) | Q(start__lte=models.F("end")),
                name="an_event_starts_before_it_ends",
            ),
        ),
        migrations.AddConstraint(
            model_name="event",
            constraint=models.CheckConstraint(
                condition=Q(category__in=["PROCEDURE", "MEASUREMENT", "OCCURRENCE"]),
                name="an_event_is_a_procedure_measurement_or_occurrence",
            ),
        ),
        migrations.AddConstraint(
            model_name="event",
            constraint=models.CheckConstraint(
                condition=~Q(category="PROCEDURE") | Q(protocol__isnull=False),
                name="a_procedure_follows_a_protocol",
            ),
        ),
        migrations.AddConstraint(
            model_name="event",
            constraint=models.CheckConstraint(
                condition=~Q(category="OCCURRENCE")
                | (Q(protocol__isnull=True) & Q(name__isnull=False)),
                name="an_occurrence_is_named_and_follows_none",
            ),
        ),
    ]
