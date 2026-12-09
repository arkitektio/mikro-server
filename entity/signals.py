"""What keeps the entity app's derived tables in step with their writers."""

from django.db.models.signals import post_save
from django.dispatch import receiver

from entity import ancestry, models


@receiver(post_save, sender=models.Entity)
def entity_saved(
    sender: type[models.Entity],
    instance: models.Entity,
    created: bool,
    **kwargs: object,
) -> None:
    if created:
        ancestry.write(instance.pk)
