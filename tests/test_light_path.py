"""A light path as sent, and what an image, a part and a setup read from it."""

import datetime

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext

from core import enums, models
from mikro_server.schema import schema
from tests import seed

AXES = [seed.axis("y", enums.AxisType.SPACE), seed.axis("x", enums.AxisType.SPACE)]

_ANCHOR = """
    mutation Anchor($dataset: ID!, $path: LightPathInput!) {
        createCoordinateAnchor(input: { dataset: $dataset, anchor: {
            axisAnchors: [], microscope: { lightPath: $path }
        }}) { microscope {
            instrument { ref parts { id app scope key kind } }
            lightPath {
                elements {
                    id kind nominal { magnification }
                    config { exposure position { x } }
                    active { id nominal { magnification } }
                    holds { config { temperature } }
                }
                stated { kind x }
            }
            imaging {
                magnification { value source }
                pixelAtSample { value source }
                contradicts
            }
            state {
                temperature stage { x }
                elements { element kind engaged exposure }
            }
            path {
                elements { id ... on ObjectiveElement { magnification } }
                edges { sourceElementId targetElementId }
            }
        } }
    }
"""

_UPDATE = """
    mutation Update($id: ID!) {
        updatePart(input: { id: $id, nominal: { magnification: 20 } }) { pinned }
    }
"""

_PARTS = """
    mutation Parts($setup: ID!, $part: ID!, $since: DateTime!) {
        setSetupParts(input: {
            setup: $setup, parts: [{ part: $part, since: $since }]
        }) { datasets { id } undatedDatasets { id } }
    }
"""


async def _run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


def _path(exposure: str = "100 ms", x: str = "5 mm") -> dict:
    """A Ti2 with a 10x in its turret, a 0.7x adapter and a 7.3 um camera."""
    return {
        "identifiers": [{"scope": "UNIT", "value": "Ti2-0042"}],
        "elements": [
            {
                "id": "stage",
                "kind": "STAGE",
                "config": {"position": {"x": x}},
                "holds": {
                    "id": "sample",
                    "kind": "SAMPLE",
                    "config": {"temperature": "37 degC"},
                },
            },
            {
                "id": "nosepiece",
                "kind": "CHANGER",
                "slot": "2",
                "active": {
                    "id": "objective",
                    "kind": "OBJECTIVE",
                    "identifiers": [{"scope": "PRODUCT", "value": "MRD00105"}],
                    "nominal": {"magnification": 10, "numericalAperture": 0.45},
                },
            },
            {"id": "adapter", "kind": "LENS", "nominal": {"magnification": 0.7}},
            {
                "id": "camera",
                "kind": "CCD",
                "nominal": {"pixelSize": "7.3 um"},
                "config": {"exposure": exposure, "binning": 1},
            },
        ],
        "edges": [
            {"source": "stage", "target": "nosepiece", "focused": True},
            {"source": "nosepiece", "target": "adapter"},
            {"source": "adapter", "target": "camera"},
        ],
        "stated": [{"kind": "PIXEL_SIZE", "detector": "camera", "x": "1.043 um"}],
    }


async def _taken(
    ctx: HttpContext, name: str, **path: str
) -> tuple[models.ArrayDataset, dict]:
    dataset = await seed.create_array_dataset(ctx, name, axes=AXES, shapes=[[4, 4]])
    data = await _run(ctx, _ANCHOR, {"dataset": str(dataset.pk), "path": _path(**path)})
    return dataset, data["createCoordinateAnchor"]["microscope"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_light_path_reads_back_whole(
    db: None, authenticated_context: HttpContext
) -> None:
    """One path for two settings; nominal values on the part, a person's kept; old fields filled."""
    ctx = authenticated_context
    _, first = await _taken(ctx, "first")
    elements = {e["id"]: e for e in first["lightPath"]["elements"]}
    assert elements["nosepiece"]["active"]["nominal"] == {"magnification": 10}
    assert elements["stage"]["config"]["position"]["x"]
    assert elements["stage"]["holds"]["config"]["temperature"]
    (imaged,) = first["imaging"]
    assert {a["source"] for a in imaged["magnification"]} == {"PATH", "STATED"}
    assert [round(a["value"], 2) for a in imaged["magnification"]] == [7.0, 7.0]
    assert not imaged["contradicts"]

    state = {e["element"]: e for e in first["state"]["elements"]}
    assert state["camera"]["exposure"] and first["state"]["stage"]["x"]
    assert first["state"]["temperature"]
    assert {"id": "objective", "magnification": 10} in first["path"]["elements"]
    assert {
        "sourceElementId": "sample",
        "targetElementId": "objective",
    } in first["path"]["edges"]

    parts = {p["key"]: p for p in first["instrument"]["parts"]}
    assert parts["Ti2-0042"]["kind"] == "BODY"
    objective = parts["MRD00105"]
    stored = await models.Instrument.objects.aget(ref=first["instrument"]["ref"])
    assert "nominal" not in str(stored.graph["light_path"]["elements"][1])

    updated = await _run(ctx, _UPDATE, {"id": objective["id"]})
    assert updated["updatePart"]["pinned"] == ["nominal.magnification"]
    _, second = await _taken(ctx, "second", exposure="5 ms", x="7 mm")
    assert second["instrument"]["ref"] == first["instrument"]["ref"]
    elements = {e["id"]: e for e in second["lightPath"]["elements"]}
    assert elements["nosepiece"]["active"]["nominal"] == {"magnification": 20}
    assert second["imaging"][0]["contradicts"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_setup_has_a_part_for_a_time(
    db: None, authenticated_context: HttpContext
) -> None:
    """Taken with the part after it came: the setup's. Before: not. No date: listed apart."""
    ctx = authenticated_context
    since = datetime.datetime(2026, 6, 1, tzinfo=datetime.UTC)
    ids = {}
    for name, days in (("before", -1), ("after", 1), ("undated", None)):
        dataset, state = await _taken(ctx, name)
        ids[name] = str(dataset.pk)
        if days is not None:
            taken = since + datetime.timedelta(days=days)
            rows = models.ArrayDataset.objects.filter(pk=dataset.pk)
            await rows.aupdate(acquisition_start=taken)
    body = next(p for p in state["instrument"]["parts"] if p["kind"] == "BODY")
    setup = await sync_to_async(models.Setup.objects.create)(
        organization=dataset.organization, name="Ti2", creator=dataset.creator
    )
    data = await _run(
        ctx,
        _PARTS,
        {"setup": str(setup.pk), "part": body["id"], "since": since.isoformat()},
    )
    assert data["setSetupParts"] == {
        "datasets": [{"id": ids["after"]}],
        "undatedDatasets": [{"id": ids["undated"]}],
    }
