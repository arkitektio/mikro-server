"""DNA as a kind of its own: what it encodes, under which promoter, and what it was built to need."""

from typing import Any

import pytest
from kante.context import HttpContext

from mikro_server.schema import schema

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
UPDATE = "mutation U($input: UpdateEntityKindInput!) { updateEntityKind(input: $input) { id } }"
DELETE = (
    "mutation D($input: DeleteEntityKindInput!) { deleteEntityKind(input: $input) }"
)
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
READ = """
query R($id: ID!) {
  entityKind(id: $id) {
    encodes { key }
    behaviours { type target { key } promoter { key } needs { key } }
  }
}
"""
FOUND = """
query F($encodes: EncodedInput!) {
  entityKinds(filters: {encodes: $encodes}) { key }
  entities(filters: {encodes: $encodes}) { name }
}
"""


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


async def kind(
    ctx: HttpContext, key: str, *does: dict, category: str = "STRUCTURE"
) -> str:
    given = {"key": key, "category": category, "behaviours": list(does)}
    return (await run(ctx, KIND, {"input": given}))["ensureEntityKind"]["id"]


async def test_dna_says_what_is_made_from_it(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    cre, tdtomato, gcamp = [await kind(ctx, k) for k in ("Cre", "tdTomato", "GCaMP6f")]
    cag = await kind(ctx, "CAG")
    floxed = {"product": tdtomato, "promoter": cag, "needs": [cre]}
    dna = await kind(ctx, "Ai14", {"encodes": floxed}, {"encodes": {"product": gcamp}})
    read = (await run(ctx, READ, {"id": dna}))["entityKind"]
    assert read["encodes"] == [{"key": "GCaMP6f"}, {"key": "tdTomato"}]
    assert read["behaviours"][1] == {
        "type": "ENCODES",
        "target": {"key": "tdTomato"},
        "promoter": {"key": "CAG"},
        "needs": [{"key": "Cre"}],
    }
    # The same said again changes nothing; other needs are not a second fact.
    await kind(ctx, "Ai14", {"encodes": floxed})
    other = {"encodes": {**floxed, "needs": None}}
    given = {"key": "Ai14", "category": "STRUCTURE", "behaviours": [other]}
    assert "other needs" in await refused(ctx, KIND, {"input": given})
    await run(ctx, UPDATE, {"input": {"id": dna, "behaviours": [other]}})
    read = (await run(ctx, READ, {"id": dna}))["entityKind"]
    assert [b["needs"] for b in read["behaviours"]] == [[]]


async def test_only_dna_encodes(authenticated_context: HttpContext) -> None:
    ctx = authenticated_context
    gfp = await kind(ctx, "GFP")
    said = {"key": "Mouse", "category": "SPECIMEN"}
    for behaviour, why in (
        ({"encodes": {"product": gfp}}, "make its DNA a kind of its own"),
        ({"each": {"type": "ENCODES"}}, "BEARS"),
    ):
        given = {**said, "behaviours": [behaviour]}
        assert why in await refused(ctx, KIND, {"input": given})


async def test_what_dna_names_is_not_deleted(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    gfp, cag, cre = [await kind(ctx, k) for k in ("GFP", "CAG", "Cre")]
    await kind(
        ctx, "DNA", {"encodes": {"product": gfp, "promoter": cag, "needs": [cre]}}
    )
    for named in (gfp, cag, cre):
        assert "take that off DNA first" in await refused(
            ctx, DELETE, {"input": {"id": named}}
        )


async def test_found_by_what_is_encoded(authenticated_context: HttpContext) -> None:
    ctx = authenticated_context
    gfp, ankyrin, cre = [await kind(ctx, k) for k in ("GFP", "AnkyrinG", "Cre")]
    camk, pv = [await kind(ctx, k) for k in ("Camk2a", "Parv")]
    fusion = await kind(ctx, "AnkGGFP", {"bears": gfp}, {"bears": ankyrin})
    knock_in = await kind(ctx, "AnkGGFPki", {"encodes": {"product": fusion}})
    camk_cre = await kind(
        ctx, "Camk2aCre", {"encodes": {"product": cre, "promoter": camk}}
    )
    pv_cre = await kind(ctx, "ParvCre", {"encodes": {"product": cre, "promoter": pv}})
    await kind(ctx, "Mouse", {"each": {"type": "BEARS"}}, category="SPECIMEN")
    await kind(ctx, "ParvLine", {"bears": pv_cre}, category="SPECIMEN")
    for name, key, bears in (
        ("M1", "Mouse", [knock_in, camk_cre]),
        ("M2", "Mouse", [knock_in]),
        ("M3", "ParvLine", None),
    ):
        given: dict[str, Any] = {"kindKey": key, "name": name}
        if bears:
            given["attributes"] = {"bears": bears}
        await run(ctx, ENTITY, {"input": given})

    async def found(**encodes: str) -> tuple[set[str], set[str]]:
        data = await run(ctx, FOUND, {"encodes": encodes})
        return (
            {k["key"] for k in data["entityKinds"]},
            {e["name"] for e in data["entities"]},
        )

    # The protein's own kind is not DNA, and GFP is found inside the fusion.
    assert await found(product=gfp) == ({"AnkGGFPki"}, {"M1", "M2"})
    assert await found(product=ankyrin) == ({"AnkGGFPki"}, {"M1", "M2"})
    assert await found(product=cre) == (
        {"Camk2aCre", "ParvCre", "ParvLine"},
        {"M1", "M3"},
    )
    assert await found(promoter=camk) == ({"Camk2aCre"}, {"M1"})
    # Of the same DNA: M1 has both, but not in one.
    assert await found(product=gfp, promoter=camk) == (set(), set())
    assert "Say what it encodes" in await refused(ctx, FOUND, {"encodes": {}})
