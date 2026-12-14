"""IDENTIFIABLE kinds: named by pseudonyms that never repeat; a pseudonymised server stores no identities."""

import pytest
from kante.context import HttpContext

from mikro_server.schema import schema

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
UPDATE_KIND = "mutation U($input: UpdateEntityKindInput!) { updateEntityKind(input: $input) { id } }"
ENTITY = (
    "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id name } }"
)
IDENTITY = "mutation S($input: SetIdentityInput!) { setIdentity(input: $input) { id } }"
SUPPORT = "query { identitySupport { enabled mayReveal } }"
WHO = "query W($id: ID!) { entity(id: $id) { identity { name } } }"


async def run(ctx: HttpContext, query: str, variables: dict | None = None) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


async def patient(ctx: HttpContext) -> str:
    created = await run(ctx, ENTITY, {"input": {"kindKey": "Patient"}})
    return created["createEntity"]["name"]


async def test_pseudonyms_count_on_across_a_new_template_and_names_are_never_given(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    given = {
        "key": "Patient",
        "category": "SPECIMEN",
        "behaviours": [{"identifiable": {"template": "sub-{n:03}"}}],
    }
    kind = (await run(ctx, KIND, {"input": given}))["ensureEntityKind"]["id"]
    assert [await patient(ctx), await patient(ctx)] == ["sub-001", "sub-002"]

    renamed = {"id": kind, "behaviours": [{"identifiable": {"template": "pt-{n:02}"}}]}
    await run(ctx, UPDATE_KIND, {"input": renamed})
    assert await patient(ctx) == "pt-03", (
        "a re-saved behaviour never restarts the count"
    )

    named = {"input": {"kindKey": "Patient", "name": "Maria Huber"}}
    assert "pseudonym" in await refused(ctx, ENTITY, named)
    dropped = {"input": {"id": kind, "behaviours": []}}
    assert "already has entities" in await refused(ctx, UPDATE_KIND, dropped)


async def test_a_pseudonymised_server_stores_and_shows_no_identity(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    given = {
        "key": "Patient",
        "category": "SPECIMEN",
        "behaviours": [{"identifiable": {}}],
    }
    await run(ctx, KIND, {"input": given})
    created = await run(ctx, ENTITY, {"input": {"kindKey": "Patient"}})
    entity = created["createEntity"]
    assert entity["name"] == "patient-0001"

    assert (await run(ctx, SUPPORT))["identitySupport"] == {
        "enabled": False,
        "mayReveal": False,
    }
    who = {"input": {"entity": entity["id"], "name": "Maria Huber"}}
    assert "pseudonymised" in await refused(ctx, IDENTITY, who)
    shown = await run(ctx, WHO, {"id": entity["id"]})
    assert shown["entity"]["identity"] is None


SET_REFERENCE = "mutation R($input: SetReferenceInput!) { setReference(input: $input) { reference } }"


async def test_a_clinic_code_names_a_patient_once_and_is_never_changed(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    given = {
        "key": "Patient",
        "category": "SPECIMEN",
        "behaviours": [{"identifiable": {"template": "{reference}"}}],
    }
    await run(ctx, KIND, {"input": given})
    coded = {"input": {"kindKey": "Patient", "reference": "epigliom:EPI-017"}}
    first = (await run(ctx, ENTITY, coded))["createEntity"]
    again = (await run(ctx, ENTITY, coded))["createEntity"]
    assert first == again and first["name"] == "EPI-017"
    uncoded = {"input": {"kindKey": "Patient"}}
    assert "reference" in await refused(ctx, ENTITY, uncoded)
    moved = {"input": {"entity": first["id"], "reference": "epigliom:EPI-018"}}
    assert "set once" in await refused(ctx, SET_REFERENCE, moved)
