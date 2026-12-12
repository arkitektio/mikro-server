"""One event model: `ProtocolEvent` becomes `Event` (ids kept), with a category and a name."""

import django.db.models.deletion
import django_choices_field.fields
import entity.enums
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("entity", "0046_kind_categories_schema")]

    operations = [
        migrations.RenameModel("ProtocolEvent", "Event"),
        migrations.RenameModel("HistoricalProtocolEvent", "HistoricalEvent"),
        migrations.AlterModelOptions(
            name="historicalevent",
            options={
                "get_latest_by": ("history_date", "history_id"),
                "ordering": ("-history_date", "-history_id"),
                "verbose_name": "historical event",
                "verbose_name_plural": "historical events",
            },
        ),
        migrations.RenameIndex(
            model_name="event", new_name="event_desc_gin", old_name="protocol_event_desc_gin"
        ),
        migrations.RenameIndex(
            model_name="event", new_name="event_start_idx", old_name="protocol_event_start_idx"
        ),
        migrations.RemoveConstraint(
            model_name="event", name="protocol_event_starts_before_it_ends"
        ),
        *(
            migrations.AddField(
                model_name=model,
                name="category",
                field=django_choices_field.fields.TextChoicesField(
                    choices=[
                        ("PROCEDURE", "A protocol done to its participants: a staining, a surgery"),
                        ("MEASUREMENT", "Data acquired: it only observes, so it has no participants; its MEASURES mentions say of what"),
                        ("OCCURRENCE", "Something that happened, done by no one: a birth, a death, a seizure"),
                    ],
                    choices_enum=entity.enums.EventCategoryChoices,
                    default="PROCEDURE",
                    help_text="A procedure, a measurement or an occurrence",
                    max_length=11,
                ),
            )
            for model in ("event", "historicalevent")
        ),
        *(
            migrations.AddField(
                model_name=model,
                name="name",
                field=models.CharField(
                    blank=True,
                    help_text="What it was: Head CT, Death; unset, its protocol's name",
                    max_length=1000,
                    null=True,
                ),
            )
            for model in ("event", "historicalevent")
        ),
        migrations.AlterField(
            model_name="event",
            name="protocol",
            field=models.ForeignKey(
                blank=True,
                help_text="The recipe it followed (a procedure always does, an occurrence never); its parameters are checked against it",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="events",
                to="entity.protocol",
            ),
        ),
        migrations.AlterField(
            model_name="historicalevent",
            name="protocol",
            field=models.ForeignKey(
                blank=True,
                db_constraint=False,
                help_text="The recipe it followed (a procedure always does, an occurrence never); its parameters are checked against it",
                null=True,
                on_delete=django.db.models.deletion.DO_NOTHING,
                related_name="+",
                to="entity.protocol",
            ),
        ),
        # Where a measurement's data will point once measurements are events (0048 fills it).
        migrations.AddField(
            model_name="instancemention",
            name="measured_in",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="entity.event",
            ),
        ),
    ]
