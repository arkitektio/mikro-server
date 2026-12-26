"""A light path as sent, and what an image, a part and a setup read from it."""

import datetime
import json

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext

from core import enums, models
from mikro_server.schema import schema
from optikit.imaging import imaging
from optikit.path import LightPathModel, path_ref
from tests import seed
from tests.test_recording import _STATE, WIDEFIELD

AXES = [seed.axis("y", enums.AxisType.SPACE), seed.axis("x", enums.AxisType.SPACE)]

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
            {
                "source": "stage",
                "target": "nosepiece",
                "focused": True,
                "roles": ["EMISSION"],
            },
            {"source": "nosepiece", "target": "adapter"},
            {"source": "adapter", "target": "camera"},
        ],
        "stated": [{"kind": "PIXEL_SIZE", "detector": "camera", "x": "1.043 um"}],
    }


def test_depletion_is_no_diffraction_limit() -> None:
    """With a depletion beam, the diffraction-limited resolution is marked as incomplete."""
    sent = _path()
    del sent["stated"]
    sent["elements"][2] = {
        "id": "adapter",
        "kind": "FILTER",
        "nominal": {"bands": [{"min": "650 nm", "max": "700 nm"}]},
    }
    sent = json.loads(
        json.dumps(sent).replace("numericalAperture", "numerical_aperture")
    )
    sent["elements"][3]["nominal"] = {"pixel_size": "7.3 um"}
    plain = LightPathModel.model_validate(sent)
    sent["elements"].append({"id": "sted", "kind": "LASER"})
    shared = {"source": "sted", "target": "stage"}
    sent["edges"].append({**shared, "roles": ["DEPLETION", "EXCITATION"]})
    sted = LightPathModel.model_validate(sent)
    assert not imaging(plain)[0].resolution[0].missing
    assert imaging(sted)[0].resolution[0].missing

    sent["edges"][-1]["roles"].reverse()
    assert path_ref(LightPathModel.model_validate(sent)) == path_ref(sted)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_part_keeps_how_it_is_known(
    db: None, authenticated_context: HttpContext
) -> None:
    """A guess fills a gap on a part, and goes when somebody knows."""
    ctx = authenticated_context
    guess = {"of": "pulseWidth", "knownBy": "ASSUMED", "reason": "a data sheet"}

    async def laser(name: str, **nominal: object) -> dict:
        dataset = await seed.create_array_dataset(ctx, name, axes=AXES, shapes=[[4, 4]])
        path = {
            "elements": [
                {
                    "id": "sted",
                    "kind": "LASER",
                    "identifiers": [{"scope": "UNIT", "value": "sted-1"}],
                    "nominal": nominal,
                }
            ]
        }
        query = """
            mutation State($input: StateRecordingInput!) {
                stateRecording(input: $input) { recordedWith { elements {
                    nominal { pulseWidth basis { of knownBy reason } }
                } } }
            }
        """
        said = {
            "dataset": str(dataset.pk),
            "recordedWith": path,
        }
        told = await _run(ctx, query, {"input": said})
        (element,) = told["stateRecording"]["recordedWith"]["elements"]
        return element["nominal"]

    first = await laser("first", pulseWidth="650 ps", basis=[guess])
    assert first["pulseWidth"] == "650 ps"
    assert first["basis"] == [guess | {"of": "pulse_width"}]
    assert await laser("second", pulseWidth="300 ps") == {
        "pulseWidth": "300 ps",
        "basis": None,
    }
    third = await laser("third", pulseWidth="650 ps", basis=[guess])
    assert third == {"pulseWidth": "300 ps", "basis": None}


def test_light_that_is_only_collected_has_no_resolution() -> None:
    """A two-photon image: scanned, but the light does not go back through the scanner."""

    def seen(*after: str) -> list:
        way = ["laser", "scanner", "objective", "stage", *after]
        path = LightPathModel.model_validate(
            {
                "elements": [
                    {"id": "laser", "kind": "LASER"},
                    {"id": "scanner", "kind": "SCANNER"},
                    {
                        "id": "objective",
                        "kind": "OBJECTIVE",
                        "nominal": {"numerical_aperture": 1.0},
                    },
                    {
                        "id": "stage",
                        "kind": "STAGE",
                        "holds": {"id": "s", "kind": "SAMPLE"},
                    },
                    {"id": "pmt", "kind": "DETECTOR"},
                ],
                "edges": [
                    {"source": a, "target": b}
                    for a, b in zip(way, way[1:], strict=False)
                ],
            }
        )
        return imaging(path)[0].numerical_aperture

    assert seen("objective", "scanner", "pmt")
    assert not seen("objective", "pmt")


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
        dataset = await seed.create_array_dataset(ctx, name, axes=AXES, shapes=[[4, 4]])
        ids[name] = str(dataset.pk)
        said = {"dataset": ids[name], "recordedWith": WIDEFIELD}
        if days is not None:
            taken = since + datetime.timedelta(days=days)
            said["startedAt"] = taken.isoformat()
        await _run(ctx, _STATE, {"input": said})
    laser = await models.Part.objects.aget(key="laser-7")
    setup = await sync_to_async(models.Setup.objects.create)(
        organization=dataset.organization, name="Ti2", creator=dataset.creator
    )
    data = await _run(
        ctx,
        _PARTS,
        {"setup": str(setup.pk), "part": str(laser.pk), "since": since.isoformat()},
    )
    assert data["setSetupParts"] == {
        "datasets": [{"id": ids["after"]}],
        "undatedDatasets": [{"id": ids["undated"]}],
    }
