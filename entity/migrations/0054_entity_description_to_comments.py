from django.db import migrations


def to_comments(apps, schema_editor) -> None:  # noqa: ANN001 -- a RunPython callable
    """Each entity's description becomes a comment on it, by its creator, one paragraph a line."""
    Entity = apps.get_model("entity", "Entity")
    Comment = apps.get_model("arkitekt_comments", "Comment")
    ContentType = apps.get_model("contenttypes", "ContentType")
    on = ContentType.objects.get_or_create(app_label="entity", model="entity")[0]
    made = []
    for pk, organization, creator, description in (
        Entity.objects.exclude(description__isnull=True)
        .exclude(description="")
        .values_list("pk", "organization_id", "creator_id", "description")
        .iterator()
    ):
        lines = [line for line in description.splitlines() if line.strip()]
        if not lines:
            continue
        made.append(
            Comment(
                organization_id=organization,
                content_type=on,
                object_id=str(pk),
                descendants=[
                    {"type": "p", "children": [{"text": line}]} for line in lines
                ],
                text="\n".join(lines),
                created_by_id=creator,
            )
        )
    Comment.objects.bulk_create(made, batch_size=1000)


class Migration(migrations.Migration):
    dependencies = [
        ("entity", "0053_trash"),
        ("arkitekt_comments", "0002_comment_points_at_its_row"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(to_comments, migrations.RunPython.noop),
        migrations.RemoveField(model_name="entity", name="description"),
        migrations.RemoveField(model_name="historicalentity", name="description"),
    ]
