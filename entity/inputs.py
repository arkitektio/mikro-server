"""Inputs shared by filters and mutations."""

import strawberry

from core import enums as core_enums
from core.types.lineage import LineageStepInput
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
    description="A measure's plausible range: a value outside it is warned of, not dropped"
)
class ReadoutRangeInput:
    min: float | None = None
    max: float | None = None


@strawberry.input(
    description="A readout's rows as a path: from the data that MEASURES each member's `feature`, down its lineage step by step (the lineage page's steps), to the table TABLE columns read -- a step's match, or the table a matched mask's labels key"
)
class ReadoutPathInput:
    feature: str = strawberry.field(
        default="general",
        description="The member's feature whose measured data the path starts at",
    )
    protocol: strawberry.ID | None = strawberry.field(
        default=None,
        description="Only data recorded by a measurement following this protocol",
    )
    steps: list[LineageStepInput] = strawberry.field(default_factory=list)
    pick: enums.ReadoutPick = strawberry.field(
        default=enums.ReadoutPick.ONLY,
        description="Which table when the path ends at several: ONLY warns and reads none",
    )


@strawberry.input(
    description="Inside the members' data: the shapes that are a `kind`'s `feature` (an AIS is a Neuron's), on data of one member"
)
class ReadoutInsideInput:
    kind: strawberry.ID
    feature: str


def path_of(path: ReadoutPathInput | None) -> dict | None:
    if path is None:
        return None
    return {
        "feature": path.feature,
        "protocol": str(path.protocol) if path.protocol else None,
        "steps": [
            {
                "app": step.app,
                "action": step.action,
                "kinds": [k.value for k in step.kinds] if step.kinds else None,
                "direct": step.direct,
                "origin": step.origin.value if step.origin else None,
                "key": step.key,
            }
            for step in path.steps
        ],
        "pick": path.pick.value,
    }


@strawberry.input(
    description="One scalar variant a SCALAR column accepts: its key, and optionally only one origin, person or app"
)
class ReadoutScalarVariantInput:
    key: str = strawberry.field(
        description="The scalars' key: `ais_suite/n_clusters`, `org/cluster_count`"
    )
    origin: core_enums.Origin | None = strawberry.field(
        default=None, description="Only COMPUTED or only JUDGED scalars"
    )
    creator: strawberry.ID | None = strawberry.field(
        default=None, description="Only scalars this user recorded"
    )
    app: str | None = strawberry.field(
        default=None,
        description="Only scalars recorded through this app (its identifier)",
    )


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
        description="SCALAR: scalars of `source_key` about the feature (or derived from a shape that is it); ATTRIBUTE: the entity's attribute `source_key`; MARKS: how many places are it; TABLE: column `source_key` of the table the rows' path ends at"
    )
    source_key: str | None = strawberry.field(
        default=None,
        description="The scalars' key (`ais_suite/ais_length`), the attribute's, or (TABLE) the column's name as the table spells it",
    )
    accepts: list[ReadoutScalarVariantInput] | None = strawberry.field(
        default=None,
        description="(SCALAR) Instead of `sourceKey`: every variant the column reads, converted to its `unit`. The first names it",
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
    path: ReadoutPathInput | None = strawberry.field(
        default=None,
        description="(SCALAR, TABLE) Where its value lies: from the data measuring its feature, down these steps (the feature and protocol are the path's). A TABLE column without one, or down the rows' own path, reads the rows' table row by row",
    )


def measures_of(items: list[ReadoutMeasureInput]) -> list[dict]:
    return [
        {
            "key": m.key,
            "label": m.label,
            "description": m.description,
            "feature": m.feature,
            "source": {
                "type": m.source.value,
                "key": m.source_key,
                "accepts": [
                    {
                        "key": v.key,
                        "origin": v.origin.value if v.origin else None,
                        "creator": str(v.creator) if v.creator else None,
                        "app": v.app,
                    }
                    for v in m.accepts
                ]
                if m.accepts
                else None,
            },
            "protocol": str(m.protocol) if m.protocol else None,
            "unit": m.unit,
            "aggregate": m.aggregate.value,
            "range": {"min": m.range.min, "max": m.range.max} if m.range else None,
            "within": m.within.value,
            "kind": str(m.kind) if m.kind else None,
            "path": path_of(m.path),
        }
        for m in items
    ]


COMPUTED_ONLY_DESCRIPTION = "Leave out every value, table and mark a person judged or that was made from something judged, however far up. The cells and rows say how many were"


@strawberry.input(
    description="Readout rules nobody saved, to read before saving: its rows (a slot's members, down `path`) and its measures"
)
class ReadoutDraftInput:
    slot: str | None = None
    measures: list[ReadoutMeasureInput]
    path: ReadoutPathInput | None = None
    computed_only: bool = strawberry.field(
        default=False, description=COMPUTED_ONLY_DESCRIPTION
    )
