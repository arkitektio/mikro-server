"""What a dataset was recorded with, and how its parts were set over the axes."""

import json
from datetime import datetime
from unittest.mock import patch

import pytest
from arkitekt_datalayer.models import ZarrStore
from asgiref.sync import sync_to_async
from django.db.models import RestrictedError
from kante.context import HttpContext

from core import enums, models
from core.logic import instrument as instrument_logic
from core.logic import lens_names, vouch
from factkit.facts import Settled
from factkit.route import path_at
from factkit.values import LinearValue, PiecesValue
from mikro_server.schema import schema
from optikit.path import LightPathModel
from tests import seed

AXES = [
    seed.axis("c", enums.AxisType.CHANNEL),
    seed.axis("z", enums.AxisType.SPACE),
    seed.axis("y", enums.AxisType.SPACE),
    seed.axis("x", enums.AxisType.SPACE),
]

_STATE = """
    mutation State($dataset: ID!, $with: RecordedWithInput, $facts: [FactInput!]!) {
        stateFacts(input: { dataset: $dataset, recordedWith: $with, facts: $facts }) { id }
    }
"""

_READ = """
    query Read($dataset: ID!, $at: [CoordinateInput!]!) {
        arrayDataset(id: $dataset) {
            recording {
                kind
                parts { key }
                lightPath { elements { id slots { name holds { id } } } }
                lightPathAt(at: $at) {
                    elements { id slot empty active { id } config { power exposure wavelength } }
                    edges { source target }
                }
                imagingAt(at: $at) { magnification { value } }
            }
            facts { kind part settings { name dependsOn value {
                __typename
                ... on ConstantValue { knownBy }
                ... on PiecesValue { pieces { where { axis start stop } value {
                    ... on LinearValue { axis start stop }
                } } }
            } } }
            factsAt(at: $at) { kind part settings {
                name quantity number text flag needs knownBy lookup { dataset axes indices }
            } }
        }
    }
"""


def constant(**value: object) -> dict:
    return {"kind": "CONSTANT", **value}


def along_c(*texts: str) -> dict:
    return {"kind": "LIST", "axes": ["c"], "texts": list(texts)}


def edge(source: str, target: str, *roles: str) -> dict:
    return {"source": source, "target": target, "roles": list(roles)}


OUT, BACK = "EXCITATION", "EMISSION"

#: A widefield: two lasers, a filter wheel, two cameras.
WIDEFIELD = {
    "kind": "LIGHT_PATH",
    "lightPath": {
        "elements": [
            {"kind": "LASER", "id": "violet"},
            {
                "kind": "LASER",
                "id": "blue",
                "identifiers": [{"scope": "UNIT", "value": "laser-7"}],
            },
            {"kind": "OBJECTIVE", "id": "objective", "nominal": {"magnification": 60}},
            {
                "kind": "STAGE",
                "id": "stage",
                "holds": {"kind": "SAMPLE", "id": "sample"},
            },
            {
                "kind": "CHANGER",
                "id": "wheel",
                "slots": [
                    {"name": "DAPI", "holds": {"kind": "FILTER", "id": "dapi"}},
                    {"name": "GFP", "holds": {"kind": "FILTER", "id": "gfp"}},
                    {"name": "open"},
                ],
            },
            {"kind": "CCD", "id": "left", "nominal": {"pixelSize": "6.5 um"}},
            {"kind": "CCD", "id": "right"},
        ],
        "edges": [
            edge("violet", "objective", OUT),
            edge("blue", "objective", OUT),
            edge("objective", "stage", OUT),
            edge("stage", "objective", BACK),
            edge("objective", "wheel", BACK),
            edge("wheel", "left", BACK),
            edge("wheel", "right", BACK),
        ],
    },
}

#: The blue laser is off for DAPI and gets stronger with depth for GFP.
RAMP = {
    "kind": "PIECES",
    "pieces": [
        {
            "where": [{"axis": "c", "start": 0, "stop": 1}],
            "value": constant(quantity="0 mW"),
        },
        {
            "where": [{"axis": "c", "start": 1, "stop": 2}],
            "value": {"kind": "LINEAR", "axis": "z", "start": "5 mW", "stop": "40 mW"},
        },
    ],
}
FACTS = [
    {"kind": "LASER", "part": "blue", "power": RAMP},
    {
        "kind": "LASER",
        "part": "violet",
        "on": {"kind": "LIST", "axes": ["c"], "flags": [True, False]},
    },
    {"kind": "CHANGER", "part": "wheel", "slot": along_c("DAPI", "GFP")},
    {
        "kind": "CCD",
        "part": "left",
        "exposure": {"kind": "LIST", "axes": ["c"], "numbers": [10, 50], "unit": "ms"},
    },
    {"kind": "RECORDED_BY", "value": constant(text="left")},
]


async def _run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, variable_values=variables, context_value=ctx)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def _refusal(ctx: HttpContext, dataset: str, facts: list, **more: object) -> str:
    variables = {"dataset": dataset, "facts": facts, **more}
    result = await schema.execute(_STATE, variable_values=variables, context_value=ctx)
    assert result.errors
    return result.errors[0].message


async def _stack(ctx: HttpContext, name: str = "stack") -> str:
    dataset = await seed.create_array_dataset(
        ctx, name, axes=AXES, shapes=[[2, 5, 8, 8]]
    )
    return str(dataset.pk)


async def _read(ctx: HttpContext, dataset: str, **at: int) -> dict:
    pins = [{"name": axis, "value": index} for axis, index in at.items()]
    return (await _run(ctx, _READ, {"dataset": dataset, "at": pins}))["arrayDataset"]


def _settings(read: dict, part: str | None) -> dict:
    (fact,) = [fact for fact in read["factsAt"] if fact["part"] == part]
    return {setting["name"]: setting for setting in fact["settings"]}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_one_recording_answers_for_every_position(
    db: None, authenticated_context: HttpContext
) -> None:
    """Two colours through depth: said once, read at any channel and slice."""
    ctx = authenticated_context
    stack = await _stack(ctx)
    await _run(ctx, _STATE, {"dataset": stack, "with": WIDEFIELD, "facts": FACTS})

    deep = await _read(ctx, stack, c=1, z=2)
    recording = deep["recording"]
    assert [part["key"] for part in recording["parts"]] == ["laser-7"]
    wheel = next(e for e in recording["lightPath"]["elements"] if e["id"] == "wheel")
    assert [slot["name"] for slot in wheel["slots"]] == ["DAPI", "GFP", "open"]

    met = {e["id"]: e for e in recording["lightPathAt"]["elements"]}
    assert set(met) == {"blue", "objective", "stage", "wheel", "left"}
    assert met["blue"]["config"]["power"] == "22.5 mW"
    assert met["wheel"]["slot"] == "GFP"
    assert met["wheel"]["active"] == {"id": "gfp"}
    assert met["left"]["config"]["exposure"] == "50 ms"
    assert recording["imagingAt"][0]["magnification"][0]["value"] == 60

    first = (await _read(ctx, stack, c=0, z=2))["recording"]["lightPathAt"]
    assert {e["id"] for e in first["elements"]} == set(met) - {"blue"} | {"violet"}

    ramp = next(f for f in deep["facts"] if f["part"] == "blue")["settings"][0]
    assert ramp["dependsOn"] == ["c", "z"]
    assert ramp["value"]["__typename"] == "PiecesValue"
    assert await sync_to_async(models.Fact.objects.count)() == len(FACTS)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_position_left_open_names_what_it_needs(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    await _run(ctx, _STATE, {"dataset": stack, "with": WIDEFIELD, "facts": FACTS})
    read = await _read(ctx, stack, c=1)
    assert _settings(read, "blue")["power"]["needs"] == ["z"]
    assert _settings(read, "wheel")["slot"]["text"] == "GFP"
    assert _settings(read, None)["value"]["text"] == "left"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_detector_per_channel_and_a_tuned_laser(
    db: None, authenticated_context: HttpContext
) -> None:
    """A confocal's two detectors, and a scan of the excitation: one light path for both."""
    ctx = authenticated_context
    stack = await _stack(ctx)
    path = {
        "elements": [
            {"kind": "LASER", "id": "white"},
            {"kind": "SAMPLE", "id": "sample"},
            {"kind": "DETECTOR", "id": "one"},
            {"kind": "DETECTOR", "id": "two"},
        ],
        "edges": [
            edge("white", "sample", OUT),
            edge("sample", "one", BACK),
            edge("sample", "two", BACK),
        ],
    }
    tuned = {"kind": "LINEAR", "axis": "z", "start": "470 nm", "step": "10 nm"}
    await _run(
        ctx,
        _STATE,
        {
            "dataset": stack,
            "with": {"kind": "LIGHT_PATH", "lightPath": path},
            "facts": [
                {"kind": "LASER", "part": "white", "wavelength": tuned},
                {"kind": "RECORDED_BY", "value": along_c("one", "two")},
            ],
        },
    )
    met = (await _read(ctx, stack, c=1, z=3))["recording"]["lightPathAt"]["elements"]
    assert [e["id"] for e in met] == ["white", "sample", "two"]
    assert met[0]["config"]["wavelength"] == "500 nm"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_what_cannot_be_so_is_refused(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    assert "recorded with" in await _refusal(ctx, stack, [FACTS[0]])

    configured = json.loads(json.dumps(WIDEFIELD))
    configured["lightPath"]["elements"][0]["config"] = {"power": "1 mW"}
    said = await _refusal(ctx, stack, [], **{"with": configured})
    assert "`facts`" in said
    assert not await sync_to_async(models.Recording.objects.exists)()

    await _run(ctx, _STATE, {"dataset": stack, "with": WIDEFIELD, "facts": FACTS})
    power = {"kind": "LASER", "part": "blue"}
    for fact, words in (
        ({**power, "part": "red", "power": constant(quantity="1 mW")}, "'red'"),
        ({**power, "kind": "LAMP", "power": constant(quantity="1 mW")}, "is a LASER"),
        ({**power, "power": constant(quantity="1 ms")}, "unit like watt"),
        ({**power, "gain": constant(number=1)}, "gain"),
        ({**power, "power": {**RAMP["pieces"][1]["value"], "axis": "t"}}, "axis 't'"),
        ({**FACTS[2], "slot": constant(text="Cy5")}, "'Cy5'"),
        ({**FACTS[4], "value": constant(text="blue")}, "'blue'"),
    ):
        assert words in await _refusal(ctx, stack, [fact]), fact
    assert "already said" in await _refusal(ctx, stack, [], **{"with": WIDEFIELD})


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_setting_said_again_replaces_only_itself(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    await _run(ctx, _STATE, {"dataset": stack, "with": WIDEFIELD, "facts": FACTS})
    gain = {"kind": "CCD", "part": "left", "gain": constant(number=2)}
    await _run(ctx, _STATE, {"dataset": stack, "facts": [gain]})
    camera = _settings(await _read(ctx, stack, c=0), "left")
    assert camera["gain"]["number"] == 2
    assert camera["exposure"]["quantity"] == "10 millisecond"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_lookup_follows_its_dataset_and_keeps_it(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    measured = await seed.create_array_dataset(
        ctx, "powers", axes=AXES[:2], shapes=[[2, 5]]
    )
    other = await seed.create_array_dataset(
        ctx, "short", axes=AXES[:2], shapes=[[2, 4]]
    )

    def reads(dataset: models.ArrayDataset) -> list:
        value = {"kind": "LOOKUP", "dataset": str(dataset.pk), "unit": "mW"}
        value |= {"low": 1, "high": 9}
        return [{"kind": "LASER", "part": "blue", "power": value}]

    refused = await _refusal(ctx, stack, reads(other), **{"with": WIDEFIELD})
    assert "4 positions along 'z'" in refused
    await _run(
        ctx, _STATE, {"dataset": stack, "with": WIDEFIELD, "facts": reads(measured)}
    )
    power = _settings(await _read(ctx, stack, c=1, z=4), "blue")["power"]
    assert power["lookup"] == {
        "dataset": str(measured.pk),
        "axes": ["c", "z"],
        "indices": [1, 4],
    }
    with pytest.raises(RestrictedError):
        await sync_to_async(measured.delete)()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_recording_is_found_by_its_parts_and_not_signed_yet(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = int(await _stack(ctx))
    await _run(ctx, _STATE, {"dataset": str(stack), "with": WIDEFIELD, "facts": FACTS})

    def found() -> tuple[list[int], set[int], int]:
        laser = models.Part.objects.get(key="laser-7")
        setup = models.Setup.objects.create(
            name="Room 2", organization_id=laser.organization_id
        )
        models.SetupPart.objects.create(setup=setup, part=laser)
        by_part = instrument_logic.part_dataset_ids(laser)
        by_setup = models.ArrayDataset.objects.filter(
            instrument_logic.setup_datasets(setup)
        )
        assert [d.pk for d in by_setup] == [stack]
        setups = instrument_logic.setups_of_datasets([stack], laser.organization_id)
        return [row["id"] for row in by_part], setups, setup.pk

    by_part, setups, setup = await sync_to_async(found)()
    assert by_part == [stack]
    assert setups == {setup}

    def problems() -> list[str]:
        organization = models.ArrayDataset.objects.get(pk=stack).organization
        built = vouch.manifest([("dataset", stack)], organization=organization)
        assert not built.exportable
        return [said for node in built.nodes for said in node.problems]

    assert any("recorded with" in said for said in await sync_to_async(problems)())


_CREATE = """
    mutation Create($input: CreateArrayDatasetInput!) {
        createArrayDataset(input: $input) { id }
    }
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_upload_says_it_all_or_makes_nothing(
    db: None, authenticated_context: HttpContext
) -> None:
    """One call makes the dataset, its recording and its facts; a wrong fact makes none of them."""
    ctx = authenticated_context
    store = await ZarrStore.objects.acreate(
        organization=ctx.request.organization,
        key="stack",
        bucket="zarr",
        shape=[2, 5, 8, 8],
        chunks=[1, 1, 8, 8],
        version="3",
        dtype="uint16",
        populated=True,
    )
    given = {
        "name": "Uploaded",
        "data": str(store.pk),
        "axes": [{"name": a.name, "type": a.type.value} for a in AXES],
        "facts": FACTS,
    }

    async def refused(sent: dict) -> str:
        result = await schema.execute(
            _CREATE, variable_values={"input": sent}, context_value=ctx
        )
        assert result.errors
        return result.errors[0].message

    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        assert "state both" in await refused(given)
        given["recordedWith"] = WIDEFIELD
        short = {**FACTS[2], "slot": along_c("DAPI")}
        assert "2 along c" in await refused({**given, "facts": [short]})
        assert not await models.ArrayDataset.objects.filter(name="Uploaded").aexists()
        made = await _run(ctx, _CREATE, {"input": given})

    uploaded = made["createArrayDataset"]["id"]
    read = await _read(ctx, uploaded, c=1, z=4)
    assert _settings(read, "blue")["power"]["quantity"] == "40 milliwatt"

    await models.ArrayDataset.objects.filter(pk=uploaded).aupdate(key="mask")
    assert "computed from" in await _refusal(ctx, uploaded, [FACTS[0]])


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_anchor_takes_no_slots(
    db: None, authenticated_context: HttpContext
) -> None:
    """The per-anchor form says what one image had in the beam, not what there was."""
    ctx = authenticated_context
    result = await schema.execute(
        """mutation Anchor($dataset: ID!, $path: LightPathInput!) {
            createCoordinateAnchor(input: { dataset: $dataset, anchor: {
                axisAnchors: [], microscope: { lightPath: $path }
            }}) { id }
        }""",
        variable_values={"dataset": await _stack(ctx), "path": WIDEFIELD["lightPath"]},
        context_value=ctx,
    )
    assert result.errors and "`recordedWith`" in result.errors[0].message


_DERIVE = """
    mutation Derive($input: CreateDerivedArrayDatasetInput!) {
        createDerivedArrayDataset(input: $input) { id }
    }
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_computed_data_arrives_with_its_own_label(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    source = await _stack(ctx)
    whole = await seed.whole_lens_id(models.ArrayDataset, source)
    store = await ZarrStore.objects.acreate(
        organization=ctx.request.organization,
        key="ratio",
        bucket="zarr",
        shape=[2, 8, 8],
        chunks=[1, 8, 8],
        version="3",
        dtype="float32",
        populated=True,
    )
    given = {
        "key": "ratio",
        "data": str(store.pk),
        "axes": [{"name": a.name, "type": a.type.value} for a in (AXES[0], *AXES[2:])],
        "derivedFrom": [{"kind": "LENS", "lens": whole}],
        "facts": [{"kind": "LABEL", "value": along_c("ratio", "mask")}],
    }
    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        made = await _run(ctx, _DERIVE, {"input": given})
    pk = int(made["createDerivedArrayDataset"]["id"])
    assert await sync_to_async(_lens)(pk, c=1) == "mask"


_NAMES = """
    query Names($dataset: ID!, $at: [CoordinateInput!]!) {
        arrayDataset(id: $dataset) {
            acquisitionStart
            acquisitionEnd
            acquiredAt(at: $at) { start end needs }
            facts { kind part settings { name dependsOn } }
        }
    }
"""


async def _times(ctx: HttpContext, dataset: str, **at: int) -> dict:
    pins = [{"name": axis, "value": index} for axis, index in at.items()]
    return (await _run(ctx, _NAMES, {"dataset": dataset, "at": pins}))["arrayDataset"]


def _lens(dataset: int, **held: int) -> str | None:
    """The name of the lens holding these positions, made when there is none."""
    slices = [
        {"axis": axis, "start": index, "stop": index + 1}
        for axis, index in held.items()
    ]
    row = models.ArrayLens(dataset_id=dataset, slices=slices)
    return lens_names.resolve_name(row)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_label_names_the_lenses_at_its_positions(
    db: None, authenticated_context: HttpContext
) -> None:
    """One fact names every channel; a person's name for one still wins, and so does a finer one."""
    ctx = authenticated_context
    stack = await _stack(ctx)
    pk = int(stack)
    label = {"kind": "LABEL", "value": along_c("DAPI", "GFP")}
    await _run(ctx, _STATE, {"dataset": stack, "facts": [label]})

    def names() -> None:
        dataset = models.ArrayDataset.objects.get(pk=pk)
        assert lens_names.position_names(dataset, "c") == {0: "DAPI", 1: "GFP"}
        assert _lens(pk, c=1) == "GFP"
        assert _lens(pk, c=1, z=3) == "GFP"
        assert _lens(pk, z=3) is None
        anchor = models.CoordinateAnchor.objects.create(
            dataset=dataset, coordinates={"c": 1}
        )
        models.ChannelLabel.objects.create(anchor=anchor, label="488")
        assert _lens(pk, c=1) == "GFP"
        models.PositionLabel.objects.create(anchor=anchor, label="Tubulin")
        assert _lens(pk, c=1) == "Tubulin"
        assert lens_names.position_names(dataset, "c") == {0: "DAPI", 1: "Tubulin"}

    await sync_to_async(names)()

    def piece(value: str, **where: int) -> dict:
        kept = [{"axis": a, "start": i, "stop": i + 1} for a, i in where.items()]
        return {"where": kept, "value": constant(text=value)}

    parts = [piece("DAPI", c=0), piece("bleached", c=1, z=4)]
    label = {"kind": "LABEL", "value": {"kind": "PIECES", "pieces": parts}}
    await _run(ctx, _STATE, {"dataset": stack, "facts": [label]})

    def finer() -> None:
        assert _lens(pk, c=0, z=2) == "DAPI"
        assert _lens(pk, c=1, z=4) == "bleached"
        assert _lens(pk, c=1, z=2) == "Tubulin"

    await sync_to_async(finer)()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_label_said_again_renames_the_lenses_there_are(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(
        ctx, "stack", axes=AXES, shapes=[[2, 5, 8, 8]]
    )
    stack = str(dataset.pk)
    slices = [{"axis": "c", "start": 0, "stop": 1}]
    lens = await seed.create_lens(ctx, dataset, slices)
    for names in (("DAPI", "GFP"), ("Hoechst", "GFP")):
        label = {"kind": "LABEL", "value": along_c(*names)}
        await _run(ctx, _STATE, {"dataset": stack, "facts": [label]})
        await lens.arefresh_from_db()
        assert lens.name == names[0]
    assert await models.Fact.objects.acount() == 1


_SECONDS = {"start": "0 s", "step": "1 s"}

#: 100 ms per slice, the second channel 2 s after the first, 50 ms each.
ACQUIRED = {
    "kind": "ACQUIRED",
    "start": "2026-03-01T10:00:00+01:00",
    "delay": {
        "kind": "SUM",
        "values": [
            {"kind": "LINEAR", "axis": "z", "start": "0 ms", "step": "100 ms"},
            {"kind": "LIST", "axes": ["c"], "numbers": [0, 2], "unit": "s"},
        ],
    },
    "lasting": constant(quantity="50 ms"),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_delays_add_up_to_when_a_position_was_acquired(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    assert (await _times(ctx, stack, c=0))["acquiredAt"] is None
    await _run(ctx, _STATE, {"dataset": stack, "facts": [ACQUIRED]})

    def at(moment: str) -> datetime:
        return datetime.fromisoformat(moment)

    read = await _times(ctx, stack, c=1, z=3)
    assert at(read["acquiredAt"]["start"]) == at("2026-03-01T09:00:02.300+00:00")
    assert at(read["acquiredAt"]["end"]) == at("2026-03-01T09:00:02.350+00:00")
    assert at(read["acquisitionStart"]) == at("2026-03-01T09:00:00+00:00")
    assert at(read["acquisitionEnd"]) == at("2026-03-01T09:00:02.450+00:00")
    assert (await _times(ctx, stack, z=3))["acquiredAt"] == {
        "start": None,
        "end": None,
        "needs": ["c"],
    }

    later = {"kind": "ACQUIRED", "start": "2026-03-02T10:00:00+00:00"}
    await _run(ctx, _STATE, {"dataset": stack, "facts": [later]})
    read = await _times(ctx, stack)
    assert read["acquiredAt"]["end"] is None
    assert read["acquisitionStart"] == read["acquisitionEnd"]
    assert [s["name"] for s in read["facts"][0]["settings"]] == ["start"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_names_and_times_that_cannot_be_so_are_refused(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    slices, channels = ACQUIRED["delay"]["values"]
    held = {"kind": "LOOKUP", "dataset": stack, "unit": "s", "low": 0, "high": 1}

    def adding(*values: dict) -> dict:
        return {**ACQUIRED, "delay": {"kind": "SUM", "values": list(values)}}

    for fact, words in (
        ({"kind": "LABEL", "value": along_c("DAPI")}, "2 along c"),
        ({"kind": "LABEL", "value": constant(number=3)}, "takes a text"),
        ({**ACQUIRED, "start": "2026-03-01T10:00:00"}, "no time zone"),
        ({**ACQUIRED, "delay": constant(quantity="3 mW")}, "unit like"),
        (adding(slices, slices), "axis 'z'"),
        (adding(slices), "at least 2"),
        (adding(slices, constant(quantity="3 mW")), "same kind of unit"),
        (adding(slices, constant(text="soon")), "are numbers"),
        (adding(slices, held), "LOOKUP"),
        (adding(slices, adding(slices, channels)["delay"]), "SUM"),
        (
            {"kind": "LABEL", "value": adding(slices, channels)["delay"]},
            "a SUM adds numbers",
        ),
        ({**ACQUIRED, "lasting": constant(quantity="-1 s")}, "less than nothing"),
    ):
        assert words in await _refusal(ctx, stack, [fact]), fact
    label = {"kind": "LABEL", "value": along_c("a", "b")}
    assert "Two facts are about LABEL" in await _refusal(ctx, stack, [label, label])

    # Computed data names its own channels; its source says when it was acquired.
    await models.ArrayDataset.objects.filter(pk=stack).aupdate(key="ratio")
    await _run(ctx, _STATE, {"dataset": stack, "facts": [label]})
    assert "computed from" in await _refusal(ctx, stack, [ACQUIRED])


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_any_number_may_be_a_sum(
    db: None, authenticated_context: HttpContext
) -> None:
    """A tile and a slice make a stage position; a rise is added in its own unit's steps."""
    ctx = authenticated_context
    stack = await _stack(ctx)

    def added(*values: dict) -> dict:
        return {"kind": "SUM", "values": list(values)}

    tiles = {"kind": "LIST", "axes": ["c"], "numbers": [1, 2], "unit": "mm"}
    slices = {"kind": "LINEAR", "axis": "z", "start": "0 um", "step": "2 um"}
    warmer = {"kind": "LIST", "axes": ["c"], "numbers": [0, 2], "unit": "degC"}
    # A pause before the last slice, and the second channel after it all.
    paused = {
        "kind": "PIECES",
        "pieces": [
            {"where": [{"axis": "z", "stop": 4}], "value": slices | _SECONDS},
            {"where": [{"axis": "z", "start": 4}], "value": constant(quantity="1 min")},
        ],
    }
    channels = {"kind": "LIST", "axes": ["c"], "numbers": [0, 90], "unit": "s"}
    path = {
        "elements": [
            {"kind": "SAMPLE", "id": "cells"},
            {"kind": "STAGE", "id": "stage"},
        ],
        "edges": [],
    }
    stage = {"kind": "STAGE", "part": "stage", "z": added(tiles, slices)}
    cells = {"kind": "SAMPLE", "part": "cells"}
    await _run(
        ctx,
        _STATE,
        {
            "dataset": stack,
            "with": {"kind": "LIGHT_PATH", "lightPath": path},
            "facts": [
                stage,
                {**cells, "temperature": added(constant(quantity="35 degC"), warmer)},
                {**ACQUIRED, "delay": added(paused, channels)},
            ],
        },
    )
    read = await _read(ctx, stack, c=1, z=3)
    assert _settings(read, "stage")["z"]["quantity"] == "2.006 millimeter"
    assert _settings(read, "cells")["temperature"]["quantity"] == "37 degree_Celsius"
    assert _settings(await _read(ctx, stack, c=1), "stage")["z"]["needs"] == ["z"]
    held = await models.Fact.objects.aget(part="cells")
    assert held.bounds["temperature"] == pytest.approx([308.15e9, 310.15e9])
    moment = (await _times(ctx, stack, c=1, z=4))["acquiredAt"]["start"]
    assert moment.startswith("2026-03-01T10:02:30")

    # The limits are the total's.
    share = {"kind": "SAMPLE", "part": "cells", "humidity": None}
    half = constant(number=0.5)
    share["humidity"] = added(half, {**tiles, "numbers": [0.1, 0.6], "unit": None})
    assert "at most 1" in await _refusal(ctx, stack, [share])


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_value_says_how_it_is_known(
    db: None, authenticated_context: HttpContext
) -> None:
    """A part speaks for itself, and the whole for the parts that do not."""
    ctx = authenticated_context
    stack = await _stack(ctx)

    def of(value: dict, how: str) -> dict:
        return {**value, "knownBy": how}

    where = [[{"axis": "c", "start": i, "stop": i + 1}] for i in range(2)]
    one, two = constant(quantity="1 mW"), constant(quantity="2 mW")
    pieces = [
        {"where": where[0], "value": of(one, "MEASURED")},
        {"where": where[1], "value": two},
    ]
    slices = {"kind": "LINEAR", "axis": "z", "start": "0 ms", "step": "1 ms"}

    def exposure(first: str, second: str) -> dict:
        added = [of(slices, first), of(constant(quantity="5 ms"), second)]
        return {"exposure": {"kind": "SUM", "values": added}}

    camera = {"kind": "CCD", "part": "left"}
    facts = [
        {
            "kind": "LASER",
            "part": "blue",
            "power": of({"kind": "PIECES", "pieces": pieces}, "SET"),
            "wavelength": of(constant(quantity="488 nm"), "ASSUMED"),
        },
        {**camera, **exposure("SET", "SET"), "gain": constant(number=1)},
    ]
    await _run(ctx, _STATE, {"dataset": stack, "with": WIDEFIELD, "facts": facts})

    first = await _read(ctx, stack, c=0, z=1)
    assert _settings(first, "blue")["power"]["knownBy"] == "MEASURED"
    assert _settings(first, "blue")["wavelength"]["knownBy"] == "ASSUMED"
    assert _settings(first, "left")["exposure"]["knownBy"] == "SET"
    assert _settings(first, "left")["gain"]["knownBy"] is None
    stored = next(f for f in first["facts"] if f["part"] == "blue")["settings"]
    assert {"__typename": "ConstantValue", "knownBy": "ASSUMED"} in [
        setting["value"] for setting in stored
    ]
    second = _settings(await _read(ctx, stack, c=1, z=1), "blue")["power"]
    assert second["knownBy"] == "SET"
    left_open = _settings(await _read(ctx, stack), "blue")["power"]
    assert (left_open["needs"], left_open["knownBy"]) == (["c"], None)

    # Said again, a value brings its own answer to how it is known.
    again = {**camera, **exposure("SET", "MEASURED")}
    await _run(ctx, _STATE, {"dataset": stack, "facts": [again]})
    mixed = _settings(await _read(ctx, stack, c=0, z=1), "left")["exposure"]
    assert (mixed["quantity"], mixed["knownBy"]) == ("6 millisecond", None)


def test_what_a_kind_needs_is_published_as_needed() -> None:
    """A generated client must not think the pieces or the parts of a sum optional."""
    sdl = schema.as_str()
    for member, field in (
        ("PiecesValueInput", "pieces: [PieceInput!]!"),
        ("SumValueInput", "values: [FactValueInput!]!"),
        ("ListValueInput", "axes: [String!]!"),
    ):
        body = sdl.split(f"input {member} ")[1].split("\n}")[0]
        assert field in body, member


def test_pieces_in_a_piece_count_from_its_start() -> None:
    """As every other value in a piece does."""
    inner = [
        {"where": [{"axis": "z", "start": 0, "stop": 2}], "value": constant(number=1)},
        {"where": [{"axis": "z", "start": 2, "stop": 4}], "value": constant(number=2)},
    ]
    added = [{"kind": "PIECES", "pieces": inner}, constant(number=10)]
    piece = {
        "where": [{"axis": "z", "start": 2, "stop": 6}],
        "value": {"kind": "SUM", "values": added},
    }
    value = PiecesValue.model_validate({"kind": "PIECES", "pieces": [piece]})
    answers = [value.at({"z": z}, {"z": (0, 8)}).scalar for z in range(8)]
    assert [a and a.number for a in answers] == [None, None, 11, 11, 12, 12, None, None]


@pytest.mark.parametrize(
    ("start", "step"), [("300 kelvin", "2 degC"), ("20 degC", "2 kelvin")]
)
def test_a_step_between_temperature_scales_is_refused(start: str, step: str) -> None:
    """2 degC more is not 275 K more."""
    with pytest.raises(ValueError, match="ambiguous"):
        LinearValue.model_validate({"axis": "z", "start": start, "step": step})


def test_a_way_with_pieces_taken_out() -> None:
    """Nothing left is no path, and light never goes straight back where it came from."""
    alone = LightPathModel.model_validate({"elements": [{"id": "l", "kind": "LASER"}]})
    assert path_at(alone, {"l": Settled(on=False)}, None) is None

    there_and_back = [
        edge(source, target)
        for one, other in (("stage", "lens"), ("lens", "cube"))
        for source, target in ((one, other), (other, one))
    ]
    scope = LightPathModel.model_validate(
        {
            "elements": [
                {"id": "stage", "kind": "STAGE"},
                {"id": "lens", "kind": "OBJECTIVE"},
                {"id": "cube", "kind": "FILTER"},
            ],
            "edges": there_and_back,
        }
    )
    out = Settled(in_beam=False)
    left = path_at(scope, {"cube": out, "lens": out}, None)
    assert left is not None
    assert [element.id for element in left.elements] == ["stage"]
    assert left.edges == []
