"""Entities, mentions and protocol events: the writes and the tree walks (RFC-13)."""

import dataclasses
import datetime
import json
import re
from collections.abc import Iterable, Sequence
from typing import Any

from django.db import IntegrityError, connection, transaction
from django.db.models import Q, QuerySet
from kante.types import Info

from core import enums as core_enums
from core import models as core_models
from core.creation import CreationContext
from core.logic import coordinate_system as coordinate_system_logic
from core.scoping import for_org, get_for_org
from entity import enums, features, models

#: A kind key: one word.
KIND_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")

#: How deep a `part_of` walk goes: animal -> region -> slice -> cell is four.
MAX_TREE_DEPTH = 16

_PARAMETER_TYPES = {
    "FLOAT": (int, float),
    "INT": (int,),
    "STRING": (str,),
    "BOOL": (bool,),
    "CHOICE": (str,),
    "DATE": (str,),
}


# --- kinds and entities ------------------------------------------------------------------


OTHER = enums.KindCategoryChoices.OTHER.value


def _categorized(kind: models.EntityKind, category: str | None) -> models.EntityKind:
    """A kind still OTHER takes the first category asked for; a set one never changes here. Asking OTHER asks nothing."""
    if category in (None, OTHER) or kind.category == category:
        return kind
    if kind.category != OTHER:
        raise ValueError(
            f"The kind {kind.key} is a {kind.category}, not a {category}; change it with `updateEntityKind`"
        )
    models.EntityKind.objects.filter(pk=kind.pk).update(category=category)
    kind.refresh_from_db(fields=["category"])
    return kind


#: Peaks outside this window (pm) are a typo or the wrong unit, not a fluorophore.
PEAK_WINDOW = (200_000, 1_500_000)
FLUORESCES = enums.BehaviourTypeChoices.FLUORESCES.value


def set_reagent_facts(
    info: Info, kind: models.EntityKind, facts: dict, *, fill_only: bool
) -> models.EntityKind:
    """Set a kind's behaviours, structure and database entries. ``facts`` holds only what was given; ``None`` clears.

    ``fill_only`` (ensuring a kind): behaviours and entries are added, an unset value is set, a different one refused.
    Otherwise a given list replaces the old one.
    """
    changed = []
    for name, value in facts.items():
        if name == "behaviours":
            _set_behaviours(info, kind, value or [], add=fill_only)
            continue
        if name == "identifiers":
            _set_identifiers(kind, value or [], add=fill_only)
            continue
        if name == "smiles" and value is not None:
            value = value.strip()
            if not value or any(c.isspace() for c in value):
                raise ValueError("A SMILES is one word without spaces, e.g. 'CCO'")
        current = getattr(kind, name)
        if current == value:
            continue
        if fill_only and current is not None:
            raise ValueError(
                f"The kind {kind.key} already has another {name.replace('_', ' ')}; change it with `updateEntityKind`"
            )
        setattr(kind, name, value)
        changed.append(name)
    if changed:
        kind.save(update_fields=changed)
    return kind


def _set_identifiers(kind: models.EntityKind, entries: list, *, add: bool) -> None:
    wanted = {(e.source.value, e.accession.strip()) for e in entries}
    if any(not accession for _, accession in wanted):
        raise ValueError("An identifier needs its accession, e.g. PubChem CID '2954'")
    if not add:
        for row in models.KindIdentifier.objects.filter(kind=kind):
            if (row.source, row.accession) not in wanted:
                row.delete()
    models.KindIdentifier.objects.bulk_create(
        [models.KindIdentifier(kind=kind, source=s, accession=a) for s, a in wanted],
        ignore_conflicts=True,
    )


def fluoresces(kind: models.EntityKind) -> bool:
    return kind.behaviours.filter(type=FLUORESCES).exists()  # pyright: ignore[reportAttributeAccessIssue]


def _behaviour_key(info: Info, kind: models.EntityKind, spec: dict) -> tuple:
    """A behaviour as `(type, target id, excitation, emission)`, checked."""
    type_ = spec["type"]
    if type_ == FLUORESCES:
        for name in ("excitation", "emission"):
            value = spec.get(name)
            if value is not None and not PEAK_WINDOW[0] <= value <= PEAK_WINDOW[1]:
                raise ValueError(f"An {name} peak lies between 200 and 1500 nm")
        if spec.get("emission") is None:
            raise ValueError(f"{kind.key} fluoresces: give at least its emission peak")
        return (type_, None, spec.get("excitation"), spec["emission"])
    if type_ in enums.ENTITY_FIELD_BEHAVIOURS:
        return (type_, None, None, None)
    target = get_for_org(models.EntityKind, info, pk=spec["target"])
    if target.pk == kind.pk:
        raise ValueError(f"{kind.key} cannot {type_.lower().rstrip('s')} itself")
    return (type_, target.pk, None, None)


def _set_behaviours(
    info: Info, kind: models.EntityKind, specs: list[dict], *, add: bool
) -> None:
    """Add these behaviours, or (not ``add``) make them all it does. A fluorophore something relies on keeps fluorescing."""
    wanted = {_behaviour_key(info, kind, spec) for spec in specs}
    rows = models.KindBehaviour.objects.filter(kind=kind)
    have = {(r.type, r.target_id, r.excitation, r.emission): r for r in rows}
    glows = {key for key in have if key[0] == FLUORESCES}
    if add and glows and any(k[0] == FLUORESCES and k not in glows for k in wanted):
        # Two sources disagreeing on its peaks: one is wrong, not a second fluorescence.
        raise ValueError(
            f"{kind.key} already fluoresces at other peaks; change them with `updateEntityKind`"
        )
    if not add:
        stale = [r.pk for key, r in have.items() if key not in wanted]
        if stale and not any(key[0] == FLUORESCES for key in wanted):
            relied = models.ClassMention.objects.filter(kind=kind, verb="DETECTS")
            borne = models.KindBehaviour.objects.filter(target=kind, type="BEARS")
            if fluoresces(kind) and (relied.exists() or borne.exists()):
                raise ValueError(
                    f"Channels or reagents rely on {kind.key} as a fluorophore; it keeps fluorescing"
                )
        dropped = {str(key[0]) for key in have if key not in wanted}
        _check_fields_unheld(kind, dropped & enums.ENTITY_FIELD_BEHAVIOURS)
        models.KindBehaviour.objects.filter(pk__in=stale).delete()
    models.KindBehaviour.objects.bulk_create(
        [
            models.KindBehaviour(
                kind=kind, type=t, target_id=target, excitation=ex, emission=em
            )
            for t, target, ex, em in wanted - set(have)
        ]
    )


def _check_fields_unheld(kind: models.EntityKind, dropped: set[str]) -> None:
    """A kind keeps EXPIRES or CARRIES while any of its entities holds the field."""
    entities = models.Entity.objects.filter(kind=kind)
    if "EXPIRES" in dropped and entities.filter(expires_on__isnull=False).exists():
        raise ValueError(
            f"Entities of {kind.key} have an expiry date; clear them before it stops expiring"
        )
    if (
        "CARRIES" in dropped
        and models.CarriedKind.objects.filter(entity__kind=kind).exists()
    ):
        raise ValueError(
            f"Entities of {kind.key} carry kinds of their own; clear them before it stops carrying"
        )


def has_behaviour(kind: models.EntityKind, type_: str) -> bool:
    return models.KindBehaviour.objects.filter(kind=kind, type=type_).exists()


#: An entity field left as it is.
KEEP: Any = object()


def set_entity_fields(
    info: Info,
    entity: models.Entity,
    *,
    expires_on: datetime.date | None = KEEP,
    carries: list[str] | None = None,
) -> None:
    """Set the fields its kind's behaviours give it: an expiry (``None`` clears), the kinds it carries (replaces the list)."""
    kind = entity.kind
    if expires_on is not KEEP:
        if expires_on is not None and not has_behaviour(kind, "EXPIRES"):
            raise ValueError(
                f"{kind.key} does not expire: give the kind the EXPIRES behaviour first"
            )
        entity.expires_on = expires_on
        entity.save(update_fields=["expires_on"])
    if carries is not None:
        if carries and not has_behaviour(kind, "CARRIES"):
            raise ValueError(
                f"{kind.key} carries nothing of its own: give the kind the CARRIES behaviour first"
            )
        wanted = {get_for_org(models.EntityKind, info, pk=pk).pk for pk in carries}
        if kind.pk in wanted:
            raise ValueError(f"{entity.name} cannot carry its own kind")
        models.CarriedKind.objects.filter(entity=entity).exclude(
            kind_id__in=wanted
        ).delete()
        models.CarriedKind.objects.bulk_create(
            [models.CarriedKind(entity=entity, kind_id=pk) for pk in wanted],
            ignore_conflicts=True,
        )


def ensure_kind(
    info: Info,
    key: str,
    label: str | None = None,
    description: str | None = None,
    category: str | None = None,
) -> models.EntityKind:
    """The organization's kind of this key, made on first ask."""
    if not KIND_KEY.match(key):
        raise ValueError(
            f"A kind key is one word (`Cell`, `PyramidalCell`), not {key!r}; put prose in `label`"
        )
    ctx = CreationContext.from_info(info)
    kind = models.EntityKind.objects.filter(
        organization=ctx.organization, key=key
    ).first()
    if kind is not None:
        return _categorized(kind, category)
    try:
        with transaction.atomic():
            return models.EntityKind.objects.create(
                organization=ctx.organization,
                key=key,
                label=label or key,
                description=description,
                category=category or OTHER,
                creator=ctx.user,
            )
    except IntegrityError:
        kind = models.EntityKind.objects.get(organization=ctx.organization, key=key)
        return _categorized(kind, category)


def resolve_region(
    info: Info, *, id: str | None = None, key: str | None = None
) -> models.EntityKind | None:
    """A REGION kind by id or key (made on first ask), or None when neither is given."""
    region = enums.KindCategoryChoices.REGION.value
    if id is None and key is None:
        return None
    if id is not None and key is not None:
        raise ValueError("Name a region by `region` (its id) or `regionKey`, not both")
    if key is not None:
        return ensure_kind(info, key, category=region)
    kind = get_for_org(models.EntityKind, info, pk=id)
    return _categorized(kind, region)


def resolve_kind(
    info: Info, *, id: str | None = None, key: str | None = None
) -> models.EntityKind:
    if (id is None) == (key is None):
        raise ValueError("Name a kind by `kind` (its id) or `kindKey`, exactly one")
    if id is not None:
        return get_for_org(models.EntityKind, info, pk=id)
    return ensure_kind(info, key)  # type: ignore[arg-type]


def org_kinds(info: Info, ids: Iterable[object], what: str) -> list[models.EntityKind]:
    """The organization's kinds by id, each once, in order: a reference names a kind, it never makes one."""
    wanted = list(dict.fromkeys(str(i) for i in ids))
    found = {
        str(kind.pk): kind
        for kind in models.EntityKind.objects.filter(
            organization_id=info.context.request.organization.id,
            pk__in=[i for i in wanted if i.isdigit()],
        )
    }
    missing = [i for i in wanted if i not in found]
    if missing:
        raise ValueError(f"{what}: there is no kind {', '.join(missing)}")
    return [found[i] for i in wanted]


def kinds_by_id(ids: Iterable[object]) -> dict[str, models.EntityKind]:
    """Stored kind ids to their kinds, in one query; a deleted one is left out."""
    wanted = {str(i) for i in ids if str(i).isdigit()}
    if not wanted:
        return {}
    return {str(k.pk): k for k in models.EntityKind.objects.filter(pk__in=wanted)}


def kind_keys(ids: Iterable[object]) -> list[str]:
    """Stored kind ids as their keys, for a sentence; a deleted one reads as its id."""
    ids = [str(i) for i in ids]
    known = kinds_by_id(ids)
    return [known[i].key if i in known else f"kind {i}" for i in ids]


def create_entity(
    info: Info,
    *,
    kind: models.EntityKind,
    name: str,
    part_of: str | None = None,
    frame: str | None = None,
    reference: str | None = None,
    description: str | None = None,
    attributes: dict | None = None,
) -> models.Entity:
    """A new entity, or the one already holding ``reference`` (whose kind must agree; given attributes fill, never overwrite)."""
    ctx = CreationContext.from_info(info)
    values = checked_values(
        attributes or {}, kind.attributes, f"The kind {kind.key}", noun="attribute"
    )
    parent = get_for_org(models.Entity, info, pk=part_of) if part_of else None
    space = get_for_org(core_models.CoordinateSystem, info, pk=frame) if frame else None
    fields = dict(
        organization=ctx.organization,
        kind=kind,
        name=name,
        description=description,
        part_of=parent,
        frame=space,
        attributes=values,
        creator=ctx.user,
    )
    if reference is None:
        return models.Entity.objects.create(**fields)

    reference, app = coordinate_system_logic.resolve_reference(
        reference, ctx.app_identifier
    )
    lookup = dict(organization=ctx.organization, reference=reference, reference_app=app)
    existing = models.Entity.objects.filter(**lookup).first()
    if existing is None:
        try:
            with transaction.atomic():
                return models.Entity.objects.create(
                    **fields, reference=reference, reference_app=app
                )
        except IntegrityError:
            existing = models.Entity.objects.get(**lookup)
    if existing.kind != kind:
        raise ValueError(
            f"Entity {existing.pk} holds the reference {reference!r} as a {existing.kind.key}, not a {kind.key}"
        )
    clash = sorted(k for k, v in values.items() if existing.attributes.get(k, v) != v)
    if clash:
        raise ValueError(
            f"'{existing.name}' already has another {', '.join(clash)}; change it with `updateEntity`"
        )
    missing = {k: v for k, v in values.items() if k not in existing.attributes}
    if missing:
        existing.attributes = {**existing.attributes, **missing}
        existing.save(update_fields=["attributes"])
    return existing


def set_attributes(entity: models.Entity, given: dict) -> None:
    """Merge the given values in; null removes one, even one its kind no longer declares."""
    kind = entity.kind
    values = checked_values(
        {k: v for k, v in given.items() if v is not None},
        kind.attributes,
        f"The kind {kind.key}",
        noun="attribute",
    )
    merged = {**entity.attributes, **values}
    entity.attributes = {k: v for k, v in merged.items() if given.get(k, v) is not None}


def set_kind_attributes(
    kind: models.EntityKind, declared: list[dict], *, fill_only: bool
) -> None:
    """Declare what a kind's entities record. A held value keeps its key's type, unit and choice; a dropped key's values stay."""
    check_fields(declared, "attribute")
    if declared == kind.attributes:
        return
    if fill_only and kind.attributes:
        raise ValueError(
            f"The kind {kind.key} already declares other attributes; change them with `updateEntityKind`"
        )
    new = {spec["key"]: spec for spec in declared}
    for old in kind.attributes:
        key = old["key"]
        held = models.Entity.objects.filter(kind=kind, attributes__has_key=key)
        if key not in new or not held.exists():
            continue
        for field in ("type", "unit"):
            if new[key].get(field) != old.get(field):
                raise ValueError(
                    f"Entities of {kind.key} hold `{key}` as a {old['type']}{' in ' + old['unit'] if old.get('unit') else ''}; its {field} stays"
                )
        dropped = set(old.get("choices") or []) - set(new[key].get("choices") or [])
        in_use = sorted(
            c for c in dropped if held.filter(attributes__contains={key: c}).exists()
        )
        if in_use:
            raise ValueError(
                f"Entities of {kind.key} hold `{key}` = {', '.join(in_use)}; keep those choices"
            )
    kind.attributes = declared
    kind.save(update_fields=["attributes"])


# --- the part_of tree -----------------------------------------------------------------------


def _tree(ids: Iterable[int], *, down: bool, depth: int) -> set[int]:
    """``ids`` and everything below them (``down``) or above them, ``depth`` hops at most."""
    start = list({int(i) for i in ids})
    if not start:
        return set()
    table = connection.ops.quote_name(models.Entity._meta.db_table)
    step = (
        f"SELECT e.id, t.d + 1 FROM {table} e JOIN t ON e.part_of_id = t.id WHERE t.d < %s"
        if down
        else f"SELECT e.part_of_id, t.d + 1 FROM {table} e JOIN t ON e.id = t.id "
        "WHERE e.part_of_id IS NOT NULL AND t.d < %s"
    )
    sql = (
        f"WITH RECURSIVE t(id, d) AS (SELECT unnest(%s::bigint[]), 0 UNION {step}) "
        "SELECT DISTINCT id FROM t"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, [start, min(depth, MAX_TREE_DEPTH)])
        return {row[0] for row in cursor.fetchall()}


def descendant_ids(ids: Iterable[int], depth: int = MAX_TREE_DEPTH) -> set[int]:
    """The entities and all their parts, transitively."""
    return _tree(ids, down=True, depth=depth)


def ancestor_ids(ids: Iterable[int], depth: int = MAX_TREE_DEPTH) -> set[int]:
    """The entities and everything they are part of."""
    return _tree(ids, down=False, depth=depth)


# --- protocols and events -------------------------------------------------------------------


def current_events(
    queryset: QuerySet[models.ProtocolEvent],
) -> QuerySet[models.ProtocolEvent]:
    """The heads of each correction chain, retractions dropped."""
    return queryset.filter(superseded_by__isnull=True, retracts=False)


def check_fields(declared: list[dict], what: str) -> None:
    """Keys once each; a CHOICE with its choices, nothing else with any."""
    keys = [spec["key"] for spec in declared]
    if len(keys) != len(set(keys)):
        raise ValueError(f"Each {what} key is declared once: {keys}")
    for spec in declared:
        choices = spec.get("choices") or []
        if spec["type"] == "CHOICE":
            if not choices or len(choices) != len(set(choices)) or not all(choices):
                raise ValueError(
                    f"The {what} `{spec['key']}` is a CHOICE: give its distinct `choices`"
                )
        elif choices:
            raise ValueError(
                f"Only a CHOICE takes `choices`; the {what} `{spec['key']}` is a {spec['type']}"
            )


def checked_values(
    values: dict, declared: list[dict], what: str, noun: str = "parameter"
) -> dict:
    """The values as stored: each declared and of its type; a DATE as `YYYY-MM-DD`."""
    by_key = {spec["key"]: spec for spec in declared}
    unknown = sorted(set(values) - set(by_key))
    if unknown:
        raise ValueError(
            f"{what} declares no {noun} {', '.join(unknown)}; it takes {sorted(by_key) or 'none'}"
        )
    out = {}
    for key, value in values.items():
        spec = by_key[key]
        type_ = spec["type"]
        expected = _PARAMETER_TYPES[type_]
        if isinstance(value, bool) and bool not in expected:
            raise ValueError(f"{what}: `{key}` is a {type_}, not a boolean")
        if not isinstance(value, expected):
            raise ValueError(
                f"{what}: `{key}` is a {type_}{' in ' + spec['unit'] if spec.get('unit') else ''}, not {value!r}"
            )
        if type_ == "CHOICE" and value not in (spec.get("choices") or []):
            raise ValueError(
                f"{what}: `{key}` is one of {spec.get('choices')}, not {value!r}"
            )
        if type_ == "DATE":
            try:
                value = datetime.date.fromisoformat(value).isoformat()
            except ValueError:
                raise ValueError(
                    f"{what}: `{key}` is a date (2026-12-08), not {value!r}"
                ) from None
        out[key] = value
    return out


#: The largest written procedure, as JSON.
MAX_DOCUMENT_BYTES = 512 * 1024


#: A picture in a document: ``{type: "img", media: <MediaStore id>, caption?, width?}``.
IMAGE = "img"


def document_text(document: object) -> str:
    """A rich-text document's text: one line per block, blocks inside blocks (columns) included, a picture by its caption."""

    def text(node: object) -> str:
        if not isinstance(node, dict):
            return ""
        if isinstance(node.get("text"), str):
            return node["text"]
        if node.get("type") == IMAGE:
            caption = node.get("caption")
            return caption if isinstance(caption, str) else ""
        children = [c for c in node.get("children") or [] if isinstance(c, dict)]
        if any(isinstance(c.get("text"), str) for c in children):
            return "".join(text(child) for child in children)  # a block of text and inlines
        return "\n".join(t for t in (text(child) for child in children) if t)

    if not isinstance(document, list):
        return ""
    return "\n".join(t for t in (text(block) for block in document) if t).strip()


def _nodes(nodes: object) -> Iterable[dict]:
    """Every element of a document, nested ones included."""
    for node in nodes if isinstance(nodes, list) else []:
        if isinstance(node, dict):
            yield node
            yield from _nodes(node.get("children"))


def document_media(document: object) -> list[str]:
    """The media stores a document's pictures show, in order, each once."""
    ids = (n.get("media") for n in _nodes(document) if n.get("type") == IMAGE)
    return list(dict.fromkeys(str(i) for i in ids if i))


def check_media(info: Info, document: object) -> list[Any]:
    """The stores a document's pictures show: each this organization's, an uploaded picture, not deleted data."""
    for node in _nodes(document):
        if node.get("type") == IMAGE and not node.get("media"):
            if node.get("url"):
                raise ValueError(
                    "A picture in the steps links to somewhere else: upload the picture instead, so it stays with the protocol"
                )
            raise ValueError(
                "A picture in the steps has not finished uploading: wait for it, then save"
            )
    ids = document_media(document)
    if not ids:
        return []
    stores = {
        str(s.pk): s
        for s in for_org(core_models.MediaStore, info).filter(pk__in=ids)
    }
    for id_ in ids:
        store = stores.get(id_)
        if store is None or not store.populated or store.orphaned_at is not None:
            raise ValueError(
                f"A picture in the steps ({id_}) is not an upload of this organization's that finished"
            )
        if not (store.content_type or "").startswith("image/"):
            raise ValueError(
                f"'{store.original_file_name or id_}' in the steps is not a picture ({store.content_type})"
            )
    return [stores[i] for i in ids]


def link_media(protocol: models.Protocol, stores: Sequence[Any]) -> None:
    """Keep the pictures a save showed with the protocol. Never unlinked by an edit: older versions still show them."""
    models.ProtocolMedia.objects.bulk_create(
        [models.ProtocolMedia(protocol=protocol, store=s) for s in stores],
        ignore_conflicts=True,
    )


def described(
    description: str | None, document: list | None
) -> tuple[str | None, list | None]:
    """The description and document to store: a document's text is its description."""
    if document is None:
        return description, None
    if description is not None:
        raise ValueError(
            "Give a `document` or a plain `description`, not both: a document's text is its description"
        )
    if not isinstance(document, list) or not all(isinstance(n, dict) for n in document):
        raise ValueError("A document is a list of block nodes")
    if len(json.dumps(document)) > MAX_DOCUMENT_BYTES:
        raise ValueError(f"A document is at most {MAX_DOCUMENT_BYTES // 1024} KiB")
    return document_text(document) or None, document


def current_version(protocol: models.Protocol) -> object:
    """The protocol's newest history row: what an event recorded now pins."""
    history = protocol.provenance_entries  # pyright: ignore[reportAttributeAccessIssue]
    version = history.order_by("-history_date", "-history_id").first()
    if version is None:
        raise ValueError(f"Protocol '{protocol.name}' has no recorded version")
    return version


def version_number(row: object) -> int:
    """A version's place in its protocol's history, from 1."""
    history = type(row).objects.filter(id=row.id)  # type: ignore[attr-defined]
    return history.filter(
        Q(history_date__lt=row.history_date)  # type: ignore[attr-defined]
        | Q(history_date=row.history_date, history_id__lte=row.history_id)  # type: ignore[attr-defined]
    ).count()


def _check_declarations(info: Info, roles: list[dict], parameters: list[dict]) -> None:
    """Checks the declarations, and gives a role saying no `direction` its inferred one (in place)."""
    keys = [role["key"] for role in roles]
    if len(keys) != len(set(keys)):
        raise ValueError(f"Each role key is declared once: {keys}")
    check_fields(parameters, "parameter")
    for role in roles:
        check_fields(role.get("parameters") or [], f"role `{role['key']}` parameter")
        kinds = org_kinds(info, role.get("kinds") or [], f"Role `{role['key']}`")
        role["kinds"] = [str(kind.pk) for kind in kinds]
        if not role.get("direction"):
            role["direction"] = inferred_direction(
                role, [kind.category for kind in kinds]
            )
        if role.get("max") is not None and role["max"] < (role.get("min") or 0):
            raise ValueError(
                f"Role `{role['key']}` takes at most {role['max']} but at least {role['min']}"
            )


def _comparable(value: object) -> object:
    """Declarations without unset fields: a save that only drops a null or an empty list changes nothing."""
    if isinstance(value, list):
        return [_comparable(v) for v in value]
    if isinstance(value, dict):
        return {k: _comparable(v) for k, v in value.items() if v not in (None, [])}
    return value


def update_protocol(
    info: Info,
    id: str,
    *,
    name: str | None = None,
    description: str | None = None,
    document: list | None = None,
    roles: list[dict] | None = None,
    parameters: list[dict] | None = None,
    action: str | None = None,
    change: str | None = None,
) -> models.Protocol:
    """Edit a protocol in place: the save is a new version; recorded events keep the one they pinned."""
    protocol = get_for_org(models.Protocol, info, pk=id)
    tracked = (
        "name",
        "description",
        "document",
        "roles",
        "parameters",
        "action",
    )
    before = [_comparable(getattr(protocol, field)) for field in tracked]
    if name is not None:
        protocol.name = name
    if description is not None or document is not None:
        protocol.description, protocol.document = described(description, document)
    if roles is not None:
        protocol.roles = roles
    if parameters is not None:
        protocol.parameters = parameters
    if action is not None:
        protocol.action = action or None
    _check_declarations(info, protocol.roles, protocol.parameters)
    media = check_media(info, protocol.document)
    if change is not None and len(change) > 100:
        raise ValueError("Say what changed in at most 100 characters")
    if change is None and before == [
        _comparable(getattr(protocol, f)) for f in tracked
    ]:
        return protocol  # nothing changed: no new version
    protocol._change_reason = change  # pyright: ignore[reportAttributeAccessIssue]
    with transaction.atomic():
        protocol.save()
        link_media(protocol, media)
    return protocol


def create_protocol(
    info: Info,
    *,
    name: str,
    roles: list[dict],
    parameters: list[dict],
    description: str | None = None,
    document: list | None = None,
    action: str | None = None,
) -> models.Protocol:
    description, document = described(description, document)
    _check_declarations(info, roles, parameters)
    media = check_media(info, document)
    ctx = CreationContext.from_info(info)
    with transaction.atomic():
        protocol = models.Protocol.objects.create(
            organization=ctx.organization,
            name=name,
            description=description,
            document=document,
            roles=roles,
            parameters=parameters,
            action=action,
            creator=ctx.user,
        )
        link_media(protocol, media)
    return protocol


@dataclasses.dataclass(frozen=True)
class ParticipantSpec:
    role: str
    entity: str | None = None
    parameters: dict = dataclasses.field(default_factory=dict)
    #: (OUT) a new entity: its kind (`kind_id`, or a key made on first ask), name, and optionally what it is part of.
    kind: str | None = None
    kind_id: str | None = None
    name: str | None = None
    part_of: str | None = None
    reference: str | None = None


def record_event(
    info: Info,
    *,
    protocol: str,
    start: datetime.datetime,
    end: datetime.datetime | None,
    parameters: dict,
    participants: Sequence[ParticipantSpec],
    note: str | None = None,
    supersedes: str | None = None,
    retracts: bool = False,
) -> models.ProtocolEvent:
    """One event and its participants; OUT entities named by kind are created with it."""
    ctx = CreationContext.from_info(info)
    proto = get_for_org(models.Protocol, info, pk=protocol)
    old = get_for_org(models.ProtocolEvent, info, pk=supersedes) if supersedes else None
    if old is not None and models.ProtocolEvent.objects.filter(supersedes=old).exists():
        raise ValueError(
            f"Event {old.pk} is already corrected; supersede the newest correction"
        )
    if old is not None and old.protocol_id != proto.pk:  # pyright: ignore[reportAttributeAccessIssue]
        raise ValueError(
            f"Event {old.pk} is of another protocol; a correction keeps its protocol"
        )
    # A correction keeps the version the original followed; a new event follows today's.
    version = (
        old.protocol_version
        if old is not None and old.protocol_version is not None
        else current_version(proto)
    )
    pinned: Any = version
    if retracts:
        if old is None:
            raise ValueError(
                "A retraction names the event it withdraws in `supersedes`"
            )
        if participants or parameters:
            raise ValueError(
                "A retraction records nothing itself: no participants, no parameters"
            )
    else:
        parameters = checked_values(
            parameters, pinned.parameters, f"Protocol '{proto.name}'"
        )

    roles = roles_of(pinned.roles)
    counts: dict[str, int] = {key: 0 for key in roles}
    values: list[dict] = []
    for spec in participants:
        role = roles.get(spec.role)
        if role is None:
            raise ValueError(
                f"Protocol '{proto.name}' has no role `{spec.role}`; it has {sorted(roles)}"
            )
        new = spec.kind is not None or spec.kind_id is not None
        if (spec.entity is None) != new or (
            spec.kind is not None and spec.kind_id is not None
        ):
            raise ValueError(
                f"A participant names an existing `entity` or a new one's `kind` (or `kindKey`), exactly one (role `{spec.role}`)"
            )
        if new and role["direction"] != "OUT":
            raise ValueError(
                f"Only an OUT role brings out a new entity; `{spec.role}` is {role['direction']}"
            )
        values.append(
            checked_values(
                spec.parameters, role.get("parameters") or [], f"Role `{spec.role}`"
            )
        )
        counts[spec.role] += 1
    if not retracts:
        for key, role in roles.items():
            low, high = role.get("min") or 0, role.get("max")
            if counts[key] < low or (high is not None and counts[key] > high):
                raise ValueError(
                    f"Role `{key}` of '{proto.name}' takes {low}..{high if high is not None else 'n'} participants, not {counts[key]}"
                )

    with transaction.atomic():
        event = models.ProtocolEvent.objects.create(
            organization=ctx.organization,
            protocol=proto,
            protocol_version=version,
            start=start,
            end=end,
            parameters=parameters,
            note=note,
            supersedes=old,
            retracts=retracts,
            creator=ctx.user,
        )
        for spec, own in zip(participants, values, strict=True):
            role = roles[spec.role]
            if spec.entity is not None:
                entity = get_for_org(models.Entity, info, pk=spec.entity)
            else:
                if spec.kind_id is not None:
                    kind = get_for_org(models.EntityKind, info, pk=spec.kind_id)
                else:
                    # A kind new to a role admitting one category is made of that category.
                    admitted = role.get("categories") or []
                    named = models.EntityKind.objects.filter(
                        organization=ctx.organization, key=spec.kind
                    ).first()
                    category = (
                        admitted[0]
                        if len(admitted) == 1
                        and not (named and str(named.pk) in (role.get("kinds") or []))
                        else None
                    )
                    kind = ensure_kind(info, spec.kind, category=category)  # type: ignore[arg-type]
                entity = create_entity(
                    info,
                    kind=kind,
                    name=spec.name or f"{kind.key} of {proto.name}",
                    part_of=spec.part_of,
                    reference=spec.reference,
                )
            if not admits(role, entity.kind):
                takes = " or ".join(
                    [
                        *kind_keys(role.get("kinds") or []),
                        *(c.lower() for c in role.get("categories") or []),
                    ]
                )
                raise ValueError(
                    f"Role `{spec.role}` takes {takes}, not the {entity.kind.key} '{entity.name}'"
                )
            models.Participant.objects.create(
                organization=ctx.organization,
                event=event,
                entity=entity,
                role=spec.role,
                parameters=own,
            )
    return event


#: Every protocol takes what was applied, as much as was used, of any kind (a cell line too):
#: in this role, unless it declares its own `applied`.
IMPLICIT_ROLE = {
    "key": "applied",
    "direction": "APPLIED",
    "kinds": [],
    "categories": [],
    "min": 0,
    "max": None,
}


def roles_of(declared: list[dict]) -> dict[str, dict]:
    """A protocol's roles by key: the declared ones, and the implicit `applied`."""
    roles = {role["key"]: role for role in declared}
    roles.setdefault(IMPLICIT_ROLE["key"], IMPLICIT_ROLE)
    return roles


def inferred_direction(role: dict, kind_categories: list[str]) -> str:
    """A role saying no direction: APPLIED when everything it admits is a reagent, ACTED_ON otherwise.

    ``kind_categories`` are the categories of the kinds it names. A role admitting anything is ACTED_ON.
    """
    admitted = [*(role.get("categories") or []), *kind_categories]
    reagent = enums.KindCategoryChoices.REAGENT.value
    return "APPLIED" if admitted and all(c == reagent for c in admitted) else "ACTED_ON"


def applied_roles(declared: list[dict]) -> frozenset[str]:
    """The keys of a protocol's APPLIED roles, the implicit `applied` included unless redeclared."""
    return frozenset(
        key
        for key, role in roles_of(declared).items()
        if role["direction"] == "APPLIED"
    )


def applied_roles_by_event(events: Iterable[int]) -> dict[int, frozenset[str]]:
    """Each event's APPLIED role keys, read from the protocol version it followed."""
    rows = models.ProtocolEvent.objects.filter(pk__in=list(events)).values_list(
        "pk", "protocol_version__roles", "protocol__roles"
    )
    return {
        pk: applied_roles(pinned if pinned is not None else current)
        for pk, pinned, current in rows
    }


def admits(role: dict, kind: models.EntityKind) -> bool:
    """Whether an entity of ``kind`` can fill ``role``: a role naming no kinds and no categories takes anything."""
    kinds, categories = role.get("kinds") or [], role.get("categories") or []
    return (
        not (kinds or categories)
        or str(kind.pk) in kinds
        or kind.category in categories
    )


def playable_protocol_ids(info: Info, entity: str) -> list[int]:
    """The protocols with a role this entity can take part in (not OUT).

    The implicit `applied` role takes anything, so it would offer every protocol to everything: it
    counts only for a kind shelved as a REAGENT, which is where a picker looks for what to apply.
    """
    kind = get_for_org(models.Entity, info, pk=entity).kind
    shelved = kind.category == enums.KindCategoryChoices.REAGENT.value
    return [
        protocol.pk
        for protocol in for_org(models.Protocol, info).only("id", "roles")
        if any(
            role.get("direction") != "OUT"
            and admits(role, kind)
            and (role is not IMPLICIT_ROLE or shelved)
            for role in roles_of(protocol.roles).values()
        )
    ]


def underwent_entity_ids(
    info: Info,
    *,
    protocol: str,
    role: str | None = None,
    after: datetime.datetime | None = None,
    before: datetime.datetime | None = None,
    inherited: bool = True,
) -> set[int]:
    """The entities that underwent a protocol (any version), or are part of one that did."""
    proto = get_for_org(models.Protocol, info, pk=protocol)
    events = current_events(for_org(models.ProtocolEvent, info).filter(protocol=proto))
    if after is not None:
        events = events.filter(start__gte=after)
    if before is not None:
        events = events.filter(start__lte=before)
    participations = models.Participant.objects.filter(event__in=events)
    if role is not None:
        participations = participations.filter(role=role)
    ids = set(participations.values_list("entity_id", flat=True))
    return descendant_ids(ids) if inherited else ids


def history(
    entity: models.Entity, *, inherited: bool = True
) -> list[models.Participant]:
    """Every current participation of the entity (and of what it is part of), in time order."""
    ids = ancestor_ids([entity.pk]) if inherited else {entity.pk}
    return list(
        models.Participant.objects.filter(
            entity_id__in=ids,
            event__superseded_by__isnull=True,
            event__retracts=False,
        )
        .select_related("event", "event__protocol", "entity")
        .order_by("event__start", "pk")
    )


def last_event_before(
    entity_id: int, protocol: models.Protocol, at: datetime.datetime
) -> models.ProtocolEvent | None:
    """The latest current event of the protocol's family the entity (or an ancestor) took part in, at or before ``at``."""
    return (
        current_events(
            models.ProtocolEvent.objects.filter(
                protocol=protocol,
                participants__entity_id__in=ancestor_ids([entity_id]),
                start__lte=at,
            )
        )
        .order_by("-start")
        .first()
    )


def days_since(
    entity_id: int, protocol: models.Protocol, at: datetime.datetime
) -> float | None:
    """Days from the latest such event to ``at``: days in vitro, days post-injection. Never stored."""
    event = last_event_before(entity_id, protocol, at)
    if event is None:
        return None
    return (at - event.start).total_seconds() / 86400


# --- mentions -------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class SourceSpec:
    """What a mention points from: exactly one of these (``label`` goes with ``segmentation``)."""

    anchor: str | None = None
    annotation: str | None = None
    segmentation: str | None = None
    label: int | None = None
    scalar: str | None = None


def _source_fields(info: Info, source: SourceSpec) -> tuple[str, dict]:
    named = {
        name
        for name in ("anchor", "annotation", "segmentation", "scalar")
        if getattr(source, name) is not None
    }
    if len(named) != 1:
        raise ValueError(
            "A mention names one source: an `anchor`, an `annotation`, a `segmentation` with its `label`, or a `scalar`"
        )
    (name,) = named
    if (name == "segmentation") != (source.label is not None):
        raise ValueError("A `label` goes with a `segmentation`, and only with it")
    if name == "anchor":
        return name, {
            "anchor": get_for_org(core_models.CoordinateAnchor, info, pk=source.anchor)
        }
    if name == "annotation":
        return name, {
            "annotation": get_for_org(
                core_models.Annotation, info, pk=source.annotation
            )
        }
    if name == "scalar":
        return name, {
            "scalar": get_for_org(core_models.ScalarDataset, info, pk=source.scalar)
        }
    anchor = get_for_org(core_models.CoordinateAnchor, info, pk=source.segmentation)
    if source.label is None or source.label <= 0:
        raise ValueError("A label is a positive mask value: 0 is the background")
    return name, {"segmentation": anchor, "label": source.label}


def _segmentation_kind(anchor: core_models.CoordinateAnchor) -> str | None:
    spoke = getattr(anchor, "segmentation", None)
    return spoke.kind if spoke is not None else None


def _same_place(fields: dict, feature: str) -> Q:
    if "annotation" in fields:
        return Q(annotation=fields["annotation"], feature=feature)
    return Q(
        segmentation=fields["segmentation"], label=fields["label"], feature=feature
    )


def create_instance_mention(
    info: Info,
    *,
    verb: str,
    entity: str,
    source: SourceSpec,
    event: models.MeasurementEvent | None = None,
    region: models.EntityKind | None = None,
    feature: str = features.GENERAL,
) -> models.InstanceMention:
    name, fields = _source_fields(info, source)
    if (event is not None or region is not None) and (
        verb != "MEASURES" or name != "anchor"
    ):
        raise ValueError(
            "A measurement or a region goes with data acquired of the thing: MEASURES from an anchor"
        )
    if name not in enums.INSTANCE_SOURCES[verb]:
        raise ValueError(
            f"{verb} is said from {' or '.join(sorted(enums.INSTANCE_SOURCES[verb]))}, not from a {name}"
        )
    if (
        name == "segmentation"
        and _segmentation_kind(fields["segmentation"])
        != core_enums.SegmentationKindChoices.INSTANCE.value
    ):
        raise ValueError(
            "Only an INSTANCE mask's label marks one thing; a SEMANTIC mask's label CLASSIFIES a kind"
        )
    thing = get_for_org(models.Entity, info, pk=entity)
    features.check_link(
        kind=thing.kind,
        feature=feature,
        verb=verb,
        name=name,
        fields=fields,
        entity=thing,
    )
    if verb == "MARKS":
        classified = (
            models.ClassMention.objects.filter(_same_place(fields, feature))
            .select_related("kind")
            .first()
        )
        if classified is not None and classified.kind != thing.kind:
            raise ValueError(
                f"This place is classified as {classified.kind.key}; it cannot mark the {thing.kind.key} '{thing.name}'"
            )
    if verb == "MEASURES" and name == "anchor":
        said = models.InstanceMention.objects.filter(
            anchor=fields["anchor"], entity=thing, verb=verb, feature=feature
        ).first()
        if said is not None:
            return _adopt(said, event, region)
    ctx = CreationContext.from_info(info)
    return models.InstanceMention.objects.create(
        organization=ctx.organization,
        verb=verb,
        entity=thing,
        event=event,
        region=region,
        feature=feature,
        creator=ctx.user,
        **fields,
    )


def _adopt(
    said: models.InstanceMention,
    event: models.MeasurementEvent | None,
    region: models.EntityKind | None,
) -> models.InstanceMention:
    """Data already said to measure this thing takes the measurement and region it lacks."""
    if event is not None and said.event is not None:
        if said.event.pk not in measurement_chain(event):
            raise ValueError(
                f"This data of '{said.entity.name}' is already from measurement {said.event.pk}; delete that mention to file it under another"
            )
    if region is not None and said.region is not None and said.region.pk != region.pk:
        raise ValueError(
            f"This data of '{said.entity.name}' is already of the region {said.region.key}"
        )
    said.event = said.event or event
    said.region = said.region or region
    said.save(update_fields=["event", "region"])
    return said


def create_class_mention(
    info: Info,
    *,
    verb: str,
    kind: models.EntityKind,
    source: SourceSpec,
    feature: str = features.GENERAL,
) -> models.ClassMention:
    name, fields = _source_fields(info, source)
    if name not in enums.CLASS_SOURCES[verb]:
        raise ValueError(
            f"{verb} is said from {' or '.join(sorted(enums.CLASS_SOURCES[verb]))}, not from a {name}"
        )
    if name == "segmentation" and _segmentation_kind(fields["segmentation"]) is None:
        raise ValueError(
            "That anchor records no segmentation: give it a Segmentation spoke first"
        )
    if verb == "DETECTS" and not fluoresces(kind):
        raise ValueError(
            f"{kind.key} does not fluoresce: a channel detects a fluorophore (AF488, DAPI), not the reagent carrying it"
        )
    features.check_link(kind=kind, feature=feature, verb=verb, name=name, fields=fields)
    if verb == "CLASSIFIES":
        marked = (
            models.InstanceMention.objects.filter(_same_place(fields, feature))
            .select_related("entity__kind")
            .first()
        )
        if marked is not None and marked.entity.kind != kind:
            raise ValueError(
                f"This place marks the {marked.entity.kind.key} '{marked.entity.name}'; it cannot be classified as {kind.key}"
            )
    ctx = CreationContext.from_info(info)
    return models.ClassMention.objects.create(
        organization=ctx.organization,
        verb=verb,
        kind=kind,
        feature=feature,
        creator=ctx.user,
        **fields,
    )


def mention_labels(
    info: Info,
    *,
    segmentation: str,
    instances: Sequence[tuple[int, str]],
    classes: Sequence[tuple[int, models.EntityKind]],
    feature: str = features.GENERAL,
) -> tuple[list[models.InstanceMention], list[models.ClassMention]]:
    """A whole mask's labels in one transaction: instance labels MARK entities, semantic ones CLASSIFY kinds, every one as ``feature``."""
    with transaction.atomic():
        marked = [
            create_instance_mention(
                info,
                verb="MARKS",
                entity=entity,
                source=SourceSpec(segmentation=segmentation, label=label),
                feature=feature,
            )
            for label, entity in instances
        ]
        classified = [
            create_class_mention(
                info,
                verb="CLASSIFIES",
                kind=kind,
                source=SourceSpec(segmentation=segmentation, label=label),
                feature=feature,
            )
            for label, kind in classes
        ]
    return marked, classified


def acquired_at(mention: models.InstanceMention) -> datetime.datetime | None:
    """When the measured data was taken: its measurement, else the anchor's window, else its dataset's start."""
    if mention.event is not None:
        head = measurement_head(mention.event)
        if not head.retracts:
            return head.start
    anchor = mention.anchor
    if anchor is None:
        return None
    window = getattr(anchor, "acquisition_window", None)
    if window is not None:
        return window.start
    dataset = anchor.dataset
    return dataset.acquisition_start if dataset is not None else None


def scalar_ids_about(entity_ids: Iterable[int], org: int) -> set[int]:
    """Scalars about entities: measuring them, or one hop below data that measures or marks them."""
    from core.logic import scalar as scalar_logic

    mentions = models.InstanceMention.objects.filter(entity_id__in=entity_ids)
    ids = set(mentions.filter(scalar__isnull=False).values_list("scalar_id", flat=True))
    rows = mentions.values_list(
        "annotation_id",
        "anchor__dataset_id",
        "anchor__table_id",
        "anchor__sparse_id",
        "segmentation__dataset_id",
    )
    for annotation, dataset, table, sparse, masked in rows:
        for kind, pk in (
            ("annotation", annotation),
            ("dataset", dataset),
            ("tabledataset", table),
            ("sparsedataset", sparse),
            ("dataset", masked),
        ):
            if pk is not None:
                ids |= set(scalar_logic.scalar_ids_derived_from(kind, str(pk), org))
    return ids


def mentioned_data(entity_ids: Iterable[int]) -> list[tuple[str, int]]:
    """The lineage nodes of the data pointing at entities: anchors' containers, shapes, masks."""
    rows = models.InstanceMention.objects.filter(entity_id__in=entity_ids).values_list(
        "annotation_id",
        "anchor__dataset_id",
        "anchor__table_id",
        "anchor__sparse_id",
        "segmentation__dataset_id",
    )
    kinds = ("annotation", "dataset", "tabledataset", "sparsedataset", "dataset")
    return list(
        dict.fromkeys(
            (kind, pk)
            for row in rows
            for kind, pk in zip(kinds, row, strict=True)
            if pk is not None
        )
    )


# --- projects -------------------------------------------------------------------------------


def project_entity_ids(project: models.Project, inherited: bool = True) -> set[int]:
    """A project's members (added, and joined by its slots' rules), and (``inherited``) everything they are made of."""
    from entity import design

    ids = set(project.entities.values_list("pk", flat=True)) | design.included_ids(
        project
    )
    return descendant_ids(ids) if inherited else ids


def project_event_ids(project: models.Project) -> QuerySet:
    """Events of a project's entities and their parts, and of what its members are part of."""
    members = set(project.entities.values_list("pk", flat=True))
    ids = descendant_ids(members) | ancestor_ids(members)
    return models.Participant.objects.filter(entity_id__in=ids).values("event_id")


def change_members(
    info: Info, project: str, entities: list[str], *, add: bool
) -> models.Project:
    """Add entities to a project, or take them out (their parts follow either way)."""
    found = get_for_org(models.Project, info, pk=project)
    members = list(
        for_org(models.Entity, info).filter(pk__in=entities).select_related("kind")
    )
    missing = sorted(set(map(str, entities)) - {str(e.pk) for e in members})
    if missing:
        raise ValueError(f"No entity {', '.join(missing)} in this organization")
    if add:
        from entity import blinding, design

        design.check_additions(found, members, blinding.view_of(info).codes)
        found.entities.add(*members)
    else:
        found.entities.remove(*members)
    return found


# --- measurements ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class MeasuredSpec:
    """One piece of acquired data, of what, and where in it."""

    source: SourceSpec
    entity: str
    region: str | None = None
    region_key: str | None = None
    feature: str = features.GENERAL


def measurement_head(event: models.MeasurementEvent) -> models.MeasurementEvent:
    """The newest record of a measurement: what its data reads."""
    while True:
        newer = models.MeasurementEvent.objects.filter(supersedes=event).first()
        if newer is None:
            return event
        event = newer


def measurement_chain(event: models.MeasurementEvent) -> set[int]:
    """Every record of one measurement: what it corrects and what corrects it."""
    chain, frontier = {event.pk}, {event.pk}
    while frontier:
        rows = models.MeasurementEvent.objects.filter(
            Q(pk__in=frontier) | Q(supersedes_id__in=frontier)
        ).values_list("pk", "supersedes_id")
        found = {pk for row in rows for pk in row if pk is not None}
        frontier = found - chain
        chain |= found
    return chain


def measurement_ids_of(entity_ids: Iterable[int]) -> set[int]:
    """The current measurements of these entities: heads of their chains, retractions dropped."""
    originals = models.MeasurementEvent.objects.filter(
        measured__entity_id__in=entity_ids
    ).distinct()
    heads = {measurement_head(event) for event in originals}
    return {head.pk for head in heads if not head.retracts}


def record_measurement(
    info: Info,
    *,
    start: datetime.datetime,
    end: datetime.datetime | None = None,
    name: str | None = None,
    protocol: str | None = None,
    parameters: dict | None = None,
    note: str | None = None,
    measured: Sequence[MeasuredSpec] = (),
    supersedes: str | None = None,
    retracts: bool = False,
) -> models.MeasurementEvent:
    """One measurement and the data it acquired. A correction's data keeps pointing at the original and reads the correction."""
    ctx = CreationContext.from_info(info)
    parameters = parameters or {}
    old = (
        get_for_org(models.MeasurementEvent, info, pk=supersedes)
        if supersedes
        else None
    )
    if (
        old is not None
        and models.MeasurementEvent.objects.filter(supersedes=old).exists()
    ):
        raise ValueError(
            f"Measurement {old.pk} is already corrected; supersede the newest correction"
        )
    if retracts:
        if old is None:
            raise ValueError(
                "A retraction names the measurement it withdraws in `supersedes`"
            )
        if measured or parameters:
            raise ValueError(
                "A retraction records nothing itself: no data, no parameters"
            )
    recipe = get_for_org(models.Protocol, info, pk=protocol) if protocol else None
    if recipe is None and old is not None and not retracts:
        recipe = old.protocol
    # A correction keeps the version the original followed; a new recipe, today's.
    version: Any = None
    if recipe is not None:
        same = (
            old is not None
            and old.protocol is not None
            and old.protocol.pk == recipe.pk
        )
        version = (
            old.protocol_version
            if same and old is not None and old.protocol_version is not None
            else current_version(recipe)
        )
        parameters = checked_values(
            parameters, version.parameters, f"Protocol '{recipe.name}'"
        )
    elif parameters:
        raise ValueError("Parameters are checked against a `protocol`; name one")

    with transaction.atomic():
        event = models.MeasurementEvent.objects.create(
            organization=ctx.organization,
            name=name
            or (old.name if old else None)
            or (recipe.name if recipe else None),
            protocol=recipe,
            protocol_version=version,
            start=start,
            end=end,
            parameters=parameters,
            note=note,
            supersedes=old,
            retracts=retracts,
            creator=ctx.user,
        )
        for spec in measured:
            create_instance_mention(
                info,
                verb="MEASURES",
                entity=spec.entity,
                source=spec.source,
                event=event,
                region=resolve_region(info, id=spec.region, key=spec.region_key),
                feature=spec.feature,
            )
    return event
