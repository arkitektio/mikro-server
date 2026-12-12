"""Features: every link names one (`general` unless it says) and comes from a place it takes; a kind's curators declare the list, anyone adds one, and only a place said to *be* a feature counts against how many."""

import pytest
from kante.context import HttpContext

from core import models as core_models
from mikro_server.schema import schema
from tests import seed

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, result.data
    return result.errors[0].message


ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id kind { id } } }"
FEATURES = """
mutation F($input: SetKindFeaturesInput!) {
  setKindFeatures(input: $input) { features { key cardinality parent general linkables { identifier } } }
}
"""
MENTION = """
mutation M($input: CreateInstanceMentionInput!) { createInstanceMention(input: $input) { id verb feature } }
"""
CLASSIFY = """
mutation C($input: CreateClassMentionInput!) { createClassMention(input: $input) { id feature } }
"""
DRAW = "mutation D($input: CreateAnnotationInput!) { createAnnotation(input: $input) { id } }"
ENTITY_FEATURES = """
query Q($id: ID!) { entity(id: $id) { features { feature { key } marks { id } measures { id } } } }
"""

POINT_ONLY = {
    "identifier": "@mikro/annotation",
    "requires": [
        {"key": "@mikro/annotation_kind", "operator": "IN", "value": ["POINT"]}
    ],
}
OUTLINE = {
    "identifier": "@mikro/annotation",
    "requires": [
        {
            "key": "@mikro/annotation_kind",
            "operator": "IN",
            "value": ["POLYGON", "ELLIPSE"],
        }
    ],
}
IMAGE = {"identifier": "@mikro/arraydataset", "requires": []}
SCALAR = {"identifier": "@mikro/scalardataset", "requires": []}
NEURON_FEATURES = [
    {"key": "soma", "cardinality": "ONE", "linkables": [OUTLINE, IMAGE, SCALAR]},
    {"key": "ais", "description": "The axon initial segment"},
    {
        "key": "ais.start",
        "cardinality": "ONE",
        "description": "Where AnkG first rises above half its maximum",
        "linkables": [POINT_ONLY],
    },
]


SLICE_FEATURES = [
    {"key": "cortex", "cardinality": "ONE", "linkables": [OUTLINE, IMAGE]},
    {"key": "injection", "cardinality": "ONE", "linkables": [POINT_ONLY]},
]
KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"


async def specimen(ctx: HttpContext, name: str = "Slice 7") -> tuple[str, str]:
    """A slice: a SPECIMEN, so data may measure it."""
    await run(ctx, KIND, {"input": {"key": "Slice", "category": "SPECIMEN"}})
    data = await run(ctx, ENTITY, {"input": {"kindKey": "Slice", "name": name}})
    return data["createEntity"]["id"], data["createEntity"]["kind"]["id"]


async def neuron(ctx: HttpContext, name: str = "Neuron 7") -> tuple[str, str]:
    made = {"kindKey": "Neuron", "kindCategory": "STRUCTURE", "name": name}
    data = await run(ctx, ENTITY, {"input": made})
    return data["createEntity"]["id"], data["createEntity"]["kind"]["id"]


async def draw(ctx: HttpContext, scene: str, kind: str, vectors: list) -> str:
    data = await run(
        ctx, DRAW, {"input": {"scene": scene, "kind": kind, "vectors": vectors}}
    )
    return data["createAnnotation"]["id"]


async def test_a_link_that_names_no_feature_is_to_the_whole_thing(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    cell, _ = await neuron(ctx)
    scene = str((await seed.create_scene(ctx)).pk)
    point = await draw(ctx, scene, "POINT", [[1.0, 2.0, 3.0]])

    marked = await run(
        ctx,
        MENTION,
        {"input": {"verb": "MARKS", "entity": cell, "source": {"annotation": point}}},
    )
    assert marked["createInstanceMention"]["feature"] == "general"

    features = (await run(ctx, ENTITY_FEATURES, {"id": cell}))["entity"]["features"]
    assert [f["feature"]["key"] for f in features] == ["general"]
    assert features[0]["marks"] == [{"id": marked["createInstanceMention"]["id"]}]


async def test_only_a_curator_declares_features(
    authenticated_context: HttpContext, editor_context: HttpContext
) -> None:
    _, kind = await neuron(authenticated_context)
    variables = {"input": {"kind": kind, "features": NEURON_FEATURES}}

    await refused(editor_context, FEATURES, variables)

    declared = (await run(authenticated_context, FEATURES, variables))[
        "setKindFeatures"
    ]["features"]
    assert [(f["key"], f["parent"], f["general"]) for f in declared] == [
        ("general", None, True),
        ("soma", None, False),
        ("ais", None, False),
        ("ais.start", "ais", False),
    ]


ADD = """
mutation A($input: AddKindFeatureInput!) { addKindFeature(input: $input) { features { key linkables { identifier } } } }
"""


async def test_a_curator_adds_a_feature_but_not_one_the_kind_has(
    authenticated_context: HttpContext, editor_context: HttpContext
) -> None:
    _, kind = await neuron(authenticated_context)
    await run(
        authenticated_context,
        FEATURES,
        {"input": {"kind": kind, "features": NEURON_FEATURES}},
    )
    added = {"key": "dendrite", "label": "Dendrite", "linkables": [OUTLINE]}
    await refused(editor_context, ADD, {"input": {"kind": kind, "feature": added}})

    features = (
        await run(
            authenticated_context, ADD, {"input": {"kind": kind, "feature": added}}
        )
    )["addKindFeature"]["features"]
    assert [f["key"] for f in features] == [
        "general",
        "soma",
        "ais",
        "ais.start",
        "dendrite",
    ]
    assert features[-1]["linkables"] == [{"identifier": "@mikro/annotation"}]
    assert "already has the feature `soma`" in await refused(
        authenticated_context,
        ADD,
        {"input": {"kind": kind, "feature": {"key": "soma"}}},
    )


@pytest.mark.parametrize(
    ("features", "says"),
    [
        ([{"key": "ais.start"}], "declare `ais` before it"),
        ([{"key": "Soma"}], "lowercase"),
        ([{"key": "soma"}, {"key": "soma"}], "twice"),
        (
            [
                {
                    "key": "trace",
                    "linkables": [
                        {
                            "identifier": "@elektro/trace",
                            "requires": [
                                {
                                    "key": "@elektro/x",
                                    "operator": "EXISTS",
                                    "value": True,
                                }
                            ],
                        }
                    ],
                }
            ],
            "cannot read",
        ),
        (
            [
                {
                    "key": "start",
                    "linkables": [
                        {
                            "identifier": "@mikro/annotation",
                            "requires": [
                                {
                                    "key": "@mikro/nope",
                                    "operator": "EXISTS",
                                    "value": True,
                                }
                            ],
                        }
                    ],
                }
            ],
            "not a descriptor",
        ),
    ],
)
async def test_a_declaration_is_refused_when_it_cannot_hold(
    authenticated_context: HttpContext, features: list[dict], says: str
) -> None:
    _, kind = await neuron(authenticated_context)
    message = await refused(
        authenticated_context, FEATURES, {"input": {"kind": kind, "features": features}}
    )
    assert says in message


async def test_a_place_is_one_feature_of_one_thing_if_it_fits_and_only_once_when_it_is_one(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    cell, kind = await neuron(ctx)
    await run(ctx, FEATURES, {"input": {"kind": kind, "features": NEURON_FEATURES}})
    scene = str((await seed.create_scene(ctx)).pk)
    point = await draw(ctx, scene, "POINT", [[1.0, 2.0, 3.0]])
    other = await draw(ctx, scene, "POINT", [[4.0, 2.0, 3.0]])
    polygon = await draw(
        ctx, scene, "POLYGON", [[0.0, 0.0, 3.0], [5.0, 0.0, 3.0], [5.0, 5.0, 3.0]]
    )

    def mark(annotation: str, feature: str) -> dict:
        return {
            "input": {
                "verb": "MARKS",
                "entity": cell,
                "source": {"annotation": annotation},
                "feature": feature,
            }
        }

    assert "takes @mikro/annotation" in await refused(
        ctx, MENTION, mark(polygon, "ais.start")
    )
    assert "no feature `dendrite`" in await refused(
        ctx, MENTION, mark(point, "dendrite")
    )
    started = await run(ctx, MENTION, mark(point, "ais.start"))
    assert started["createInstanceMention"]["feature"] == "ais.start"
    assert "already has its `ais.start`" in await refused(
        ctx, MENTION, mark(other, "ais.start")
    )
    # A place is one thing: the point is the AIS start, not also the whole neuron.
    assert "a place is one thing" in await refused(ctx, MENTION, mark(point, "general"))
    await run(ctx, MENTION, mark(polygon, "soma"))

    keyed = {
        f["feature"]["key"]: len(f["marks"])
        for f in (await run(ctx, ENTITY_FEATURES, {"id": cell}))["entity"]["features"]
    }
    assert keyed == {"general": 0, "soma": 1, "ais": 0, "ais.start": 1}


async def test_data_about_a_feature_comes_from_what_it_takes_but_is_not_counted(
    authenticated_context: HttpContext,
) -> None:
    """Two images both measure the cortex, which only one outline may be; no image measures the injection site, which only a point may link to."""
    ctx = authenticated_context
    slice_, kind = await specimen(ctx)
    await run(ctx, FEATURES, {"input": {"kind": kind, "features": SLICE_FEATURES}})
    traces = [
        await seed.create_array_dataset(ctx, name, axes=seed.YX_AXES, shapes=[[8, 8]])
        for name in ("Image 1", "Image 2")
    ]
    anchors: list[core_models.CoordinateAnchor] = []
    for trace in traces:
        anchor = await core_models.CoordinateAnchor.objects.acreate(
            dataset=trace, organization=ctx.request.organization, coordinates={}
        )
        anchors.append(anchor)
        measured = await run(
            ctx,
            MENTION,
            {
                "input": {
                    "verb": "MEASURES",
                    "entity": slice_,
                    "source": {"anchor": str(anchor.pk)},
                    "feature": "cortex",
                }
            },
        )
        assert measured["createInstanceMention"]["feature"] == "cortex"
    assert "takes @mikro/annotation" in await refused(
        ctx,
        MENTION,
        {
            "input": {
                "verb": "MEASURES",
                "entity": slice_,
                "source": {"anchor": str(anchors[-1].pk)},
                "feature": "injection",
            }
        },
    )

    cortex = next(
        f
        for f in (await run(ctx, ENTITY_FEATURES, {"id": slice_}))["entity"]["features"]
        if f["feature"]["key"] == "cortex"
    )
    assert (len(cortex["marks"]), len(cortex["measures"])) == (0, 2)


async def test_a_feature_links_hold_cannot_be_dropped_or_narrowed_past_them(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    cell, kind = await neuron(ctx)
    await run(ctx, FEATURES, {"input": {"kind": kind, "features": NEURON_FEATURES}})
    scene = str((await seed.create_scene(ctx)).pk)
    polygon = await draw(
        ctx, scene, "POLYGON", [[0.0, 0.0, 3.0], [5.0, 0.0, 3.0], [5.0, 5.0, 3.0]]
    )
    await run(
        ctx,
        CLASSIFY,
        {
            "input": {
                "verb": "CLASSIFIES",
                "kindKey": "Neuron",
                "source": {"annotation": polygon},
                "feature": "soma",
            }
        },
    )

    dropped = [f for f in NEURON_FEATURES if f["key"] != "soma"]
    assert "Links name `soma`" in await refused(
        ctx, FEATURES, {"input": {"kind": kind, "features": dropped}}
    )
    narrowed = [
        {**f, "linkables": [POINT_ONLY]} if f["key"] == "soma" else f
        for f in NEURON_FEATURES
    ]
    assert "is none of them" in await refused(
        ctx, FEATURES, {"input": {"kind": kind, "features": narrowed}}
    )
    assert cell


RECORD = """
mutation R($input: RecordEventInput!) { recordEvent(input: $input) { id measured { feature } } }
"""


async def test_a_new_measurement_says_which_feature_its_data_is_about(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    slice_, kind = await specimen(ctx)
    await run(ctx, FEATURES, {"input": {"kind": kind, "features": SLICE_FEATURES}})
    image = await seed.create_array_dataset(
        ctx, "Overview", axes=seed.YX_AXES, shapes=[[8, 8]]
    )
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=image, organization=ctx.request.organization, coordinates={}
    )
    recorded = await run(
        ctx,
        RECORD,
        {
            "input": {
                "category": "MEASUREMENT",
                "start": "2026-12-09T09:00:00Z",
                "measured": [
                    {
                        "source": {"anchor": str(anchor.pk)},
                        "entity": slice_,
                        "feature": "cortex",
                    }
                ],
            }
        },
    )
    assert recorded["recordEvent"]["measured"] == [{"feature": "cortex"}]


OPTIONS = """
query O($identifier: String!, $id: ID!, $search: String, $values: [String!]) {
  featureOptions(identifier: $identifier, id: $id, search: $search, values: $values) { value label group }
}
"""


async def test_a_place_is_offered_the_features_of_things_it_may_link_to(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    cell, kind = await neuron(ctx)
    await run(ctx, FEATURES, {"input": {"kind": kind, "features": NEURON_FEATURES}})
    scene = str((await seed.create_scene(ctx)).pk)
    point = await draw(ctx, scene, "POINT", [[1.0, 1.0, 3.0]])
    image = await seed.create_array_dataset(
        ctx, "Calcium", axes=seed.YX_AXES, shapes=[[8, 8]]
    )

    async def offered(identifier: str, id: str, search: str | None) -> list[str]:
        data = await run(
            ctx, OPTIONS, {"identifier": identifier, "id": id, "search": search}
        )
        return [o["label"] for o in data["featureOptions"]]

    assert await offered("@mikro/annotation", point, "neuron 7") == [
        "Neuron 7",
        "ais of Neuron 7",
        "ais › start of Neuron 7",
    ]
    # The soma takes an image, but a neuron is marked in its specimen's data, never measured.
    assert await offered("@mikro/arraydataset", str(image.pk), "soma") == []
    slice_, kind = await specimen(ctx)
    await run(ctx, FEATURES, {"input": {"kind": kind, "features": SLICE_FEATURES}})
    assert await offered("@mikro/arraydataset", str(image.pk), "slice 7") == [
        "Slice 7",
        "cortex of Slice 7",
    ]
    back = await run(
        ctx,
        OPTIONS,
        {
            "identifier": "@mikro/annotation",
            "id": point,
            "values": [f"{cell}:ais.start"],
        },
    )
    assert back["featureOptions"] == [
        {
            "value": f"{cell}:ais.start",
            "label": "ais › start of Neuron 7",
            "group": "Neuron",
        }
    ]


async def test_what_a_place_links_to_and_what_was_linked_lately_come_first(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    slice_, kind = await specimen(ctx)
    await specimen(ctx, "Slice 8")
    await run(ctx, FEATURES, {"input": {"kind": kind, "features": SLICE_FEATURES}})
    first, second = [
        await seed.create_array_dataset(ctx, name, axes=seed.YX_AXES, shapes=[[8, 8]])
        for name in ("Overview 1", "Overview 2")
    ]
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=first, organization=ctx.request.organization, coordinates={}
    )
    await run(
        ctx,
        MENTION,
        {
            "input": {
                "verb": "MEASURES",
                "entity": slice_,
                "source": {"anchor": str(anchor.pk)},
                "feature": "cortex",
            }
        },
    )

    async def top(dataset: core_models.ArrayDataset) -> dict:
        data = await run(
            ctx,
            """query O($identifier: String!, $id: ID!) { featureOptions(identifier: $identifier, id: $id) { label description } }""",
            {"identifier": "@mikro/arraydataset", "id": str(dataset.pk)},
        )
        return data["featureOptions"][0]

    assert await top(first) == {
        "label": "cortex of Slice 7",
        "description": "Slice · linked here",
    }
    assert await top(second) == {
        "label": "cortex of Slice 7",
        "description": "Slice · linked lately",
    }


DRILL = """
query D($identifier: String!, $id: ID!, $kind: ID!) {
  kindOptions(identifier: $identifier, id: $id) { value label description }
  thingOptions(identifier: $identifier, id: $id, kind: $kind) { label description }
  nextThingName(kind: $kind)
}
"""


async def test_a_place_drills_from_kinds_to_things_best_first(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    slice_, kind = await specimen(ctx)
    await specimen(ctx, "Slice 8")
    await run(ctx, KIND, {"input": {"key": "Mouse", "category": "SPECIMEN"}})
    await neuron(ctx)
    first, second = [
        await seed.create_array_dataset(ctx, name, axes=seed.YX_AXES, shapes=[[8, 8]])
        for name in ("Overview 1", "Overview 2")
    ]
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=first, organization=ctx.request.organization, coordinates={}
    )
    await run(
        ctx,
        MENTION,
        {
            "input": {
                "verb": "MEASURES",
                "entity": slice_,
                "source": {"anchor": str(anchor.pk)},
            }
        },
    )

    data = await run(
        ctx,
        DRILL,
        {"identifier": "@mikro/arraydataset", "id": str(second.pk), "kind": kind},
    )
    assert data["kindOptions"][0] == {
        "value": kind,
        "label": "Slice",
        "description": "linked lately",
    }
    offered = [k["label"] for k in data["kindOptions"]]
    assert "Mouse" in offered and "Neuron" not in offered, (
        "data measures, never a neuron"
    )
    assert data["thingOptions"][:2] == [
        {"label": "Slice 7", "description": "linked lately"},
        {"label": "Slice 8", "description": None},
    ]
    assert data["nextThingName"] == "Slice 9"
