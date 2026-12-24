"""A light path as sent, and what an image, a part and a setup read from it."""

import datetime
import json

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext

from core import enums, models
from core.types.array_dataset import _resolve_laser_frequency
from kanne_server.scalars import Frequency
from mikro_server.schema import schema
from optikit.imaging import imaging
from optikit.path import LightPathModel, path_ref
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
                    config { exposure position { x } pulseWidth deadTime gate { delay width } }
                    active { id nominal { magnification } }
                    holds { config { temperature } }
                }
                edges { source roles photons }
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

_SHAPED = """
    mutation Shaped($dataset: ID!, $path: LightPathInput!) {
        createCoordinateAnchor(input: { dataset: $dataset, anchor: {
            axisAnchors: [], microscope: { lightPath: $path }
        }}) { microscope {
            lightPath {
                elements {
                    id
                    subkind
                    nominal { bandwidth elements freeSpectralRange vortexCharge }
                    config { innerDiameter period angle phase }
                }
                edges { roles thickness incidence }
            }
            state { elements { element settings { name number } } }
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
    edges = first["lightPath"]["edges"]
    assert {"source": "stage", "roles": ["EMISSION"], "photons": None} in edges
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
                stateRecording(input: $input) { recordedWith { lightPath { elements {
                    nominal { pulseWidth basis { of knownBy reason } }
                } } } }
            }
        """
        said = {
            "dataset": str(dataset.pk),
            "recordedWith": {"kind": "LIGHT_PATH", "lightPath": path},
        }
        told = await _run(ctx, query, {"input": said})
        (element,) = told["stateRecording"]["recordedWith"]["lightPath"]["elements"]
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
async def test_a_lifetime_runs_on_the_exciting_laser(
    db: None, authenticated_context: HttpContext
) -> None:
    """Gated STED-FLIM: pulses and gate read back; the phasor's clock is not the depletion laser's."""
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(ctx, "flim", axes=AXES, shapes=[[4, 4]])
    gate = {"delay": "1 ns", "width": "6 ns"}

    def laser(name: str, rate: str) -> dict:
        config = {"repetitionRate": rate, "pulseWidth": "100 ps"}
        return {"id": name, "kind": "LASER", "config": config}

    path = {
        "elements": [
            laser("sted", "80 MHz"),
            laser("excitation", "40 MHz"),
            {"id": "sample", "kind": "SAMPLE"},
            {
                "id": "apd",
                "kind": "DETECTOR",
                "config": {"gate": gate, "deadTime": "23 ns"},
            },
        ],
        "edges": [
            {"source": "sted", "target": "sample", "roles": ["DEPLETION"]},
            {
                "source": "excitation",
                "target": "sample",
                "roles": ["EXCITATION"],
                "photons": 2,
            },
            {"source": "sample", "target": "apd", "roles": ["EMISSION"]},
        ],
    }
    data = await _run(ctx, _ANCHOR, {"dataset": str(dataset.pk), "path": path})
    read = data["createCoordinateAnchor"]["microscope"]["lightPath"]
    elements = {e["id"]: e["config"] for e in read["elements"]}
    assert elements["apd"]["gate"] == gate and elements["apd"]["deadTime"]
    assert elements["excitation"]["pulseWidth"]
    assert [edge["photons"] for edge in read["edges"]] == [None, 2, None]
    rate = await sync_to_async(_resolve_laser_frequency)(dataset)
    assert rate == 40_000_000 * Frequency.scale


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


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_shaped_and_scattered_light_reads_back(
    db: None, authenticated_context: HttpContext
) -> None:
    """A ring stop, stripes, a sheet from the side and scattered light, as they were sent."""
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(ctx, "shaped", axes=AXES, shapes=[[4, 4]])
    ring = {"diameter": "12 mm", "innerDiameter": "9 mm"}
    stripes = {"period": "220 nm", "angle": "60 deg", "phase": "72 deg"}
    lit = {"thickness": "4 um", "incidence": "90 deg"}
    path = {
        "elements": [
            {
                "id": "lamp",
                "kind": "LAMP",
                "nominal": {"wavelength": "530 nm", "bandwidth": "40 nm"},
            },
            {"id": "stop", "kind": "APERTURE", "config": ring},
            {
                "id": "slm",
                "kind": "MODULATOR",
                "subkind": "SLM",
                "config": stripes,
            },
            {
                "id": "vortex",
                "kind": "PHASE_PLATE",
                "nominal": {"vortexCharge": 1},
            },
            {"id": "sample", "kind": "SAMPLE"},
            {
                "id": "vipa",
                "kind": "DISPERSER",
                "nominal": {"freeSpectralRange": "30 GHz"},
            },
            {"id": "array", "kind": "DETECTOR", "nominal": {"elements": 32}},
        ],
        "edges": [
            {"source": "lamp", "target": "stop"},
            {"source": "stop", "target": "slm"},
            {"source": "slm", "target": "vortex"},
            {"source": "vortex", "target": "sample", **lit},
            {"source": "sample", "target": "vipa", "roles": ["SCATTER"]},
            {"source": "vipa", "target": "array", "roles": ["SCATTER"]},
        ],
    }
    data = await _run(ctx, _SHAPED, {"dataset": str(dataset.pk), "path": path})
    read = data["createCoordinateAnchor"]["microscope"]["lightPath"]
    elements = {e["id"]: e for e in read["elements"]}
    assert elements["stop"]["config"]["innerDiameter"]
    assert all(elements["slm"]["config"][name] for name in stripes)
    assert elements["slm"]["subkind"] == "SLM"
    assert elements["vortex"]["nominal"]["vortexCharge"] == 1
    assert elements["array"]["nominal"]["elements"] == 32
    assert elements["vipa"]["nominal"]["freeSpectralRange"]
    assert elements["lamp"]["nominal"]["bandwidth"]
    assert read["edges"][3]["thickness"] and read["edges"][3]["incidence"]
    assert read["edges"][4]["roles"] == ["SCATTER"]
    state = data["createCoordinateAnchor"]["microscope"]["state"]
    assert not any(e["settings"] for e in state["elements"])  # no length without a unit
