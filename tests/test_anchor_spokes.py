"""What an anchor says of the values it pins, written at ingest."""

from unittest.mock import patch

import pytest
from arkitekt_datalayer.models import ZarrStore
from kante.context import HttpContext
from strawberry.types import ExecutionResult

from core.enums import ValueQuantity
from core.mutations.array_dataset import ValueMeaningInputModel
from mikro_server.schema import schema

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


def test_a_unit_measures_what_the_values_are_of() -> None:
    def said(quantity: ValueQuantity, unit: str) -> str | None:
        return ValueMeaningInputModel(quantity=quantity, unit=unit).unit

    assert said(ValueQuantity.ATTENUATION, "HU") == "HU"
    assert said(ValueQuantity.FIELD_MAP, "rad/s") == "rad/s"
    assert said(ValueQuantity.SIGNAL, "photon") == "photon"
    for quantity, unit in (
        (ValueQuantity.VELOCITY, "HU"),
        (ValueQuantity.SIGNAL, "count"),
        (ValueQuantity.VELOCITY, "cm/scond"),
    ):
        with pytest.raises(ValueError):
            said(quantity, unit)
