"""Derived containers: named by their primary source and their key, never by the caller."""

import dataclasses
from collections.abc import Sequence
from typing import Any

from django.db.models import Count, F
from kante.types import Info

from core.logic import folder as folder_logic
from core.logic.graph import MODEL_BY_KEY
from core.made import Keyed
from core.scoping import for_org

#: The shortest name column a derived container has (ArrayDataset, SparseDataset).
MAX_NAME = 1000


def assert_derived(key: str, derived_from: Sequence[Any] | None) -> None:
    """A derived container states its key and at least one source."""
    if not key or not key.strip():
        raise ValueError(
            "A derived container needs a key: what your app calls this output"
        )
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
        rows = for_org(model, info).filter(key__isnull=False)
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
