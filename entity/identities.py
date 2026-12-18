"""Who IDENTIFIABLE entities are: pseudonyms always; identities only where `identities.enabled`.

A pseudonymised server (the default) names such entities by their kind's template and can
store nothing about who they are. Enabled, a custodian (the `mikro_custodian` role, through
an app holding `mikro_identities`) may store and see an identity: encrypted at rest, found
by keyed hashes of whole words, every look and change logged without its values.
"""

import hashlib
import hmac
import json
import re
import secrets
import unicodedata
from functools import cache

from cryptography.fernet import Fernet, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError
from django.db.models import F, Q
from kante.types import Info

from entity import enums, models
from mikro_server.contract import CUSTODIAN, IDENTITIES

IDENTIFIABLE = enums.BehaviourTypeChoices.IDENTIFIABLE.value
FIELDS = ("name", "birth_date", "address", "identifiers")

_PLACEHOLDER = re.compile(r"\{(n(?::0([1-9])d?)?|codename|reference)\}")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:")

ADJECTIVES = (
    "amber", "bold", "brisk", "calm", "clever", "coral", "crisp", "dapper", "eager", "fair",
    "gentle", "glad", "golden", "hazel", "humble", "ivory", "jolly", "keen", "kind", "lively",
    "lucid", "mellow", "merry", "misty", "noble", "olive", "patient", "plucky", "proud", "quick",
    "quiet", "rapid", "rosy", "rustic", "sandy", "silent", "silver", "steady", "sunny", "swift",
    "tidy", "tranquil", "vivid", "warm", "wild", "wise", "witty", "zesty",
)  # fmt: skip
ANIMALS = (
    "badger", "beaver", "bison", "crane", "cricket", "dolphin", "falcon", "ferret", "finch",
    "gecko", "heron", "ibis", "jackal", "jay", "kestrel", "koala", "lark", "lemur", "lynx",
    "magpie", "marten", "mole", "newt", "ocelot", "orca", "osprey", "otter", "owl", "panda",
    "pelican", "puffin", "quail", "raven", "robin", "salmon", "seal", "shrike", "sparrow",
    "stork", "swan", "tapir", "tern", "toad", "trout", "vole", "walrus", "wren", "yak",
)  # fmt: skip


def enabled() -> bool:
    return bool(settings.IDENTITIES["ENABLED"])


# --- pseudonyms -------------------------------------------------------------------------------


def check_template(template: str) -> str:
    """A pseudonym template: text with `{n}`, `{n:03}`, `{codename}` or `{reference}`; no other braces."""
    template = template.strip()
    if not _PLACEHOLDER.search(template):
        raise ValueError(
            f"The pseudonym template {template!r} says none of `{{n}}` (`{{n:03}}`), `{{codename}}`, `{{reference}}`"
        )
    if "{" in _PLACEHOLDER.sub("", template) or "}" in _PLACEHOLDER.sub("", template):
        raise ValueError(
            f"The pseudonym template {template!r} may only hold `{{n}}`, `{{n:0N}}`, `{{codename}}` and `{{reference}}`"
        )
    return template


def template_of(kind: models.EntityKind) -> str | None:
    """Its pseudonym template, when its entities are people."""
    return (
        models.KindBehaviour.objects.filter(kind=kind, type=IDENTIFIABLE)
        .values_list("pseudonym_template", flat=True)
        .first()
    )


def needs_reference(template: str) -> bool:
    return "{reference}" in template


def _fill(template: str, n: int, reference: str | None) -> str:
    def one(match: re.Match[str]) -> str:
        if match.group(1) == "codename":
            return f"{secrets.choice(ADJECTIVES)} {secrets.choice(ANIMALS)}"
        if match.group(1) == "reference":
            return _SCHEME.sub("", reference or "")
        width = match.group(2)
        return f"{n:0{width}d}" if width else str(n)

    return _PLACEHOLDER.sub(one, template)


def issue(kind: models.EntityKind, template: str, reference: str | None = None) -> str:
    """The next pseudonym of a kind the caller has locked (`logic.lock_kind`). Its counter only
    ever counts up, so a number is never given twice, a trashed one's included. `{reference}` is
    the entity's code without its scheme (`epigliom:EPI-017` → `EPI-017`)."""
    if needs_reference(template) and not reference:
        raise ValueError(
            f"A {kind.key} is named by its code ({template}): give its `reference`"
        )
    counted = _PLACEHOLDER.search(
        template.replace("{reference}", "").replace("{codename}", "")
    )
    for _ in range(64 if counted or "{codename}" in template else 1):
        n = kind.pseudonym_count + 1
        if counted:
            models.EntityKind.objects.filter(pk=kind.pk).update(
                pseudonym_count=F("pseudonym_count") + 1
            )  # an update, so the kind's history is not touched
            kind.pseudonym_count = n
        name = _fill(template, n, reference)
        if not models.Entity.all_objects.filter(kind=kind, name=name).exists():
            return name
    raise ValueError(
        f"No free pseudonym for {kind.key} ({template}): a {kind.key} named so exists, perhaps trashed"
    )


# --- who may see -------------------------------------------------------------------------------


def may_reveal(info: Info) -> bool:
    """Stored here, the person a custodian, through an app granted `mikro_identities` itself.

    Neither `mikro_all` nor unenforced scopes count: this is judged on its own.
    """
    if not enabled():
        return False
    request = info.context.request
    scopes = request.get_extension("token").scopes or []
    roles = getattr(request.membership, "roles", None) or []
    return IDENTITIES in scopes and CUSTODIAN in roles


def require_custodian(info: Info) -> None:
    if not enabled():
        raise PermissionError(
            "This server is pseudonymised: it stores no identities (identities.enabled is off)"
        )
    if not may_reveal(info):
        raise PermissionError(
            f"Only a {CUSTODIAN}, through an app granted {IDENTITIES}, sees or stores who someone is"
        )


def _log(
    info: Info,
    action: str,
    entities: list[models.Entity | None],
    fields: list[str],
) -> None:
    request = (
        info.context.request
    )  # no CreationContext: reads must not open a provenance task
    models.IdentityAccess.objects.bulk_create(
        models.IdentityAccess(
            organization=request.organization,
            entity=entity,
            user=request.user,
            action=action,
            fields=fields,
        )
        for entity in entities
    )


# --- at rest -----------------------------------------------------------------------------------


@cache
def _cipher(keys: tuple[str, ...]) -> MultiFernet:
    return MultiFernet([Fernet(key.encode()) for key in keys])


def _seal(value: object) -> str | None:
    if value is None:
        return None
    token = _cipher(tuple(settings.IDENTITIES["KEYS"])).encrypt(
        json.dumps(value).encode()
    )
    return token.decode()


def _open(token: str | None) -> object:
    if token is None:
        return None
    return json.loads(
        _cipher(tuple(settings.IDENTITIES["KEYS"])).decrypt(token.encode())
    )


def _hash(kind: str, text: str) -> str:
    key = str(settings.IDENTITIES["INDEX_KEY"]).encode()
    return hmac.new(key, f"{kind}:{text}".encode(), hashlib.sha256).hexdigest()


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return sorted(set(re.findall(r"\w+", folded)))


def _identifier_hash(issuer: str, value: str) -> str:
    return _hash("id", f"{issuer.strip().casefold()}\x1f{value.strip()}")


# --- reading and writing -----------------------------------------------------------------------


def reveal(info: Info, entity: models.Entity) -> dict | None:
    """Who it is, for a custodian (logged); None for anyone else, or when nothing is stored."""
    if not may_reveal(info):
        return None
    row = models.EntityIdentity.objects.filter(entity=entity).first()
    if row is None:
        return None
    found = {field: _open(getattr(row, field)) for field in FIELDS}
    _log(
        info,
        enums.IdentityActionChoices.READ.value,
        [entity],
        [f for f, v in found.items() if v is not None],
    )
    return {**found, "updated_at": row.updated_at}


def store(info: Info, entity: models.Entity, given: dict) -> None:
    """Set the fields given (a None clears one); `identifiers` as `[(issuer, value)]`."""
    require_custodian(info)
    if template_of(entity.kind) is None:
        raise ValueError(f"A {entity.kind.key} is not IDENTIFIABLE: it has no identity")
    row, _ = models.EntityIdentity.objects.get_or_create(entity=entity)
    for field, value in given.items():
        setattr(row, field, _seal(value))
    name = given["name"] if "name" in given else _open(row.name)
    identifiers = (
        given["identifiers"] if "identifiers" in given else _open(row.identifiers)
    )
    row.name_index = [_hash("name", word) for word in _words(str(name or ""))]
    pairs = (
        identifiers if isinstance(identifiers, list) else []
    )  # JSON: [[issuer, value]]
    row.identifier_index = [_identifier_hash(i, v) for i, v in pairs]
    row.updated_by = info.context.request.user
    row.save()
    _log(info, enums.IdentityActionChoices.WRITE.value, [entity], sorted(given))


def erase(info: Info, entity: models.Entity) -> None:
    """Forget who it is; the pseudonymous entity and its data stay."""
    require_custodian(info)
    deleted, _ = models.EntityIdentity.objects.filter(entity=entity).delete()
    if deleted:
        _log(info, enums.IdentityActionChoices.ERASE.value, [entity], list(FIELDS))


def matching(
    info: Info, name: str | None, identifier: tuple[str, str] | None, prefix: str = ""
) -> Q:
    """Entities whose stored name holds every word of ``name`` and that carry ``identifier``."""
    require_custodian(info)
    q = Q()
    searched = []
    if name:
        q &= Q(
            **{
                f"{prefix}identity__name_index__contains": [
                    _hash("name", w) for w in _words(name)
                ]
            }
        )
        searched.append("name")
    if identifier is not None:
        q &= Q(
            **{
                f"{prefix}identity__identifier_index__contains": [
                    _identifier_hash(*identifier)
                ]
            }
        )
        searched.append("identifiers")
    _log(info, enums.IdentityActionChoices.SEARCH.value, [None], searched)
    return q


def assert_consistent() -> None:
    """Refuse to serve a pseudonymised server that still holds identities."""
    if enabled():
        return
    try:
        held = models.EntityIdentity.objects.exists()
    except DatabaseError:  # not migrated yet: nothing held
        return
    if held:
        raise ImproperlyConfigured(
            "identities.enabled is off but identities are stored: turn it on, or erase them with `manage.py purge_identities`"
        )
