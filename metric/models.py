"""Retired: no models. ``UuidV7`` stays because migration 0001 references it."""

from django.db import models


class UuidV7(models.Func):
    """``uuidv7()`` (Postgres 18+): a time-ordered uuid, minted by the database."""

    function = "uuidv7"
    template = "%(function)s()"
    output_field = models.UUIDField()
