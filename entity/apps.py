from django.apps import AppConfig


class EntityConfig(AppConfig):
    """Entities, mentions and protocols (RFC-13). Points into core; core never imports it."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "entity"
