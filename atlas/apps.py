from django.apps import AppConfig


class AtlasConfig(AppConfig):
    """Atlases (RFC-14). Points into core; core never imports it."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "atlas"

    def ready(self) -> None:
        from atlas import signals  # noqa: F401 -- connects the receivers
