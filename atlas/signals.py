"""An atlas made or removed changes who its frame belongs to: its edges say again."""

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from atlas import models
from core.logic import frame_relation


@receiver(post_save, sender=models.Atlas)
@receiver(post_delete, sender=models.Atlas)
def atlas_handler(
    sender: type[models.Atlas], instance: models.Atlas, **kwargs: object
) -> None:
    frame_relation.refresh([instance.frame_id])
