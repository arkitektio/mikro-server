"""An instrument is stored by content, and a state is checked against the one it names."""

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext
from strawberry.types import ExecutionResult

from core import enums, models
from core.logic import instrument as instrument_logic
from devicekit.models import (
    ComponentStateModel,
    DeviceGraphModel,
    device_instrument_ref,
)
from lightpath.enums import ElementKind
from lightpath.inputs.models import LightpathGraphInputModel
from lightpath.objects.models import instrument_ref
from mikro_server.schema import schema
from mrkit.models import MrStateModel
from optikit.inputs import OptikitStateInputModel
from optikit.models import OptikitStateModel, engaged_path
from tests import seed


def _turret(laser_wavelength: str = "488 nm", reverse: bool = False) -> dict:
    def port(name: str, role: str) -> dict:
        return {"name": name, "role": role}

    elements = [
        {
            "id": "laser",
            "label": "488",
            "kind": "LASER",
            "nominal_wavelength": laser_wavelength,
            "ports": [port("out", "OUTPUT")],
        },
        {
            "id": "obj-10x",
            "label": "10x",
            "kind": "OBJECTIVE",
            "ports": [port("in", "INPUT")],
        },
        {
            "id": "obj-60x",
            "label": "60x",
            "kind": "OBJECTIVE",
            "ports": [port("in", "INPUT")],
        },
    ]
    edges = [
        {
            "source_element_id": "laser",
            "source_port_id": "out",
            "target_element_id": target,
            "target_port_id": "in",
        }
        for target in ("obj-10x", "obj-60x")
    ]
    if reverse:
        elements, edges = elements[::-1], edges[::-1]
    return {
        "elements": elements,
        "edges": edges,
        "groups": [{"name": "turret", "elements": ["obj-10x", "obj-60x"]}],
    }


def test_the_same_optics_get_the_same_ref() -> None:
    """Neither unit spelling nor order makes a second instrument."""
    one = LightpathGraphInputModel(**_turret()).to_graph()
    other = LightpathGraphInputModel(**_turret("0.488 um", reverse=True)).to_graph()
    changed = LightpathGraphInputModel(**_turret("561 nm")).to_graph()

    assert instrument_ref(one) == instrument_ref(other)
    assert instrument_ref(one) != instrument_ref(changed)


def test_a_state_is_checked_against_its_instrument() -> None:
    """Unknown elements, slots a kind lacks and two engaged in a group are refused."""
    graph = LightpathGraphInputModel(**_turret()).to_graph()
    ref = instrument_ref(graph)

    def state(*elements: dict) -> OptikitStateModel:
        return OptikitStateModel.model_validate(
            {"instrument": ref, "elements": list(elements)}
        ).against(graph)

    good = state(
        {"element": "laser", "power": "5 mW"}, {"element": "obj-60x", "engaged": True}
    )
    assert [e.kind for e in good.elements] == [ElementKind.LASER, ElementKind.OBJECTIVE]
    assert [e.id for e in engaged_path(graph, good).elements] == ["laser", "obj-60x"]

    with pytest.raises(ValueError, match="does not have"):
        state({"element": "obj-100x", "engaged": True})
    with pytest.raises(ValueError, match="does not read `power`"):
        state({"element": "obj-60x", "power": "5 mW"})
    with pytest.raises(ValueError, match="one at a time"):
        state(
            {"element": "obj-10x", "engaged": True},
            {"element": "obj-60x", "engaged": True},
        )


async def _run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


_ACQUIRED = """
    query Acquired($id: ID!) {
        instrument(id: $id) { ref name datasetCount datasets { id } }
        arrayDatasets(filters: { instrument: $id }) { id }
    }
"""

_RENAME = """
    mutation Rename($id: ID!) {
        updateInstrument(input: { id: $id, name: "LSM 980" }) { ref name }
    }
"""


def _acquire(dataset: models.ArrayDataset) -> models.Instrument:
    """Two anchors of the dataset name one instrument."""
    graph = LightpathGraphInputModel(**_turret()).to_graph()
    instrument = instrument_logic.ensure_instrument(dataset.organization, graph)
    for c in (0, 1):
        anchor = models.CoordinateAnchor.objects.create(
            dataset=dataset, coordinates={"c": c}
        )
        models.OptikitState.objects.create(
            anchor=anchor, state={"instrument": instrument.ref}
        )
    return instrument


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_datasets_acquired_on_an_instrument(
    db: None, authenticated_context: HttpContext
) -> None:
    """Found through the ref in the states, once each; a name leaves the ref alone."""
    axes = [seed.axis("y", enums.AxisType.SPACE), seed.axis("x", enums.AxisType.SPACE)]
    on = await seed.create_array_dataset(
        authenticated_context, "on", axes=axes, shapes=[[4, 4]]
    )
    await seed.create_array_dataset(
        authenticated_context, "off", axes=axes, shapes=[[4, 4]]
    )
    instrument = await sync_to_async(_acquire)(on)
    variables = {"id": str(instrument.pk)}

    data = await _run(authenticated_context, _ACQUIRED, variables)
    assert data["instrument"]["datasets"] == [{"id": str(on.pk)}]
    assert data["instrument"]["datasetCount"] == 1
    assert data["arrayDatasets"] == [{"id": str(on.pk)}]

    renamed = await _run(authenticated_context, _RENAME, variables)
    assert renamed["updateInstrument"] == {
        "ref": instrument.ref,
        "name": "LSM 980",
    }


def _scanner(field: str = "3 T", reverse: bool = False) -> DeviceGraphModel:
    components = [
        {
            "id": "scanner",
            "kind": "scanner",
            "model": "Prisma",
            "settings": [{"name": "field strength", "quantity": field}],
        },
        {"id": "coil-32", "kind": "receive coil"},
        {"id": "coil-64", "kind": "receive coil"},
    ]
    return DeviceGraphModel.model_validate(
        {
            "components": components[::-1] if reverse else components,
            "groups": [{"name": "receive", "components": ["coil-32", "coil-64"]}],
        }
    )


def test_a_device_instrument_is_its_content_and_modality() -> None:
    """Order and unit spelling make no second instrument; another modality does."""
    ref = device_instrument_ref("MR", _scanner())
    assert ref == device_instrument_ref("MR", _scanner("3000 mT", reverse=True))
    assert ref != device_instrument_ref("MR", _scanner("1.5 T"))
    assert ref != device_instrument_ref("CT", _scanner())

    state = MrStateModel(
        instrument=ref,
        components=[
            ComponentStateModel(component="coil-32", engaged=True),
            ComponentStateModel(component="coil-64", engaged=True),
        ],
    )
    with pytest.raises(ValueError, match="one at a time"):
        state.against(_scanner())


_ENSURE_RIG = """
    mutation Ensure($input: DeviceInstrumentInput!) {
        ensureDeviceInstrument(input: $input) { ref modality deviceGraph { connections { id } } }
    }
"""

_ATTACH = """
    mutation Attach($input: CreateCoordinateAnchorInput!) {
        createCoordinateAnchor(input: $input) { id mr { instrument { id ref } } }
    }
"""

_SCANNED = """
    query Scanned($id: ID!) {
        instrument(id: $id) { modality datasetCount graph { elements { id } } }
    }
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_device_instruments_through_graphql(
    db: None, authenticated_context: HttpContext
) -> None:
    """A rig is wired without edge ids; an MR state stores its scanner inline and is found by it."""
    ctx = authenticated_context
    rig = await _run(
        ctx,
        _ENSURE_RIG,
        {
            "input": {
                "modality": "RIG",
                "components": [
                    {"id": "amp", "kind": "amplifier"},
                    {"id": "hs1", "kind": "headstage"},
                ],
                "connections": [{"source": "hs1", "target": "amp", "targetPort": "1"}],
            }
        },
    )
    assert rig["ensureDeviceInstrument"]["deviceGraph"]["connections"] == [
        {"id": "hs1:->amp:1"}
    ]

    axes = [seed.axis("y", enums.AxisType.SPACE), seed.axis("x", enums.AxisType.SPACE)]
    dataset = await seed.create_array_dataset(ctx, "scan", axes=axes, shapes=[[4, 4]])
    scanner = _scanner()
    mr = {
        "instrumentGraph": {
            "components": [
                {"id": c.id, "kind": c.kind, "model": c.model}
                for c in scanner.components
            ],
            "groups": [{"name": "receive", "components": ["coil-32", "coil-64"]}],
        },
        "components": [{"component": "coil-32", "engaged": True}],
    }
    attached = await _run(
        ctx,
        _ATTACH,
        {
            "input": {
                "dataset": str(dataset.pk),
                "anchor": {"axisAnchors": [], "mr": mr},
            }
        },
    )
    instrument = attached["createCoordinateAnchor"]["mr"]["instrument"]

    with pytest.raises(ValueError, match="is MR"):
        await sync_to_async(instrument_logic.resolve_state)(
            dataset.organization, OptikitStateInputModel(instrument=instrument["ref"])
        )

    scanned = await _run(ctx, _SCANNED, {"id": instrument["id"]})
    assert scanned["instrument"] == {
        "modality": "MR",
        "datasetCount": 1,
        "graph": {"elements": []},
    }


_SETUP = """
    mutation Group($instruments: [ID!]!) {
        createSetup(input: { name: "LSM 980", instruments: $instruments }) { id }
    }
"""

_MERGE = """
    mutation Merge($into: ID!, $setups: [ID!]!) {
        mergeSetups(input: { into: $into, setups: $setups }) {
            revisions { ref setup { name } }
            datasetCount
        }
    }
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_revisions_of_a_setup(
    db: None, authenticated_context: HttpContext
) -> None:
    """Merged setups keep every revision; refs stay; datasets are the revisions' together."""
    ctx = authenticated_context
    axes = [seed.axis("y", enums.AxisType.SPACE), seed.axis("x", enums.AxisType.SPACE)]
    dataset = await seed.create_array_dataset(ctx, "on", axes=axes, shapes=[[4, 4]])
    old = await sync_to_async(_acquire)(dataset)
    new = await sync_to_async(instrument_logic.ensure_instrument)(
        dataset.organization, LightpathGraphInputModel(**_turret("561 nm")).to_graph()
    )

    ids = []
    for instrument in (old, new):
        made = await _run(ctx, _SETUP, {"instruments": [str(instrument.pk)]})
        ids.append(made["createSetup"]["id"])

    merged = await _run(ctx, _MERGE, {"into": ids[0], "setups": ids[1:]})
    setup = merged["mergeSetups"]
    assert {r["ref"] for r in setup["revisions"]} == {old.ref, new.ref}
    assert setup["datasetCount"] == 1
    assert not await models.Setup.objects.filter(id=ids[1]).aexists()


def _keyed(key: str | None, laser: str = "488 nm", kind: str = "OBJECTIVE") -> dict:
    """The turret, its 60x keyed as `key`."""
    graph = _turret(laser)
    graph["elements"][2] |= {"part_key": key, "kind": kind}
    return graph


def test_an_unkeyed_element_keeps_the_ref() -> None:
    """`partKey` came after refs were stored: unset, it changes none; set, it is content."""
    unkeyed = LightpathGraphInputModel(**_turret()).to_graph()
    keyed = LightpathGraphInputModel(**_keyed("leica:article:1")).to_graph()

    assert instrument_ref(unkeyed) == (
        "sha256:9f4b8b0cb7981c873cc3a787a7599f069135b3b236d586c93b686870441fec48"
    )
    assert instrument_ref(keyed) != instrument_ref(unkeyed)


_PART = """
    query Part($id: ID!) {
        part(id: $id) { key kind standsFor { key } instruments { ref } datasetCount }
        arrayDatasets(filters: { part: $id }) { id }
    }
"""

_MERGE_PARTS = """
    mutation Merge($into: ID!, $parts: [ID!]!) {
        mergeParts(input: { into: $into, parts: $parts }) { key aliases { key } }
    }
"""


def _acquire_on(dataset: models.ArrayDataset, graph: dict) -> models.Instrument:
    instrument = instrument_logic.ensure_instrument(
        dataset.organization, LightpathGraphInputModel(**graph).to_graph()
    )
    anchor = models.CoordinateAnchor.objects.create(dataset=dataset, coordinates={})
    models.OptikitState.objects.create(
        anchor=anchor, state={"instrument": instrument.ref}
    )
    return instrument


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_datasets_acquired_with_a_part(
    db: None, authenticated_context: HttpContext
) -> None:
    """One key across instruments is one part; a merged part's datasets join; a key is one kind."""
    ctx = authenticated_context
    axes = [seed.axis("y", enums.AxisType.SPACE), seed.axis("x", enums.AxisType.SPACE)]
    sets = [
        await seed.create_array_dataset(ctx, name, axes=axes, shapes=[[4, 4]])
        for name in ("monday", "friday", "other-tool")
    ]
    for dataset, graph in zip(
        sets,
        (
            _keyed("leica:article:1"),
            _keyed("leica:article:1", "561 nm"),
            _keyed("lif-converter:name:63x"),
        ),
        strict=True,
    ):
        await sync_to_async(_acquire_on)(dataset, graph)
    lens, other = [
        await models.Part.objects.aget(key=key)
        for key in ("leica:article:1", "lif-converter:name:63x")
    ]

    seen = await _run(ctx, _PART, {"id": str(lens.pk)})
    assert seen["part"]["kind"] == "OBJECTIVE"
    assert len(seen["part"]["instruments"]) == 2
    assert {d["id"] for d in seen["arrayDatasets"]} == {
        str(sets[0].pk),
        str(sets[1].pk),
    }

    merged = await _run(
        ctx, _MERGE_PARTS, {"into": str(lens.pk), "parts": [str(other.pk)]}
    )
    assert merged["mergeParts"]["aliases"] == [{"key": "lif-converter:name:63x"}]
    after = await _run(ctx, _PART, {"id": str(other.pk)})
    assert after["part"]["standsFor"] == {"key": "leica:article:1"}
    assert after["part"]["datasetCount"] == 3

    with pytest.raises(ValueError, match="is a OBJECTIVE"):
        await sync_to_async(_acquire_on)(
            sets[0], _keyed("leica:article:1", "640 nm", kind="DETECTOR")
        )


_MR_STATE = """
    mutation Attach($input: CreateCoordinateAnchorInput!) {
        createCoordinateAnchor(input: $input) { mr { instrument {
            ref deviceGraph { components { id kind } }
            mrHardware { components {
                __typename id
                ... on MrGradient { maxAmplitude }
                ... on MrCoil { channels nuclei }
                ... on MrCustomComponent { customKind settings { name } }
            } }
        } } }
    }
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_typed_mr_hardware_reads_back_and_refuses_what_a_part_cannot_do(
    db: None, authenticated_context: HttpContext
) -> None:
    """A receive-only coil excites nothing and a coil hears only its nuclei; a CUSTOM part may do any step."""
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(ctx, "scan")
    parts = [
        {"id": "magnet", "kind": "MAGNET", "fieldStrength": "3 T"},
        {"id": "gradient", "kind": "GRADIENT", "maxAmplitude": "45 mT/m"},
        {"id": "body", "kind": "COIL", "transmits": True, "receives": True},
        {
            "id": "head",
            "kind": "COIL",
            "transmits": False,
            "receives": True,
            "channels": 32,
            "nuclei": ["H1"],
        },
        {
            "id": "insert",
            "kind": "CUSTOM",
            "customKind": "head gradient insert",
            "settings": [{"name": "turns", "number": 12}],
        },
    ]

    async def attach(
        excite: str = "body", parts: list = parts, **state: object
    ) -> ExecutionResult:
        mr = {
            "fieldStrength": "3 T",
            "hardware": {"components": parts},
            "pulseTrain": {
                "steps": [
                    {"kind": "EXCITE", "component": excite},
                    {"kind": "DIFFUSE", "component": "gradient"},
                    {"kind": "READ", "component": "head"},
                ]
            },
            **state,
        }
        return await schema.execute(
            _MR_STATE,
            context_value=ctx,
            variable_values={
                "input": {
                    "dataset": str(dataset.pk),
                    "anchor": {"axisAnchors": [], "mr": mr},
                }
            },
        )

    kept = await attach()
    assert not kept.errors, kept.errors
    assert kept.data is not None
    instrument = kept.data["createCoordinateAnchor"]["mr"]["instrument"]
    typed = {part["id"]: part for part in instrument["mrHardware"]["components"]}
    assert typed["head"]["__typename"] == "MrCoil"
    assert (typed["head"]["channels"], typed["head"]["nuclei"]) == (32, ["H1"])
    assert typed["gradient"]["maxAmplitude"]
    assert typed["insert"]["customKind"] == "head gradient insert"
    assert len(instrument["deviceGraph"]["components"]) == len(parts)

    # Same parts, other order and unit: the same scanner. An export's copy hashes alike.
    again = await attach(
        parts=[
            {"id": "gradient", "kind": "GRADIENT", "maxAmplitude": "0.045 T/m"},
            *(part for part in parts if part["id"] != "gradient"),
        ]
    )
    assert again.data is not None, again.errors
    ref = again.data["createCoordinateAnchor"]["mr"]["instrument"]["ref"]
    assert ref == instrument["ref"]
    stored = await models.Instrument.objects.aget(ref=ref)
    copy = instrument_logic.device_graph(enums.InstrumentModality.MR, stored.graph)
    assert device_instrument_ref("MR", copy) == ref

    assert not (await attach(excite="insert")).errors
    unlike = [
        {**part, "maxAmplitude": "45 mT"} if part["id"] == "gradient" else part
        for part in parts
    ]
    for refused, said in (
        (await attach(excite="head"), "does not transmit"),
        (await attach(excite="magnet"), "it is a MAGNET"),
        (await attach(nucleus="P31"), "not tuned to P31"),
        (await attach(fieldStrength="7 T"), "one field"),
        (await attach(parts=unlike), "Expected a quantity like"),
    ):
        assert refused.errors and said in refused.errors[0].message, refused.errors


_EM_STATE = """
    mutation Attach($input: CreateCoordinateAnchorInput!) {
        createCoordinateAnchor(input: $input) { em {
            wavelength
            state { mode dose detection { signal component innerAngle } }
            instrument { ref modality emHardware { components {
                __typename id
                ... on EmSource { emitter energySpread }
                ... on EmDetector { detectorType }
                ... on EmCustomComponent { customKind }
            } } }
        } }
    }
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_typed_em_hardware_reads_back_and_refuses_a_beam_that_cannot_be(
    db: None, authenticated_context: HttpContext
) -> None:
    """The wavelength follows from the voltages, and a detection names a detector."""
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(ctx, "tilts")
    gun = {
        "id": "gun",
        "kind": "SOURCE",
        "emitter": "COLD_FIELD",
        "energySpread": "0.3 eV",
    }
    parts = [
        gun,
        {"id": "haadf", "kind": "DETECTOR", "detectorType": "SCINTILLATOR"},
        {"id": "gis", "kind": "CUSTOM", "customKind": "gas injector"},
    ]

    async def attach(parts: list = parts, **state: object) -> ExecutionResult:
        em = {
            "mode": "STEM",
            "accelerationVoltage": "300 kV",
            "dose": "40 e/angstrom**2",
            "detection": {
                "signal": "HIGH_ANGLE_DARK_FIELD",
                "component": "haadf",
                "innerAngle": "60 mrad",
            },
            "hardware": {"components": parts},
            **state,
        }
        return await schema.execute(
            _EM_STATE,
            context_value=ctx,
            variable_values={
                "input": {
                    "dataset": str(dataset.pk),
                    "anchor": {"axisAnchors": [], "em": em},
                }
            },
        )

    kept = await attach()
    assert not kept.errors, kept.errors
    assert kept.data is not None
    em = kept.data["createCoordinateAnchor"]["em"]
    assert em["wavelength"] == "1.969 pm"
    assert em["state"]["detection"]["component"] == "haadf"
    typed = {p["id"]: p for p in em["instrument"]["emHardware"]["components"]}
    assert typed["gun"]["__typename"] == "EmSource"
    assert typed["gun"]["emitter"] == "COLD_FIELD"
    assert typed["gis"]["customKind"] == "gas injector"

    # Same parts in another unit and order: the same microscope, and it finds its dataset.
    again = await attach(parts=[*parts[1:], {**gun, "energySpread": "300 meV"}])
    assert again.data is not None, again.errors
    ref = again.data["createCoordinateAnchor"]["em"]["instrument"]["ref"]
    assert ref == em["instrument"]["ref"]
    stored = await models.Instrument.objects.aget(ref=ref)
    taken = instrument_logic.acquired_dataset_ids(stored)
    assert await taken.aget() == {"anchor__dataset_id": dataset.pk}

    for refused, said in (
        (await attach(detection={"component": "gun"}), "is a SOURCE and no DETECTOR"),
        (await attach(stageBias="-300 kV"), "stops the beam"),
        (await attach(mode="TEM", dwellTime="2 us"), "dwells nowhere"),
        (await attach(dose="40 V"), "Expected a quantity like"),
    ):
        assert refused.errors and said in refused.errors[0].message, refused.errors
