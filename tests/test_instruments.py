"""An instrument is stored by content, and a state is checked against the one it names."""

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext

from core import enums, models
from core.logic import instrument as instrument_logic
from lightpath.inputs.models import LightpathGraphInputModel
from lightpath.objects.models import instrument_ref
from mikro_server.schema import schema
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
