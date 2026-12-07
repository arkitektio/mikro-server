from django.apps import AppConfig


class MetricConfig(AppConfig):
    """Retired (RFC-13: scalar datasets replace metrics). Installed only so 0003 drops its tables."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "metric"
