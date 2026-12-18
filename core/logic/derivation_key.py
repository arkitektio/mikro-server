"""Derived containers: named by their primary source and their key, never by the caller."""

import collections
import dataclasses
import re
from collections.abc import Sequence
from typing import Any

from django.apps import apps as django_apps
from django.db.models import Count, F, Model, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce
from kante.types import Info

from core.logic import folder as folder_logic
from core.logic.graph import MODEL_BY_KEY
from core.made import Keyed, Tasked
from core.scoping import for_org

#: The shortest name column a derived container has (ArrayDataset, SparseDataset).
MAX_NAME = 1000

#: The key every root carries; no app may choose it.
ROOT = "root"

#: What migration 0048 stores on a row from before keys, for the setup job to key:
#: telling a root from a derived row takes this live code, which a migration must not run.
PENDING = "backfill-pending"


def assert_derived(key: str, derived_from: Sequence[Any] | None) -> None:
    """A derived container states its key and at least one source."""
    if not key or not key.strip():
        raise ValueError(
            "A derived container needs a key: what your app calls this output"
        )
    if key in (ROOT, PENDING):
        raise ValueError(f"'{key}' is reserved: name the output")
    if len(key) > MAX_NAME // 2:
        raise ValueError(
            f"A key is a short word for the output, not {len(key)} characters: '{key[:40]}…'"
        )
    if not derived_from:
        raise ValueError(
            f"'{key}' names no source: a derived container needs at least one `derivedFrom` entry. "
            "A root is made through the plain create mutation, without a key"
        )


def derived_name(info: Info, key: str, derived_from: Sequence[Any]) -> str:
    """``<primary source name> › <key>``; just the key when the source is a bare space."""
    parent = folder_logic.parent_from_specs(info, list(derived_from))
    source = getattr(parent, "name", None) if parent is not None else None
    if not source:
        return key
    room = MAX_NAME - len(key) - len(" › ")
    if len(source) > room:
        # A long chain keeps its head: the measurement the lineage starts from.
        source = source[: room - 1] + "…"
    return f"{source} › {key}"


@dataclasses.dataclass(frozen=True)
class KeyUse:
    """One key an app release has used, over every kind it made with it."""

    app: str | None
    release: str | None
    key: str
    kinds: tuple[str, ...]
    actions: tuple[str, ...]
    count: int


def vocabulary(
    info: Info, *, app: str | None = None, release: str | None = None
) -> list[KeyUse]:
    """The keys in use here, per app release: computed from the rows, nothing stored."""
    merged: dict[tuple, dict] = {}
    for model in {m for m in MODEL_BY_KEY.values() if issubclass(m, Keyed)}:
        rows = for_org(model, info).exclude(key__in=(ROOT, PENDING))
        if app is not None:
            rows = rows.filter(creator_client__release__app__identifier=app)
        if release is not None:
            rows = rows.filter(creator_client__release__version=release)
        for row in rows.values(
            "key",
            app_id=F("creator_client__release__app__identifier"),
            version=F("creator_client__release__version"),
            action=F("created_through__action_name"),
        ).annotate(count=Count("id")):
            entry = merged.setdefault(
                (row["app_id"], row["version"], row["key"]),
                {"kinds": set(), "actions": set(), "count": 0},
            )
            entry["kinds"].add(model.__name__)
            if row["action"]:
                entry["actions"].add(row["action"])
            entry["count"] += row["count"]
    return [
        KeyUse(
            app=app_id,
            release=version,
            key=key,
            kinds=tuple(sorted(entry["kinds"])),
            actions=tuple(sorted(entry["actions"])),
            count=entry["count"],
        )
        for (app_id, version, key), entry in sorted(
            merged.items(), key=lambda item: tuple(part or "" for part in item[0])
        )
    ]


def _has_parent(row: Model) -> bool:
    from core import models
    from core.logic import graph as graph_logic

    if isinstance(row, models.ArrayDataset):
        return bool(graph_logic.derivation_edges(row))
    system = getattr(row, "coordinate_system", None)
    return bool(system and graph_logic.collection_derivation_edges(system))


def _slug(action: str | None) -> str:
    return (
        re.sub(r"[^a-z0-9]+", "_", (action or "unknown").lower()).strip("_")
        or "unknown"
    )


def backfill() -> int:
    """Keys the rows 0048 left pending: ``root``, or ``backfill-<action>-<n>`` with n
    counting a task's derived outputs in creation order. Their history takes the row's key
    (a deleted row's, ``root``). Returns the rows keyed."""
    keyed_models = sorted(
        {m for m in MODEL_BY_KEY.values() if issubclass(m, Keyed)},
        key=lambda m: m.__name__,
    )
    by_task: dict[int, list] = collections.defaultdict(list)
    updates: list[tuple[Model, str]] = []
    for model in keyed_models:
        rows = model.objects.select_related("created_through").filter(key=PENDING)
        for row in rows.iterator():
            if not _has_parent(row):
                updates.append((row, ROOT))
            elif not isinstance(row, Tasked) or row.created_through_id is None:
                updates.append((row, "backfill-unknown-0"))
            else:
                by_task[row.created_through_id].append(row)
    for rows in by_task.values():
        rows.sort(key=lambda r: (r.created_at, type(r).__name__, r.pk))
        action = _slug(rows[0].created_through.action_name)
        updates.extend((row, f"backfill-{action}-{n}") for n, row in enumerate(rows))
    for row, key in updates:
        type(row).objects.filter(pk=row.pk).update(key=key)
    for model in keyed_models:
        history = django_apps.get_model(
            model._meta.app_label, f"Historical{model.__name__}"
        )
        history.objects.filter(key=PENDING).update(
            key=Coalesce(
                Subquery(model.objects.filter(id=OuterRef("id")).values("key")[:1]),
                Value(ROOT),
            )
        )
    return len(updates)
