"""Readouts: a project's versioned measures, read on every ask from what is recorded about each member's features."""

import pytest
from kante.context import HttpContext

from core import models as core_models
from entity import models as entity_models
from tests import seed
from tests.test_entity_features import (
    FEATURES,
    KIND,
    MENTION,
    NEURON_FEATURES,
    draw,
    neuron,
    refused,
    run,
    specimen,
)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

PROJECT = (
    "mutation C($input: CreateProjectInput!) { createProject(input: $input) { id } }"
)
SCALAR = (
    "mutation S($input: ScalarInput!) { createScalarDataset(input: $input) { id } }"
)
RECORD = "mutation R($input: RecordEventInput!) { recordEvent(input: $input) { id } }"
PROTOCOL = (
    "mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { id } }"
)
SET = """
mutation S($input: SetProjectReadoutInput!) {
  setProjectReadout(input: $input) { version measures { key aggregate unit } }
}
"""
TABLE = """
query T($project: ID!, $version: Int) {
  readoutTable(project: $project, version: $version) {
    total coded readout { version measures { key } }
    rows { entity { id } groups cells { measure value unit code count warnings scalars } }
  }
}
"""
LENGTH = "ais_suite/ais_length"


async def study(ctx: HttpContext) -> tuple[str, str, str]:
    cell, kind = await neuron(ctx)
    await run(ctx, FEATURES, {"input": {"kind": kind, "features": NEURON_FEATURES}})
    project = (await run(ctx, PROJECT, {"input": {"name": "AIS", "entities": [cell]}}))[
        "createProject"
    ]["id"]
    return cell, kind, project


#: A slice's parts its readouts read: a SPECIMEN, so data measures them.
SLICE_PARTS = [{"key": "lesion"}, {"key": "border"}]


async def slice_study(ctx: HttpContext) -> tuple[str, str, str]:
    slice_, kind = await specimen(ctx)
    await run(ctx, FEATURES, {"input": {"kind": kind, "features": SLICE_PARTS}})
    project = (
        await run(ctx, PROJECT, {"input": {"name": "Lesions", "entities": [slice_]}})
    )["createProject"]["id"]
    return slice_, kind, project


async def scalar(
    ctx: HttpContext, magnitude: float, unit: str, **source: object
) -> str:
    """A length: computed from ``source``, or with none, acquired (read off an instrument)."""
    given = {"key": LENGTH, "magnitude": magnitude, "unit": unit}
    if source:
        given["derivedFrom"] = [source]
    return (await run(ctx, SCALAR, {"input": given}))["createScalarDataset"]["id"]


async def measured_data(
    ctx: HttpContext, slice_: str, protocol: str | None = None
) -> tuple[core_models.ArrayDataset, str]:
    """An image that measured the lesion, and the measurement that took it."""
    trace = await seed.create_array_dataset(
        ctx, "Image", axes=seed.YX_AXES, shapes=[[4, 4]]
    )
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=trace, organization=ctx.request.organization, coordinates={}
    )
    event = {
        "category": "MEASUREMENT",
        "start": "2026-12-09T09:00:00Z",
        "measured": [
            {
                "source": {"anchor": str(anchor.pk)},
                "entity": slice_,
                "feature": "lesion",
            }
        ],
    }
    if protocol:
        event["protocol"] = protocol
    recorded = (await run(ctx, RECORD, {"input": event}))["recordEvent"]["id"]
    return trace, recorded


def measure(key: str, **extra: object) -> dict:
    return {
        "key": key,
        "feature": "ais",
        "source": "SCALAR",
        "sourceKey": LENGTH,
        **extra,
    }


async def read(ctx: HttpContext, project: str, version: int | None = None) -> dict:
    return (await run(ctx, TABLE, {"project": project, "version": version}))[
        "readoutTable"
    ]


def cells(table: dict) -> dict[str, dict]:
    return {c["measure"]: c for c in table["rows"][0]["cells"]}


async def test_a_feature_is_read_from_its_data_its_shapes_and_the_data_measured_of_it(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    slice_, _, project = await slice_study(ctx)
    # Read off an instrument of the lesion …
    direct = await scalar(ctx, 30, "µm")
    await run(
        ctx,
        MENTION,
        {
            "input": {
                "verb": "MEASURES",
                "entity": slice_,
                "source": {"scalar": direct},
                "feature": "lesion",
            }
        },
    )
    # … measured on the path that is the lesion (a pipeline's, by lineage) …
    scene = str((await seed.create_scene(ctx)).pk)
    path = await draw(ctx, scene, "PATH", [[0.0, 0.0, 0.0], [5.0, 5.0, 0.0]])
    await run(
        ctx,
        MENTION,
        {
            "input": {
                "verb": "MARKS",
                "entity": slice_,
                "source": {"annotation": path},
                "feature": "lesion",
            }
        },
    )
    await scalar(ctx, 0.032, "mm", kind="ANNOTATION", annotation=path)
    # … and from an image taken of it.
    trace, _ = await measured_data(ctx, slice_)
    await scalar(ctx, 34, "µm", kind="DATASET", dataset=str(trace.pk))
    # A length of the border is not the lesion's.
    other = await scalar(ctx, 99, "µm")
    await run(
        ctx,
        MENTION,
        {
            "input": {
                "verb": "MEASURES",
                "entity": slice_,
                "source": {"scalar": other},
                "feature": "border",
            }
        },
    )

    set_ = await run(
        ctx,
        SET,
        {
            "input": {
                "project": project,
                "measures": [
                    measure(
                        "length",
                        feature="lesion",
                        aggregate="MEAN",
                        unit="µm",
                        range={"max": 31},
                    ),
                    measure("only", feature="lesion"),
                    {"key": "marks", "feature": "lesion", "source": "MARKS"},
                ],
            }
        },
    )
    assert set_["setProjectReadout"]["version"] == 1
    table = await read(ctx, project)
    assert (table["total"], table["coded"]) == (1, False)
    got = cells(table)
    mean = got["length"]
    assert (round(mean["value"], 6), mean["unit"], mean["count"]) == (32.0, "µm", 3)
    assert direct in mean["scalars"] and other not in mean["scalars"]
    assert any("plausible" in w for w in mean["warnings"])
    only = got["only"]
    assert (
        only["value"] is None and "3 values where it takes one" in only["warnings"][0]
    )
    assert (got["marks"]["value"], got["marks"]["unit"]) == (1.0, None)


async def test_only_current_records_are_read_and_a_protocol_narrows_them(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    slice_, _, project = await slice_study(ctx)
    # A corrected scalar reads as its correction.
    first = await scalar(ctx, 10, "µm")
    await run(
        ctx,
        MENTION,
        {
            "input": {
                "verb": "MEASURES",
                "entity": slice_,
                "source": {"scalar": first},
                "feature": "lesion",
            }
        },
    )
    raw = await seed.create_array_dataset(
        ctx, "Raw", axes=seed.YX_AXES, shapes=[[4, 4]]
    )
    fixed = (
        await run(
            ctx,
            SCALAR,
            {
                "input": {
                    "key": LENGTH,
                    "magnitude": 12,
                    "unit": "µm",
                    "supersedes": first,
                    "derivedFrom": [{"kind": "DATASET", "dataset": str(raw.pk)}],
                }
            },
        )
    )["createScalarDataset"]["id"]
    # A deleted measurement's data is read no more.
    trace, recorded = await measured_data(ctx, slice_)
    await scalar(ctx, 50, "µm", kind="DATASET", dataset=str(trace.pk))
    await run(
        ctx,
        "mutation D($id: ID!) { deleteEvent(input: {id: $id}) }",
        {"id": recorded},
    )
    # A protocol keeps only what measurements following it took.
    imaging = (await run(ctx, PROTOCOL, {"input": {"name": "AnkG imaging"}}))[
        "createProtocol"
    ]["id"]
    stained, _ = await measured_data(ctx, slice_, protocol=imaging)
    imaged = await scalar(ctx, 40, "µm", kind="DATASET", dataset=str(stained.pk))

    await run(
        ctx,
        SET,
        {
            "input": {
                "project": project,
                "measures": [
                    measure("every", feature="lesion", aggregate="MEAN"),
                    measure(
                        "imaged", feature="lesion", aggregate="ONLY", protocol=imaging
                    ),
                ],
            }
        },
    )
    got = cells(await read(ctx, project))
    assert sorted(got["every"]["scalars"]) == sorted([fixed, imaged])
    assert got["every"]["value"] == 26.0
    assert (got["imaged"]["value"], got["imaged"]["scalars"]) == (40.0, [imaged])


async def test_versions_are_kept_the_owner_sets_them_and_the_blinded_read_no_values(
    authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    owner = authenticated_context
    cell, _, project = await study(owner)
    first = {"input": {"project": project, "measures": [measure("a")]}}
    assert (await run(owner, SET, first))["setProjectReadout"]["version"] == 1
    # The same again is no new version.
    assert (await run(owner, SET, first))["setProjectReadout"]["version"] == 1
    second = {
        "input": {
            "project": project,
            "measures": [measure("a"), measure("b", aggregate="MAX")],
        }
    }
    assert (await run(owner, SET, second))["setProjectReadout"]["version"] == 2
    pinned = await read(owner, project, version=1)
    assert [m["key"] for m in pinned["readout"]["measures"]] == ["a"]
    assert [c["measure"] for c in pinned["rows"][0]["cells"]] == ["a"]

    assert "owner" in await refused(bot_context, SET, second)
    assert "declares a feature `dendrite`" in await refused(
        owner,
        SET,
        {"input": {"project": project, "measures": [measure("c", feature="dendrite")]}},
    )
    assert "a count of marks has no unit" in await refused(
        owner,
        SET,
        {
            "input": {
                "project": project,
                "measures": [
                    {"key": "m", "feature": "ais", "source": "MARKS", "unit": "µm"}
                ],
            }
        },
    )

    await run(
        owner,
        "mutation D($input: DesignProjectInput!) { designProject(input: $input) { id } }",
        {"input": {"id": project, "blind": ["2"]}},
    )
    blind = await read(bot_context, project)
    assert blind["coded"] is True
    assert blind["rows"][0]["groups"] == [], "no groups to a blind reader"
    assert [c["measure"] for c in blind["rows"][0]["cells"]] == ["a", "b"], (
        "the values stay: measuring blind is the point"
    )
    assert "owner writes its rules" in await refused(
        bot_context, PLANNED, {"project": project, "draft": {"measures": []}}
    )


KIND_MEASURES = """
mutation F($input: SetKindFeaturesInput!) {
  setKindFeatures(input: $input) { measures { key feature source sourceKey aggregate } }
}
"""


async def test_a_kind_has_default_measures_of_features_it_declares(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    _, kind = await neuron(ctx)
    declared = {
        "input": {
            "kind": kind,
            "features": NEURON_FEATURES,
            "measures": [measure("ais_length", aggregate="MEAN")],
        }
    }
    got = (await run(ctx, KIND_MEASURES, declared))["setKindFeatures"]["measures"]
    assert got == [
        {
            "key": "ais_length",
            "feature": "ais",
            "source": "SCALAR",
            "sourceKey": LENGTH,
            "aggregate": "MEAN",
        }
    ]
    # Features changed without measures keep them, and must still declare what they read.
    without_ais = [f for f in NEURON_FEATURES if f["key"] == "soma"]
    assert "declares a feature `ais`" in await refused(
        ctx, KIND_MEASURES, {"input": {"kind": kind, "features": without_ais}}
    )
    imaging = (await run(ctx, PROTOCOL, {"input": {"name": "AnkG imaging"}}))[
        "createProtocol"
    ]["id"]
    assert "names no protocol" in await refused(
        ctx,
        KIND_MEASURES,
        {
            "input": {
                "kind": kind,
                "features": NEURON_FEATURES,
                "measures": [measure("x", protocol=imaging)],
            }
        },
    )


async def test_a_slot_names_the_kinds_its_readout_reads_by_id(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    _, kind = await neuron(ctx)
    await run(ctx, FEATURES, {"input": {"kind": kind, "features": NEURON_FEATURES}})
    design = """
    mutation D($input: DesignProjectInput!) { designProject(input: $input) { id } }
    """
    layout = [{"key": "cells", "kinds": [kind], "min": 0}]
    project = (await run(ctx, design, {"input": {"name": "AIS", "layout": layout}}))[
        "designProject"
    ]["id"]
    # No members yet: what its rows may be is the slot's kinds, read by id.
    readout = {"project": project, "slot": "cells", "measures": [measure("ais_length")]}
    assert (await run(ctx, SET, {"input": readout}))["setProjectReadout"][
        "version"
    ] == 1


EXPORT = """
mutation X($input: RecordReadoutExportInput!) {
  recordReadoutExport(input: $input) { rows readout { version } table { id } }
}
"""
EXPORTS = "query E($id: ID!) { project(id: $id) { readoutExports { rows readout { version } } } }"
PAGE = """
query P($project: ID!, $after: ID, $limit: Int) {
  readoutTable(project: $project, after: $after, limit: $limit) { total rows { entity { id } } }
}
"""


async def bare_table(ctx: HttpContext, name: str) -> str:
    from asgiref.sync import sync_to_async

    from tests.seed import _seed_parquet_store_sync

    store = await sync_to_async(_seed_parquet_store_sync)(ctx, key=f"{name}.parquet")
    table = await core_models.TableDataset.objects.acreate(
        name=name,
        store=store,
        creator=ctx.request.user,
        organization=ctx.request.organization,
    )
    return str(table.pk)


async def test_an_export_names_the_version_it_read_and_pages_by_entity(
    authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    owner = authenticated_context
    cell, _, _ = await study(owner)
    others = [(await neuron(owner, f"Neuron {n}"))[0] for n in (8, 9)]
    project = (
        await run(
            owner, PROJECT, {"input": {"name": "All", "entities": [cell, *others]}}
        )
    )["createProject"]["id"]
    readout = (
        await run(
            owner, SET, {"input": {"project": project, "measures": [measure("a")]}}
        )
    )["setProjectReadout"]
    ids = sorted([cell, *others], key=int)
    first = (await run(owner, PAGE, {"project": project, "limit": 2}))["readoutTable"]
    after = first["rows"][-1]["entity"]["id"]
    rest = (await run(owner, PAGE, {"project": project, "after": after, "limit": 2}))[
        "readoutTable"
    ]
    assert [r["entity"]["id"] for r in first["rows"] + rest["rows"]] == ids
    assert first["total"] == 3

    readout_id = (
        await run(
            owner,
            "query R($id: ID!) { project(id: $id) { readout { id } } }",
            {"id": project},
        )
    )["project"]["readout"]["id"]
    table = await bare_table(owner, "AIS readout v1")
    made = (
        await run(
            owner, EXPORT, {"input": {"readout": readout_id, "table": table, "rows": 3}}
        )
    )["recordReadoutExport"]
    assert made == {
        "rows": 3,
        "readout": {"version": readout["version"]},
        "table": {"id": table},
    }
    assert "already a readout's export" in await refused(
        owner, EXPORT, {"input": {"readout": readout_id, "table": table, "rows": 3}}
    )
    assert (await run(owner, EXPORTS, {"id": project}))["project"][
        "readoutExports"
    ] == [{"rows": 3, "readout": {"version": 1}}]

    await run(
        owner,
        "mutation D($input: DesignProjectInput!) { designProject(input: $input) { id } }",
        {"input": {"id": project, "blind": ["2"]}},
    )
    other = await bare_table(bot_context, "Leaked")
    assert "blind" in await refused(
        bot_context,
        EXPORT,
        {"input": {"readout": readout_id, "table": other, "rows": 3}},
    )


async def test_an_agent_reads_as_blind_as_whoever_asked(
    authenticated_context: HttpContext,
) -> None:
    """The owner's agent, working on a task a blinded user started, reads the project coded."""
    from types import SimpleNamespace

    from koherent.vars import current_provenance

    owner = authenticated_context
    _, _, project = await study(owner)
    await run(owner, SET, {"input": {"project": project, "measures": [measure("a")]}})
    await run(
        owner,
        "mutation D($input: DesignProjectInput!) { designProject(input: $input) { id } }",
        {"input": {"id": project, "blind": ["2"]}},
    )
    assert (await read(owner, project))["coded"] is False

    # The agent's next call: a fresh request, so a fresh view.
    owner._loaders.clear()
    token = current_provenance.set(SimpleNamespace(sub="1", rcb="2"))  # type: ignore[arg-type]
    try:
        assert (await read(owner, project))["coded"] is True
    finally:
        current_provenance.reset(token)


TRACED = "mutation D($input: CreateAnnotationInput!) { createAnnotation(input: $input) { id } }"
CLASSIFY = "mutation C($input: CreateClassMentionInput!) { createClassMention(input: $input) { id } }"


async def test_a_sample_reads_what_is_marked_inside_its_images(
    authenticated_context: HttpContext,
) -> None:
    """Two AISs drawn on an image of Sample 12 (just "a Neuron's AIS", no neuron named) are its
    count and mean length; Sample 13, with no image, reads none."""
    ctx = authenticated_context
    cell, neuron_kind = await neuron(ctx)
    await run(
        ctx, FEATURES, {"input": {"kind": neuron_kind, "features": NEURON_FEATURES}}
    )
    entity = (
        "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
    )
    await run(ctx, KIND, {"input": {"key": "Sample", "category": "SPECIMEN"}})
    sample, other = [
        (await run(ctx, entity, {"input": {"kindKey": "Sample", "name": name}}))[
            "createEntity"
        ]["id"]
        for name in ("Sample 12", "Sample 13")
    ]
    project = (
        await run(
            ctx, PROJECT, {"input": {"name": "Inside", "entities": [sample, other]}}
        )
    )["createProject"]["id"]
    image = await seed.create_array_dataset(
        ctx, "Slice", axes=seed.YX_AXES, shapes=[[8, 8]]
    )
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=image, organization=ctx.request.organization, coordinates={}
    )
    await run(
        ctx,
        MENTION,
        {
            "input": {
                "verb": "MEASURES",
                "entity": sample,
                "source": {"anchor": str(anchor.pk)},
            }
        },
    )
    lens = await core_models.ArrayLens.objects.filter(dataset=image).afirst()
    assert lens is not None
    scene = str((await seed.create_scene(ctx)).pk)
    shapes = []
    for length, y in ((0.032, 1.0), (0.040, 3.0)):
        shape = (
            await run(
                ctx,
                TRACED,
                {
                    "input": {
                        "scene": scene,
                        "kind": "PATH",
                        "vectors": [[0.0, y, 0.0], [5.0, y, 0.0]],
                        "judgedFrom": [{"lens": str(lens.pk)}],
                    }
                },
            )
        )["createAnnotation"]["id"]
        await run(
            ctx,
            CLASSIFY,
            {
                "input": {
                    "verb": "CLASSIFIES",
                    "kind": neuron_kind,
                    "source": {"annotation": shape},
                    "feature": "ais",
                }
            },
        )
        await scalar(ctx, length, "mm", kind="ANNOTATION", annotation=shape)
        shapes.append(shape)

    inside = {"within": "INSIDE", "kind": neuron_kind}
    await run(
        ctx,
        SET,
        {
            "input": {
                "project": project,
                "measures": [
                    {"key": "ais_count", "feature": "ais", "source": "MARKS", **inside},
                    {**measure("ais_length", aggregate="MEAN", unit="mm"), **inside},
                ],
            }
        },
    )
    table = await read(ctx, project)
    by_entity = {
        row["entity"]["id"]: {c["measure"]: c for c in row["cells"]}
        for row in table["rows"]
    }
    assert by_entity[sample]["ais_count"]["value"] == 2
    assert by_entity[sample]["ais_length"]["value"] == pytest.approx(0.036)
    assert by_entity[other]["ais_count"]["value"] == 0

    # Saying which neuron replaces saying only what kind; the AIS still counts for the sample.
    await run(
        ctx,
        MENTION,
        {
            "input": {
                "verb": "MARKS",
                "entity": cell,
                "source": {"annotation": shapes[0]},
                "feature": "ais",
            }
        },
    )
    assert "a place is one thing" in await refused(
        ctx,
        CLASSIFY,
        {
            "input": {
                "verb": "CLASSIFIES",
                "kind": neuron_kind,
                "source": {"annotation": shapes[0]},
                "feature": "ais",
            }
        },
    )
    again = await read(ctx, project)
    counted = {r["entity"]["id"]: r["cells"][0]["value"] for r in again["rows"]}
    assert counted[sample] == 2


async def test_an_inside_measure_names_a_kind_and_reads_no_attribute(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    _, kind, project = await study(ctx)
    inside = {"within": "INSIDE"}
    assert "what kind of thing is inside" in await refused(
        ctx,
        SET,
        {
            "input": {
                "project": project,
                "measures": [
                    {"key": "n", "feature": "ais", "source": "MARKS", **inside}
                ],
            }
        },
    )
    assert "not attributes" in await refused(
        ctx,
        SET,
        {
            "input": {
                "project": project,
                "measures": [
                    {
                        "key": "n",
                        "source": "ATTRIBUTE",
                        "sourceKey": "x",
                        "kind": kind,
                        **inside,
                    }
                ],
            }
        },
    )


PLANNED = """
query T($project: ID!, $draft: ReadoutDraftInput) {
  readoutTable(project: $project, draft: $draft) {
    readout { version }
    path { feature pick steps { kinds } }
    options { kinds }
    rows {
      warnings
      cells { measure value warnings }
      plan { sql columns { measure column factor unit } found { table { id } trail { kind id } } }
      candidates { table { id } }
    }
  }
}
"""


async def test_a_row_path_ends_at_the_table_a_derived_mask_keys(
    authenticated_context: HttpContext,
) -> None:
    """Measured image → derived mask (a step) → the table the mask keys (a FIELD edge, not lineage):
    planned row by row, and the draft stored nowhere."""
    from tests.test_derived_datasets import _derive
    from tests.test_keyed_by import _create

    ctx = authenticated_context
    slice_, _, project = await slice_study(ctx)
    image, _ = await measured_data(ctx, slice_)
    derived = await _derive(
        ctx,
        "lesion_labels",
        axes=seed.YX_AXES,
        shape=[4, 4],
        lens=await seed.create_lens(ctx, image, slices=[]),
    )
    assert not derived.errors, derived.errors
    assert derived.data is not None
    mask = derived.data["createArrayDataset"]["id"]
    made = await _create(
        ctx,
        "lesions",
        [
            {"name": "i", "dtype": "BIGINT", "role": "COORDINATE", "axisType": "INDEX"},
            {"name": "length_um", "dtype": "DOUBLE", "role": "ATTRIBUTE", "unit": "µm"},
        ],
        identified_by={"i": [{"kind": "DATASET", "dataset": mask}]},
    )
    assert not made.errors, made.errors
    assert made.data is not None
    table = made.data["createTableDataset"]["id"]

    def draft() -> dict:
        return {
            "path": {
                "feature": "lesion",
                "steps": [{"kinds": ["DATASET"], "direct": True}],
            },
            "measures": [
                {
                    "key": "length",
                    "feature": "lesion",
                    "source": "TABLE",
                    "sourceKey": "length_um",
                    "unit": "nm",
                }
            ],
        }

    read = (await run(ctx, PLANNED, {"project": project, "draft": draft()}))[
        "readoutTable"
    ]
    assert read["readout"] is None, "a draft is stored nowhere"
    assert read["path"]["pick"] == "ONLY"
    assert "TABLE_DATASET" in read["options"]["kinds"], "a keyed table is offered"
    row = read["rows"][0]
    assert row["warnings"] == []
    assert row["cells"][0]["value"] is None, "the client reads the Parquet"
    plan = row["plan"]
    assert plan["found"]["table"]["id"] == table
    assert [(n["kind"], n["id"]) for n in plan["found"]["trail"]] == [
        ("DATASET", str(image.pk)),
        ("DATASET", mask),
        ("TABLE_DATASET", table),
    ], "down the lineage, then across the key"
    assert plan["columns"] == [
        {
            "measure": "length",
            "column": "length_um",
            "factor": pytest.approx(1000.0),
            "unit": "nm",
        }
    ]
    assert plan["sql"] == (
        'SELECT CAST("i" AS VARCHAR) AS k, TRY_CAST("length_um" AS DOUBLE) AS v0, '
        'TRY_CAST("length_um" AS VARCHAR) AS c0 FROM read_parquet(?)'
    ), "every row of the table, keyed by its INDEX column"

    def ending(table_step: dict) -> dict:
        given = draft()
        given["path"]["steps"].append({"kinds": ["TABLE_DATASET"], **table_step})
        return given

    crossed = (await run(ctx, PLANNED, {"project": project, "draft": ending({})}))[
        "readoutTable"
    ]["rows"][0]
    assert [c["table"]["id"] for c in crossed["candidates"]] == [table], (
        "a table step crosses the mask's key"
    )
    other = (
        await run(
            ctx, PLANNED, {"project": project, "draft": ending({"app": "someone-else"})}
        )
    )["readoutTable"]["rows"][0]
    assert other["candidates"] == [] and other["plan"] is None
    assert other["warnings"] == ["The path finds no table under its data"]


LEAKS = (
    "query L($project: ID!) { blindingLeaks(project: $project) { kind name word why } }"
)


async def test_the_owner_sees_which_names_give_the_condition_away(
    authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    """A group's name in the name of data about a member is a leak; inside a word it is not."""
    owner = authenticated_context
    slice_, _, project = await slice_study(owner)
    trace, _ = await measured_data(owner, slice_)
    trace.name = "KO_slice-1 lesion"
    await trace.asave()
    await entity_models.Project.objects.filter(pk=project).aupdate(
        groups=[
            {
                "key": "ko",
                "label": "KO",
                "rule": {"has": [{"attribute": "g", "equals": "Kosmos"}]},
            }
        ]
    )
    leaks = (await run(owner, LEAKS, {"project": project}))["blindingLeaks"]
    assert leaks == [
        {
            "kind": "DATASET",
            "name": "KO_slice-1 lesion",
            "word": "ko",
            "why": "the name of group 'KO'",
        }
    ], "a word of the condition, matched whole: `kosmos` is in no name"
    assert "owner" in await refused(bot_context, LEAKS, {"project": project})


VALUES = """
query V($project: ID!, $path: ReadoutPathInput!) {
  readoutValues(project: $project, path: $path) { values { source key unit members low high } lookedAt }
}
"""


async def test_a_column_reads_the_scalar_its_path_ends_at(
    authenticated_context: HttpContext,
) -> None:
    """A column is a path down from the member's measured data: the picker offers what lies
    there, and the cell reads the scalar of the key picked."""
    ctx = authenticated_context
    slice_, _, project = await slice_study(ctx)
    image, _ = await measured_data(ctx, slice_)
    await scalar(ctx, 34, "µm", kind="DATASET", dataset=str(image.pk))
    down = {
        "feature": "lesion",
        "steps": [{"kinds": ["SCALAR_DATASET"], "direct": True}],
    }

    offered = (await run(ctx, VALUES, {"project": project, "path": down}))[
        "readoutValues"
    ]
    assert offered["lookedAt"] == 1
    assert offered["values"] == [
        {
            "source": "SCALAR",
            "key": LENGTH,
            "unit": "µm",
            "members": 1,
            "low": 34.0,
            "high": 34.0,
        }
    ]

    draft = {
        "measures": [
            {
                "key": "length",
                "source": "SCALAR",
                "sourceKey": LENGTH,
                "unit": "nm",
                "path": down,
            }
        ]
    }
    read = (await run(ctx, PLANNED, {"project": project, "draft": draft}))[
        "readoutTable"
    ]
    assert read["rows"][0]["cells"][0]["value"] == pytest.approx(34000.0)


RULED = """
query R($project: ID!, $draft: ReadoutDraftInput) {
  readoutTable(project: $project, draft: $draft) {
    rows {
      warnings
      cells { measure value warnings }
      candidates { id trail { id judged } }
    }
  }
}
"""
SAVE_RULES = """
mutation S($input: SetProjectReadoutInput!) {
  setProjectReadout(input: $input) { version computedOnly path { steps { origin key } } }
}
"""


async def test_computed_only_leaves_out_what_rests_on_a_judgement(
    authenticated_context: HttpContext,
) -> None:
    """A table made from the image AND a hand-corrected mask is reached without crossing the
    judgement, and one is only keyed by that mask: both are left out, and the row says so."""
    from tests.test_derived_datasets import _derive
    from tests.test_keyed_by import _create

    ctx = authenticated_context
    slice_, _, project = await slice_study(ctx)
    image, _ = await measured_data(ctx, slice_)
    whole = await seed.create_lens(ctx, image, slices=[])

    async def mask(name: str) -> str:
        made = await _derive(ctx, name, axes=seed.YX_AXES, shape=[4, 4], lens=whole)
        assert not made.errors, made.errors
        assert made.data is not None
        return made.data["createArrayDataset"]["id"]

    async def keyed_by(name: str, dataset: str) -> str:
        made = await _create(
            ctx,
            name,
            [
                {
                    "name": "i",
                    "dtype": "BIGINT",
                    "role": "COORDINATE",
                    "axisType": "INDEX",
                },
                {
                    "name": "length_um",
                    "dtype": "DOUBLE",
                    "role": "ATTRIBUTE",
                    "unit": "µm",
                },
            ],
            identified_by={"i": [{"kind": "DATASET", "dataset": dataset}]},
        )
        assert not made.errors, made.errors
        assert made.data is not None
        return made.data["createTableDataset"]["id"]

    automatic, corrected = await mask("automatic"), await mask("corrected")
    fixed = await core_models.ArrayDataset.objects.aget(pk=corrected)
    await core_models.Transformation.objects.filter(
        input=fixed.coordinate_system_id
    ).aupdate(origin="JUDGED")
    plain, by_hand = await keyed_by("a", automatic), await keyed_by("b", corrected)
    # Derived from the image and the corrected mask, both COMPUTED edges.
    for row, sources in ((plain, [image]), (by_hand, [image, fixed])):
        space = (
            await core_models.TableDataset.objects.aget(pk=row)
        ).coordinate_system_id
        for source in sources:
            await core_models.Transformation.objects.acreate(
                kind="UNMAPPABLE",
                input_id=space,
                output_id=source.coordinate_system_id,
                organization=ctx.request.organization,
            )
    for magnitude, source in ((1, str(image.pk)), (2, corrected)):
        await scalar(ctx, magnitude, "µm", kind="DATASET", dataset=source)

    def rules(**step: object) -> dict:
        return {
            "path": {
                "feature": "lesion",
                "steps": [{"kinds": ["TABLE_DATASET"], **step}],
            },
            "measures": [
                {
                    "key": "length",
                    "source": "SCALAR",
                    "sourceKey": LENGTH,
                    "aggregate": "COUNT",
                    "path": {
                        "feature": "lesion",
                        "steps": [{"kinds": ["SCALAR_DATASET"]}],
                    },
                }
            ],
        }

    async def read_with(draft: dict) -> dict:
        got = await run(ctx, RULED, {"project": project, "draft": draft})
        return got["readoutTable"]["rows"][0]

    both = await read_with(rules())
    assert {c["id"] for c in both["candidates"]} == {plain, by_hand}
    assert both["cells"][0]["value"] == 2

    only = await read_with({**rules(), "computedOnly": True})
    assert [c["id"] for c in only["candidates"]] == [plain]
    assert only["warnings"] == ["1 table left out: it rests on a judgement"]
    assert only["cells"][0]["value"] == 1
    assert only["cells"][0]["warnings"] == ["1 value left out: it rests on a judgement"]

    hand = rules()
    hand["path"]["steps"].insert(0, {"origin": "JUDGED"})
    down = await read_with(hand)
    assert [c["id"] for c in down["candidates"]] == [by_hand]
    assert {t["id"]: t["judged"] for t in down["candidates"][0]["trail"]}[corrected]

    async def save(**extra: object) -> dict:
        return (await run(ctx, SAVE_RULES, {"input": {"project": project, **extra}}))[
            "setProjectReadout"
        ]

    # A path saved before steps had an origin: saving it unchanged is no new version.
    first = await save(**rules())
    stored = await entity_models.ProjectReadout.objects.aget(project_id=project)
    assert "origin" not in stored.path["steps"][0]
    assert (await save(**rules()))["version"] == first["version"]
    switched = await save(**hand, computedOnly=True)
    assert switched["version"] == first["version"] + 1 and switched["computedOnly"]
    assert switched["path"]["steps"][0] == {"origin": "JUDGED", "key": None}
