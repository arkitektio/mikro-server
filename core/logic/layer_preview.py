"""Building a layer, or a whole scene, without writing it: what ``previewLayer`` and ``previewScene`` answer with.

A preview is the row a ``create*Layer`` mutation WOULD write, resolved through the same
``Layer`` type -- so a client draws it from the very fields (``asAffine``, ``pathToWorld``,
the kind's render columns) it would read off a saved layer, and "keep it" is the same
create sent for real. There is no second recipe: every create writes its row through
:func:`persist_layer`, and inside :func:`previewing` that call builds the instance and
saves nothing. Everything before it -- the org scope, ``assert_renderable``,
``assert_placeable_in``, the kind's defaults -- runs unchanged, so a preview is refused
for exactly the reasons the create would be.

An unsaved instance cannot carry a primary key of its own, and every resolver that walks a
relation needs one. It gets a negative one, so it can never name a row -- :data:`PREVIEW_PK`
for the first layer of a preview, one lower for each after it -- and its one many-to-many the
resolvers read (``channel_lenses``, which an image layer's graph indexes) is answered from the
prefetch cache rather than a through table that has no row for it. A preview is never saved:
:func:`persist_layer` is the only writer here, and in preview mode it does not write.

A previewed **scene** is the same idea one level up. The scene bootstrap writes its scene
through :func:`persist_scene` and its layers through :func:`persist_layer`, so inside
:func:`previewing` it builds an unsaved scene (:data:`PREVIEW_PK`) and the unsaved layers the
policy would materialize. :func:`attach_layers` then makes them what the scene's ``layers``
relation answers, and :func:`preview_layers_of` is how the scene graph finds them. The one
thing a previewed scene does write is the lens a channel is drawn through: a lens is one row
per (container, selection), shared by every scene and owning the crop's space, so it is the
row the create would find or make, and no part of the scene.
"""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import transaction

from core import models

#: The primary key a previewed scene and the first layer of a preview carry: negative, so
#: it never names a saved row. Each further layer of one preview counts down from it.
PREVIEW_PK = -1


@dataclasses.dataclass
class Preview:
    """What one preview built: its layers, in the order they were made."""

    layers: list[models.Layer] = dataclasses.field(default_factory=list)


_preview: ContextVar[Preview | None] = ContextVar("mikro_layer_preview", default=None)


@contextmanager
def previewing() -> Iterator[Preview]:
    """Inside this, :func:`persist_layer` and :func:`persist_scene` build their rows and write nothing."""
    preview = Preview()
    token = _preview.set(preview)
    try:
        yield preview
    finally:
        _preview.reset(token)


def is_previewing() -> bool:
    """Whether the current create is a preview."""
    return _preview.get() is not None


def persist_scene(**fields: object) -> models.Scene:
    """Write a new scene row -- or, while :func:`previewing`, build the row it would be."""
    if not is_previewing():
        return models.Scene.objects.create(**fields)
    # As a row read back would carry them: a choice column holds the value, not the member.
    scene = models.Scene(
        **{
            name: value.value if isinstance(value, enum.Enum) else value
            for name, value in fields.items()
        }
    )
    scene.pk = PREVIEW_PK
    return scene


def attach_layers(scene: models.Scene, layers: Iterable[models.Layer]) -> None:
    """Make ``layers`` what a previewed scene's ``layers`` relation answers.

    There is no row to find them by, so the relation is answered from the prefetch cache,
    as a list: nothing filters or pages a preview.
    """
    vars(scene)["_prefetched_objects_cache"] = {"layers": list(layers)}


def preview_layers_of(scene: models.Scene) -> list[models.Layer] | None:
    """The unsaved layers of a previewed scene, or None for a saved one."""
    if scene.pk is None or scene.pk >= 0:
        return None
    return list(vars(scene).get("_prefetched_objects_cache", {}).get("layers", []))


def persist_layer(
    *, channel_lens_ids: Iterable[int] | None = None, **fields: object
) -> models.Layer:
    """Write a new layer row -- or, while :func:`previewing`, build the row it would be.

    ``channel_lens_ids`` is the image kind's index of the lenses its render graph names;
    the row and that index are one write, as they always were.
    """
    preview = _preview.get()
    if preview is None:
        if channel_lens_ids is None:
            return models.Layer.objects.create(**fields)
        with transaction.atomic():
            layer = models.Layer.objects.create(**fields)
            layer.channel_lenses.set(channel_lens_ids)
        return layer

    layer = models.Layer(**fields)
    layer.pk = PREVIEW_PK - len(preview.layers)
    # What `layer.channel_lenses.all()` answers for a row with no through-table entries.
    vars(layer)["_prefetched_objects_cache"] = {
        "channel_lenses": models.ArrayLens.objects.filter(
            pk__in=list(channel_lens_ids or [])
        ),
    }
    preview.layers.append(layer)
    return layer
