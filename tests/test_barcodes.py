"""BARCODED kinds: each entity carries a code of its own on its label, its `reference`."""

import re

import pytest
from kante.context import HttpContext

from tests.test_identities import ENTITY, KIND, UPDATE_KIND, refused, run

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

TUBE = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id name reference } }"
ISSUE = "mutation I($input: IssueBarcodesInput!) { issueBarcodes(input: $input) { id reference } }"
BEHAVIOURS = (
    "query B($id: ID!) { entityKind(id: $id) { behaviours { type barcodeSymbology } } }"
)
SCANNED = (
    "query S($code: String!) { entities(filters: {reference: {exact: $code}}) { id } }"
)
CODE = re.compile(r"^barcode:[0-9A-HJKMNP-TV-Z]{8}$")


def tube(**more: object) -> dict:
    return {"input": {"key": "Tube", "category": "SPECIMEN", **more}}


async def make(ctx: HttpContext, **more: object) -> dict:
    created = await run(ctx, TUBE, {"input": {"kindKey": "Tube", **more}})
    return created["createEntity"]


async def test_a_new_one_gets_a_code_of_its_own_and_is_found_by_it(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    kind = await run(ctx, KIND, tube(behaviours=[{"barcoded": {}}]))
    shown = await run(ctx, BEHAVIOURS, {"id": kind["ensureEntityKind"]["id"]})
    assert shown["entityKind"]["behaviours"] == [
        {"type": "BARCODED", "barcodeSymbology": "DATA_MATRIX"}
    ]
    first, second = await make(ctx), await make(ctx)
    assert CODE.match(first["reference"]) and CODE.match(second["reference"])
    assert first["reference"] != second["reference"]
    found = await run(ctx, SCANNED, {"code": first["reference"]})
    assert found["entities"] == [{"id": first["id"]}]


async def test_one_with_a_reference_keeps_it(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    await run(ctx, KIND, tube(behaviours=[{"barcoded": {"symbology": "QR"}}]))
    made = await make(ctx, reference="barcode:FD0012")
    assert made["reference"] == "barcode:FD0012"
    issued = await run(ctx, ISSUE, {"input": {"entities": [made["id"]]}})
    assert issued["issueBarcodes"] == [
        {"id": made["id"], "reference": "barcode:FD0012"}
    ]


async def test_those_made_before_get_theirs_when_asked_once(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    await run(ctx, KIND, tube())
    old = [await make(ctx), await make(ctx)]
    assert [one["reference"] for one in old] == [None, None]
    wanted = {"input": {"entities": [one["id"] for one in reversed(old)]}}
    assert "not BARCODED" in await refused(ctx, ISSUE, wanted)

    # Added to what the kind does, by asking for it again; its things are there already.
    await run(ctx, KIND, tube(behaviours=[{"barcoded": {}}]))
    issued = (await run(ctx, ISSUE, wanted))["issueBarcodes"]
    assert [one["id"] for one in issued] == [one["id"] for one in reversed(old)]
    assert all(CODE.match(one["reference"]) for one in issued)
    assert (await run(ctx, ISSUE, wanted))["issueBarcodes"] == issued


async def test_a_kind_is_labelled_with_one_sort_of_code(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    matrix, qr = {"barcoded": {}}, {"barcoded": {"symbology": "QR"}}
    kind = (await run(ctx, KIND, tube(behaviours=[matrix])))["ensureEntityKind"]["id"]
    assert "one sort of code" in await refused(ctx, KIND, tube(behaviours=[qr]))
    each = {"each": {"type": "BARCODED"}}
    assert "is its reference" in await refused(ctx, KIND, tube(behaviours=[each]))

    # Changed, or taken off, the codes stay on what has them.
    made = await make(ctx)
    for behaviours in ([qr], []):
        await run(ctx, UPDATE_KIND, {"input": {"id": kind, "behaviours": behaviours}})
        found = await run(ctx, SCANNED, {"code": made["reference"]})
        assert found["entities"] == [{"id": made["id"]}]
    assert (await make(ctx))["reference"] is None


async def test_a_patient_named_by_its_clinic_code_still_needs_it(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    given = {
        "key": "Patient",
        "category": "SPECIMEN",
        "behaviours": [{"identifiable": {"template": "{reference}"}}, {"barcoded": {}}],
    }
    await run(ctx, KIND, {"input": given})
    assert "reference" in await refused(ctx, ENTITY, {"input": {"kindKey": "Patient"}})
