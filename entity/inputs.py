"""Inputs shared by filters and mutations."""

import strawberry

from core import enums as core_enums
from entity import enums


@strawberry.input(
    description="Where shapes are drawn: a collection whose shapes overlap images, or the image itself (`dataset`, for a collection with no shapes yet). The specimen there is found, or named with `specimen`"
)
class MarkableInInput:
    collection: strawberry.ID | None = None
    dataset: strawberry.ID | None = None
    specimen: strawberry.ID | None = strawberry.field(
        default=None,
        description="The specimen, when the images there measure several",
    )


@strawberry.input(description="Which kinds' features to list")
class KindFeatureFilter:
    annotation_kind: core_enums.AnnotationKind | None = strawberry.field(
        default=None,
        description="Only features declared for this shape (a feature taking anything is not)",
    )
    markable_in: MarkableInInput | None = strawberry.field(
        default=None,
        description="Only features of the kinds of the structures inside the specimen there",
    )
    kinds: list[strawberry.ID] | None = strawberry.field(
        default=None, description="Only features of these kinds"
    )
    search: str | None = strawberry.field(
        default=None,
        description="Every word in the feature's key or label, or its kind's",
    )


@strawberry.input(description="A kind's entry in a public database")
class KindIdentifierInput:
    source: enums.KindSource
    accession: str = strawberry.field(
        description="The entry: a PubChem CID, a UniProt accession, an FPbase slug, an RRID number"
    )
