"""Entities, mentions and protocol events: the writes and the tree walks (RFC-13)."""

import dataclasses
import datetime
import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any

from django.db import IntegrityError, transaction
from django.db.models import Case, DateField, Exists, OuterRef, Q, QuerySet, Value, When
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast
from kante.types import Info
from koherent.archive import ArchivedError
from kursiv import document as kursiv_document

from core import enums as core_enums
from core import models as core_models
from core.creation import CreationContext
from core.logic import coordinate_system as coordinate_system_logic
from core.logic import frame_relation
from core.logic import recording as recording_logic
from core.scoping import for_org, get_for_org
from entity import (
    ancestry,
    barcodes,
    containment,
    enums,
    features,
    frames,
    identities,
    measuring,
    models,
    relations,
)
from entity import tags as kind_tags
from kanne_server.registry import get_registry
from kanne_server.scalars import normalize_compact_units, parse_unit

if TYPE_CHECKING:
    from entity.blinding import View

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
    "KINDS": (list,),
    "PEAKS": (dict,),
    "STAIN": (dict,),
}


def _peaks(value: dict, what: str) -> dict:
    """Peaks as stored: `{"excitation"?: nm, "emission": nm}`."""
    if set(value) - {"excitation", "emission"} or not isinstance(
        value.get("emission"), (int, float)
    ):
        raise ValueError(
            f"{what} is peaks in nm, {{excitation?, emission}}, not {value!r}"
        )
    excitation = value.get("excitation")
    if excitation is not None and not isinstance(excitation, (int, float)):
        raise ValueError(f"{what}: an excitation peak is in nm, not {excitation!r}")
    _check_peaks(
        None if excitation is None else excitation * 1000, value["emission"] * 1000
    )
    return {
        **({"excitation": excitation} if excitation is not None else {}),
        "emission": value["emission"],
    }


def _stain(value: dict, what: str) -> dict:
    """A stain as stored: `{"absorbance"?: nm, "vector"?: [r, g, b]}`, at least one."""
    absorbance, vector = value.get("absorbance"), value.get("vector")
    if (
        set(value) - {"absorbance", "vector"}
        or (absorbance is None and vector is None)
        or (absorbance is not None and not isinstance(absorbance, (int, float)))
    ):
        raise ValueError(
            f"{what} is a stain, {{absorbance? in nm, vector? [r, g, b]}}, not {value!r}"
        )
    if absorbance is not None:
        _check_absorbance(absorbance * 1000)
    return {
        **({"absorbance": absorbance} if absorbance is not None else {}),
        **({"vector": list(stain_vector(vector))} if vector is not None else {}),
    }


def stain_vector(vector: object) -> tuple[float, float, float]:
    """An RGB optical density, made unit length and rounded (an ensured one compares equal)."""
    if (
        not isinstance(vector, (list, tuple))
        or len(vector) != 3
        or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
            for v in vector
        )
    ):
        raise ValueError(
            f"A stain vector is three optical densities, red, green, blue, none negative: not {vector!r}"
        )
    norm = sum(v * v for v in vector) ** 0.5
    if norm == 0:
        raise ValueError("A stain vector absorbs something: not all zero")
    return tuple(round(v / norm, 4) for v in vector)  # type: ignore[return-value]


# --- kinds and entities ------------------------------------------------------------------


def _categorized(kind: models.EntityKind, category: str | None) -> models.EntityKind:
    """``kind``, refused when it is not of ``category`` (None asks nothing)."""
    if category is None or kind.category == category:
        return kind
    raise ValueError(
        f"The kind {kind.key} is a {kind.category}, not a {category}; change it with `updateEntityKind`"
    )


#: Peaks outside this window (pm) are a typo or the wrong unit, not a fluorophore.
PEAK_WINDOW = (200_000, 1_500_000)
#: A measured curve may reach past its peak's window (pm).
CURVE_WINDOW = (100_000, 2_500_000)
MOST_POINTS = 2000
FLUORESCES = enums.BehaviourTypeChoices.FLUORESCES.value
STAINS = enums.BehaviourTypeChoices.STAINS.value
#: What a channel can detect.
DETECTABLE = (FLUORESCES, STAINS)
STORABLE = enums.BehaviourTypeChoices.STORABLE.value
ORDERABLE = enums.BehaviourTypeChoices.ORDERABLE.value
IDENTIFIABLE = enums.BehaviourTypeChoices.IDENTIFIABLE.value
QUANTIFIED = enums.BehaviourTypeChoices.QUANTIFIED.value
BARCODED = enums.BehaviourTypeChoices.BARCODED.value
ENCODES = enums.BehaviourTypeChoices.ENCODES.value
#: What one tuple says, after (type, target, excitation, emission, expires on, column, relation, storage temperature, storage note, absorbance, stain vector).
_OFFER = (None, None, None, None)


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


def stains(kind: models.EntityKind) -> bool:
    return kind.behaviours.filter(type=STAINS).exists()  # pyright: ignore[reportAttributeAccessIssue]


def detectable(kind: models.EntityKind) -> bool:
    return kind.behaviours.filter(type__in=DETECTABLE).exists()  # pyright: ignore[reportAttributeAccessIssue]


def _behaviour_key(info: Info, kind: models.EntityKind, spec: dict) -> tuple:
    """A behaviour as `(type, target id, excitation, emission, expires on, column, relation type id, storage temperature, storage note, absorbance, stain vector, vendor, catalogue number, pack size, order url)`, checked.

    With ``each`` it is different for each entity and marks a column (RELATES: each one's
    relations, no column); otherwise its value is the kind's.
    """
    type_ = spec["type"]
    if type_ == "RELATES":
        return _relates_key(info, kind, spec)
    if type_ == STORABLE:
        if spec.get("each"):
            raise ValueError(
                f"Where each {kind.key} is, is its placement; STORABLE says how every one is kept"
            )
        note = (spec.get("storage_note") or "").strip() or None
        return (
            type_,
            None,
            None,
            None,
            None,
            None,
            None,
            spec.get("storage_temperature"),
            note,
            None,
            None,
            *_OFFER,
        )
    if type_ == IDENTIFIABLE:
        if spec.get("each"):
            raise ValueError(
                f"Every {kind.key} is named alike: IDENTIFIABLE is the kind's, its template one"
            )
        return (type_, *(None,) * 10, *_OFFER)
    if type_ == BARCODED:
        if spec.get("each"):
            raise ValueError(
                f"Each {kind.key}'s own code is its reference; BARCODED says how every one is drawn"
            )
        return (type_, *(None,) * 10, *_OFFER)
    if type_ == ORDERABLE:
        if spec.get("each"):
            raise ValueError(
                f"Every {kind.key} is ordered alike; say each vendor's offer once"
            )
        return (type_, *(None,) * 10, *_offer(kind, spec))
    if type_ == ENCODES:
        _check_code(kind, spec)
    if type_ == QUANTIFIED and not spec.get("each"):
        raise ValueError(
            f"Each {kind.key} starts with its own amount: QUANTIFIED is each one's"
        )
    if spec.get("each"):
        column = _marked_column(kind, type_, spec.get("attribute"))
        if type_ == QUANTIFIED:
            _quantity_unit(kind, column, spec.get("unit"))
        return (
            type_,
            None,
            None,
            None,
            None,
            column,
            None,
            None,
            None,
            None,
            None,
            *_OFFER,
        )
    if type_ == FLUORESCES:
        _check_peaks(spec.get("excitation"), spec.get("emission"))
        if spec.get("emission") is None:
            raise ValueError(f"{kind.key} fluoresces: give at least its emission peak")
        return (
            type_,
            None,
            spec.get("excitation"),
            spec["emission"],
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            *_OFFER,
        )
    if type_ == STAINS:
        absorbance, vector = spec.get("absorbance"), spec.get("stain_vector")
        if absorbance is None and vector is None:
            raise ValueError(
                f"{kind.key} stains: give its absorbance peak, its stain vector or both"
            )
        _check_absorbance(absorbance)
        return (
            type_,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            absorbance,
            None if vector is None else stain_vector(vector),
            *_OFFER,
        )
    if type_ == "EXPIRES":
        if spec.get("expires_on") is None:
            raise ValueError(
                f"Say the day every {kind.key} expires, or make it each one's own"
            )
        return (
            type_,
            *(None, None, None, spec["expires_on"]),
            *(None,) * 6,
            *_OFFER,
        )
    target = get_for_org(models.EntityKind, info, pk=spec["target"])
    if target.pk == kind.pk:
        raise ValueError(f"{kind.key} cannot {type_.lower().rstrip('s')} itself")
    return (type_, target.pk, *(None,) * 9, *_OFFER)


def _relates_key(info: Info, kind: models.EntityKind, spec: dict) -> tuple:
    if not spec.get("relation"):
        raise ValueError(f"Say how {kind.key} relates: pick a relation type")
    type_ = get_for_org(models.RelationType, info, pk=spec["relation"])
    if spec.get("each"):
        return ("RELATES", *(None,) * 5, type_.pk, *(None,) * 4, *_OFFER)
    if not spec.get("target"):
        raise ValueError(
            f"Say which kind every {kind.key} {type_.label.lower()}, or make it each one's own"
        )
    target = get_for_org(models.EntityKind, info, pk=spec["target"])
    if target.pk == kind.pk:
        raise ValueError(f"{kind.key} cannot relate to itself")
    relations.check_target_kind(type_, target)
    return ("RELATES", target.pk, *(None,) * 4, type_.pk, *(None,) * 4, *_OFFER)


def _offer(kind: models.EntityKind, spec: dict) -> tuple:
    """(vendor, catalogue number, pack size, url), trimmed; a vendor is required."""
    vendor, number, pack, url = (
        (spec.get(name) or "").strip() or None
        for name in ("vendor", "catalog_number", "pack_size", "order_url")
    )
    if vendor is None:
        raise ValueError(f"Say who sells {kind.key}: its vendor")
    if url is not None and not url.startswith(("https://", "http://")):
        raise ValueError(f"{url} is not a web address: start it with https://")
    return vendor, number, pack, url


def _check_absorbance(absorbance: object) -> None:
    if absorbance is not None and not PEAK_WINDOW[0] <= absorbance <= PEAK_WINDOW[1]:  # type: ignore[operator]
        raise ValueError("An absorbance peak lies between 200 and 1500 nm")


def _check_peaks(excitation: object, emission: object) -> None:
    for name, value in (("excitation", excitation), ("emission", emission)):
        if value is not None and not PEAK_WINDOW[0] <= value <= PEAK_WINDOW[1]:  # type: ignore[operator]
            raise ValueError(f"An {name} peak lies between 200 and 1500 nm")


def _quantity_unit(kind: models.EntityKind, column: str, unit: str | None) -> None:
    """The unit a QUANTIFIED kind counts in: its column's, set from ``unit`` when it has none."""
    spec = next(a for a in kind.attributes if a["key"] == column)
    if unit is not None:
        unit = parse_unit(unit)
    if spec.get("unit") is None:
        if unit is None:
            raise ValueError(
                f"Say what {kind.key} is counted in: a `unit` (µl, mg, or `count`)"
            )
        kind.attributes = [
            {**a, "unit": unit} if a["key"] == column else a for a in kind.attributes
        ]
        kind.save(update_fields=["attributes"])
    elif unit is not None and not same_unit(spec["unit"], unit):
        raise ValueError(
            f"{kind.key} is counted in {spec['unit']} (`{column}`), not {unit}"
        )


def _marked_column(kind: models.EntityKind, type_: str, key: str | None) -> str:
    """The column a behaviour different for each entity marks: the one named, else its default, declared (or restored from the archive) if the kind has none."""
    column_type, default = enums.COLUMN_TYPES[type_], enums.DEFAULT_COLUMNS[type_]
    word = type_.lower()
    active = {a["key"]: a for a in kind.attributes}
    if key is None and default not in active:
        archived = next(
            (a for a in kind.archived_attributes if a["key"] == default), None
        )
        if archived is not None and archived["type"] != column_type:
            raise ValueError(
                f"{kind.key} has an archived `{default}` {archived['type']}; name a {column_type} column for what each one {word}"
            )
        kind.archived_attributes = [
            a for a in kind.archived_attributes if a["key"] != default
        ]
        kind.attributes = [
            *kind.attributes,
            archived or {"key": default, "type": column_type},
        ]
        kind.save(update_fields=["attributes", "archived_attributes"])
        return default
    key = key or default
    if key not in active:
        raise ValueError(
            f"{kind.key} has no column `{key}`; it has {sorted(active) or 'none'}"
        )
    if active[key]["type"] != column_type:
        raise ValueError(
            f"What each {kind.key} {word} is a {column_type} column; `{key}` is a {active[key]['type']}"
        )
    return key


def _set_behaviours(
    info: Info, kind: models.EntityKind, specs: list[dict], *, add: bool
) -> None:
    """Add these behaviours, or (not ``add``) make them all it does. A fluorophore something relies on keeps fluorescing.

    The inferred labels of what it reaches are refreshed once, at the end (a bulk insert sends no signal).
    """
    from entity import inferred_labels

    with inferred_labels.batched():
        targets = _write_behaviours(info, kind, specs, add=add)
        inferred_labels.touch(inferred_labels.of_kinds([kind.pk, *targets]))


def _write_behaviours(
    info: Info, kind: models.EntityKind, specs: list[dict], *, add: bool
) -> list[int]:
    """What `_set_behaviours` writes; the kinds its new behaviours target."""
    specs = [_in_its_state(kind, spec) for spec in specs]
    wanted = {
        (
            *_behaviour_key(info, kind, spec),
            _template_of(kind, spec),
            _symbology_of(spec),
            *_code_of(info, kind, spec),
            spec.get("state"),
        )
        for spec in specs
    }
    columns = [key[0] for key in wanted if key[5] is not None]
    if len(columns) != len(set(columns)):
        raise ValueError(f"{kind.key} marks one column for each thing each one does")
    rows = models.KindBehaviour.objects.filter(kind=kind)
    have = {
        (
            r.type,
            r.target_id,
            r.excitation,
            r.emission,
            r.expires_on,
            r.attribute,
            r.relation_id,
            r.storage_temperature,
            r.storage_note,
            r.absorbance,
            None if r.stain_vector is None else tuple(r.stain_vector),
            r.vendor,
            r.catalog_number,
            r.pack_size,
            r.order_url,
            r.pseudonym_template,
            r.barcode_symbology,
            r.promoter_id,
            None if r.needs is None else tuple(r.needs),
            r.state,
        ): r
        for r in rows
    }
    if not add:
        _move_states(have, wanted)
    _check_encoded_once(kind, set(have) if add else set(), wanted)
    _check_identifiable(kind, set(have), wanted, add=add)
    glows = {key for key in have if key[0] == FLUORESCES and key[5] is None}
    for key in wanted - glows if add else ():
        if key[0] != FLUORESCES or key[5] is not None:
            continue
        # Two sources disagreeing on its peaks: one is wrong, not a second fluorescence.
        if any(key[-1] == held[-1] for held in glows):
            where = f" when {key[-1]}" if key[-1] else ""
            raise ValueError(
                f"{kind.key} already fluoresces at other peaks{where}; change them with `updateEntityKind`"
            )
        if glows and (key[-1] is None or any(held[-1] is None for held in glows)):
            raise ValueError(
                f"{kind.key} fluoresces either always or by its state; say the `state` of each with `updateEntityKind`"
            )
    absorbs = {key for key in have if key[0] == STAINS and key[5] is None}
    if (
        add
        and absorbs
        and any(k[0] == STAINS and k[5] is None and k not in absorbs for k in wanted)
    ):
        raise ValueError(
            f"{kind.key} already stains another way; change it with `updateEntityKind`"
        )
    kept = {key for key in have if key[0] == STORABLE}
    if add and kept and any(k[0] == STORABLE and k not in kept for k in wanted):
        raise ValueError(
            f"{kind.key} is already kept another way; change it with `updateEntityKind`"
        )
    if len([k for k in wanted if k[0] == STORABLE]) > 1:
        raise ValueError(f"Say once how {kind.key} is kept")
    drawn = {key for key in have if key[0] == BARCODED}
    labels = {key for key in wanted if key[0] == BARCODED}
    if len(labels) > 1 or (add and len(drawn | labels) > 1):
        raise ValueError(
            f"{kind.key} is labelled with one sort of code; change it with `updateEntityKind`"
        )
    if add and set(columns) & {
        k[0] for k in have if k[5] is not None and k not in wanted
    }:
        raise ValueError(
            f"{kind.key} already marks another column for that; change it with `updateEntityKind`"
        )
    if not add:
        stale = [r.pk for key, r in have.items() if key not in wanted]
        if stale and not any(key[0] in DETECTABLE for key in wanted):
            relied = models.ClassMention.objects.filter(kind=kind, verb="DETECTS")
            borne = models.KindBehaviour.objects.filter(
                target=kind, type__in=["BEARS", ENCODES]
            )
            if detectable(kind) and (relied.exists() or borne.exists()):
                raise ValueError(
                    f"Channels or reagents rely on {kind.key} as what a channel detects; it keeps fluorescing or staining"
                )
        models.KindBehaviour.objects.filter(pk__in=stale).delete()
    models.KindBehaviour.objects.bulk_create(
        [
            models.KindBehaviour(
                kind=kind,
                type=t,
                target_id=target,
                excitation=ex,
                emission=em,
                expires_on=day,
                attribute=column,
                relation_id=relation,
                storage_temperature=temperature,
                storage_note=note,
                absorbance=absorbance,
                stain_vector=None if vector is None else list(vector),
                vendor=vendor,
                catalog_number=number,
                pack_size=pack,
                order_url=url,
                pseudonym_template=template,
                barcode_symbology=symbology,
                promoter_id=promoter,
                needs=None if needs is None else list(needs),
                state=state,
            )
            for (
                t,
                target,
                ex,
                em,
                day,
                column,
                relation,
                temperature,
                note,
                absorbance,
                vector,
                vendor,
                number,
                pack,
                url,
                template,
                symbology,
                promoter,
                needs,
                state,
            ) in wanted - set(have)
        ]
    )
    for spec in specs:
        if spec["type"] == FLUORESCES and not spec.get("each"):
            _draw(kind, spec, add=add)
    return [key[1] for key in wanted - set(have) if isinstance(key[1], int)]


def _in_its_state(kind: models.EntityKind, spec: dict) -> dict:
    """A fluorescence with its state, checked; one left out is the state it has at these peaks."""
    if spec["type"] != FLUORESCES or spec.get("each"):
        return spec
    if "state" not in spec:
        held = models.KindBehaviour.objects.filter(
            kind=kind,
            type=FLUORESCES,
            attribute__isnull=True,
            excitation=spec.get("excitation"),
            emission=spec.get("emission"),
        ).values_list("state", flat=True)
        if len(held) > 1:
            raise ValueError(
                f"{kind.key} fluoresces alike in several states; say which `state` you mean"
            )
        spec = {**spec, "state": held[0] if held else None}
    if spec["state"] is not None:
        _check_state(kind, spec["state"])
    return spec


def _check_state(kind: models.EntityKind, state: str) -> None:
    keys = [s["key"] for s in kind.states]
    if state not in keys:
        raise ValueError(
            f"{kind.key} has no state `{state}`; it has {', '.join(keys) or 'none'}"
        )


def _move_states(have: dict[tuple, models.KindBehaviour], wanted: set[tuple]) -> None:
    """A fluorescence given another state stays the row it is, with its curves."""
    for key in sorted(
        (k for k in wanted - set(have) if k[0] == FLUORESCES), key=lambda k: str(k[-1])
    ):
        old = next((h for h in have if h[:-1] == key[:-1] and h not in wanted), None)
        if old is not None:
            row = have.pop(old)
            row.state = key[-1]
            row.save(update_fields=["state"])
            have[key] = row


def _draw(kind: models.EntityKind, spec: dict, *, add: bool) -> None:
    """Write the curves given with a fluorescence. No part of what it is: its peaks are, and curves left out stay."""
    given = {
        name: _curve(kind, name, spec[name])
        for name in ("excitation_curve", "emission_curve")
        if spec.get(name) is not None
    }
    if not given:
        return
    row = models.KindBehaviour.objects.get(
        kind=kind,
        type=FLUORESCES,
        attribute__isnull=True,
        excitation=spec.get("excitation"),
        emission=spec["emission"],
        state=spec["state"],
    )
    changed = []
    for name, curve in given.items():
        held = getattr(row, name)
        if held == curve:
            continue
        if add and held is not None:
            raise ValueError(
                f"{kind.key} already has another {name.replace('_', ' ')}; change it with `updateEntityKind`"
            )
        setattr(row, name, curve)
        changed.append(name)
    if changed:
        row.save(update_fields=changed)


def _curve(
    kind: models.EntityKind, name: str, points: list[tuple[float, float]]
) -> list[list[float]] | None:
    """A measured curve as stored: rising in wavelength (pm), its best 1, noise below nothing cut off. Empty: none."""
    if not points:
        return None
    what = f"The {name.replace('_', ' ')} of {kind.key}"
    rising = sorted((float(at), float(value)) for at, value in points)
    if not 2 <= len(rising) <= MOST_POINTS:
        raise ValueError(f"{what} has 2 to {MOST_POINTS} points, not {len(rising)}")
    if len({at for at, _ in rising}) != len(rising):
        raise ValueError(f"{what} says one wavelength twice")
    if not all(math.isfinite(value) for _, value in rising):
        raise ValueError(f"{what} has a value that is no number")
    if not (CURVE_WINDOW[0] <= rising[0][0] and rising[-1][0] <= CURVE_WINDOW[1]):
        raise ValueError(f"{what} lies between 100 and 2500 nm")
    most = max(value for _, value in rising)
    if most <= 0:
        raise ValueError(f"{what} is nowhere above nothing")
    return [[at, round(max(0.0, value) / most, 5)] for at, value in rising]


def _check_code(kind: models.EntityKind, spec: dict) -> None:
    """ENCODES is a stretch of DNA's or RNA's: what has it in it (a mouse, a virus) BEARS that."""
    if spec.get("each"):
        raise ValueError(
            f"Every {kind.key} encodes the same; where each thing has its own DNA, that is a kind it BEARS"
        )
    if kind.category == enums.KindCategoryChoices.SPECIMEN.value:
        raise ValueError(
            f"{kind.key} is a specimen: make its DNA a kind of its own, which ENCODES this, and say {kind.key} BEARS it"
        )


def _code_of(
    info: Info, kind: models.EntityKind, spec: dict
) -> tuple[int | None, tuple[int, ...] | None]:
    """(promoter id, the ids of what it needs), checked; only ENCODES has them."""
    if spec["type"] != ENCODES:
        return None, None

    def named(pk: object) -> int:
        found = get_for_org(models.EntityKind, info, pk=pk)
        if found.pk == kind.pk:
            raise ValueError(f"{kind.key} is neither its own promoter nor its own need")
        return found.pk

    promoter = named(spec["promoter"]) if spec.get("promoter") else None
    needs = tuple(sorted({named(pk) for pk in spec.get("needs") or []}))
    return promoter, needs or None


def _check_encoded_once(
    kind: models.EntityKind, have: set[tuple], wanted: set[tuple]
) -> None:
    """One product under one promoter is said once: said twice, what it needs would contradict itself."""
    said = [(key[1], key[-3]) for key in have | wanted if key[0] == ENCODES]
    if len(said) != len(set(said)):
        raise ValueError(
            f"{kind.key} already encodes that with other needs; change them with `updateEntityKind`"
        )


def _symbology_of(spec: dict) -> str | None:
    if spec["type"] != BARCODED:
        return None
    return (
        spec.get("barcode_symbology") or enums.BarcodeSymbologyChoices.DATA_MATRIX.value
    )


def _template_of(kind: models.EntityKind, spec: dict) -> str | None:
    if spec["type"] != IDENTIFIABLE:
        return None
    return identities.check_template(
        spec.get("pseudonym_template") or f"{kind.key.lower()}-{{n:04}}"
    )


def _check_identifiable(
    kind: models.EntityKind, have: set[tuple], wanted: set[tuple], *, add: bool
) -> None:
    """IDENTIFIABLE is a specimen kind's, said before its first entity and kept while it has any:
    names given before it may be real (their history keeps them), and a kind dropping it could be
    renamed. Its template may change (`updateEntityKind`); one at a time."""
    had = {key for key in have if key[0] == IDENTIFIABLE}
    wants = {key for key in wanted if key[0] == IDENTIFIABLE}
    if wants and kind.category != enums.KindCategoryChoices.SPECIMEN.value:
        raise ValueError(
            f"Only a specimen kind is IDENTIFIABLE; {kind.key} is a {kind.category.lower()}"
        )
    if len(wants) > 1 or (add and len(had | wants) > 1):
        raise ValueError(
            f"{kind.key} is named by one template; change it with `updateEntityKind`"
        )
    dropping = had and not wants and not add
    if (wants and not had) or dropping:
        if models.Entity.all_objects.filter(kind=kind).exists():
            raise ValueError(
                f"{kind.key} already has entities: IDENTIFIABLE is said before the first one and kept while any exist"
            )


def has_behaviour(kind: models.EntityKind, type_: str) -> bool:
    return models.KindBehaviour.objects.filter(kind=kind, type=type_).exists()


def marked_columns(type_: str, organization: object = None) -> dict[int, str]:
    """Each kind's column for what each of its entities does (``type_``): kind id → column key."""
    rows = models.KindBehaviour.objects.filter(type=type_, attribute__isnull=False)
    if organization is not None:
        rows = rows.filter(kind__organization=organization)
    return dict(rows.values_list("kind_id", "attribute"))  # pyright: ignore[reportArgumentType]


def kind_expiries(organization: object) -> dict[int, datetime.date]:
    """Kinds whose every entity expires on one day: kind id → that day."""
    return dict(
        models.KindBehaviour.objects.filter(
            type="EXPIRES", attribute__isnull=True, kind__organization=organization
        ).values_list("kind_id", "expires_on")  # pyright: ignore[reportArgumentType]
    )


def expiry_expression(organization: object, prefix: str = "") -> Case | Value:
    """When each entity expires, as a query expression: its own day in the column its kind marks, else its kind's day."""
    whens = [
        When(
            Q(**{f"{prefix}kind_id": kind}, **{f"{prefix}attributes__has_key": column}),
            then=Cast(KeyTextTransform(column, f"{prefix}attributes"), DateField()),
        )
        for kind, column in marked_columns("EXPIRES", organization).items()
    ] + [
        When(Q(**{f"{prefix}kind_id": kind}), then=Value(day))
        for kind, day in kind_expiries(organization).items()
    ]
    if not whens:
        return Value(None, output_field=DateField())
    return Case(*whens, default=Value(None), output_field=DateField())


def expiring_q(organization: object, before: datetime.date, prefix: str = "") -> Q:
    """Entities expiring on or before ``before``: by their own day, else their kind's."""
    nothing = Q(**{f"{prefix}pk__in": []})
    q = nothing
    columns = marked_columns("EXPIRES", organization)
    for kind, column in columns.items():
        q |= Q(
            **{
                f"{prefix}kind_id": kind,
                f"{prefix}attributes__{column}__lte": before.isoformat(),
            }
        )
    for kind, day in kind_expiries(organization).items():
        if day <= before:
            own = (
                Q(**{f"{prefix}attributes__has_key": columns[kind]})
                if kind in columns
                else nothing
            )
            q |= Q(**{f"{prefix}kind_id": kind}) & ~own
    return q


def own_values(
    entities: Iterable[models.Entity], view: Callable[[int, dict], dict] | None = None
) -> list[tuple[int, int, str, object]]:
    """What each entity does of its own: `(entity id, kind id, type, value)` for each behaviour its kind marks a column for, as the viewer may see them."""
    entities = list(entities)
    columns: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for kind_id, type_, column in models.KindBehaviour.objects.filter(
        kind_id__in={e.kind_id for e in entities},  # pyright: ignore[reportAttributeAccessIssue]
        attribute__isnull=False,
    ).values_list("kind_id", "type", "attribute"):
        columns[kind_id].append((type_, column))
    found = []
    for entity in entities:
        values = entity.attributes or {}
        if view is not None:
            values = view(entity.pk, values)
        for type_, column in columns.get(entity.kind_id, []):  # pyright: ignore[reportAttributeAccessIssue]
            if values.get(column) is not None:
                found.append((entity.pk, entity.kind_id, type_, values[column]))  # pyright: ignore[reportAttributeAccessIssue]
    return found


def ensure_kind(
    info: Info,
    key: str,
    label: str | None = None,
    description: str | None = None,
    category: str | None = None,
) -> models.EntityKind:
    """The organization's kind of this key, made on first ask: a new one needs its ``category``."""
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
    if category is None:
        raise ValueError(
            f"No kind {key} yet: say its category (SPECIMEN, STRUCTURE or REAGENT) to make it"
        )
    try:
        with transaction.atomic():
            return models.EntityKind.objects.create(
                organization=ctx.organization,
                key=key,
                label=label or key,
                description=description,
                category=category,
                creator=ctx.user,
            )
    except IntegrityError:
        kind = models.EntityKind.objects.get(organization=ctx.organization, key=key)
        return _categorized(kind, category)


def set_short_label(kind: models.EntityKind, given: str | None) -> None:
    """What the kind is called where there is no room; nothing, or its own label, is none."""
    text = (given or "").strip()
    if len(text) > 64:
        raise ValueError(
            f"A short label has at most 64 characters, not {len(text)}: '{text[:40]}…'"
        )
    kind.short_label = text if text and text != kind.label else None
    kind.save(update_fields=["short_label"])


def resolve_kind(
    info: Info,
    *,
    id: str | None = None,
    key: str | None = None,
    made_as: str | None = None,
) -> models.EntityKind:
    """A kind by id, or by key: an existing one as it is, a new one made as ``made_as``."""
    if (id is None) == (key is None):
        raise ValueError("Name a kind by `kind` (its id) or `kindKey`, exactly one")
    if id is not None:
        return get_for_org(models.EntityKind, info, pk=id)
    ctx = CreationContext.from_info(info)
    found = models.EntityKind.objects.filter(
        organization=ctx.organization, key=key
    ).first()
    return found or ensure_kind(info, key, category=made_as)  # type: ignore[arg-type]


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
    name: str | None,
    part_of: str | None = None,
    frame: str | None = None,
    reference: str | None = None,
    attributes: dict | None = None,
) -> models.Entity:
    """A new entity, or the one already holding ``reference`` (whose kind must agree; given attributes fill, never overwrite).

    No name: the kind's next. An IDENTIFIABLE kind's are its pseudonyms, and a given one is refused.
    No reference: a BARCODED kind's get a code of their own.
    """
    ctx = CreationContext.from_info(info)
    template = identities.template_of(kind)
    if template is not None and name:
        raise ValueError(
            f"A {kind.key} is named by its pseudonym ({template}); who it is goes in `setIdentity`"
        )
    values = checked_values(
        attributes or {}, kind.attributes, f"The kind {kind.key}", noun="attribute"
    )
    check_kind_lists(kind, values)
    parent = get_for_org(models.Entity, info, pk=part_of) if part_of else None
    if parent is not None:
        containment.check(kind, parent)
    space = get_for_org(core_models.CoordinateSystem, info, pk=frame) if frame else None
    fields = dict(
        organization=ctx.organization,
        kind=kind,
        name=name,
        part_of=parent,
        attributes=values,
        creator=ctx.user,
    )
    if reference is None:
        fields["name"] = _new_name(kind, name, template)
        if barcodes.is_barcoded(kind):
            fields["reference"] = barcodes.issue(ctx.organization.id)
        made = models.Entity.objects.create(**fields)
        if space is not None:
            frames.bind(made, space, main=True)
        return made

    reference, app = coordinate_system_logic.resolve_reference(
        reference, ctx.app_identifier
    )
    lookup = dict(organization=ctx.organization, reference=reference, reference_app=app)
    existing = models.Entity.objects.filter(**lookup).first()
    if existing is None:
        fields["name"] = _new_name(kind, name, template, reference)
        try:
            with transaction.atomic():
                made = models.Entity.objects.create(
                    **fields, reference=reference, reference_app=app
                )
                if space is not None:
                    frames.bind(made, space, main=True)
                return made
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
    if space is not None:
        frames.bind(existing, space)
    missing = {k: v for k, v in values.items() if k not in existing.attributes}
    if missing:
        existing.attributes = {**existing.attributes, **missing}
        existing.save(update_fields=["attributes"])
    return existing


def _new_name(
    kind: models.EntityKind,
    name: str | None,
    template: str | None,
    reference: str | None = None,
) -> str:
    """The given name; else, the kind locked, its next pseudonym or its next numbered name."""
    if name:
        return name
    locked = lock_kind(kind)
    if template:
        return identities.issue(locked, template, reference)
    return next_name(locked)


def set_reference(info: Info, entity: models.Entity, reference: str) -> models.Entity:
    """Give an entity its code, once: a code names one thing, so it is never moved or changed."""
    reference, app = coordinate_system_logic.resolve_reference(
        reference, CreationContext.from_info(info).app_identifier
    )
    if entity.reference is not None:
        if (entity.reference, entity.reference_app) == (reference, app):
            return entity
        raise ValueError(
            f"'{entity.name}' already has its reference; a code is set once"
        )
    held = models.Entity.objects.filter(
        organization_id=entity.organization_id, reference=reference, reference_app=app
    ).first()
    if held is not None:
        raise ValueError(f"The reference {reference!r} already names '{held.name}'")
    entity.reference, entity.reference_app = reference, app
    entity.save(update_fields=["reference", "reference_app"])
    return entity


def issue_barcodes(entities: list[models.Entity]) -> None:
    """Give each its code, one that has a reference keeping it: made before its kind was BARCODED."""
    for entity in entities:
        if not barcodes.is_barcoded(entity.kind):
            raise ValueError(
                f"'{entity.name}' is a {entity.kind.key}, which is not BARCODED"
            )
        if entity.reference is None:
            entity.reference = barcodes.issue(entity.organization_id)
            entity.save(update_fields=["reference"])


def set_attributes(entity: models.Entity, given: dict) -> None:
    """Merge the given values in; null removes one, even one its kind no longer declares."""
    kind = entity.kind
    values = checked_values(
        {k: v for k, v in given.items() if v is not None},
        kind.attributes,
        f"The kind {kind.key}",
        noun="attribute",
    )
    check_kind_lists(kind, values)
    merged = {**entity.attributes, **values}
    entity.attributes = {k: v for k, v in merged.items() if given.get(k, v) is not None}


def _check_counted_unit(kind: models.EntityKind, new: dict[str, dict]) -> None:
    """A counted kind's uses and stock checks are stored in its unit: it stays once one is."""
    column = (
        models.KindBehaviour.objects.filter(kind=kind, type=QUANTIFIED)
        .values_list("attribute", flat=True)
        .first()
    )
    old = next((a for a in kind.attributes if a["key"] == column), None)
    if column is None or old is None or column not in new:
        return
    if same_unit(new[column].get("unit"), old.get("unit")):
        return
    used = models.Participant.objects.filter(of_kind_q(kind.pk), amount__isnull=False)
    checked = models.StockCheck.objects.filter(entity__kind=kind)
    if used.exists() or checked.exists():
        raise ValueError(
            f"Uses and stock checks of {kind.key} are stored in {old.get('unit')}: `{column}` keeps it"
        )


def set_kind_attributes(
    kind: models.EntityKind,
    declared: list[dict],
    *,
    fill_only: bool,
    marks_checked: bool = True,
) -> None:
    """Declare what a kind's entities record. A column left out is archived, its values kept; declared again, it is restored. A held value keeps its key's type, unit and choice."""
    check_fields(declared, "attribute")
    if declared == kind.attributes:
        return
    if fill_only and kind.attributes:
        raise ValueError(
            f"The kind {kind.key} already declares other attributes; change them with `updateEntityKind`"
        )
    new = {spec["key"]: spec for spec in declared}
    _check_counted_unit(kind, new)
    for old in [*kind.attributes, *kind.archived_attributes]:
        key = old["key"]
        held = models.Entity.objects.filter(kind=kind, attributes__has_key=key)
        if key not in new or not held.exists():
            continue
        as_held = f"{old['type']}{' in ' + old['unit'] if old.get('unit') else ''}"
        if new[key]["type"] != old["type"]:
            raise ValueError(
                f"Entities of {kind.key} hold `{key}` as a {as_held}; its type stays"
            )
        if not same_unit(new[key].get("unit"), old.get("unit")):
            raise ValueError(
                f"Entities of {kind.key} hold `{key}` as a {as_held}; its unit stays"
            )
        dropped = set(choice_values(old)) - set(choice_values(new[key]))
        in_use = sorted(
            c for c in dropped if held.filter(attributes__contains={key: c}).exists()
        )
        if in_use:
            raise ValueError(
                f"Entities of {kind.key} hold `{key}` = {', '.join(in_use)}; keep those choices"
            )
        low, high = new[key].get("min"), new[key].get("max")
        if low is not None or high is not None:
            outside = sorted(
                {
                    v
                    for v in held.values_list(f"attributes__{key}", flat=True)
                    if out_of_bounds(v, new[key])
                },
                key=str,
            )
            if outside:
                raise ValueError(
                    f"Entities of {kind.key} hold `{key}` = {', '.join(map(str, outside[:5]))}, outside {low}..{high}"
                )
    archived = [
        *(a for a in kind.archived_attributes if a["key"] not in new),
        *(
            a
            for a in kind.attributes
            if a["key"] not in new
            and all(b["key"] != a["key"] for b in kind.archived_attributes)
        ),
    ]
    kind.attributes, kind.archived_attributes = declared, archived
    kind.save(update_fields=["attributes", "archived_attributes"])
    if marks_checked:
        check_marks(kind)


def check_marks(kind: models.EntityKind) -> None:
    """Each column a behaviour marks is in use and of its type."""
    active = {a["key"]: a for a in kind.attributes}
    for key, type_ in models.KindBehaviour.objects.filter(
        kind=kind, attribute__isnull=False
    ).values_list("attribute", "type"):
        word, column_type = str(type_).lower(), enums.COLUMN_TYPES[str(type_)]
        if key not in active:
            raise ValueError(
                f"`{key}` holds what each {kind.key} {word}; take that behaviour away before archiving it"
            )
        if active[key]["type"] != column_type:
            raise ValueError(
                f"`{key}` holds what each {kind.key} {word}: it stays a {column_type}"
            )


def set_kind_states(
    kind: models.EntityKind, declared: list[dict], *, add: bool
) -> None:
    """The states its molecules can be in: replaced, or (``add``) those it lacks added. `check_states` follows."""
    keys = [s["key"] for s in declared]
    if len(keys) != len(set(keys)):
        raise ValueError(f"{kind.key} says a state twice")
    if add:
        have = {s["key"] for s in kind.states}
        declared = [*kind.states, *(s for s in declared if s["key"] not in have)]
    if declared != kind.states:
        kind.states = declared
        kind.save(update_fields=["states"])


def check_states(kind: models.EntityKind) -> None:
    """States are a molecule's, and one a behaviour holds in stays."""
    if kind.states and kind.category == enums.KindCategoryChoices.SPECIMEN.value:
        raise ValueError(
            f"{kind.key} is a specimen: what happens to one is an event or an attribute, not a state"
        )
    for state in models.KindBehaviour.objects.filter(
        kind=kind, state__isnull=False
    ).values_list("state", flat=True):
        _check_state(kind, str(state))


def delete_archived_attribute(kind: models.EntityKind, key: str) -> int:
    """Delete an archived column and every value of it (an admin's, deliberately); their history keeps them. How many entities lost one."""
    if any(a["key"] == key for a in kind.attributes):
        raise ValueError(f"`{key}` is in use on {kind.key}: archive it first")
    if all(a["key"] != key for a in kind.archived_attributes):
        raise ValueError(f"{kind.key} has no archived column `{key}`")
    held = models.Entity.objects.filter(kind=kind, attributes__has_key=key)
    count = 0
    for entity in held:
        entity.attributes = {k: v for k, v in entity.attributes.items() if k != key}
        entity.save(update_fields=["attributes"])
        count += 1
    kind.archived_attributes = [a for a in kind.archived_attributes if a["key"] != key]
    kind.save(update_fields=["archived_attributes"])
    return count


def check_kind_lists(kind: models.EntityKind, values: dict) -> None:
    """A KINDS value names kinds of the entity's organization, never its own kind."""
    kinds = {a["key"] for a in kind.attributes if a["type"] == "KINDS"}
    for key in kinds & set(values):
        ids = [str(i) for i in values[key]]
        found = set(
            str(pk)
            for pk in models.EntityKind.objects.filter(
                organization_id=kind.organization_id,  # pyright: ignore[reportAttributeAccessIssue]
                pk__in=[i for i in ids if i.isdigit()],
            ).values_list("pk", flat=True)
        )
        missing = [i for i in ids if i not in found]
        if missing:
            raise ValueError(f"`{key}`: there is no kind {', '.join(missing)}")
        if str(kind.pk) in ids:
            raise ValueError(
                f"`{key}`: an entity of {kind.key} cannot name its own kind"
            )
        values[key] = list(dict.fromkeys(ids))


# --- the part_of tree -----------------------------------------------------------------------


def set_part_of(info: Info, *, entity: str, part_of: str) -> models.Entity:
    """Say once what a thing that was part of nothing is in: ``entity`` and its parts go below ``part_of``.

    Never a move: a thing already in something keeps it (asking for the same is no change). Both
    rows are locked, entities in pk order as every write on the tree takes them, so two of these
    cannot cross into a cycle and a part made meanwhile below either waits (`ancestry.write`).
    The caller holds the transaction.
    """
    thing = get_for_org(models.Entity, info, pk=entity)
    parent = get_for_org(models.Entity, info, pk=part_of)
    if thing.pk == parent.pk:
        raise ValueError(f"'{thing.name}' cannot be part of itself")
    locked = {
        row.pk: row
        for row in models.Entity.objects.select_for_update()
        .filter(pk__in=[thing.pk, parent.pk])
        .order_by("pk")
    }
    thing, parent = locked[thing.pk], locked[parent.pk]
    if thing.part_of_id is not None:
        if thing.part_of_id == parent.pk:
            return thing
        raise ValueError(
            f"'{thing.name}' is already part of entity {thing.part_of_id}: what a thing is part of is said once, never moved"
        )
    if models.EntityAncestry.objects.filter(
        ancestor_id=thing.pk, descendant_id=parent.pk
    ).exists():
        raise ValueError(
            f"'{parent.name}' is part of '{thing.name}': it cannot also hold it"
        )
    below = (
        models.EntityAncestry.objects.filter(ancestor_id=thing.pk)
        .order_by("-depth")
        .values_list("depth", flat=True)
        .first()
    ) or 0
    above = (
        models.EntityAncestry.objects.filter(descendant_id=parent.pk)
        .order_by("-depth")
        .values_list("depth", flat=True)
        .first()
    ) or 0
    if below + 1 + above > ancestry.MAX_DEPTH:
        raise ValueError(
            f"Under '{parent.name}' the tree would be {below + 1 + above} deep; {ancestry.MAX_DEPTH} at most"
        )
    containment.check(thing.kind, parent)
    # The rows first: saving refreshes the inferred labels of what is measured in or below it,
    # and those read what it is now part of.
    ancestry.attach(thing.pk, parent.pk)
    thing.part_of = parent
    thing.save(update_fields=["part_of"])
    # ACROSS between it (or its parts) and what holds it is WITHIN now.
    frame_relation.refresh(
        set(
            models.SpecimenFrame.objects.filter(
                entity__ancestor_links__ancestor_id=thing.pk
            ).values_list("frame_id", flat=True)
        )
    )
    return thing


def next_name(kind: models.EntityKind) -> str:
    """A name for a new thing of a kind: its label and the next number after its things' (`Sample 13`).

    Two callers asking at once get the same answer; one about to make the thing locks the kind
    first (`lock_kind`), so the second asks after the first's thing is committed.
    """
    names = models.Entity.objects.filter(kind=kind).values_list("name", flat=True)
    numbers = [int(m.group(1)) for name in names if (m := _NUMBERED.search(name))]
    return f"{kind.label} {max(numbers, default=len(numbers)) + 1}"


_NUMBERED = re.compile(r"(\d+)\s*$")


def lock_kind(kind: models.EntityKind) -> models.EntityKind:
    """Hold a kind until the transaction ends: what names its next thing is asked one at a time.

    NO KEY: a row naming the kind (an entity of it, a fact) key-shares it at commit, and must not
    wait on a name being picked.
    """
    return models.EntityKind.objects.select_for_update(no_key=True).get(pk=kind.pk)


def _tree(ids: Iterable[int], *, down: bool, depth: int) -> set[int]:
    """``ids`` and everything below them (``down``) or above them, ``depth`` hops at most."""
    start = list({int(i) for i in ids})
    if not start:
        return set()
    rows = models.EntityAncestry.objects.filter(depth__lte=min(depth, MAX_TREE_DEPTH))
    if down:
        return set(
            rows.filter(ancestor_id__in=start).values_list("descendant_id", flat=True)
        )
    return set(
        rows.filter(descendant_id__in=start).values_list("ancestor_id", flat=True)
    )


def descendant_ids(ids: Iterable[int], depth: int = MAX_TREE_DEPTH) -> set[int]:
    """The entities and all their parts, transitively."""
    return _tree(ids, down=True, depth=depth)


def ancestor_ids(ids: Iterable[int], depth: int = MAX_TREE_DEPTH) -> set[int]:
    """The entities and everything they are part of."""
    return _tree(ids, down=False, depth=depth)


# --- protocols and events -------------------------------------------------------------------


def check_fields(declared: list[dict], what: str) -> None:
    """Keys once each; a CHOICE with distinct choices; a unit and bounds on a number only. Normalizes in place."""
    keys = [spec["key"] for spec in declared]
    if len(keys) != len(set(keys)):
        raise ValueError(f"Each {what} key is declared once: {keys}")
    for spec in declared:
        name, type_ = f"The {what} `{spec['key']}`", spec["type"]
        for text in ("label", "description"):
            if not (spec.get(text) or "").strip():
                spec.pop(text, None)
            else:
                spec[text] = spec[text].strip()
        choices = spec.get("choices") or []
        if type_ == "CHOICE":
            values = [c["value"] for c in choices]
            if not values or len(values) != len(set(values)) or not all(values):
                raise ValueError(f"{name} is a CHOICE: give its distinct `choices`")
            for choice in choices:
                for text in ("label", "description"):
                    if not (choice.get(text) or "").strip():
                        choice.pop(text, None)
        elif choices:
            raise ValueError(f"Only a CHOICE takes `choices`; {name} is a {type_}")
        numeric = type_ in ("FLOAT", "INT")
        if spec.get("unit") is not None:
            if not numeric:
                raise ValueError(f"Only a FLOAT or INT has a unit; {name} is a {type_}")
            spec["unit"] = parse_unit(spec["unit"])
        low, high = spec.get("min"), spec.get("max")
        if (low is not None or high is not None) and not numeric:
            raise ValueError(f"Only a FLOAT or INT has bounds; {name} is a {type_}")
        if low is not None and high is not None and low > high:
            raise ValueError(f"{name} runs from min to max: {low} is above {high}")
        if type_ in ("KINDS", "PEAKS", "STAIN") and what != "attribute":
            raise ValueError(f"Only an attribute is a {type_}; {name} is not")


def choice_values(spec: dict) -> list[str]:
    """A CHOICE's values, in order."""
    return [c["value"] for c in spec.get("choices") or []]


def same_unit(a: str | None, b: str | None) -> bool:
    """Whether two unit spellings name one unit (`um`, `micrometer`)."""
    if a is None or b is None:
        return a == b
    ureg = get_registry()
    try:
        return ureg.Unit(normalize_compact_units(a)) == ureg.Unit(
            normalize_compact_units(b)
        )
    except Exception:  # noqa: BLE001 - an unparsable stored spelling only equals itself
        return a == b


def out_of_bounds(value: object, spec: dict) -> bool:
    """Whether a number lies outside its column's `min`/`max`."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    low, high = spec.get("min"), spec.get("max")
    return (low is not None and value < low) or (high is not None and value > high)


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
        if type_ == "CHOICE" and value not in choice_values(spec):
            raise ValueError(
                f"{what}: `{key}` is one of {choice_values(spec)}, not {value!r}"
            )
        if out_of_bounds(value, spec):
            raise ValueError(
                f"{what}: `{key}` lies in {spec.get('min')}..{spec.get('max')}, not {value!r}"
            )
        if type_ == "PEAKS" and isinstance(value, dict):
            value = _peaks(value, f"{what}: `{key}`")
        if type_ == "STAIN" and isinstance(value, dict):
            value = _stain(value, f"{what}: `{key}`")
        if (
            type_ == "KINDS"
            and isinstance(value, list)
            and not all(
                isinstance(i, (str, int))
                and not isinstance(i, bool)
                and str(i).isdigit()
                for i in value
            )
        ):
            raise ValueError(f"{what}: `{key}` is a list of kind ids, not {value!r}")
        if type_ == "DATE" and isinstance(value, str):
            try:
                value = datetime.date.fromisoformat(value).isoformat()
            except ValueError:
                raise ValueError(
                    f"{what}: `{key}` is a date (2026-12-08), not {value!r}"
                ) from None
        out[key] = value
    return out


def check_media(info: Info, document: object) -> list[Any]:
    """The stores a document's pictures show: each this organization's, an uploaded picture, not deleted data."""
    for node in kursiv_document.nodes(document):
        if node.get("type") == kursiv_document.IMAGE and not node.get("media"):
            if node.get("url"):
                raise ValueError(
                    "A picture in the steps links to somewhere else: upload the picture instead, so it stays with the protocol"
                )
            raise ValueError(
                "A picture in the steps has not finished uploading: wait for it, then save"
            )
    ids = kursiv_document.media(document)
    if not ids:
        return []
    stores = {
        str(s.pk): s for s in for_org(core_models.MediaStore, info).filter(pk__in=ids)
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


#: A participant named in the text: ``{type: "role", role: <role key>}``.
ROLE_MENTION = "role"


def check_role_mentions(document: object, roles: list[dict]) -> None:
    """Every participant the steps name is one the protocol declares (or the implicit `applied`)."""
    declared = roles_of(roles)
    for node in kursiv_document.nodes(document):
        if node.get("type") == ROLE_MENTION and node.get("role") not in declared:
            raise ValueError(
                f"The steps name @{node.get('role')}, which is not one of its participants: add it, or take it out of the text"
            )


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
    kursiv_document.check(document)
    return kursiv_document.text(document) or None, document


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
        role["tags"] = kind_tags.normalized(role.get("tags") or [])
        if not role.get("direction"):
            role["direction"] = inferred_direction(
                role, [kind.category for kind in kinds]
            )
        if role.get("max") is not None and role["max"] < (role.get("min") or 0):
            raise ValueError(
                f"Role `{role['key']}` takes at most {role['max']} but at least {role['min']}"
            )
        if not role.get("allow_unknown"):
            role.pop("allow_unknown", None)
        elif role["direction"] == "OUT":
            raise ValueError(
                f"Role `{role['key']}` is OUT: what an event makes is never unknown"
            )
    declared = roles_of(roles)
    for role in roles:
        sources = role.get("made_from") or []
        if not sources:
            role.pop("made_from", None)
            continue
        if role["direction"] == "IN":
            raise ValueError(
                f"Role `{role['key']}` is IN: only an OUT or THROUGH role is made from others"
            )
        for key in sources:
            source = declared.get(key)
            if source is None or key == role["key"]:
                raise ValueError(
                    f"Role `{role['key']}` is made from `{key}`, which is no other role of the protocol"
                )
            if source["direction"] == "OUT":
                raise ValueError(
                    f"Role `{role['key']}` is made from `{key}`, an OUT role: made from what went in or through"
                )


def _comparable(value: object) -> object:
    """Declarations without unset fields: a save that only drops a null or an empty list changes nothing."""
    if isinstance(value, list):
        return [_comparable(v) for v in value]
    if isinstance(value, dict):
        return {k: _comparable(v) for k, v in value.items() if v not in (None, [])}
    return value


class _Keep:
    def __repr__(self) -> str:
        return "KEEP"


#: An edit's field left out: it keeps what it was.
KEEP: Any = _Keep()


def checked_setup_need(info: Info, need: dict | None) -> dict | None:
    """A protocol's setup need with its setups found in the organization; null, none."""
    if need is None:
        return None
    setups = [
        get_for_org(core_models.Setup, info, pk=setup)
        for setup in need.get("setups") or []
    ]
    categories = sorted({c.strip() for c in need.get("categories") or [] if c.strip()})
    return {"setups": [str(s.pk) for s in setups], "categories": categories}


def suits(need: dict | None, setup: core_models.Setup) -> bool:
    """Whether a protocol needing ``need`` can run on ``setup``: one it names, or of a category it names."""
    if need is None:
        return True
    setups, categories = need.get("setups") or [], need.get("categories") or []
    if not (setups or categories):
        return True
    wanted = {c.casefold() for c in categories}
    return str(setup.pk) in setups or (setup.category or "").casefold() in wanted


def checked_thing_slots(slots: list[dict]) -> list[dict]:
    """A protocol's thing slots: keys unique, empty fields dropped."""
    keys = [slot["key"] for slot in slots]
    if len(keys) != len(set(keys)):
        raise ValueError("Each thing a protocol uses has a key of its own")
    return [{k: v for k, v in slot.items() if v not in (None, "")} for slot in slots]


def checked_duration(duration: datetime.timedelta | None) -> datetime.timedelta | None:
    """A protocol's duration: positive, or none."""
    if duration is not None and duration <= datetime.timedelta():
        raise ValueError(
            "A protocol takes some time: give a positive duration, or none"
        )
    return duration


def suitable_setups(info: Info, need: dict | None) -> QuerySet:
    """The organization's setups a protocol needing ``need`` runs on; none when it needs none."""
    if need is None:
        return core_models.Setup.objects.none()
    setups = for_org(core_models.Setup, info)
    named, categories = need.get("setups") or [], need.get("categories") or []
    if not (named or categories):
        return setups
    category = Q()
    for c in categories:
        category |= Q(category__iexact=c)
    return setups.filter(Q(pk__in=named) | category)


def protocols_running_on(info: Info, setup: core_models.Setup) -> list[int]:
    """Ids of the organization's protocols that `suits` this setup."""
    needing = for_org(models.Protocol, info).filter(setup_need__isnull=False)
    return [
        pk for pk, need in needing.values_list("pk", "setup_need") if suits(need, setup)
    ]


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
    setup_need: dict | None = KEEP,
    duration: datetime.timedelta | None = KEEP,
    thing_slots: list[dict] | None = None,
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
        "setup_need",
        "duration",
        "thing_slots",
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
    if setup_need is not KEEP:
        protocol.setup_need = checked_setup_need(info, setup_need)
    if duration is not KEEP:
        protocol.duration = checked_duration(duration)
    if thing_slots is not None:
        protocol.thing_slots = checked_thing_slots(thing_slots)
    _check_declarations(info, protocol.roles, protocol.parameters)
    media = check_media(info, protocol.document)
    check_role_mentions(protocol.document, protocol.roles)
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
    setup_need: dict | None = None,
    duration: datetime.timedelta | None = None,
    thing_slots: list[dict] | None = None,
) -> models.Protocol:
    description, document = described(description, document)
    _check_declarations(info, roles, parameters)
    setup_need = checked_setup_need(info, setup_need)
    media = check_media(info, document)
    check_role_mentions(document, roles)
    ctx = CreationContext.from_info(info)
    with transaction.atomic():
        protocol = models.Protocol.objects.create(
            organization=ctx.organization,
            name=name,
            description=description,
            document=document,
            roles=roles,
            parameters=parameters,
            setup_need=setup_need,
            thing_slots=checked_thing_slots(thing_slots or []),
            duration=checked_duration(duration),
            action=action,
            creator=ctx.user,
        )
        link_media(protocol, media)
    return protocol


def _kept[T](value: T, current: object, field: str) -> T:
    """``value``; left out, ``current``'s ``field``."""
    return getattr(current, field) if value is KEEP else value


def _check_revision(record: models.Event, revision: int | None) -> None:
    if revision is not None and revision != record.revision:
        raise ValueError(
            f"{type(record).__name__} {record.pk} changed since you read it (revision {record.revision}, you read {revision}); read it again"
        )


def _check_sighted(info: Info, event: models.Event) -> None:
    """Refuse a user blind to what the event used: an edit could not keep what they cannot see."""
    from entity import blinding

    view = blinding.view_of(info)
    if event.pk in view.hidden_events or event.pk in view.withheld:
        raise PermissionError(
            f"You are blind to what event {event.pk} used; someone who is not edits it"
        )


def _check_span(start: datetime.datetime | None, end: datetime.datetime | None) -> None:
    if start is not None and end is not None and end < start:
        raise ValueError(
            f"It ends ({end:%Y-%m-%d %H:%M}) before it starts ({start:%Y-%m-%d %H:%M})"
        )


@dataclasses.dataclass(frozen=True)
class ParticipantSpec:
    role: str
    #: (editing an event) the participant this is, whose row it keeps.
    id: str | None = None
    entity: str | None = None
    parameters: dict = dataclasses.field(default_factory=dict)
    #: (OUT) a new entity: its kind (`kind_id`, or a key made on first ask), name, and optionally what it is part of.
    #: (IN, THROUGH) the kind of one no one knows, where its role allows that.
    kind: str | None = None
    kind_id: str | None = None
    name: str | None = None
    part_of: str | None = None
    reference: str | None = None
    #: What other participants of the same call name it by in `made_from`; unset, its entity's id.
    key: str | None = None
    #: (OUT, THROUGH) the participants it was made from, by key: overrides its role's `made_from`.
    made_from: tuple[str, ...] | None = None
    #: (a QUANTIFIED kind) how much it used: (value, unit).
    amount: tuple[float, str] | None = None


PROCEDURE = enums.EventCategoryChoices.PROCEDURE.value
MEASUREMENT = enums.EventCategoryChoices.MEASUREMENT.value
OCCURRENCE = enums.EventCategoryChoices.OCCURRENCE.value


def _check_shape(
    category: str,
    recipe: models.Protocol | None,
    name: str | None,
    participants: Sequence[ParticipantSpec],
    measured: Sequence["MeasuredSpec"],
) -> None:
    """Refuse what its category cannot have."""
    if category == PROCEDURE and recipe is None:
        raise ValueError("A procedure follows a protocol: name one")
    if category == OCCURRENCE and recipe is not None:
        raise ValueError("An occurrence is done by no one: it follows no protocol")
    if category == OCCURRENCE and not name:
        raise ValueError("Name the occurrence: Birth, Death, Seizure")
    if category == MEASUREMENT and participants:
        raise ValueError(
            "A measurement only observes: it has no participants. Record what was done first (a contrast agent given) as a procedure"
        )
    if category != MEASUREMENT and measured:
        raise ValueError("Only a measurement acquires data (`measured`)")


def record_event(
    info: Info,
    *,
    category: str = PROCEDURE,
    protocol: str | None = None,
    name: str | None = None,
    start: datetime.datetime | None = None,
    end: datetime.datetime | None = KEEP,
    parameters: dict | None = None,
    participants: Sequence[ParticipantSpec] = (),
    measured: Sequence["MeasuredSpec"] = (),
    note: str | None = None,
    setup: str | None = None,
    plan: str | None = None,
) -> models.Event:
    """One event, and its participants (OUT entities named by kind are made with it) or, a measurement, its data.

    Without ``start`` a measurement spans when its data was recorded; else no one knows when.
    The inferred labels of what it reaches are refreshed once, after the last participant.
    """
    from entity import inferred_labels

    ctx = CreationContext.from_info(info)
    recipe = get_for_org(models.Protocol, info, pk=protocol) if protocol else None
    _check_shape(category, recipe, name, participants, measured)
    if any(spec.id is not None for spec in participants):
        raise ValueError("A participant's `id` is for editing an event: leave it out")
    version: Any = current_version(recipe) if recipe is not None else None
    parameters = _checked_parameters(recipe, version, parameters or {})
    # A measurement takes no participants (refused above), so its protocol's roles ask for none.
    roles, values = (
        ({}, [])
        if category == MEASUREMENT
        else _checked_participants(recipe, version, participants)
    )
    if category == MEASUREMENT and start is None:
        start, spanned = measuring.envelope(
            [measuring.window(*_source_fields(info, spec.source)) for spec in measured]
        )
        end = spanned if end is KEEP else end
    end = None if end is KEEP else end
    _check_span(start, end)
    with inferred_labels.batched(), transaction.atomic():
        event = models.Event.objects.create(
            organization=ctx.organization,
            category=category,
            name=name,
            protocol=recipe,
            protocol_version=version,
            start=start,
            end=end,
            parameters=parameters,
            note=note,
            setup=get_for_org(core_models.Setup, info, pk=setup) if setup else None,
            creator=ctx.user,
        )
        made = [
            _participate(info, ctx, event, roles, spec, own)
            for spec, own in zip(participants, values, strict=True)
        ]
        _link_sources(event, roles, list(zip(participants, made, strict=True)))
        for item in measured:
            create_instance_mention(
                info,
                verb="MEASURES",
                entity=item.entity,
                source=item.source,
                event=event,
                feature=item.feature,
            )
        if measured:
            _check_setup(event)
        if plan is not None:
            from entity import planning

            planning.fulfil(info, plan, event)
    return event


def _check_setup(event: models.Event) -> None:
    """A measurement's setup is its data's: filled when one is named, refused when another is."""
    from core.logic import instrument as instrument_logic

    rows = models.InstanceMention.objects.filter(event=event).values_list(
        "anchor__dataset_id", "segmentation__dataset_id"
    )
    datasets = [pk for row in rows for pk in row if pk is not None]
    named = instrument_logic.setups_of_datasets(datasets, event.organization_id)  # pyright: ignore[reportAttributeAccessIssue]
    if event.setup_id is None:  # pyright: ignore[reportAttributeAccessIssue]
        if len(named) == 1:
            event.setup_id = next(iter(named))  # pyright: ignore[reportAttributeAccessIssue]
            event.save(update_fields=["setup"])
        return
    if named and event.setup_id not in named:  # pyright: ignore[reportAttributeAccessIssue]
        raise ValueError(
            "Its data was acquired on another setup: leave `setup` out, or name the one its instrument is a revision of"
        )


def update_event(
    info: Info,
    event: str,
    *,
    revision: int | None = None,
    start: datetime.datetime | None = KEEP,
    end: datetime.datetime | None = KEEP,
    name: str | None = KEEP,
    protocol: str | None = KEEP,
    parameters: dict = KEEP,
    participants: Sequence[ParticipantSpec] = KEEP,
    note: str | None = KEEP,
    setup: str | None = KEEP,
    plan: str | None = None,
) -> models.Event:
    """Edit an event in place; what is left out (``KEEP``) stays.

    A procedure keeps its protocol version; only a measurement takes another protocol, followed as
    it is today. ``participants`` replaces the list: one in the same role keeps its row (and
    history), with the parameters given; the rest are removed. ``revision`` refuses an edit over another's.
    """
    from entity import inferred_labels

    ctx = CreationContext.from_info(info)
    with inferred_labels.batched(), transaction.atomic():
        found = get_for_org(models.Event, info, pk=event)
        found = models.Event.objects.select_for_update().get(pk=found.pk)
        _check_revision(found, revision)
        _check_sighted(info, found)
        if protocol is not KEEP:
            recipe = (
                get_for_org(models.Protocol, info, pk=protocol) if protocol else None
            )
            if (recipe.pk if recipe else None) != found.protocol_id:  # pyright: ignore[reportAttributeAccessIssue]
                if found.category != MEASUREMENT:
                    raise ValueError(
                        "Only a measurement takes another protocol: a procedure keeps the one it followed, an occurrence follows none"
                    )
                found.protocol = recipe
                found.protocol_version = (
                    current_version(recipe) if recipe is not None else None
                )
        found.name = _kept(name, found, "name")
        _check_shape(
            found.category,
            found.protocol,
            found.name,
            () if participants is KEEP else participants,
            (),
        )
        version: Any = _pinned_version(found) if found.protocol is not None else None
        if parameters is not KEEP or protocol is not KEEP:
            found.parameters = _checked_parameters(
                found.protocol, version, _kept(parameters, found, "parameters") or {}
            )
        found.start = _kept(start, found, "start")
        found.end = _kept(end, found, "end")
        _check_span(found.start, found.end)
        found.note = _kept(note, found, "note")
        if setup is not KEEP:
            found.setup = (
                get_for_org(core_models.Setup, info, pk=setup) if setup else None
            )
        found.revision += 1
        found.save()
        if setup is not KEEP and found.category == MEASUREMENT:
            _check_setup(found)
        from entity import planning

        if plan is not None:
            planning.fulfil(info, plan, found)
        if start is not KEEP:
            planning.event_moved(found)
        # After the event: its participants' history rows follow the version they belong to.
        if participants is not KEEP and found.category != MEASUREMENT:
            roles, values = _checked_participants(found.protocol, version, participants)
            held = _held(found, participants)
            kept = {row.pk for row in held if row is not None}
            for gone in found.participants.exclude(pk__in=kept):  # pyright: ignore[reportAttributeAccessIssue]
                gone.delete()
            pairs = [
                (spec, _participate(info, ctx, found, roles, spec, own, same))
                for spec, own, same in zip(participants, values, held, strict=True)
            ]
            models.ParticipantSource.objects.filter(participant__event=found).delete()
            _link_sources(found, roles, pairs)
    return found


def delete_event(info: Info, event: str) -> None:
    """Delete an event, its participations and, a measurement, the mentions filing data under it; its history keeps it."""
    from entity import inferred_labels

    found = get_for_org(models.Event, info, pk=event)
    _check_sighted(info, found)
    with inferred_labels.batched(), transaction.atomic():
        # Trashed ones too: they point at it.
        models.InstanceMention.all_objects.filter(event=found).delete()
        from entity import planning

        planning.reopen_for(found)
        found.delete()


def _held(
    event: models.Event, participants: Sequence[ParticipantSpec]
) -> list[models.Participant | None]:
    """The row each spec keeps: the one its `id` names, else its role's of the same entity, or of the same kind if unknown."""
    left = {p.pk: p for p in event.participants.select_related("entity__kind", "kind")}  # pyright: ignore[reportAttributeAccessIssue]
    rows: list[models.Participant | None] = []
    for spec in participants:
        if spec.id is None:
            rows.append(None)
            continue
        row = left.pop(int(spec.id), None)
        if row is None or row.role != spec.role:
            raise ValueError(
                f"Participant {spec.id} is not in role `{spec.role}` of this event, or is named twice"
            )
        rows.append(row)
    for at, spec in enumerate(participants):
        if spec.id is None:
            rows[at] = next((p for p in left.values() if _is_same(p, spec)), None)
            if (row := rows[at]) is not None:
                del left[row.pk]
    return rows


def _is_same(row: models.Participant, spec: ParticipantSpec) -> bool:
    if row.role != spec.role:
        return False
    if spec.entity is not None:
        return str(row.entity_id) == str(spec.entity)  # pyright: ignore[reportAttributeAccessIssue]
    return row.kind is not None and (
        str(row.kind.pk) == spec.kind_id or row.kind.key == spec.kind
    )


def _pinned_version(event: models.Event) -> Any:  # noqa: ANN401 -- a history row: simple_history builds its model at runtime
    """The protocol version an event follows: pinned, else its protocol's current one."""
    assert event.protocol is not None
    return event.protocol_version or current_version(event.protocol)


def _checked_parameters(
    recipe: models.Protocol | None,
    version: Any,  # noqa: ANN401 -- a history row: simple_history builds its model at runtime
    parameters: dict,
) -> dict:
    """The event's parameter values, checked against its protocol; none without one."""
    if recipe is None:
        if parameters:
            raise ValueError("Parameters are checked against a `protocol`; name one")
        return {}
    return checked_values(parameters, version.parameters, f"Protocol '{recipe.name}'")


def _occurrence_roles(participants: Sequence[ParticipantSpec]) -> dict[str, dict]:
    """An occurrence's roles, as its participants name them: OUT for what it brought out (a litter), else THROUGH."""
    roles: dict[str, dict] = {}
    for spec in participants:
        direction = "THROUGH" if spec.entity is not None else "OUT"
        role = roles.setdefault(
            spec.role, {"key": spec.role, "direction": direction, "kinds": []}
        )
        if role["direction"] != direction:
            raise ValueError(
                f"Role `{spec.role}` either names existing entities or brings out new ones, not both"
            )
    return roles


def _checked_participants(
    proto: models.Protocol | None,
    version: Any,  # noqa: ANN401 -- a history row: simple_history builds its model at runtime
    participants: Sequence[ParticipantSpec],
) -> tuple[dict[str, dict], list[dict]]:
    """The roles, and each participant's checked parameters; refuses a wrong role or count.

    Without a protocol (an occurrence) the participants name their own roles and carry no parameters.
    """
    roles = (
        roles_of(version.roles)
        if proto is not None
        else _occurrence_roles(participants)
    )
    # An event may have followed an older version: one turned unknown in retrospect asks today's too.
    unknown = {
        key
        for declared in ([version.roles, proto.roles] if proto is not None else [])
        for key, role in roles_of(declared).items()
        if role.get("allow_unknown")
    }
    counts: dict[str, int] = {key: 0 for key in roles}
    values: list[dict] = []
    for spec in participants:
        role = roles.get(spec.role)
        if role is None:
            raise ValueError(
                f"Protocol '{proto.name if proto else ''}' has no role `{spec.role}`; it has {sorted(roles)}"
            )
        new = spec.kind is not None or spec.kind_id is not None
        if (spec.entity is None) != new or (
            spec.kind is not None and spec.kind_id is not None
        ):
            raise ValueError(
                f"A participant names an existing `entity` or a new one's `kind` (or `kindKey`), exactly one (role `{spec.role}`)"
            )
        if new and role["direction"] != "OUT":
            if spec.role not in unknown:
                raise ValueError(
                    f"Role `{spec.role}` is {role['direction']} and takes an existing `entity`; a `kind` alone (which one is not known) needs its `allowUnknown`"
                )
            if spec.name or spec.part_of or spec.reference:
                raise ValueError(
                    f"An unknown participant is only a kind: `name`, `partOf` and `reference` are for a new entity (role `{spec.role}`)"
                )
        if spec.made_from is not None and role["direction"] == "IN":
            raise ValueError(
                f"Only an OUT or THROUGH participant is made from others; `{spec.role}` is IN"
            )
        values.append(
            checked_values(
                spec.parameters, role.get("parameters") or [], f"Role `{spec.role}`"
            )
        )
        counts[spec.role] += 1
    if proto is None:
        return roles, values
    for key, role in roles.items():
        low, high = role.get("min") or 0, role.get("max")
        if counts[key] < low or (high is not None and counts[key] > high):
            raise ValueError(
                f"Role `{key}` of '{proto.name}' takes {low}..{high if high is not None else 'n'} participants, not {counts[key]}"
            )
    return roles, values


def _participate(
    info: Info,
    ctx: CreationContext,
    event: models.Event,
    roles: dict[str, dict],
    spec: ParticipantSpec,
    own: dict,
    same: models.Participant | None = None,
) -> models.Participant:
    """One participation, or ``same`` as ``spec`` now says it; an OUT participant named by kind is created with it."""
    role = roles[spec.role]
    entity: models.Entity | None = None
    if same is not None and _is_same(same, spec):
        entity, kind = same.entity, same.entity.kind if same.entity else same.kind
    elif spec.entity is not None:
        entity = get_for_org(models.Entity, info, pk=spec.entity)
        kind = entity.kind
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
            if named is None and category is None:
                raise ValueError(
                    f"No kind {spec.kind} yet, and role `{spec.role}` does not say one category: make the kind first"
                )
            kind = ensure_kind(info, spec.kind, category=category)  # type: ignore[arg-type]
        if role["direction"] == "OUT":
            entity = create_entity(
                info,
                kind=kind,
                name=spec.name
                or (None if identities.template_of(kind) else f"{kind.key} of {event}"),
                part_of=spec.part_of,
                reference=spec.reference,
            )
    if not (same is not None and _is_same(same, spec)) and not admits(role, kind):
        takes = " or ".join(
            [
                *kind_keys(role.get("kinds") or []),
                *(c.lower() for c in role.get("categories") or []),
                *(f"anything tagged {t}" for t in role.get("tags") or []),
            ]
        )
        raise ValueError(
            f"Role `{spec.role}` takes {takes}, not the {kind.key} '{entity.name if entity else 'unknown'}'"
        )
    from entity import stock

    said = {
        "entity": entity,
        "kind": kind if entity is None else None,
        "parameters": own,
        "amount": stock.in_kind_unit(kind, spec.amount) if spec.amount else None,
    }
    if same is None:
        return models.Participant.objects.create(
            organization=ctx.organization,
            event=event,
            role=spec.role,
            direction=role.get("direction"),
            **said,
        )
    if any(getattr(same, field) != value for field, value in said.items()):
        for field, value in said.items():
            setattr(same, field, value)
        same.save(update_fields=list(said))
    return same


def _link_sources(
    event: models.Event,
    roles: dict[str, dict],
    pairs: list[tuple[ParticipantSpec, models.Participant]],
) -> None:
    """What each OUT and THROUGH participant was made from: its own `made_from`, else its role's.

    An occurrence's roles declare none: what it brought out was made from what went through it
    (a litter from its parents).
    """
    by_key: dict[str, models.Participant] = {}
    by_role: dict[str, list[models.Participant]] = {}
    for spec, made in pairs:
        if key := spec.key or made.entity_id:  # pyright: ignore[reportAttributeAccessIssue]
            by_key[str(key)] = made
        by_role.setdefault(made.role, []).append(made)
    links: list[models.ParticipantSource] = []
    for spec, made in pairs:
        role = roles[made.role]
        if role["direction"] == "IN":
            continue
        if spec.made_from is not None:
            unknown = sorted(set(spec.made_from) - set(by_key))
            if unknown:
                raise ValueError(
                    f"`madeFrom` names no participant of this event: {', '.join(unknown)} (a participant's `key`, else its entity's id)"
                )
            sources = [by_key[key] for key in spec.made_from]
        elif event.protocol_id is not None:  # pyright: ignore[reportAttributeAccessIssue]
            sources = [
                p for key in role.get("made_from") or [] for p in by_role.get(key, [])
            ]
        elif role["direction"] == "OUT":
            sources = _of_direction(by_role, roles, "THROUGH")
        else:
            sources = []
        links += [
            models.ParticipantSource(
                organization_id=made.organization_id,  # pyright: ignore[reportAttributeAccessIssue]
                participant=made,
                source=source,
            )
            for source in dict.fromkeys(sources)
            if source.pk != made.pk
        ]
    models.ParticipantSource.objects.bulk_create(links)


def _of_direction(
    by_role: dict[str, list[models.Participant]], roles: dict[str, dict], direction: str
) -> list[models.Participant]:
    """The participants of every role of one direction."""
    return [
        p
        for key, made in by_role.items()
        if roles[key]["direction"] == direction
        for p in made
    ]


#: Every protocol takes what was applied, as much as was used, of any kind (a cell line too):
#: in this role, unless it declares its own `applied`.
IMPLICIT_ROLE = {
    "key": "applied",
    "direction": "IN",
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
    """A role saying no direction: IN when everything it admits is a reagent, THROUGH otherwise.

    ``kind_categories`` are the categories of the kinds it names. A role admitting anything is THROUGH.
    """
    admitted = [*(role.get("categories") or []), *kind_categories]
    reagent = enums.KindCategoryChoices.REAGENT.value
    return "IN" if admitted and all(c == reagent for c in admitted) else "THROUGH"


def applied_roles(declared: list[dict]) -> frozenset[str]:
    """The keys of a protocol's IN roles (what was put in), the implicit `applied` included unless redeclared."""
    return frozenset(
        key for key, role in roles_of(declared).items() if role["direction"] == "IN"
    )


def fill_directions() -> int:
    """Give every participant missing one its role's direction, from the version its event followed: how many."""
    filled = 0
    rows = (
        models.Participant.objects.filter(direction__isnull=True)
        .exclude(
            event__protocol=None
        )  # an occurrence's roles are its own: always stored
        .values_list(
            "pk", "role", "event__protocol_version__roles", "event__protocol__roles"
        )
    )
    for pk, role, pinned, current in rows.iterator():
        declared = roles_of(pinned if pinned is not None else current or [])
        direction = (declared.get(role) or {}).get("direction")
        if direction:
            filled += models.Participant.objects.filter(pk=pk).update(
                direction=direction
            )
    return filled


def applied_roles_by_event(events: Iterable[int]) -> dict[int, frozenset[str]]:
    """Each event's IN role keys, read from the protocol version it followed; none without one."""
    rows = models.Event.objects.filter(pk__in=list(events)).values_list(
        "pk", "protocol_id", "protocol_version__roles", "protocol__roles"
    )
    return {
        pk: applied_roles(pinned if pinned is not None else current)
        if protocol is not None
        else frozenset()
        for pk, protocol, pinned, current in rows
    }


def of_kind_q(kind: int | str, prefix: str = "") -> Q:
    """Participants of a kind: an entity's, or the one an unknown one was."""
    return Q(**{f"{prefix}entity__kind_id": kind}) | Q(**{f"{prefix}kind_id": kind})


def admits(role: dict, kind: models.EntityKind) -> bool:
    """Whether an entity of ``kind`` can fill ``role``: one of its kinds, of its categories, or tagged one of its tags. A role naming none of them takes anything."""
    kinds, categories = role.get("kinds") or [], role.get("categories") or []
    filed = role.get("tags") or []
    return (
        not (kinds or categories or filed)
        or str(kind.pk) in kinds
        or kind.category in categories
        or any(tag in (kind.tags or []) for tag in filed)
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
    protocol: str | None = None,
    role: str | None = None,
    after: datetime.datetime | None = None,
    before: datetime.datetime | None = None,
    applied: QuerySet | None = None,
    inherited: bool = True,
) -> QuerySet:
    """The ids of the entities that underwent a protocol (any version; omitted, any event), or are part of one that did: a subquery.

    ``applied`` keeps the events that took in (an IN role) one of these entities; ``before`` is strict.
    """
    events = for_org(models.Event, info)
    if protocol is not None:
        events = events.filter(protocol=get_for_org(models.Protocol, info, pk=protocol))
    if after is not None:
        events = events.filter(start__gte=after)
    if before is not None:
        events = events.filter(start__lt=before)
    if applied is not None:
        events = events.filter(
            Exists(
                models.Participant.objects.filter(
                    event=OuterRef("pk"), direction="IN", entity_id__in=applied
                )
            )
        )
    participations = models.Participant.objects.filter(
        event__in=events.values("pk"), entity__isnull=False
    )
    if role is not None:
        participations = participations.filter(role=role)
    ids = participations.values("entity_id")
    return ancestry.descendants(ids) if inherited else ids


def made_links(entity: models.Entity, view: "View", *, up: bool) -> list[models.Entity]:
    """The entities ``entity`` was made from (``up``) or that were made from it, one hop, as ``view`` may see them."""
    mine, other = ("participant", "source") if up else ("source", "participant")
    rows = models.ParticipantSource.objects.filter(
        **{f"{mine}__entity": entity}
    ).values_list(f"{other}__entity_id", f"{other}__event_id", f"{other}__role")
    ids = [pk for pk, event, role in rows if pk is not None and view.shows(event, role)]
    found = models.Entity.objects.in_bulk(ids)
    return [found[pk] for pk in dict.fromkeys(ids) if pk in found]


def made_closure(
    ids: Iterable[int], *, up: bool, reagents: bool = True, depth: int = 50
) -> set[int]:
    """Every entity ``ids`` were made from (``up``), or made from them, transitively; ``ids`` left out.

    Without ``reagents``, none that was only put in: a stained section's slice and brain, not its antibodies.
    """
    put_in = Q(
        source__direction="IN",
        source__entity__kind__category=enums.KindCategoryChoices.REAGENT.value,
    )
    sources = models.ParticipantSource.objects.all()
    if not reagents:
        sources = sources.exclude(put_in)
    mine, other = ("participant", "source") if up else ("source", "participant")
    seen: set[int] = set()
    frontier = set(ids)
    for _ in range(depth):
        if not frontier:
            break
        reached = set(
            sources.filter(
                **{
                    f"{mine}__entity_id__in": frontier,
                    f"{other}__entity__isnull": False,
                }
            ).values_list(f"{other}__entity_id", flat=True)
        )
        frontier = reached - seen - set(ids)
        seen |= frontier
    return seen


def history(
    entity: models.Entity, *, inherited: bool = True
) -> list[models.Participant]:
    """Every participation of the entity (and of what it is part of), in time order."""
    ids = ancestor_ids([entity.pk]) if inherited else {entity.pk}
    return list(
        models.Participant.objects.filter(entity_id__in=ids)
        .select_related("event", "event__protocol", "entity")
        .order_by("event__start", "pk")
    )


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
    event: models.Event | None = None,
    feature: str = features.GENERAL,
    taken: measuring.Span = (None, None),
) -> models.InstanceMention:
    """Say what data or a place is of. ``taken``: when, for data whose recording does not say."""
    name, fields = _source_fields(info, source)
    if taken != (None, None):
        if verb != "MEASURES":
            raise ValueError("Only data is taken at a time: `start` goes with MEASURES")
        if event is not None:
            raise ValueError(
                f"Measurement {event.pk} says when: give `measurement` or `start`, not both"
            )
        if taken[0] is None:
            raise ValueError("An `end` needs its `start`")
        _check_span(*taken)
        measuring.check_undated(name, fields)
    if event is not None and verb != "MEASURES":
        raise ValueError("A measurement goes with data acquired of the thing: MEASURES")
    if event is not None and event.category != MEASUREMENT:
        raise ValueError(
            f"Event {event.pk} is a {str(event.category).lower()}: data is filed under a measurement"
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
    if verb == "MEASURES":
        measuring.check(thing.kind, name, fields)
    features.check_link(
        kind=thing.kind,
        feature=feature,
        verb=verb,
        name=name,
        fields=fields,
        entity=thing,
        info=info,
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
            return _adopt(said, event)
    # A place is one thing: data is of one feature of one thing, a shape or mask label is one.
    other = (
        models.InstanceMention.objects.filter(**_place_fields(name, fields))
        .select_related("entity")
        .first()
    )
    if other is not None:
        said_feature = (
            "" if other.feature == features.GENERAL else f"the {other.feature} of "
        )
        raise ValueError(
            f"This {name} is already {said_feature}'{other.entity.name}' (mention {other.pk}); a place is one thing, so unlink that first"
        )
    ctx = CreationContext.from_info(info)
    with transaction.atomic():
        if verb == "MEASURES" and event is None:
            event = measuring.event_for(info, name, fields, taken)
        made = models.InstanceMention.objects.create(
            organization=ctx.organization,
            verb=verb,
            entity=thing,
            event=event,
            feature=feature,
            creator=ctx.user,
            **fields,
        )
    if verb == "MARKS":
        # Saying which one replaces saying only what kind ("a Neuron's AIS" → "Neuron 7's AIS").
        models.ClassMention.objects.filter(
            verb="CLASSIFIES", kind=thing.kind, **_place_fields(name, fields)
        ).delete()
    return made


def _mention_fields(
    mention: models.InstanceMention | models.ClassMention,
) -> tuple[str, dict]:
    """The source name and fields a stored mention points from, as `_source_fields` gives them."""
    if mention.annotation_id is not None:
        return "annotation", {"annotation": mention.annotation}
    if mention.segmentation_id is not None:
        return "segmentation", {
            "segmentation": mention.segmentation,
            "label": mention.label,
        }
    if mention.scalar_id is not None:
        return "scalar", {"scalar": mention.scalar}
    return "anchor", {"anchor": mention.anchor}


def move_instance_mention(
    info: Info,
    *,
    mention: models.InstanceMention,
    entity: str | None = None,
    feature: str | None = None,
) -> models.InstanceMention:
    """Re-point a link to another thing or feature, held to what creating it there would be; its id and provenance stay."""
    name, fields = _mention_fields(mention)
    thing = get_for_org(models.Entity, info, pk=entity) if entity else mention.entity
    feature = feature or mention.feature
    if mention.verb == "MEASURES":
        measuring.check(thing.kind, name, fields)
    features.check_link(
        kind=thing.kind,
        feature=feature,
        verb=mention.verb,
        name=name,
        fields=fields,
        entity=thing,
        info=info,
    )
    if mention.verb == "MARKS":
        classified = (
            models.ClassMention.objects.filter(_same_place(fields, feature))
            .select_related("kind")
            .first()
        )
        if classified is not None and classified.kind != thing.kind:
            raise ValueError(
                f"This place is classified as {classified.kind.key}; it cannot mark the {thing.kind.key} '{thing.name}'"
            )
    mention.entity, mention.feature = thing, feature
    mention.save(update_fields=["entity", "feature"])
    return mention


def move_class_mention(
    info: Info,
    *,
    mention: models.ClassMention,
    kind: models.EntityKind | None = None,
    feature: str | None = None,
) -> models.ClassMention:
    """Re-point a class link to another kind or feature, held to what creating it there would be; its id and provenance stay."""
    name, fields = _mention_fields(mention)
    kind = kind or mention.kind
    feature = feature or mention.feature
    if mention.verb == "DETECTS" and not detectable(kind):
        raise ValueError(
            f"{kind.key} neither fluoresces nor stains: a channel detects a fluorophore or a stain"
        )
    features.check_link(
        kind=kind, feature=feature, verb=mention.verb, name=name, fields=fields
    )
    if mention.verb == "CLASSIFIES":
        marked = (
            models.InstanceMention.objects.filter(_same_place(fields, feature))
            .select_related("entity__kind")
            .first()
        )
        if marked is not None and marked.entity.kind != kind:
            raise ValueError(
                f"This place marks the {marked.entity.kind.key} '{marked.entity.name}'; it cannot be classified as {kind.key}"
            )
    mention.kind, mention.feature = kind, feature
    mention.save(update_fields=["kind", "feature"])
    return mention


def _place_fields(name: str, fields: dict) -> dict:
    """The fields naming one place: a mask label is its segmentation and label."""
    if name == "segmentation":
        return {"segmentation": fields["segmentation"], "label": fields["label"]}
    return {name: fields[name]}


def _adopt(
    said: models.InstanceMention, event: models.Event | None
) -> models.InstanceMention:
    """Data already said to measure this thing takes the measurement it lacks."""
    if event is not None and said.event is not None:
        if said.event.pk != event.pk:
            raise ValueError(
                f"This data of '{said.entity.name}' is already from measurement {said.event.pk}; delete that mention to file it under another"
            )
    said.event = said.event or event
    said.save(update_fields=["event"])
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
    if verb == "DETECTS" and not detectable(kind):
        raise ValueError(
            f"{kind.key} neither fluoresces nor stains: a channel detects a fluorophore (AF488, DAPI) or a stain (hematoxylin), not the reagent carrying it"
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
        # A place is one thing: "a Neuron's AIS" says less than "Neuron 7's AIS", and once.
        precise = (
            models.InstanceMention.objects.filter(**_place_fields(name, fields))
            .select_related("entity")
            .first()
        )
        if precise is not None:
            raise ValueError(
                f"This {name} is already '{precise.entity.name}' (mention {precise.pk}); a place is one thing, so unlink that first"
            )
        said = (
            models.ClassMention.objects.filter(verb=verb, **_place_fields(name, fields))
            .select_related("kind")
            .first()
        )
        if said is not None:
            if said.kind_id == kind.pk and said.feature == feature:
                return said
            raise ValueError(
                f"This {name} is already classified as {said.kind.label} (mention {said.pk}); a place is one thing, so unlink that first"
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
    """When the measured data was taken: as its measurement says, else its recording."""
    if mention.event is not None and mention.event.start is not None:
        return mention.event.start
    anchor = mention.anchor
    return None if anchor is None else recording_logic.span_at(anchor)[0]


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
    if found.archive_id is not None:  # pyright: ignore[reportAttributeAccessIssue]
        raise ArchivedError(
            f"Project {found.pk} is archived: unarchive it to change its members"
        )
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
    """One piece of acquired data, and of what."""

    source: SourceSpec
    entity: str
    feature: str = features.GENERAL


def measurement_ids_of(entity_ids: Iterable[int]) -> set[int]:
    """The measurements of these entities."""
    return set(
        models.Event.objects.filter(measured__entity_id__in=entity_ids).values_list(
            "pk", flat=True
        )
    )
