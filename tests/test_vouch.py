"""A lineage is signed by digest: the manifest names parents by theirs, and an export opens with this instance's key."""

from unittest.mock import patch

import pytest
from arkitekt_datalayer.models import ZarrStore
from arkitekt_spec import vouch as spec
from asgiref.sync import sync_to_async
from django.utils import timezone
from joserfc.jwk import OKPKey
from kante.context import HttpContext

from core import models
from mikro_server.schema import schema
from tests import seed

DERIVE = """
mutation D($input: CreateDerivedArrayDatasetInput!) { createDerivedArrayDataset(input: $input) { id } }
"""

MANIFEST = """
query M($roots: [LineageRootInput!]!) {
  lineageManifest(roots: $roots) { exportable nodes { key digest statement problems } }
}
"""

TRUST = """
mutation T($input: TrustHubInput!) { trustHub(input: $input) { id hub } }
"""

PLAN = """
query P($envelope: JSON!) {
  planImport(envelope: $envelope) { signer hub { name } entries { digest state kind name held } }
}
"""

COMMIT = """
mutation C($input: CommitImportInput!) {
  commitImport(input: $input) { bundle { digest } entries { digest outcome node name reason } }
}
"""

EXPORT = """
mutation E($input: ExportLineageInput!) {
  exportLineage(input: $input) { sequence digest previous keyid envelope keys }
}
"""


async def _store(ctx: HttpContext, key: str, *, final: bool) -> ZarrStore:
    return await ZarrStore.objects.acreate(
        organization=ctx.request.organization,
        key=key,
        bucket="zarr",
        shape=[3, 64, 64],
        chunks=[3, 64, 64],
        version="3",
        dtype="uint8",
        populated=True,
        digest=key.encode().hex().ljust(64, "0"),
        digest_algorithm="sha256-manifest",
        digested_at=timezone.now(),
        digest_final_at=timezone.now() if final else None,
    )


async def _source_and_mask(ctx: HttpContext, *, final: bool) -> tuple[int, int]:
    """A source whose level has hashed bytes, and a mask derived from it."""
    source = await seed.create_array_dataset(ctx, "Source")
    store = await _store(ctx, "source", final=True)
    await models.DataArray.objects.filter(dataset=source).aupdate(store=store)
    lens = await seed.create_lens(ctx, source, slices=[])
    mask_store = await _store(ctx, "mask", final=final)
    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        made = await schema.execute(
            DERIVE,
            context_value=ctx,
            variable_values={
                "input": {
                    "key": "mask",
                    "data": str(mask_store.pk),
                    "axes": [
                        {"name": a.name, "type": a.type.value} for a in seed.SIMPLE_AXES
                    ],
                    "derivedFrom": [
                        {
                            "kind": "LENS",
                            "lens": str(lens.pk),
                            "transform": {"kind": "IDENTITY"},
                        }
                    ],
                }
            },
        )
    assert not made.errors, made.errors
    assert made.data is not None
    return source.pk, int(made.data["createDerivedArrayDataset"]["id"])


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_export_names_parents_by_digest_and_opens_with_the_instance_key(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    source, mask = await _source_and_mask(ctx, final=True)
    roots = [{"kind": "DATASET", "id": str(mask)}]

    read = await schema.execute(
        MANIFEST, context_value=ctx, variable_values={"roots": roots}
    )
    assert not read.errors, read.errors
    assert read.data is not None
    manifest = read.data["lineageManifest"]
    nodes = {node["key"]: node for node in manifest["nodes"]}
    assert manifest["exportable"], nodes
    parent = nodes[f"dataset:{mask}"]["statement"]["parents"][0]
    assert parent["digest"] == nodes[f"dataset:{source}"]["digest"]
    assert parent["edge"]["origin"] == "COMPUTED"
    assert parent["edge"]["map"] == {"kind": "IDENTITY"}
    assert nodes[f"dataset:{mask}"]["statement"]["fields"]["key"] == "mask"

    key = await sync_to_async(OKPKey.generate_key)("Ed25519")
    with (
        patch("core.logic.vouch.trust.instance_key", return_value=key),
        patch("core.logic.vouch.trust.hub_id", return_value="hub-1"),
    ):
        first = await schema.execute(
            EXPORT, context_value=ctx, variable_values={"input": {"roots": roots}}
        )
        second = await schema.execute(
            EXPORT,
            context_value=ctx,
            variable_values={"input": {"roots": roots, "up": 0}},
        )
    assert not first.errors, first.errors
    assert not second.errors, second.errors
    assert first.data is not None
    assert second.data is not None
    exported, again = first.data["exportLineage"], second.data["exportLineage"]

    opened, signer = spec.unseal(
        spec.Envelope.model_validate(exported["envelope"]),
        spec.ed25519_verifiers(exported["keys"]),
    )
    assert signer == exported["keyid"]
    assert opened.roots == (nodes[f"dataset:{mask}"]["digest"],)
    assert opened.digest() == exported["digest"]
    assert opened.issuer.hub == "hub-1"

    # Unpinned, a bundle is refused. Pinned, its nodes are found here by their bytes.
    unknown = await schema.execute(
        PLAN, context_value=ctx, variable_values={"envelope": exported["envelope"]}
    )
    assert unknown.errors and "No trusted key" in unknown.errors[0].message
    pinned = await schema.execute(
        TRUST,
        context_value=ctx,
        variable_values={
            "input": {"hub": "hub-1", "name": "Ours", "keys": exported["keys"]}
        },
    )
    assert not pinned.errors, pinned.errors
    planned = await schema.execute(
        PLAN, context_value=ctx, variable_values={"envelope": exported["envelope"]}
    )
    assert not planned.errors, planned.errors
    assert planned.data is not None
    plan = planned.data["planImport"]
    assert plan["signer"] == exported["keyid"]
    held = {entry["digest"]: entry for entry in plan["entries"]}
    assert held[nodes[f"dataset:{mask}"]["digest"]]["held"] == [f"dataset:{mask}"]
    assert held[nodes[f"dataset:{source}"]["digest"]]["state"] == "HELD"

    # Gone here, the mask is made again from its bytes, under the source held here, and
    # comes out with the digest that was signed. A second import makes nothing.
    await models.ArrayDataset.objects.filter(pk=mask).adelete()
    store = await ZarrStore.objects.aget(key="mask")
    signed_mask = nodes[f"dataset:{mask}"]["digest"]
    commit = {
        "input": {
            "envelope": exported["envelope"],
            "stores": [
                {"payload": f"sha256-manifest:{store.digest}", "store": str(store.pk)}
            ],
        }
    }
    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        taken = await schema.execute(COMMIT, context_value=ctx, variable_values=commit)
        twice = await schema.execute(COMMIT, context_value=ctx, variable_values=commit)
    assert not taken.errors, taken.errors
    assert not twice.errors, twice.errors
    assert taken.data is not None
    assert twice.data is not None
    outcomes = {e["digest"]: e for e in taken.data["commitImport"]["entries"]}
    assert outcomes[signed_mask]["outcome"] == "CREATED", outcomes
    assert outcomes[nodes[f"dataset:{source}"]["digest"]]["outcome"] == "HELD"
    remade = outcomes[signed_mask]["node"]
    again_held = {e["digest"]: e for e in twice.data["commitImport"]["entries"]}
    assert again_held[signed_mask] == {**outcomes[signed_mask], "outcome": "HELD"}
    reread = await schema.execute(
        MANIFEST,
        context_value=ctx,
        variable_values={"roots": [{"kind": "DATASET", "id": remade.split(":")[1]}]},
    )
    assert reread.data is not None
    digests = {n["key"]: n["digest"] for n in reread.data["lineageManifest"]["nodes"]}
    assert digests[remade] == signed_mask

    # The chain, and a cut: the source goes out as a stub.
    assert again["previous"] == exported["digest"]
    cut, _ = spec.unseal(
        spec.Envelope.model_validate(again["envelope"]),
        spec.ed25519_verifiers(again["keys"]),
    )
    stubs = [entry.digest for entry in cut.entries if entry.node is None]
    assert stubs == [nodes[f"dataset:{source}"]["digest"]]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_bytes_whose_digest_is_not_final_are_not_exported(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    _, mask = await _source_and_mask(ctx, final=False)
    key = await sync_to_async(OKPKey.generate_key)("Ed25519")
    with (
        patch("core.logic.vouch.trust.instance_key", return_value=key),
        patch("core.logic.vouch.trust.hub_id", return_value="hub-1"),
    ):
        refused = await schema.execute(
            EXPORT,
            context_value=ctx,
            variable_values={
                "input": {"roots": [{"kind": "DATASET", "id": str(mask)}]}
            },
        )
    assert refused.errors and "not final" in refused.errors[0].message
    assert not await models.LineageExport.objects.aexists()
