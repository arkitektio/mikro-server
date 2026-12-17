"""What a new shape was made from: shapes (refined, converted, split, merged) and, when a person
judged it, the lenses they looked at.

The one reader of a shape's ``derivedFrom`` / ``judgedFrom`` and the one writer of
:class:`~core.models.AnnotationSource`. Container lineage is the coordinate graph
(``core.logic.coordinate_system.write_derivation_edges``); a shape made from a shape is
not, for the reasons the model gives -- so this module writes no edge, ever.

Everything is resolved before anything is written, as ``write_derivation_edges`` does:
a refused third source must not leave the first two behind as a half-recorded lineage.
"""

import dataclasses
import re
from collections.abc import Sequence

from django.core.exceptions import ValidationError
from kante.types import Info
from pydantic import BaseModel, ConfigDict

from core import enums, made, models
from core.creation import CreationContext
from core.scoping import for_org, get_for_org

#: A role is a literal its app picks, like a key: never a name, a channel or a count.
ROLE = re.compile(r"^[a-z][a-z0-9_]{0,99}$")


class AnnotationSourceInputModel(BaseModel):
    """One shape a new shape was made from, and how; or (judged only) a lens it was judged on."""

    model_config = ConfigDict(extra="forbid")

    annotation: str | None = None
    relation: enums.AnnotationRelation | None = None
    lens: str | None = None
    role: str | None = None
    reason: str | None = None


@dataclasses.dataclass(frozen=True)
class ResolvedSource:
    """A source shape or lens, fetched and checked, with what the link will say about it."""

    source: "models.Annotation | None"
    relation: str | None
    reason: str | None
    lens: "models.Lens | None" = None
    role: str | None = None


@dataclasses.dataclass(frozen=True)
class Origin:
    """A new shape's origin and its sources' entries, from its `derivedFrom` / `judgedFrom`."""

    origin: str
    entries: Sequence[AnnotationSourceInputModel]
    position: str


def origin_of(
    derived_from: Sequence[AnnotationSourceInputModel] | None,
    judged_from: Sequence[AnnotationSourceInputModel] | None,
    position: str = "",
) -> Origin:
    """JUDGED when `judgedFrom` is given (even empty: drawn looking at nothing named), else COMPUTED."""
    if derived_from and judged_from is not None:
        raise ValueError(
            f"`{position}derivedFrom` and `{position}judgedFrom` exclude each other: a shape is computed or judged, not both"
        )
    if judged_from is not None:
        return Origin(
            enums.OriginChoices.JUDGED.value, judged_from, f"{position}judgedFrom"
        )
    return Origin(
        enums.OriginChoices.COMPUTED.value, derived_from or [], f"{position}derivedFrom"
    )


def resolve_sources(
    info: Info,
    *,
    child_kind: str,
    entries: Sequence[AnnotationSourceInputModel],
    position: str = "derivedFrom",
    judged: bool = False,
) -> list[ResolvedSource]:
    """Fetch and check the sources one new shape names, in its declared order.

    A source is fetched as every read is (``get_for_org``): a guest names what their
    collaborations show them, and nothing of another organization resolves at all. Whether
    the caller may *draw* is the target collection's check, made by the mutation already.
    """
    if not entries:
        return []

    lenses = [entry for entry in entries if entry.lens is not None]
    entries = [entry for entry in entries if entry.lens is None]
    for entry in lenses:
        if entry.annotation is not None or entry.relation is not None:
            raise ValueError(
                f"`{position}` entry names lens {entry.lens}: a lens entry names nothing else (no annotation, no relation)"
            )
        if entry.role is not None and not ROLE.match(entry.role):
            raise ValueError(
                f"`{position}` names role {entry.role!r}: a role is a short lowercase word your app picks, like `traced_on`"
            )
    if lenses and not judged:
        raise ValueError(
            f"`{position}` names a lens: only a judged shape (`judgedFrom`) names what it was looked at. "
            "A shape a function made from data is its collection's `derivedFrom`"
        )
    for entry in entries:
        if entry.annotation is None or entry.relation is None:
            raise ValueError(
                f"`{position}` entry names a shape with its relation, or a lens: give `annotation` and `relation`, or `lens`"
            )
        if entry.role is not None:
            raise ValueError(
                f"`{position}` gives annotation {entry.annotation} a role: a role is a lens', a shape's part is its `relation`"
            )
    resolved_lenses = _resolve_lenses(info, [entry.lens for entry in lenses], position)

    relations = [entry.relation.value for entry in entries if entry.relation]
    merged = enums.AnnotationRelation.MERGED.value
    if merged in relations and (
        len(entries) < 2 or any(relation != merged for relation in relations)
    ):
        raise ValueError(
            f"`{position}` names a MERGED source, so the shape was joined from several: name every source it was joined from, each as MERGED -- at least two. "
            "A shape made from one source was REFINED, CONVERTED or SPLIT from it"
        )

    seen: set[str] = set()
    resolved: list[ResolvedSource] = []
    for entry in entries:
        try:
            source = get_for_org(models.Annotation, info, id=entry.annotation)
        except (models.Annotation.DoesNotExist, ValidationError, ValueError) as error:
            # A malformed id is as absent as an unknown one: either way there is no such shape here.
            raise ValueError(
                f"`{position}` names annotation {entry.annotation}, which does not exist or is not visible to you"
            ) from error
        if str(source.pk) in seen:
            raise ValueError(
                f"`{position}` names annotation {source.pk} more than once. One entry per source: its relation already says how the shape came from it"
            )
        seen.add(str(source.pk))

        assert entry.relation is not None  # checked above
        relation = entry.relation.value
        if (
            relation == enums.AnnotationRelation.REFINED.value
            and source.kind != child_kind
        ):
            raise ValueError(
                f"A REFINED shape is the same kind as its source, but annotation {source.pk} is a {source.kind} and the new shape a {child_kind}. "
                "A shape drawn as another kind was CONVERTED"
            )
        if (
            relation == enums.AnnotationRelation.CONVERTED.value
            and source.kind == child_kind
        ):
            raise ValueError(
                f"A CONVERTED shape is drawn as another kind than its source, but both are {child_kind}s. A shape of the same kind with better geometry was REFINED"
            )
        resolved.append(
            ResolvedSource(source=source, relation=relation, reason=entry.reason)
        )
    return resolved + [
        ResolvedSource(
            source=None,
            relation=None,
            reason=entry.reason,
            lens=lens,
            role=entry.role,
        )
        for entry, lens in zip(lenses, resolved_lenses, strict=True)
    ]


def _resolve_lenses(
    info: Info, ids: Sequence[str | None], position: str
) -> list["models.Lens"]:
    found = []
    for lens_id in ids:
        lens = for_org(models.Lens, info).filter(pk=lens_id).first()
        if lens is None:
            raise ValueError(
                f"`{position}` names lens {lens_id}, which does not exist in this organization"
            )
        if any(other.pk == lens.pk for other in found):
            raise ValueError(f"`{position}` names lens {lens_id} more than once")
        found.append(lens)
    return found


def build_links(
    child: "models.Annotation", sources: Sequence[ResolvedSource], ctx: CreationContext
) -> list["models.AnnotationSource"]:
    """The unsaved link rows for one child, in its declared order."""
    return [
        models.AnnotationSource(
            child=child,
            source=resolved.source,
            source_lens=resolved.lens,
            relation=resolved.relation,
            role=resolved.role,
            reason=resolved.reason,
            organization=ctx.organization,
            creator=ctx.user,
            **ctx.provenance_kwargs(),
        )
        for resolved in sources
    ]


def write_links(
    rows: Sequence["models.AnnotationSource"],
) -> list["models.AnnotationSource"]:
    """Insert the links of one create, in order: pk order is the declared order."""
    if not rows:
        return []
    for row in rows:
        made.stamp(row)  # no save sees a bulk write
    return models.AnnotationSource.objects.bulk_create(list(rows))
