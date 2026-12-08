"""Inputs shared by filters and mutations."""

import strawberry

from entity import enums


@strawberry.input(description="A kind's entry in a public database")
class KindIdentifierInput:
    source: enums.KindSource
    accession: str = strawberry.field(
        description="The entry: a PubChem CID, a UniProt accession, an FPbase slug, an RRID number"
    )
