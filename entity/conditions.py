"""When a feature is offered: ``when`` on a feature declaration, a curator's suggestion or rule.

``{"mode": SUGGESTION | RULE, "conditions": [{"protocol": id | None, "kinds": [id, ...]}]}``. A
condition holds for a thing that underwent the protocol (any version; none: any event), or is
part of one that did, in an event that applied a thing of one of ``kinds`` (none: any). The
conditions are OR'd. Kinds are flat, so another marker is another condition. An id that no
longer names a protocol or kind holds for nothing.
"""

from collections.abc import Iterable

from kante.types import Info

from entity import enums, models

RULE = enums.RuleModeChoices.RULE.value
_MODES = {m.value for m in enums.RuleModeChoices}


def normalize(when: dict | None, organization_id: int) -> dict | None:
    """A declaration's ``when`` as stored; refuses unknown modes, empty conditions and foreign ids."""
    if not when:
        return None
    mode = when.get("mode") or enums.RuleModeChoices.SUGGESTION.value
    if mode not in _MODES:
        raise ValueError(f"`when` is a SUGGESTION or a RULE, not {mode!r}")
    conditions = []
    for condition in when.get("conditions") or []:
        protocol = condition.get("protocol")
        kinds = sorted({int(k) for k in condition.get("kinds") or []})
        if protocol is None and not kinds:
            raise ValueError("A condition names a protocol, reagent kinds, or both")
        if (
            protocol is not None
            and not models.Protocol.objects.filter(
                pk=protocol, organization_id=organization_id
            ).exists()
        ):
            raise ValueError(f"No protocol {protocol} here")
        known = set(
            models.EntityKind.objects.filter(
                pk__in=kinds, organization_id=organization_id
            ).values_list("pk", flat=True)
        )
        if missing := [k for k in kinds if k not in known]:
            raise ValueError(f"No kinds {missing} here")
        conditions.append(
            {
                "protocol": int(protocol) if protocol is not None else None,
                "kinds": kinds,
            }
        )
    if not conditions:
        raise ValueError(
            "`when` needs conditions: leave it out to offer the feature always"
        )
    return {"mode": mode, "conditions": conditions}


def meeting(info: Info, when: dict, entity_ids: Iterable[int]) -> set[int]:
    """Which of ``entity_ids`` meet one of ``when``'s conditions."""
    from entity import logic

    ids = list(entity_ids)
    met: set[int] = set()
    for condition in when.get("conditions") or []:
        left = [i for i in ids if i not in met]
        if not left:
            break
        protocol = condition.get("protocol")
        if (
            protocol is not None
            and not models.Protocol.objects.filter(pk=protocol).exists()
        ):
            continue
        applied = (
            models.Entity.objects.filter(kind_id__in=condition["kinds"]).values("pk")
            if condition.get("kinds")
            else None
        )
        underwent = logic.underwent_entity_ids(
            info,
            protocol=str(protocol) if protocol is not None else None,
            applied=applied,
        )
        met |= set(
            models.Entity.objects.filter(pk__in=left)
            .filter(pk__in=underwent)
            .values_list("pk", flat=True)
        )
    return met


def spelled(when: dict) -> str:
    """The conditions in words, for a refusal: `Immunostaining applying anti-AnkG`."""
    said = []
    for condition in when.get("conditions") or []:
        protocol = (
            models.Protocol.objects.filter(pk=condition["protocol"])
            .values_list("name", flat=True)
            .first()
            if condition.get("protocol") is not None
            else None
        )
        kinds = list(
            models.EntityKind.objects.filter(
                pk__in=condition.get("kinds") or []
            ).values_list("label", flat=True)
        )
        part = protocol or "any procedure"
        if kinds:
            part += " applying " + " or ".join(kinds)
        said.append(part)
    return "; or ".join(said)


def check(
    info: Info,
    kind: models.EntityKind,
    key: str,
    when: dict | None,
    entity: models.Entity,
) -> None:
    """Refuse marking feature ``key`` of ``entity`` when its ``when`` rules and no condition holds."""
    if not when or when.get("mode") != RULE:
        return
    if entity.pk not in meeting(info, when, [entity.pk]):
        raise ValueError(
            f"`{key}` of {kind.key} is only marked on things that underwent {spelled(when)}; '{entity.name}' did not (record that event, or a curator makes it a suggestion)"
        )
