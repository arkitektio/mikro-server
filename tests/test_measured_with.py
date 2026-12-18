"""`LensFilter.measuredWith`: the other contrasts of one session, for an action's pickers."""

import pytest
from kante.context import HttpContext

from core import models as core_models
from mikro_server.schema import schema
from tests import seed

ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
MENTION = """mutation M($input: CreateInstanceMentionInput!) {
  createInstanceMention(input: $input) { measurement { id } }
}"""
LENSES = "query L($f: LensFilter) { lenses(filters: $f) { id } }"


async def _run(ctx: HttpContext, query: str, **variables: object) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def _measure(
    ctx: HttpContext, name: str, patient: str, session: str | None
) -> tuple[str, str]:
    """A series measuring `patient`, in `session` (else a new one): its lens and the session."""
    stack = await seed.create_array_dataset(ctx, name, axes=seed.ZYX_AXES)
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=stack, organization=ctx.request.organization, coordinates={}
    )
    mention = await _run(
        ctx,
        MENTION,
        input={
            "verb": "MEASURES",
            "entity": patient,
            "source": {"anchor": str(anchor.pk)},
            **({"measurement": session} if session else {}),
        },
    )
    lenses = (await _run(ctx, LENSES, f={"dataset": str(stack.pk)}))["lenses"]
    return lenses[0]["id"], mention["createInstanceMention"]["measurement"]["id"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_measured_with_offers_the_same_patients_same_session(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    patient, other = [
        (
            await _run(
                ctx,
                ENTITY,
                input={"kindKey": "Human", "kindCategory": "SPECIMEN", "name": name},
            )
        )["createEntity"]["id"]
        for name in ("sub-001", "sub-002")
    ]
    t1c, session = await _measure(ctx, "t1c", patient, None)
    flair, _ = await _measure(ctx, "flair", patient, session)
    await _measure(ctx, "t1c later", patient, None)  # another session
    await _measure(ctx, "t1c of another", other, None)

    offered = (await _run(ctx, LENSES, f={"measuredWith": t1c}))["lenses"]
    assert sorted(lens["id"] for lens in offered) == sorted([t1c, flair])
    unmeasured = await seed.create_array_dataset(ctx, "unmeasured", axes=seed.ZYX_AXES)
    lone = (await _run(ctx, LENSES, f={"dataset": str(unmeasured.pk)}))["lenses"][0][
        "id"
    ]
    assert (await _run(ctx, LENSES, f={"measuredWith": lone}))["lenses"] == []
