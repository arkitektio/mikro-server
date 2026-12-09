"""Kind tags: the words a kind is filed under (`antibody`, `virus`, `fixative`).

Kinds are flat (no `is_a`), so a tag is how "any antibody" is said: a protocol role
admitting the tag takes an entity of every kind carrying it, kinds tagged later included.
"""

from collections import Counter

import strawberry
from kante.types import Info

from core.scoping import for_org
from entity import enums, models

#: The longest tag.
MAX_TAG = 64


def normalized(tags: object) -> list[str]:
    """Tags as stored: lowercase, single-spaced, each once, in the order given."""
    out: list[str] = []
    for raw in tags if isinstance(tags, (list, tuple)) else []:
        tag = " ".join(str(raw).split()).lower()
        if not tag:
            continue
        if len(tag) > MAX_TAG:
            raise ValueError(f"A tag is at most {MAX_TAG} characters, not {tag!r}")
        if tag not in out:
            out.append(tag)
    return out


def set_tags(kind: models.EntityKind, tags: list[str], *, add: bool = False) -> None:
    """Replace a kind's tags (or, `add`, add to them)."""
    kind.tags = normalized([*kind.tags, *tags] if add else tags)
    kind.save(update_fields=["tags"])


@strawberry.type(description="A word kinds are filed under, and how many carry it")
class KindTag:
    tag: str
    kinds: int = strawberry.field(description="How many kinds carry it")


async def kind_tags(
    info: Info,
    search: str | None = None,
    categories: list[enums.KindCategory] | None = None,
) -> list[KindTag]:
    """The organization's kind tags, most used first: what a role can admit besides kinds."""
    kinds = for_org(models.EntityKind, info).exclude(tags=[])
    if categories:
        kinds = kinds.filter(category__in=[c.value for c in categories])
    counts: Counter[str] = Counter()
    async for filed in kinds.values_list("tags", flat=True):
        counts.update(filed)
    needle = (search or "").strip().lower()
    return [
        KindTag(tag=tag, kinds=n)
        for tag, n in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        if needle in tag
    ]
