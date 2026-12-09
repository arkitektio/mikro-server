"""An instrument is stored by content, and a state is checked against the one it names."""

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext

from core import enums, models
from core.logic import instrument as instrument_logic
from devicekit.models import DeviceGraphModel, device_instrument_ref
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
        return OptikitStateModel(instrument=ref, elements=list(elements)).against(graph)

    good = state(
        {"element": "laser", "power": "5 mW"}, {"element": "obj-60x", "engaged": True}
    )
    assert [e.kind.value for e in good.elements] == ["LASER", "OBJECTIVE"]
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
    variables = {"id": str(instrument.id)}

    result = await schema.execute(
        _ACQUIRED, context_value=authenticated_context, variable_values=variables
    )
    assert not result.errors, result.errors
    assert result.data["instrument"]["datasets"] == [{"id": str(on.id)}]
    assert result.data["instrument"]["datasetCount"] == 1
    assert result.data["arrayDatasets"] == [{"id": str(on.id)}]

    renamed = await schema.execute(
        _RENAME, context_value=authenticated_context, variable_values=variables
    )
    assert not renamed.errors, renamed.errors
    assert renamed.data["updateInstrument"] == {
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
    return DeviceGraphModel(
        components=components[::-1] if reverse else components,
        groups=[{"name": "receive", "components": ["coil-32", "coil-64"]}],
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
            {"component": "coil-32", "engaged": True},
            {"component": "coil-64", "engaged": True},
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
    rig = await schema.execute(
        _ENSURE_RIG,
        context_value=ctx,
        variable_values={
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
    assert not rig.errors, rig.errors
    assert rig.data["ensureDeviceInstrument"]["deviceGraph"]["connections"] == [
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
    attached = await schema.execute(
        _ATTACH,
        context_value=ctx,
        variable_values={
            "input": {
                "dataset": str(dataset.id),
                "anchor": {"axisAnchors": [], "mr": mr},
            }
        },
    )
    assert not attached.errors, attached.errors
    instrument = attached.data["createCoordinateAnchor"]["mr"]["instrument"]

    with pytest.raises(ValueError, match="is MR"):
        await sync_to_async(instrument_logic.resolve_state)(
            dataset.organization, OptikitStateInputModel(instrument=instrument["ref"])
        )

    result = await schema.execute(
        _SCANNED, context_value=ctx, variable_values={"id": instrument["id"]}
    )
    assert not result.errors, result.errors
    assert result.data["instrument"] == {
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
        made = await schema.execute(
            _SETUP,
            context_value=ctx,
            variable_values={"instruments": [str(instrument.id)]},
        )
        assert not made.errors, made.errors
        ids.append(made.data["createSetup"]["id"])

    merged = await schema.execute(
        _MERGE, context_value=ctx, variable_values={"into": ids[0], "setups": ids[1:]}
    )
    assert not merged.errors, merged.errors
    setup = merged.data["mergeSetups"]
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

    seen = await schema.execute(
        _PART, context_value=ctx, variable_values={"id": str(lens.id)}
    )
    assert not seen.errors, seen.errors
    assert seen.data["part"]["kind"] == "OBJECTIVE"
    assert len(seen.data["part"]["instruments"]) == 2
    assert {d["id"] for d in seen.data["arrayDatasets"]} == {
        str(sets[0].id),
        str(sets[1].id),
    }

    merged = await schema.execute(
        _MERGE_PARTS,
        context_value=ctx,
        variable_values={"into": str(lens.id), "parts": [str(other.id)]},
    )
    assert not merged.errors, merged.errors
    assert merged.data["mergeParts"]["aliases"] == [{"key": "lif-converter:name:63x"}]
    after = await schema.execute(
        _PART, context_value=ctx, variable_values={"id": str(other.id)}
    )
    assert after.data["part"]["standsFor"] == {"key": "leica:article:1"}
    assert after.data["part"]["datasetCount"] == 3

    with pytest.raises(ValueError, match="is a OBJECTIVE"):
        await sync_to_async(_acquire_on)(
            sets[0], _keyed("leica:article:1", "640 nm", kind="DETECTOR")
        )
