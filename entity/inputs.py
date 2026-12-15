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
    own_kind: bool = strawberry.field(
        default=False,
        description="Only what the specimen's own kind may hold (and the structures already in it), not what the things it is part of may hold. A ruling kind above it still narrows",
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


@strawberry.input(
    description="The app a table was made with, and optionally its release"
)
class ReadoutMadeWithInput:
    app: str = strawberry.field(description="The app's identifier")
    version: str | None = None


@strawberry.input(description="A kind's feature the keying mask is said to show")
class ReadoutClassifiesInput:
    kind: strawberry.ID
    feature: str = "general"


@strawberry.input(
    description="Which tables under a row's data a TABLE measure reads; every condition given must hold"
)
class ReadoutFindInput:
    made_with: ReadoutMadeWithInput | None = None
    name: str | None = strawberry.field(
        default=None, description="Exactly this table name"
    )
    classifies: ReadoutClassifiesInput | None = strawberry.field(
        default=None,
        description="Keyed by a mask whose labels are said (CLASSIFIES or MARKS) to be this kind's feature",
    )
    measurement: int | None = strawberry.field(
        default=None,
        description="From the row's n-th measurement, counted from 1 by start",
    )


@strawberry.input(
    description="Read only the rows whose column equals a value (as text)"
)
class ReadoutRowFilterInput:
    column: str
    equals: str


@strawberry.input(
    description="A measure's plausible range: a value outside it is warned of, not dropped"
)
class ReadoutRangeInput:
    min: float | None = None
    max: float | None = None


@strawberry.input(
    description="One measure of a readout: what it reads, on which feature, and how it makes one value"
)
class ReadoutMeasureInput:
    key: str = strawberry.field(description="Its column: `ais_length`")
    label: str | None = None
    description: str | None = None
    feature: str = strawberry.field(
        default="general", description="The feature of the row's entity it reads: `ais`"
    )
    source: enums.ReadoutSource = strawberry.field(
        description="SCALAR: scalars of `source_key` about the feature (or derived from a shape that is it); ATTRIBUTE: the entity's attribute `source_key`; MARKS: how many places are it; TABLE: column `source_key` of a table under the row's data, found by `find`"
    )
    source_key: str | None = strawberry.field(
        default=None,
        description="The scalars' key (`ais_suite/ais_length`), the attribute's, or (TABLE) the column's name as the table spells it",
    )
    protocol: strawberry.ID | None = strawberry.field(
        default=None,
        description="Only data recorded by a measurement following this protocol",
    )
    unit: str | None = strawberry.field(
        default=None, description="The unit to give it in; the first value's when none"
    )
    aggregate: enums.ReadoutAggregate = strawberry.field(
        default=enums.ReadoutAggregate.ONLY,
        description="How many values make one: ONLY refuses more than one, LATEST takes the newest, MEAN…",
    )
    range: ReadoutRangeInput | None = None
    within: enums.ReadoutWithin = strawberry.field(
        default=enums.ReadoutWithin.SELF,
        description="SELF: the row's own feature; INSIDE: places inside the data the row is of, of `kind`'s `feature` (an AIS on an image of the sample)",
    )
    kind: strawberry.ID | None = strawberry.field(
        default=None,
        description="Within INSIDE: the kind whose feature the places are (an AIS is a Neuron's)",
    )
    find: "ReadoutFindInput | None" = strawberry.field(
        default=None,
        description="(TABLE) Which tables under the row's data it reads; every condition must hold",
    )
    pick: enums.ReadoutPick | None = strawberry.field(
        default=None,
        description="(TABLE) Which table when several match: ONLY (the default) warns and reads none",
    )
    rows: list["ReadoutRowFilterInput"] = strawberry.field(
        default_factory=list,
        description="(TABLE) Read only the rows whose column equals a value (as text)",
    )


def measures_of(items: list[ReadoutMeasureInput]) -> list[dict]:
    return [
        {
            "key": m.key,
            "label": m.label,
            "description": m.description,
            "feature": m.feature,
            "source": {"type": m.source.value, "key": m.source_key},
            "protocol": str(m.protocol) if m.protocol else None,
            "unit": m.unit,
            "aggregate": m.aggregate.value,
            "range": {"min": m.range.min, "max": m.range.max} if m.range else None,
            "within": m.within.value,
            "kind": str(m.kind) if m.kind else None,
            **(
                {
                    "find": _find_of(m.find),
                    "pick": m.pick.value if m.pick else None,
                    "rows": [{"column": r.column, "equals": r.equals} for r in m.rows],
                }
                if m.source == enums.ReadoutSource.TABLE
                else {}
            ),
        }
        for m in items
    ]


def _find_of(find: "ReadoutFindInput | None") -> dict:
    if find is None:
        return {}
    return {
        "made_with": {"app": find.made_with.app, "version": find.made_with.version}
        if find.made_with
        else None,
        "name": find.name,
        "classifies": {
            "kind": str(find.classifies.kind),
            "feature": find.classifies.feature,
        }
        if find.classifies
        else None,
        "measurement": find.measurement,
    }


@strawberry.input(
    description="Readout rules nobody saved, to read before saving: its rows (a slot's members) and its measures"
)
class ReadoutDraftInput:
    slot: str | None = None
    measures: list[ReadoutMeasureInput]
