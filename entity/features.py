"""Features: the named parts of a kind a link points at (`soma`, `ais.start`), and the checks a link meets.

A kind declares its features (``EntityKind.features``); ``general``, the whole thing, is always
there. Every mention names one, and is held to the feature's linkables: what may link to it,
whether it *is* the feature (MARKS, CLASSIFIES: a shape, a mask label) or data *about* it
(MEASURES, LABELS: an image of the slice). Only an *is* link counts against its cardinality.
Curators add a feature (``add_feature``) or declare the whole list.

A linkable is a structure identifier and, for one of mikro's own, a port-style ``requires`` on
its descriptors. mikro reads only its own descriptors, so another service's identifier is
accepted bare, and a mask label (``@mikro/masklabel``) has none to require.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from arkitekt_service.service.requires import Json
from django.db.models import Count, Model, Q
from kante.types import Info

from core import models as core_models
from entity import conditions, enums, models, symbols

GENERAL = enums.GENERAL_FEATURE
FEATURE_KEY = re.compile(enums.FEATURE_KEY_PATTERN)
IDENTIFIER = re.compile(r"^@[a-z0-9_-]+/[a-z0-9_]+$")

#: A label of an instance or semantic mask: no row of its own, so no descriptors.
MASK_LABEL = "@mikro/masklabel"

_CARDINALITIES = {c.value for c in enums.FeatureCardinalityChoices}
MARKS = enums.InstanceVerbChoices.MARKS.value
CLASSIFIES = enums.ClassVerbChoices.CLASSIFIES.value

#: The implicit ``general`` feature, as a kind that declares none has it.
DEFAULT_GENERAL: dict = {
    "key": GENERAL,
    "label": "General",
    "description": "The whole thing",
    "cardinality": enums.FeatureCardinalityChoices.MANY.value,
    "linkables": [],
}


@dataclass(frozen=True)
class Requirement:
    """One stored ``{key, operator, value}``, in the shape ``requires_q`` reads."""

    key: str
    operator: str
    value: Json


def _service():  # noqa: ANN202 -- the service object; imported late, it binds the models
    from mikro_server.service import service

    return service


def declared(kind: models.EntityKind) -> list[dict]:
    """The kind's features, ``general`` first: as declared, or the default when it narrows nothing."""
    return _with_general(kind.features or [])


def _with_general(features: Sequence[dict]) -> list[dict]:
    general = next((f for f in features if f["key"] == GENERAL), None)
    rest = [f for f in features if f["key"] != GENERAL]
    narrowed = {k: v for k, v in (general or {}).items() if v is not None}
    return [{**DEFAULT_GENERAL, **narrowed}, *rest]


def feature_of(
    kind: models.EntityKind, key: str, features: Sequence[dict] | None = None
) -> dict:
    """The declared feature of this key (of ``features``, when given, as the kind would declare them); refused, naming the declared ones, when there is none."""
    features = _with_general((kind.features or []) if features is None else features)
    found = next((f for f in features if f["key"] == key), None)
    if found is None:
        keys = ", ".join(f["key"] for f in features)
        raise ValueError(
            f"{kind.key} has no feature `{key}`: it declares {keys}. A curator adds features with `setKindFeatures`"
        )
    return found


# --- declaring ------------------------------------------------------------------------------


def _requirements(linkable: dict) -> list[Requirement]:
    return [
        Requirement(key=r["key"], operator=r["operator"], value=r.get("value"))
        for r in linkable.get("requires") or []
    ]


def _check_linkable(feature: str, linkable: dict) -> None:
    identifier = linkable.get("identifier") or ""
    if not IDENTIFIER.match(identifier):
        raise ValueError(
            f"`{feature}` links {identifier!r}: an identifier is `@<service>/<model>`, e.g. `@mikro/annotation`"
        )
    requirements = _requirements(linkable)
    if not requirements:
        return
    structure = _service().structure_for(identifier)
    if structure is None or not isinstance(structure.model, type):
        raise ValueError(
            f"`{feature}` requires descriptors of {identifier}, which mikro cannot read: link it without `requires`"
        )
    # Refuses a key the structure does not declare and a malformed constraint, as a filter would.
    _service().requires(structure.model, requirements)


def check_declarations(features: Sequence[dict]) -> None:
    """Keys well formed and unique, parents declared before their parts, cardinalities and linkables valid."""
    seen: set[str] = set()
    for feature in features:
        key = feature.get("key") or ""
        if not FEATURE_KEY.match(key):
            raise ValueError(
                f"A feature key is a lowercase word or a dotted path (`soma`, `ais.start`), not {key!r}"
            )
        if key in seen:
            raise ValueError(f"The feature `{key}` is declared twice")
        if key.startswith(f"{GENERAL}."):
            raise ValueError(
                f"`{key}`: `{GENERAL}` is the whole thing and has no parts; declare `{key.split('.', 1)[1]}`"
            )
        parent = key.rpartition(".")[0]
        if parent and parent not in seen:
            raise ValueError(
                f"`{key}` is part of `{parent}`: declare `{parent}` before it"
            )
        if feature.get("cardinality", "MANY") not in _CARDINALITIES:
            raise ValueError(
                f"`{key}` has the cardinality {feature.get('cardinality')!r}: ONE or MANY"
            )
        for linkable in feature.get("linkables") or []:
            _check_linkable(key, linkable)
        seen.add(key)


def _links(kind: models.EntityKind, key: str) -> tuple[Q, Q]:
    """Every link naming this feature: instance mentions of the kind's entities, and class mentions of the kind."""
    return Q(entity__kind=kind, feature=key), Q(kind=kind, feature=key)


def _symbol(given: str | dict | None, held: dict | None) -> dict | None:
    """A feature's symbol as stored (source, hash, tree); a source it already has is not parsed again."""
    source = given.get("source") if isinstance(given, dict) else given
    if not source:
        return None
    if held and held.get("source") == source:
        return held
    tree, digest = symbols.parse(source)
    return {"source": source, "hash": digest, "tree": tree}


def set_kind_features(kind: models.EntityKind, features: list[dict]) -> None:
    """Declare a kind's features. One still named by a link stays, and the links a feature holds keep fitting it."""
    held = {f["key"]: f.get("symbol") for f in kind.features or []}
    normalized = [
        {
            "key": f["key"],
            "label": f.get("label") or None,
            "description": f.get("description") or None,
            "cardinality": f.get("cardinality") or "MANY",
            "linkables": [
                {
                    "identifier": linkable["identifier"],
                    "requires": [
                        {
                            "key": r["key"],
                            "operator": r["operator"],
                            "value": r.get("value"),
                        }
                        for r in linkable.get("requires") or []
                    ],
                }
                for linkable in f.get("linkables") or []
            ],
            "symbol": _symbol(f.get("symbol"), held.get(f["key"])),
            "when": conditions.normalize(f.get("when"), kind.organization_id),  # pyright: ignore[reportAttributeAccessIssue]
        }
        for f in features
    ]
    check_declarations(normalized)
    new = {f["key"]: f for f in normalized}
    dropped = {f["key"] for f in declared(kind)} - set(new) - {GENERAL}
    for key in sorted(dropped):
        named = (
            models.InstanceMention.objects.filter(
                entity__kind=kind, feature=key
            ).exists()
            or models.ClassMention.objects.filter(kind=kind, feature=key).exists()
        )
        if named:
            raise ValueError(
                f"Links name `{key}` of {kind.key}; delete them before dropping the feature"
            )
    stated = {f["key"] for f in normalized}
    for key in sorted(stated):
        feature = feature_of(kind, key, normalized)
        instance, klass = _links(kind, key)
        for mention in models.InstanceMention.objects.filter(instance).select_related(
            "anchor", "annotation", "scalar"
        ):
            check_fits(feature, kind, _place_of(mention))
        for mention in models.ClassMention.objects.filter(klass).select_related(
            "anchor", "annotation"
        ):
            check_fits(feature, kind, _place_of(mention))
        if feature["cardinality"] == enums.FeatureCardinalityChoices.ONE.value:
            crowded = (
                models.InstanceMention.objects.filter(instance, verb=MARKS)
                .values("entity")
                .order_by()
                .annotate(n=Count("id"))
                .filter(n__gt=1)
                .values_list("entity", flat=True)[:5]
            )
            if crowded:
                raise ValueError(
                    f"Entities {', '.join(map(str, crowded))} have several `{key}`; it can only be ONE once they have one each"
                )
    kind.features = normalized
    kind.save(update_fields=["features"])


def add_feature(kind: models.EntityKind, feature: dict) -> dict:
    """Add one feature to a kind's list: refused when the kind has one of its key."""
    key = feature.get("key") or ""
    if any(f["key"] == key for f in declared(kind)):
        raise ValueError(f"{kind.key} already has the feature `{key}`: pick it")
    set_kind_features(kind, [*(kind.features or []), feature])
    return feature_of(kind, key)


# --- linking --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Place:
    """What a link points from, as a feature's linkables judge it: an identifier and, for mikro's own, its row.

    A place not made yet (the shape about to be drawn) has no row; ``descriptors`` then say what
    it will be, and a linkable's ``requires`` is judged on them.
    """

    identifier: str
    row: Model | None
    name: str
    descriptors: dict[str, Json] | None = None


def place_of(name: str, fields: dict) -> Place:
    """The place a mention's source fields name."""
    if name == "annotation":
        return Place("@mikro/annotation", fields["annotation"], "this shape")
    if name == "segmentation":
        return Place(MASK_LABEL, None, f"mask label {fields['label']}")
    if name == "scalar":
        return Place("@mikro/scalardataset", fields["scalar"], "this scalar")
    anchor: core_models.CoordinateAnchor = fields["anchor"]
    for attribute, identifier in (
        ("dataset", "@mikro/arraydataset"),
        ("table", "@mikro/tabledataset"),
        ("sparse", "@mikro/sparsedataset"),
    ):
        container = getattr(anchor, attribute, None)
        if container is not None:
            return Place(identifier, container, "this dataset")
    return Place("@mikro/coordinateanchor", anchor, "this anchor")


def _place_of(mention: models.InstanceMention | models.ClassMention) -> Place:
    if getattr(mention, "annotation_id", None) is not None:
        return place_of("annotation", {"annotation": mention.annotation})
    if getattr(mention, "segmentation_id", None) is not None:
        return place_of("segmentation", {"label": mention.label})
    if getattr(mention, "scalar_id", None) is not None:
        return place_of("scalar", {"scalar": mention.scalar})  # type: ignore[attr-defined]
    return place_of("anchor", {"anchor": mention.anchor})


def _fits_linkable(place: Place, linkable: dict) -> bool:
    if linkable["identifier"] != place.identifier:
        return False
    requirements = _requirements(linkable)
    if not requirements:
        return True
    if place.row is None:
        if place.descriptors is None:
            return False
        stated = place.descriptors
        return all(_holds(stated, requirement) for requirement in requirements)
    model = type(place.row)
    return (
        model._default_manager.filter(pk=place.row.pk)  # type: ignore[attr-defined]
        .filter(_service().requires(model, requirements))
        .exists()
    )


def _contains(have: Json, want: Json) -> bool:
    """JSONB containment (``@>``) of one stored value, as ``requires_q`` asks it in SQL."""
    if isinstance(have, dict) and isinstance(want, dict):
        return all(k in have and _contains(have[k], v) for k, v in want.items())
    if isinstance(have, list) and isinstance(want, list):
        return all(any(_contains(h, w) for h in have) for w in want)
    if isinstance(have, bool) or isinstance(want, bool):
        return type(have) is type(want) and have == want
    return have == want


def _holds(descriptors: dict[str, Json], requirement: Requirement) -> bool:
    """One requirement against descriptors held in hand: what ``requires_q`` asks of a stored row."""
    key, value, operator = requirement.key, requirement.value, requirement.operator
    present = key in descriptors
    have = descriptors.get(key)
    if operator in ("EQUALS", "MATCHES"):
        return present and _contains(have, value)
    if operator == "NOT_EQUALS":
        return present and not _contains(have, value)
    if operator in ("IN", "NOT_IN"):
        members = value if isinstance(value, list) else []
        hit = present and any(_contains(have, member) for member in members)
        return hit if operator == "IN" else present and not hit
    if operator == "CONTAINS":
        return present and _contains(have, [value])
    if operator == "EXISTS":
        return present if value is not False else not present
    if not present or isinstance(have, bool) or not isinstance(have, (int, float)):
        return False
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return have >= value if operator == "GTE" else have <= value


def _spelled(linkable: dict) -> str:
    requirements = linkable.get("requires") or []
    if not requirements:
        return linkable["identifier"]
    said = ", ".join(
        f"{r['key']} {r['operator']} {r.get('value')!r}" for r in requirements
    )
    return f"{linkable['identifier']} ({said})"


def fits(feature: dict, place: Place) -> bool:
    """Whether a place may link to the feature: one of its linkables fits. No linkables take anything."""
    linkables = feature.get("linkables") or []
    return not linkables or any(
        _fits_linkable(place, linkable) for linkable in linkables
    )


def when_of(declared: Sequence[dict], key: str) -> dict | None:
    """The ``when`` that holds for ``key``: its own, else its nearest parent's (`ais.start` follows `ais`)."""
    by_key = {f["key"]: f for f in declared}
    while key:
        when = (by_key.get(key) or {}).get("when")
        if when:
            return when
        key = key.rpartition(".")[0]
    return None


def declares_shape(feature: dict, annotation_kind: str) -> bool:
    """Whether the feature SAYS a shape of this kind (`POINT`) may be it: a `@mikro/annotation` linkable requiring `@mikro/annotation_kind` of it. Taking anything is not saying so."""
    from mikro_server.vocabulary import ANNOTATION_KIND

    stated: dict[str, Json] = {ANNOTATION_KIND: annotation_kind}
    for linkable in feature.get("linkables") or []:
        if linkable["identifier"] != "@mikro/annotation":
            continue
        shaped = [r for r in _requirements(linkable) if r.key == ANNOTATION_KIND]
        if shaped and all(_holds(stated, r) for r in shaped):
            return True
    return False


def check_fits(feature: dict, kind: models.EntityKind, place: Place) -> None:
    """Refuse a place the feature does not take: none of its linkables fits. No linkables take anything."""
    linkables = feature.get("linkables") or []
    if fits(feature, place):
        return
    takes = "; ".join(_spelled(linkable) for linkable in linkables)
    raise ValueError(
        f"`{feature['key']}` of {kind.key} takes {takes}, and {place.name} ({place.identifier}) is none of them"
    )


def check_link(
    *,
    kind: models.EntityKind,
    feature: str,
    verb: str,
    name: str,
    fields: dict,
    entity: models.Entity | None = None,
    info: Info | None = None,
) -> None:
    """Refuse a link to an undeclared feature or from a place it does not take; for an *is* link also a second ONE, or a thing its ruled ``when`` does not hold for."""
    declaration = feature_of(kind, feature)
    check_fits(declaration, kind, place_of(name, fields))
    if verb not in enums.IS_VERBS:
        return
    if info is not None and entity is not None:
        conditions.check(info, kind, feature, when_of(declared(kind), feature), entity)
    if (
        entity is None
        or declaration["cardinality"] != enums.FeatureCardinalityChoices.ONE.value
    ):
        return
    taken = (
        models.InstanceMention.objects.filter(
            entity=entity, feature=feature, verb=MARKS
        )
        .exclude(_same_place(name, fields))
        .first()
    )
    if taken is not None:
        raise ValueError(
            f"'{entity.name}' already has its `{feature}` (mention {taken.pk}); it has one, so delete that link first"
        )


def _same_place(name: str, fields: dict) -> Q:
    if name == "segmentation":
        return Q(segmentation=fields["segmentation"], label=fields["label"])
    return Q(**{name: fields[name]})
