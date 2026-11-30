"""Coordinate graphs kept across query requests, retired by the writes that touch them.

Every entry is tagged with what it was built from: the coordinate systems it walked
(``("cs", pk)``) and, for a scene graph, its scene (``("scene", pk)``). A graph only changes
when one of those does -- a new edge must touch a system the graph holds to reach into it --
so a committed write names its tags and only entries sharing one go.

Writes append their tags to one log in the shared cache (redis); a worker reads it at a
request's first graph and drops its own matching entries. One log, not one per organization:
a shared space can sit in another organization's graph, and the tags already do the
targeting. A gap in the log (trimmed, flushed) drops everything instead. Only queries use
shared entries: a mutation must see its own uncommitted writes.
"""

import logging
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass
from typing import Any, TypeVar

from django.conf import settings
from django.core.cache import caches
from django.db import transaction
from graphql import OperationType
from kante.types import Info

logger = logging.getLogger(__name__)

T = TypeVar("T")
Tag = tuple[str, int]

_ALIAS = "graph"
_LOG_TTL = 3600
#: More unread log entries than this and a worker starts over.
_MAX_READ = 500
#: Per process. A big world's graph is megabytes.
_MAX_ENTRIES = 64


@dataclass
class _Entry:
    value: Any
    tags: Callable[[Any], set[Tag]]


_lock = threading.Lock()
_entries: OrderedDict[tuple, _Entry] = OrderedDict()
#: The last log entry applied here, and what the recent ones were (None = everything).
_seen: int | None = None
_applied: deque[tuple[int, set[Tag] | None]] = deque(maxlen=_MAX_READ)
_epoch_seen: object = None
_warned = False


def _enabled() -> bool:
    return getattr(settings, "MIKRO_GRAPH_CACHE", True)


def _warn(message: str) -> None:
    global _warned
    if not _warned:
        _warned = True
        logger.warning(message)


# --- reading -----------------------------------------------------------------------------


def _drop(tags: set[Tag] | None) -> None:
    """Drop the entries sharing a tag; all of them for None. Holds `_lock`."""
    if tags is None:
        _entries.clear()
        return
    for key in list(_entries):
        entry = _entries[key]
        if entry.tags(entry.value) & tags:
            del _entries[key]


def _sync() -> None:
    """Apply what the log holds since this worker last read it. Holds `_lock`."""
    global _seen, _epoch_seen
    cache = caches[_ALIAS]
    epoch = cache.get("epoch")
    if epoch != _epoch_seen:
        _entries.clear()
        _epoch_seen = epoch
    current = cache.get("seq")
    if current is None:
        # Restarts past every number it ever held, so a flush reads as a gap.
        cache.add("seq", time.time_ns(), timeout=None)
        current = cache.get("seq")
    seen, _seen = _seen, current
    if seen is None or current == seen:
        return
    if current < seen or current - seen > _MAX_READ:
        _drop(None)
        _applied.append((current, None))
        return
    keys = [f"log:{n}" for n in range(seen + 1, current + 1)]
    found = cache.get_many(keys)
    union: set[Tag] | None = set()
    for n, key in enumerate(keys, start=seen + 1):
        tags = {tuple(tag) for tag in found[key]} if key in found else None
        _applied.append((n, tags))
        union = None if union is None or tags is None else union | tags
    # One pass over the entries, however many writes arrived.
    _drop(union)


def _touched_since(since: int | None, tags: set[Tag]) -> bool:
    """Whether anything applied after `since` touches `tags`; True when unknowable. Holds `_lock`."""
    if since is None:
        return True
    if _seen == since:
        return False
    if not _applied or _applied[0][0] > since + 1:
        return True
    return any(
        n > since and (touched is None or bool(touched & tags))
        for n, touched in _applied
    )


def _forget() -> None:
    """Whatever was missed while the log is unreadable is unknowable: start over."""
    global _seen
    with _lock:
        _entries.clear()
        _seen = None


def _is_query(info: Info) -> bool:
    operation = getattr(info, "operation", None)
    return getattr(operation, "operation", None) == OperationType.QUERY


def shared(
    info: Info,
    key: Hashable,
    build: Callable[[], T],
    tags: Callable[[T], set[Tag]],
) -> T:
    """`build()` once while nothing it was built from changes, for queries; every time otherwise.

    `tags(value)` names what the value was built from. It is asked when a write arrives, so a
    graph that widened lazily is judged by what it holds then.
    """
    if not _enabled() or not _is_query(info):
        return build()
    organization = getattr(info.context.request, "organization", None)
    org = organization.pk if organization is not None else None
    full = (org, key)
    loaders = getattr(info.context, "_loaders", None)
    try:
        with _lock:
            if loaders is None or not loaders.get("graph_cache_synced"):
                _sync()
                if loaders is not None:
                    loaders["graph_cache_synced"] = True
            if full in _entries:
                _entries.move_to_end(full)
                return _entries[full].value
            built_at = (_seen, _epoch_seen)
    except Exception as error:
        _forget()
        _warn(f"graph cache log unreadable, graphs are per request: {error}")
        return build()

    value = build()
    with _lock:
        seen, epoch = built_at
        if epoch == _epoch_seen and not _touched_since(seen, tags(value)):
            _entries[full] = _Entry(value, tags)
            while len(_entries) > _MAX_ENTRIES:
                _entries.popitem(last=False)
        # Else a write landed while this was built and may predate it: used once, not kept.
    return value


# --- writing -----------------------------------------------------------------------------


def invalidate_on_commit(tags: Iterable[Tag]) -> None:
    """Retire, once the transaction commits, the entries built from any of `tags`."""
    tags = set(tags)
    if not tags or not _enabled():
        return
    connection = transaction.get_connection()
    pending: set[Tag] | None = getattr(connection, "_graph_cache_pending", None)
    if pending is None:
        pending = connection._graph_cache_pending = set()
    pending |= tags
    if not any(entry[1] is _flush for entry in connection.run_on_commit):
        transaction.on_commit(_flush)


def _flush() -> None:
    connection = transaction.get_connection()
    tags: set[Tag] = getattr(connection, "_graph_cache_pending", None) or set()
    connection._graph_cache_pending = set()
    if tags:
        invalidate(tags)


def invalidate(tags: Iterable[Tag]) -> None:
    """Retire the entries built from any of `tags`, here now and in every worker at its next sync."""
    tags = set(tags)
    with _lock:
        _drop(tags)
    try:
        cache = caches[_ALIAS]
        try:
            seq = cache.incr("seq")
        except ValueError:
            cache.add("seq", time.time_ns(), timeout=None)
            seq = cache.incr("seq")
        cache.set(f"log:{seq}", [list(tag) for tag in tags], timeout=_LOG_TTL)
    except Exception as error:
        _warn(f"graph cache log not written: {error}")


def invalidate_all() -> None:
    """Retire every entry in every worker: for writes that fire no signals."""
    with _lock:
        _entries.clear()
    try:
        cache = caches[_ALIAS]
        try:
            cache.incr("epoch")
        except ValueError:
            cache.set("epoch", time.time_ns(), timeout=None)
    except Exception as error:
        _warn(f"graph cache epoch not bumped: {error}")


def graph_models() -> tuple[type, ...]:
    """The rows a coordinate graph is built from; their subclasses too."""
    from core import models
    from core.logic import graph as graph_logic

    return (
        models.Transformation,
        models.TransformationField,
        models.CoordinateSystem,
        models.Axis,
        models.CoordinateAnchor,
        models.Lens,
        models.Layer,
        models.Scene,
        *(container.model for container in graph_logic.CONTAINERS),
    )


def tags_of_write(instance: object) -> set[Tag]:
    """What a saved or deleted row touches, if a graph is built from rows like it."""
    from core import models

    if isinstance(instance, models.Transformation):
        return {("cs", pk) for pk in (instance.input_id, instance.output_id) if pk}
    if isinstance(instance, models.TransformationField):
        ends = (
            models.Transformation.objects.filter(pk=instance.transformation_id)
            .values_list("input_id", "output_id")
            .first()
        )
        return {("cs", pk) for pk in ends or () if pk}
    if isinstance(instance, models.CoordinateSystem):
        return {("cs", instance.pk)}
    if isinstance(instance, models.Scene):
        return {("scene", instance.pk)} | (
            {("cs", instance.world_id)} if instance.world_id else set()
        )
    if isinstance(instance, models.Layer):
        return {("scene", instance.scene_id)}
    if isinstance(instance, models.CoordinateAnchor):
        if instance.dataset_id:
            owner = models.ArrayDataset.objects.filter(pk=instance.dataset_id)
        elif instance.table_id:
            owner = models.TableDataset.objects.filter(pk=instance.table_id)
        else:
            return set()
        system = owner.values_list("coordinate_system_id", flat=True).first()
        return {("cs", system)} if system else set()
    if isinstance(instance, graph_models()):
        system = getattr(instance, "coordinate_system_id", None)
        return {("cs", system)} if system else set()
    return set()
