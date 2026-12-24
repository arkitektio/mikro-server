"""The coordinate-anchor metadata spokes written at ingest.

The microscope (Optikit) state is the hardware truth -- stage pose, environment,
per-device settings at the moment of acquisition -- and it is a spoke like the
others: pinned to an anchor, written once at ingest, never fabricated later. It
is *typed*, like the lightpath graph: composable input types with quantities, the
model's dump as the stored JSON, and the same model reconstructed on read.
"""

from unittest.mock import patch

import pytest
from arkitekt_datalayer.models import ZarrStore
from asgiref.sync import sync_to_async
from kante.context import HttpContext
from strawberry.types import ExecutionResult

from core import models
from mikro_server.schema import schema
from optikit.models import OptikitStateModel

CREATE = """
mutation Create($input: CreateArrayDatasetInput!) {
  createArrayDataset(input: $input) { id }
}
"""


async def _store(ctx: HttpContext, key: str) -> ZarrStore:
    return await ZarrStore.objects.acreate(
        organization=ctx.request.organization,
        key=key,
        bucket="zarr",
        shape=[3, 64, 64],
        chunks=[3, 64, 64],
        version="3",
        dtype="uint8",
        populated=True,
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_microscope_state_is_written_as_a_typed_anchor_spoke(
    authenticated_context: HttpContext,
) -> None:
    """Ingest pins the recorded Optikit state to its coordinate, through composable typed input.

    Quantities arrive as unit-carrying strings and are stored canonically; the stored
    JSON is exactly the model's dump, so reconstructing it recovers the same state.
    """
    store = await _store(authenticated_context, "optikit-anchored")

    state_input = {
        "stage": {"x": "100.5 um", "y": "-3.25 um"},
        "temperature": "37 degC",
        "devices": [
            {
                "label": "laser-488",
                "kind": "laser",
                "settings": [
                    {"name": "power", "quantity": "20 mW"},
                    {"name": "shutter", "flag": True},
                ],
            },
            {
                "label": "filter-wheel-1",
                "settings": [{"name": "position", "text": "GFP"}],
            },
        ],
    }

    variables = {
        "input": {
            "data": str(store.pk),
            "name": "Acquired",
            "scales": [],
            "axes": [
                {"name": "c", "type": "CHANNEL"},
                {"name": "y", "type": "SPACE"},
                {"name": "x", "type": "SPACE"},
            ],
            "anchors": [
                {
                    "axisAnchors": [{"axis": "c", "value": 0}],
                    "microscope": state_input,
                }
            ],
        }
    }
    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        result = await schema.execute(
            CREATE, context_value=authenticated_context, variable_values=variables
        )
    assert not result.errors, result.errors

    spoke = await models.OptikitState.objects.aget(
        anchor__dataset_id=result.data["createArrayDataset"]["id"]
    )
    anchor = await sync_to_async(lambda: spoke.anchor)()
    assert anchor.coordinates == {"c": 0}, (
        "the hardware truth is pinned to the coordinate it was recorded at"
    )

    # The stored JSON is the model's dump: reconstructing it recovers the state the
    # client sent, quantities compared canonically rather than by their spelling.
    stored = OptikitStateModel(**spoke.state)
    sent = OptikitStateModel(**state_input)
    assert stored == sent
    assert stored.devices[0].settings[0].name == "power"
    assert stored.devices[1].settings[0].text == "GFP"

    # And back out through GraphQL: the typed read surface, quantities as scalars.
    from core.models import ArrayDataset
    from tests import seed

    dataset = await ArrayDataset.objects.aget(
        pk=result.data["createArrayDataset"]["id"]
    )
    lens = await seed.create_lens(authenticated_context, dataset, slices=[])
    read = await schema.execute(
        """
        query Read($id: ID!) {
          lens(id: $id) {
            activeAnchors {
              microscope {
                state {
                  stage { x y }
                  temperature
                  devices { label kind settings { name quantity number text flag } }
                }
              }
            }
          }
        }
        """,
        context_value=authenticated_context,
        variable_values={"id": str(lens.pk)},
    )
    assert not read.errors, read.errors
    (read_anchor,) = read.data["lens"]["activeAnchors"]
    state = read_anchor["microscope"]["state"]
    assert state["stage"]["x"] is not None
    assert state["devices"][0]["label"] == "laser-488"
    assert state["devices"][0]["settings"][0]["quantity"] is not None
    assert state["devices"][1]["settings"][0]["text"] == "GFP"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_setting_holds_exactly_one_value(
    authenticated_context: HttpContext,
) -> None:
    """A setting filling two value slots is refused: it is two settings."""
    store = await _store(authenticated_context, "optikit-two-values")

    variables = {
        "input": {
            "data": str(store.pk),
            "name": "Broken",
            "scales": [],
            "axes": [
                {"name": "c", "type": "CHANNEL"},
                {"name": "y", "type": "SPACE"},
                {"name": "x", "type": "SPACE"},
            ],
            "anchors": [
                {
                    "axisAnchors": [],
                    "microscope": {
                        "devices": [
                            {
                                "label": "laser",
                                "settings": [
                                    {
                                        "name": "power",
                                        "quantity": "20 mW",
                                        "number": 20.0,
                                    }
                                ],
                            }
                        ]
                    },
                }
            ],
        }
    }
    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        result = await schema.execute(
            CREATE, context_value=authenticated_context, variable_values=variables
        )
    assert result.errors
    assert "one value" in str(result.errors[0])


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_scanner_and_rig_states_are_typed_anchor_spokes(
    authenticated_context: HttpContext,
) -> None:
    """MRI, CT and rig states and the raw header round-trip like the microscope's."""
    store = await _store(authenticated_context, "mr-rig-anchored")
    variables = {
        "input": {
            "data": str(store.pk),
            "name": "Acquired",
            "scales": [],
            "axes": [
                {"name": "c", "type": "CHANNEL"},
                {"name": "y", "type": "SPACE"},
                {"name": "x", "type": "SPACE"},
            ],
            "anchors": [
                {
                    "axisAnchors": [],
                    "mr": {
                        "fieldStrength": "3 T",
                        "sequence": ["ECHO_PLANAR", "SPIN_ECHO"],
                        "repetitionTime": "2 s",
                        "flipAngle": "90 deg",
                        "phaseEncoding": {"axis": "y", "reversed": True},
                        "diffusion": {
                            "bValue": "1000 s/mm**2",
                            "direction": [0.0, 0.0, 1.0],
                        },
                    },
                    "acquisitionMetadata": {
                        "metadataString": '{"Manufacturer": "Siemens"}'
                    },
                },
                {
                    "axisAnchors": [{"axis": "c", "value": 0}],
                    "rig": {
                        "mode": "VOLTAGE_CLAMP",
                        "holdingPotential": "-70 mV",
                        "seriesResistance": "12 Mohm",
                    },
                },
                {
                    "axisAnchors": [{"axis": "c", "value": 1}],
                    "ct": {
                        "tubeVoltage": "120 kV",
                        "exposure": "125 mA*s",
                        "acquisition": "SPIRAL",
                        "doseIndex": "12 mGy",
                    },
                },
            ],
        }
    }
    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        result = await schema.execute(
            CREATE, context_value=authenticated_context, variable_values=variables
        )
    assert not result.errors, result.errors
    assert result.data is not None

    from core.models import ArrayDataset
    from tests import seed

    dataset = await ArrayDataset.objects.aget(
        pk=result.data["createArrayDataset"]["id"]
    )
    lens = await seed.create_lens(authenticated_context, dataset, slices=[])
    read = await schema.execute(
        """
        query Read($id: ID!) {
          lens(id: $id) {
            activeAnchors {
              coordinates
              mr { state { fieldStrength sequence flipAngle phaseEncoding { axis reversed } diffusion { bValue direction } } }
              rig { state { mode holdingPotential seriesResistance } }
              ct { state { tubeVoltage acquisition doseIndex } }
              acquisitionMetadata { metadata }
            }
          }
        }
        """,
        context_value=authenticated_context,
        variable_values={"id": str(lens.pk)},
    )
    assert not read.errors, read.errors
    assert read.data is not None
    anchors = {
        str(anchor["coordinates"]): anchor
        for anchor in read.data["lens"]["activeAnchors"]
    }
    whole, channel = anchors["{}"], anchors["{'c': 0}"]
    assert whole["mr"]["state"]["fieldStrength"] == "3 T"
    assert whole["mr"]["state"]["flipAngle"] == "90 deg"
    assert whole["mr"]["state"]["sequence"] == ["ECHO_PLANAR", "SPIN_ECHO"]
    assert whole["mr"]["state"]["phaseEncoding"] == {"axis": "y", "reversed": True}
    assert whole["mr"]["state"]["diffusion"]["direction"] == [0.0, 0.0, 1.0]
    assert whole["acquisitionMetadata"]["metadata"] == {"Manufacturer": "Siemens"}
    assert channel["rig"]["state"]["mode"] == "VOLTAGE_CLAMP"
    assert channel["rig"]["state"]["holdingPotential"] == "-70 mV"
    ct = anchors["{'c': 1}"]["ct"]["state"]
    assert ct["tubeVoltage"] == "120 kV"
    assert ct["acquisition"] == "SPIRAL"


ATTACH = """
mutation Attach($input: CreateCoordinateAnchorInput!) {
  createCoordinateAnchor(input: $input) {
    mr { state { nucleus pulseTrain {
      averages without
      steps {
        __typename kind at inferred
        ... on MrPrepareStep { preparation }
        ... on MrExciteStep { flipAngle }
        ... on MrReadStep { pixelBandwidth trajectory }
      }
    } } }
  }
}
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_pulse_train_reads_back_in_order_and_may_not_contradict_its_state(
    authenticated_context: HttpContext,
) -> None:
    """Each step comes back as its own type; a wrong unit, or an echo nobody reads, is refused."""
    from tests import seed

    dataset = await seed.create_array_dataset(authenticated_context, "Scan")

    async def attach(**changes: object) -> ExecutionResult:
        state = {
            "nucleus": "H1",
            "fieldStrength": "3 T",
            "imagingFrequency": "123.2 MHz",
            "echoTime": "2.46 ms",
            "inversionTime": "900 ms",
            "pulseTrain": {
                "averages": 1,
                "without": ["T2_PREPARATION"],
                "steps": [
                    {"kind": "PREPARE", "preparation": "INVERSION", "at": "-900 ms"},
                    {"kind": "EXCITE", "at": "0 ms", "flipAngle": "9 deg"},
                    {"kind": "READ", "at": "2.46 ms", "pixelBandwidth": "240 Hz"},
                    {"kind": "SPOIL", "inferred": True},
                ],
            },
            **changes,
        }
        anchor = {"axisAnchors": [], "mr": state}
        return await schema.execute(
            ATTACH,
            context_value=authenticated_context,
            variable_values={"input": {"dataset": str(dataset.pk), "anchor": anchor}},
        )

    kept = await attach()
    assert not kept.errors, kept.errors
    assert kept.data is not None
    train = kept.data["createCoordinateAnchor"]["mr"]["state"]["pulseTrain"]
    assert [step["__typename"] for step in train["steps"]] == [
        "MrPrepareStep",
        "MrExciteStep",
        "MrReadStep",
        "MrSpoilStep",
    ]
    assert train["steps"][0]["preparation"] == "INVERSION"
    assert [step["inferred"] for step in train["steps"]] == [False] * 3 + [True]
    assert train["without"] == ["T2_PREPARATION"]

    for changes, said in (
        ({"imagingFrequency": "123200000 MHz"}, "resonates near"),
        ({"echoTime": "30 ms"}, "no READ step"),
        ({"inversionTime": "1100 ms"}, "disagree"),
        (
            {"pulseTrain": {"steps": [{"kind": "SPOIL", "flipAngle": "9 deg"}]}},
            "flipAngle",
        ),
    ):
        refused = await attach(**changes)
        assert refused.errors and said in refused.errors[0].message, refused.errors


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_anchor_says_what_its_values_are_of(
    authenticated_context: HttpContext,
) -> None:
    """One channel is a phase in rad; of the others nobody says anything."""
    store = await _store(authenticated_context, "phase-anchored")
    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        made = await schema.execute(
            CREATE,
            variable_values={
                "input": {
                    "data": str(store.pk),
                    "name": "Phase",
                    "scales": [],
                    "axes": [
                        {"name": "c", "type": "CHANNEL"},
                        {"name": "y", "type": "SPACE"},
                        {"name": "x", "type": "SPACE"},
                    ],
                    "anchors": [
                        {
                            "axisAnchors": [{"axis": "c", "value": 1}],
                            "label": {"label": "phase"},
                            "meaning": {"quantity": "PHASE", "unit": "rad"},
                        },
                        {"axisAnchors": [{"axis": "c", "value": 0}]},
                    ],
                }
            },
            context_value=authenticated_context,
        )
    assert isinstance(made, ExecutionResult) and made.data, made
    read = await schema.execute(
        """
        query Read($id: ID!, $with: CoordinateAnchorFilter) { arrayDataset(id: $id) {
            anchors(filters: $with) { channelLabel { label } meaning { quantity unit } }
        } }
        """,
        variable_values={
            "id": made.data["createArrayDataset"]["id"],
            "with": {"spokes": ["MEANING"]},
        },
        context_value=authenticated_context,
    )
    assert isinstance(read, ExecutionResult) and read.data, read
    assert read.data["arrayDataset"]["anchors"] == [
        {
            "channelLabel": {"label": "phase"},
            "meaning": {"quantity": "PHASE", "unit": "rad"},
        }
    ]
