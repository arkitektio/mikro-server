"""The GraphQL face of identities: personal-data scalars, so clients know what to redact."""

import datetime
from typing import NewType

import strawberry
from strawberry.types.scalar import ScalarDefinition


def _text(scalar: str):  # noqa: ANN202
    def parse(value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"A {scalar} is non-empty text")
        return value.strip()

    return parse


PersonalName = NewType("PersonalName", str)
PersonalAddress = NewType("PersonalAddress", str)
PersonalIdentifier = NewType("PersonalIdentifier", str)
BirthDate = NewType("BirthDate", datetime.date)


def _birth_date(value: datetime.date) -> str:
    return value.isoformat()


def _parse_birth_date(value: object) -> datetime.date:
    return datetime.date.fromisoformat(str(value))


SCALAR_MAP: dict[object, ScalarDefinition] = {
    PersonalName: strawberry.scalar(
        name="PersonalName",
        description="A person's name, as written. Personal data: only where the server stores identities, for a custodian",
        serialize=str,
        parse_value=_text("PersonalName"),
    ),
    PersonalAddress: strawberry.scalar(
        name="PersonalAddress",
        description="A person's postal address, lines separated by newlines. Personal data",
        serialize=str,
        parse_value=_text("PersonalAddress"),
    ),
    PersonalIdentifier: strawberry.scalar(
        name="PersonalIdentifier",
        description="A number that names a person in some register (a patient number). Personal data",
        serialize=str,
        parse_value=_text("PersonalIdentifier"),
    ),
    BirthDate: strawberry.scalar(
        name="BirthDate",
        description="A person's date of birth, `YYYY-MM-DD`. Personal data",
        serialize=_birth_date,
        parse_value=_parse_birth_date,
    ),
}
"""The GraphQL definitions of the scalars above, for the schema's ``scalar_map``."""


@strawberry.type(
    description="A number naming a person in a register: who issued it, and it"
)
class PersonIdentifier:
    issuer: str = strawberry.field(
        description="Who issued it, as you name them every time: `KUK patient number`; a value matches only with its issuer"
    )
    value: PersonalIdentifier


@strawberry.input(description="A number naming a person in a register")
class PersonIdentifierInput:
    issuer: str
    value: PersonalIdentifier


@strawberry.type(
    description="Who an IDENTIFIABLE entity is: only where the server stores identities, only for a custodian, every look logged"
)
class Identity:
    name: PersonalName | None
    birth_date: BirthDate | None
    address: PersonalAddress | None
    identifiers: list[PersonIdentifier]
    updated_at: datetime.datetime


@strawberry.type(
    description="Whether this server stores identities, and whether you may see them"
)
class IdentitySupport:
    enabled: bool = strawberry.field(
        description="Identities may be stored here; off, the server is pseudonymised"
    )
    may_reveal: bool = strawberry.field(
        description="You are a custodian, through an app granted `mikro_identities`"
    )


@strawberry.input(
    description="Find people by who they are: a custodian's search, logged"
)
class IdentitySearchInput:
    name: str | None = strawberry.field(
        default=None, description="Every word must be a whole word of the stored name"
    )
    identifier: PersonIdentifierInput | None = None


def identity_of(found: dict) -> Identity:
    return Identity(
        name=found["name"],
        birth_date=BirthDate(datetime.date.fromisoformat(found["birth_date"]))
        if found["birth_date"]
        else None,
        address=found["address"],
        identifiers=[
            PersonIdentifier(issuer=issuer, value=value)
            for issuer, value in found["identifiers"] or []
        ],
        updated_at=found["updated_at"],
    )
