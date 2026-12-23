"""An MR scan, an electron tomogram and a CT are told as a light path is: parts, then facts."""

import pytest
from kante.context import HttpContext

from core import enums
from tests import seed
from tests.test_facts import _STATE, _refusal, _run, constant

_READ = """
    query Read($dataset: ID!, $at: [CoordinateInput!]!) {
        arrayDataset(id: $dataset) {
            recording {
                kind
                lightPath { elements { id } }
                lightPathAt(at: $at) { elements { id } }
                imagingAt(at: $at) { magnification { value } }
                mr {
                    hardware { components { id kind ... on MrMagnet { fieldStrength } } }
                    sequence {
                        id name families acquisition nucleus without
                        phaseEncoding { axis reversed }
                        steps { id kind component inferred preparation trajectory spoiling }
                    }
                }
                em {
                    mode specimen { id sectioning }
                    hardware { components { id kind ... on EmLens { role } } }
                }
                ct {
                    acquisition contrastAgent reconstruction { id method }
                    hardware { components { id kind ... on CtTube { anode } } }
                }
            }
            factsAt(at: $at) { kind part settings { name quantity number text flag needs } }
        }
    }
"""

Said = dict[str, dict[str, object]]


def listed(axis: str, *numbers: float, unit: str | None = None) -> dict:
    value = {"kind": "LIST", "axes": [axis], "numbers": list(numbers)}
    return value if unit is None else {**value, "unit": unit}


async def _dataset(ctx: HttpContext, first: str, size: int) -> str:
    axes = [seed.axis(first, enums.AxisType.CHANNEL)] + [
        seed.axis(name, enums.AxisType.SPACE) for name in ("y", "x")
    ]
    dataset = await seed.create_array_dataset(
        ctx, "scan", axes=axes, shapes=[[size, 8, 8]]
    )
    return str(dataset.pk)


async def _read(ctx: HttpContext, dataset: str, **at: int) -> tuple[dict, Said]:
    """The recording, and what each part's settings were, by its id."""
    pins = [{"name": axis, "value": index} for axis, index in at.items()]
    read = await _run(ctx, _READ, {"dataset": dataset, "at": pins})
    told = read["arrayDataset"]
    said: Said = {
        fact["part"] or fact["kind"]: {
            setting["name"]: next(
                (
                    setting[slot]
                    for slot in ("quantity", "number", "text", "flag")
                    if setting[slot] is not None
                ),
                None,
            )
            for setting in fact["settings"]
        }
        for fact in told["factsAt"]
    }
    return told["recording"], said


#: Two spin echoes after an inversion, each its own image, on a 3 T scanner.
MR = {
    "kind": "MR",
    "mr": {
        "hardware": {
            "components": [
                {"kind": "MAGNET", "id": "magnet", "fieldStrength": "3 T"},
                {"kind": "GRADIENT", "id": "gradients"},
                {"kind": "COIL", "id": "body", "transmits": True, "receives": False},
                {"kind": "COIL", "id": "head", "transmits": False},
            ]
        },
        "sequence": {
            "id": "sequence",
            "name": "tse2d1_9",
            "families": ["SPIN_ECHO", "INVERSION_RECOVERY"],
            "acquisition": "TWO_D",
            "phaseEncoding": {"axis": "y", "reversed": True},
            "nucleus": "H1",
            "without": ["FAT_SUPPRESSION"],
            "steps": [
                {
                    "kind": "PREPARE",
                    "id": "inversion",
                    "preparation": "INVERSION",
                    "component": "body",
                },
                {"kind": "EXCITE", "id": "excitation", "component": "body"},
                {"kind": "REFOCUS", "id": "refocusing", "inferred": True},
                {"kind": "DIFFUSE", "id": "diffusion", "component": "gradients"},
                {"kind": "READ", "id": "echo", "component": "head"},
            ],
        },
    },
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_mr_scan_says_its_times_and_angles_as_facts_about_steps(
    db: None, authenticated_context: HttpContext
) -> None:
    """TE is when the readout was, TI how long before the excitation, and both can vary."""
    ctx = authenticated_context
    scan = await _dataset(ctx, "volume", 3)
    facts = [
        {
            "kind": "MR_SEQUENCE",
            "part": "sequence",
            "repetitionTime": constant(quantity="2300 ms"),
            "multibandFactor": constant(number=2),
            "settings": [{"name": "SAR", "value": constant(number=0.4)}],
        },
        {"kind": "MR_PREPARE", "part": "inversion", "at": constant(quantity="-900 ms")},
        {
            "kind": "MR_EXCITE",
            "part": "excitation",
            "flipAngle": constant(quantity="90 deg"),
        },
        {
            "kind": "MR_DIFFUSE",
            "part": "diffusion",
            "bValue": listed("volume", 0, 1000, 2000, unit="s/mm**2"),
            "directionX": listed("volume", 0, 1, 0.6),
        },
        {
            "kind": "MR_READ",
            "part": "echo",
            "at": {
                "kind": "LINEAR",
                "axis": "volume",
                "start": "10 ms",
                "step": "5 ms",
            },
        },
        {"kind": "MR_COIL", "part": "head", "used": constant(flag=True)},
        {"kind": "RECORDED_BY", "value": constant(text="head")},
    ]
    await _run(ctx, _STATE, {"dataset": scan, "with": MR, "facts": facts})

    recording, said = await _read(ctx, scan, volume=1)
    assert recording["kind"] == "MR"
    assert recording["lightPath"] is None and recording["lightPathAt"] is None
    assert recording["imagingAt"] == []
    assert recording["em"] is None and recording["ct"] is None
    parts = {part["id"]: part for part in recording["mr"]["hardware"]["components"]}
    assert parts["magnet"]["fieldStrength"] == "3 T"
    sequence = recording["mr"]["sequence"]
    assert sequence["families"] == ["SPIN_ECHO", "INVERSION_RECOVERY"]
    assert sequence["phaseEncoding"] == {"axis": "y", "reversed": True}
    assert [step["id"] for step in sequence["steps"]] == [
        "inversion",
        "excitation",
        "refocusing",
        "diffusion",
        "echo",
    ]
    assert sequence["steps"][0]["preparation"] == "INVERSION"
    assert sequence["steps"][2]["inferred"] is True

    assert said["sequence"] == {
        "repetition_time": "2300 millisecond",
        "multiband_factor": 2,
        "SAR": 0.4,
    }
    assert said["echo"] == {"at": "15 millisecond"}
    assert said["diffusion"] == {
        "b_value": "1000 second / millimeter ** 2",
        "direction_x": 1,
    }
    assert said["RECORDED_BY"] == {"value": "head"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fact", "said"),
    [
        (
            {
                "kind": "MR_DIFFUSE",
                "part": "diffusion",
                "bValue": constant(quantity="5 ms"),
            },
            "like '1000 s/mm**2'",
        ),
        (
            {"kind": "MR_READ", "part": "excitation", "at": constant(quantity="5 ms")},
            "is a MR_EXCITE",
        ),
        ({"kind": "RECORDED_BY", "value": constant(text="body")}, "'head'"),
        (
            {"kind": "MR_EXCITE", "part": "excitation", "bValue": constant(number=1)},
            "bValue",
        ),
    ],
)
async def test_an_mr_fact_that_cannot_be_so_is_refused(
    db: None, authenticated_context: HttpContext, fact: dict, said: str
) -> None:
    """A b-value is no time, a step is what it is, and a transmit coil hears nothing."""
    ctx = authenticated_context
    scan = await _dataset(ctx, "volume", 3)
    message = await _refusal(ctx, scan, [fact], **{"with": MR})
    assert said in message, message


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_scanner_that_cannot_have_played_it_is_refused(
    db: None, authenticated_context: HttpContext
) -> None:
    """A step is done by a part that can do it, and an encoding runs along an axis there is."""
    ctx = authenticated_context
    scan = await _dataset(ctx, "volume", 3)

    def playing(**sequence: object) -> dict:
        mr = {**MR["mr"], "sequence": {"id": "sequence", **sequence}}  # pyright: ignore[reportGeneralTypeIssues]
        return {"kind": "MR", "mr": mr}

    for wrong, said in (
        (
            playing(steps=[{"kind": "EXCITE", "id": "e", "component": "head"}]),
            "does not transmit",
        ),
        (
            playing(steps=[{"kind": "READ", "id": "r", "component": "neck"}]),
            "does not have",
        ),
        (playing(steps=[{"kind": "READ", "id": "head"}]), "repeat"),
        (playing(phaseEncoding={"axis": "phase"}), "names axis 'phase'"),
        ({"kind": "MR", "em": None}, "mr"),
        ({"kind": "MR", "mr": {}}, "`hardware`"),
    ):
        message = await _refusal(ctx, scan, [], **{"with": wrong})
        assert said in message, message


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_tilt_series_tilts_along_its_axis(
    db: None, authenticated_context: HttpContext
) -> None:
    """One microscope, one line for the tilt, one for the dose that adds up."""
    ctx = authenticated_context
    series = await _dataset(ctx, "tilt", 3)
    microscope = {
        "kind": "EM",
        "em": {
            "mode": "STEM",
            "specimen": {"id": "lamella"},
            "hardware": {
                "components": [
                    {"kind": "SOURCE", "id": "gun", "emitter": "COLD_FIELD"},
                    {"kind": "LENS", "id": "objective", "role": "OBJECTIVE"},
                    {"kind": "APERTURE", "id": "small", "diameter": "40 um"},
                    {"kind": "STAGE", "id": "stage", "cryo": True},
                    {"kind": "DETECTOR", "id": "haadf"},
                ]
            },
        },
    }
    facts = [
        {"kind": "EM_SOURCE", "part": "gun", "voltage": constant(quantity="300 kV")},
        {
            "kind": "EM_STAGE",
            "part": "stage",
            "tilt": {
                "kind": "LINEAR",
                "axis": "tilt",
                "start": "-60 deg",
                "stop": "60 deg",
            },
        },
        {
            "kind": "EM_SPECIMEN",
            "part": "lamella",
            "dose": {
                "kind": "LINEAR",
                "axis": "tilt",
                "start": "3 e/angstrom**2",
                "step": "3 e/angstrom**2",
            },
        },
        {
            "kind": "EM_DETECTOR",
            "part": "haadf",
            "signal": constant(text="HIGH_ANGLE_DARK_FIELD"),
            "innerAngle": constant(quantity="60 mrad"),
            "outerAngle": constant(quantity="200 mrad"),
        },
        {"kind": "EM_APERTURE", "part": "small", "inBeam": constant(flag=False)},
    ]
    await _run(ctx, _STATE, {"dataset": series, "with": microscope, "facts": facts})

    recording, said = await _read(ctx, series, tilt=2)
    assert recording["em"]["mode"] == "STEM"
    assert recording["em"]["specimen"] == {"id": "lamella", "sectioning": None}
    assert recording["em"]["hardware"]["components"][1]["role"] == "OBJECTIVE"
    assert said["stage"] == {"tilt": "60 degree"}
    assert str(said["lamella"]["dose"]).startswith("9 ")
    assert said["gun"] == {"voltage": "300 kilovolt"}
    assert said["small"] == {"in_beam": False}

    ring = {
        "kind": "EM_DETECTOR",
        "part": "haadf",
        "innerAngle": constant(quantity="300 mrad"),
    }
    assert "never smaller" in await _refusal(ctx, series, [ring])
    heard = {**ring, "innerAngle": None, "signal": constant(text="LOUD")}
    assert "'LOUD'" in await _refusal(ctx, series, [heard])


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_ct_has_a_tube_voltage_per_energy(
    db: None, authenticated_context: HttpContext
) -> None:
    """A dual-energy scan is one scanner, and one list of voltages."""
    ctx = authenticated_context
    scan = await _dataset(ctx, "energy", 2)
    scanner = {
        "kind": "CT",
        "ct": {
            "acquisition": "SPIRAL",
            "contrastAgent": "iohexol",
            "reconstruction": {"id": "volume", "method": "ITERATIVE"},
            "hardware": {
                "components": [
                    {"kind": "SCANNER", "id": "scanner", "manufacturer": "Siemens"},
                    {"kind": "TUBE", "id": "tube", "anode": "W"},
                    {"kind": "GANTRY", "id": "gantry", "bore": "70 cm"},
                    {"kind": "TABLE", "id": "table"},
                    {"kind": "CUSTOM", "id": "pump", "customKind": "injector"},
                ]
            },
        },
    }
    facts = [
        {
            "kind": "CT_TUBE",
            "part": "tube",
            "voltage": listed("energy", 80, 140, unit="kV"),
            "charge": constant(quantity="125 mA*s"),
        },
        {
            "kind": "CT_SCANNER",
            "part": "scanner",
            "doseIndex": constant(quantity="12 mGy"),
        },
        {"kind": "CT_TABLE", "part": "table", "pitch": constant(number=0.8)},
        {"kind": "CT_GANTRY", "part": "gantry", "tilt": constant(quantity="0 deg")},
        {
            "kind": "CT_RECONSTRUCTION",
            "part": "volume",
            "kernel": constant(text="B30f"),
        },
        {
            "kind": "CUSTOM",
            "part": "pump",
            "settings": [{"name": "rate", "value": constant(quantity="3 ml/s")}],
        },
    ]
    await _run(ctx, _STATE, {"dataset": scan, "with": scanner, "facts": facts})

    recording, said = await _read(ctx, scan, energy=1)
    assert recording["ct"]["acquisition"] == "SPIRAL"
    assert recording["ct"]["reconstruction"] == {"id": "volume", "method": "ITERATIVE"}
    assert recording["ct"]["hardware"]["components"][1]["anode"] == "W"
    assert said["tube"]["voltage"] == "140 kilovolt"
    assert said["scanner"] == {"dose_index": "12 milligray"}
    assert said["volume"] == {"kernel": "B30f"}
    assert said["pump"] == {"rate": "3 milliliter / second"}
