"""A lineage is signed by digest: the manifest names parents by theirs, and an export opens with this instance's key."""

from typing import Any
from unittest.mock import patch

import pytest
from arkitekt_datalayer.models import ZarrStore
from arkitekt_spec import vouch as spec
from asgiref.sync import sync_to_async
from django.utils import timezone
from joserfc.jwk import OKPKey
from kante.context import HttpContext

from core import models
from core.logic import folder as folder_logic
from mikro_server.schema import schema
from tests import seed
from tests.test_recording import (
    AXES,
    _state,
    claim,
    hold,
    of,
    read,
    widefield,
)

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


async def _store(
    ctx: HttpContext, key: str, *, final: bool, size: int = 64
) -> ZarrStore:
    return await ZarrStore.objects.acreate(
        organization=ctx.request.organization,
        key=key,
        bucket="zarr",
        shape=[3, size, size],
        chunks=[3, size, size],
        version="3",
        dtype="uint8",
        populated=True,
        digest=key.encode().hex().ljust(64, "0"),
        digest_algorithm="sha256-manifest",
        digested_at=timezone.now(),
        digest_final_at=timezone.now() if final else None,
    )


async def _source_and_mask(ctx: HttpContext, *, final: bool) -> tuple[int, int]:
    """A source whose level has hashed bytes, and a mask derived from it: two levels, and a channel with a label and a scanner."""
    source = await seed.create_array_dataset(ctx, "Source")
    store = await _store(ctx, "source", final=True)
    await models.DataArray.objects.filter(dataset=source).aupdate(store=store)
    lens = await seed.create_lens(ctx, source, slices=[])
    mask_store = await _store(ctx, "mask", final=final)
    coarse = await _store(ctx, "coarse", final=True, size=32)
    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        made = await schema.execute(
            DERIVE,
            context_value=ctx,
            variable_values={
                "input": {
                    "key": "mask",
                    "data": str(mask_store.pk),
                    "scales": [
                        {"level": 1, "array": str(coarse.pk), "scaleMethod": "NEAREST"}
                    ],
                    "anchors": [
                        {
                            "axisAnchors": [{"axis": "c", "value": 0}],
                            "label": {"label": "DAPI"},
                            "mr": {
                                "instrumentGraph": {
                                    "components": [{"id": "coil", "kind": "coil"}]
                                },
                                "components": [{"component": "coil", "engaged": True}],
                            },
                        }
                    ],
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

    # Its level and its recorded metadata are nodes of their own, made from it.
    made_from_mask = {
        key.split(":")[0]: node
        for key, node in nodes.items()
        if key.split(":")[0] in ("level", "anchor")
    }
    assert made_from_mask["level"]["statement"]["parents"][0]["edge"]["method"] == (
        "NEAREST"
    )
    assert made_from_mask["anchor"]["statement"]["fields"]["label"] == "DAPI"
    assert list(nodes[f"dataset:{mask}"]["statement"]["payloads"]) == ["level-0"]

    # Gone here, the mask is made again from its bytes, under the source held here, and
    # comes out with the digest that was signed. A second import makes nothing.
    await models.ArrayDataset.objects.filter(pk=mask).adelete()
    await models.Instrument.objects.all().adelete()
    store = await ZarrStore.objects.aget(key="mask")
    coarse = await ZarrStore.objects.aget(key="coarse")
    signed_mask = nodes[f"dataset:{mask}"]["digest"]
    commit = {
        "input": {
            "envelope": exported["envelope"],
            "stores": [
                {"payload": f"sha256-manifest:{held.digest}", "store": str(held.pk)}
                for held in (store, coarse)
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
    for kind in ("level", "anchor"):
        part = outcomes[made_from_mask[kind]["digest"]]
        assert part["outcome"] == "CREATED", part
    assert {e["outcome"] for e in twice.data["commitImport"]["entries"]} == {"HELD"}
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


async def _run(
    ctx: HttpContext, document: str, variables: dict[str, Any]
) -> dict[str, Any]:
    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        done = await schema.execute(
            document, context_value=ctx, variable_values=variables
        )
    assert not done.errors, done.errors
    assert done.data is not None
    return done.data


async def _export(
    ctx: HttpContext, *roots: int, up: int | None = None
) -> spec.Envelope:
    """An export of these datasets, by a hub pinned here."""
    key = await sync_to_async(OKPKey.generate_key)("Ed25519")
    asked = [{"kind": "DATASET", "id": str(root)} for root in roots]
    with (
        patch("core.logic.vouch.trust.instance_key", return_value=key),
        patch("core.logic.vouch.trust.hub_id", return_value="hub-1"),
    ):
        made = await _run(ctx, EXPORT, {"input": {"roots": asked, "up": up}})
    keys = made["exportLineage"]["keys"]
    await _run(ctx, TRUST, {"input": {"hub": "hub-1", "name": "Ours", "keys": keys}})
    return spec.Envelope.model_validate(made["exportLineage"]["envelope"])


async def _commit(
    ctx: HttpContext, envelope: spec.Envelope, *stores: str
) -> dict[str, dict[str, Any]]:
    """What an import given these stores did, by the name each node was exported under."""
    supplied = [
        {"payload": f"sha256-manifest:{store.digest}", "store": str(store.pk)}
        async for store in ZarrStore.objects.filter(key__in=stores)
    ]
    signed = envelope.model_dump(mode="json", by_alias=True)
    done = await _run(ctx, COMMIT, {"input": {"envelope": signed, "stores": supplied}})
    return {
        f"{entry['name']}#{index}": entry
        for index, entry in enumerate(done["commitImport"]["entries"])
    }


async def _derive(ctx: HttpContext, key: str, store: ZarrStore, *sources: int) -> int:
    lenses = [
        await seed.create_lens(
            ctx, await models.ArrayDataset.objects.aget(pk=source), slices=[]
        )
        for source in sources
    ]
    done = await _run(
        ctx,
        DERIVE,
        {
            "input": {
                "key": key,
                "data": str(store.pk),
                "axes": [
                    {"name": a.name, "type": a.type.value} for a in seed.SIMPLE_AXES
                ],
                "derivedFrom": [
                    {
                        "kind": "LENS",
                        "lens": str(lens.pk),
                        "transform": {"kind": "IDENTITY"},
                    }
                    for lens in lenses
                ],
            }
        },
    )
    return int(done["createDerivedArrayDataset"]["id"])


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_same_bytes_of_another_step_are_not_held(
    authenticated_context: HttpContext,
) -> None:
    """An empty mask of one image is not that of another, nor is a level shared by two pyramids one level.

    The source held here rests on data never hashed, and the scanner's state was stored by a
    release that knew fewer fields: neither may stop the import.
    """
    ctx = authenticated_context
    source, mask = await _source_and_mask(ctx, final=True)
    state = await models.MrState.objects.aget(anchor__dataset_id=mask)
    older = {k: v for k, v in state.state.items() if v is not None}
    assert older != state.state
    await models.MrState.objects.filter(pk=state.pk).aupdate(state=older)
    envelope = await _export(ctx, mask)

    level = await models.DataArray.objects.aget(dataset_id=mask, level=1)
    unhashed = await seed.create_array_dataset(ctx, "Never hashed")
    await models.DataArray.objects.filter(pk=level.pk).aupdate(dataset=unhashed)
    twin = await _derive(
        ctx, "mask", await ZarrStore.objects.aget(key="mask"), unhashed.pk
    )
    await models.ArrayDataset.objects.filter(pk=mask).adelete()
    owned = await models.ArrayDataset.objects.select_related("coordinate_system").aget(
        pk=source
    )
    above = await seed.create_lens(ctx, unhashed, slices=[])
    await models.Transformation.objects.acreate(
        kind="IDENTITY",
        input=owned.coordinate_system,
        output_id=above.coordinate_system_id or unhashed.coordinate_system_id,
        organization_id=owned.organization_id,
    )

    done = await _commit(ctx, envelope, "mask", "coarse")
    outcomes = {
        str(entry["node"]).split(":")[0]: entry["outcome"]
        for entry in done.values()
        if entry["node"] != f"dataset:{source}"
    }
    assert outcomes == {
        "dataset": "CREATED",
        "level": "CREATED",
        "anchor": "CREATED",
        "instrument": "HELD",
    }, done
    made = {entry["node"] for entry in done.values()}
    assert f"dataset:{source}" in made
    assert f"dataset:{twin}" not in made
    remade = await models.MrState.objects.exclude(anchor__dataset_id=None).alatest("pk")
    assert remade.state == older


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_result_of_two_sources_is_filed_by_the_one_that_was_first(
    authenticated_context: HttpContext,
) -> None:
    """Parents are signed in digest order. Two results that state the same are one entry, and
    a scanner an undisclosed ancestor shares stays disclosed.
    """
    ctx = authenticated_context
    source, mask = await _source_and_mask(ctx, final=True)
    both = await _store(ctx, "both", final=True)
    orders = [(source, mask), (mask, source)]
    made = [await _derive(ctx, f"sum-{i}", both, *o) for i, o in enumerate(orders)]
    again = await _derive(ctx, "sum-0", both, *orders[0])
    envelope = await _export(ctx, *made, again)
    await models.ArrayDataset.objects.filter(pk__in=[*made, again]).adelete()
    done = await _commit(ctx, envelope, "both")
    created = [e for e in done.values() if e["outcome"] == "CREATED"]
    assert len(created) == 2, done
    for entry in created:
        dataset = await models.ArrayDataset.objects.aget(pk=entry["node"].split(":")[1])
        first = await sync_to_async(folder_logic.derivation_parent)(dataset)
        assert first is not None
        assert first.pk == orders[int(dataset.key[-1])][0]

    anchor = await models.CoordinateAnchor.objects.acreate(
        dataset_id=source, organization=ctx.request.organization, coordinates={}
    )
    scanner = await models.MrState.objects.aget(anchor__dataset_id=mask)
    await models.MrState.objects.acreate(anchor=anchor, state=scanner.state)
    cut = await _export(ctx, mask, up=0)
    planned = await _run(
        ctx, PLAN, {"envelope": cut.model_dump(mode="json", by_alias=True)}
    )
    kinds = {entry["kind"] for entry in planned["planImport"]["entries"]}
    assert "INSTRUMENT" in kinds


async def _recorded(ctx: HttpContext) -> tuple[int, int]:
    """An image taken with a laser whose power is read from another dataset."""
    made: list[int] = []
    for name, axes, shape in (
        ("powers", AXES[:2], [2, 5]),
        ("image", AXES, [2, 5, 8, 8]),
    ):
        dataset = await seed.create_array_dataset(ctx, name, axes=axes, shapes=[shape])
        store = await _store(ctx, name, final=True)
        await ZarrStore.objects.filter(pk=store.pk).aupdate(shape=shape, chunks=shape)
        await models.DataArray.objects.filter(dataset=dataset).aupdate(store=store)
        made.append(dataset.pk)
    powers, image = made
    power = {
        "kind": "LOOKUP",
        "dataset": str(powers),
        "unit": "mW",
        "low": 1,
        "high": 9,
    }
    sold = {"nominal": {"wavelength": "488 nm"}, "manufacturer": "Coherent"}
    await _state(
        ctx,
        str(image),
        recordedWith=widefield({"blue": sold}),
        recording=hold(of("LASER", "blue", power=power), do=[read("left")]),
        stated=[claim("PINHOLE_AIRY", {"kind": "CONSTANT", "number": 1})],
        startedAt="2026-03-01T10:00:00+01:00",
    )
    return powers, image


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_recording_is_signed_and_made_again(
    authenticated_context: HttpContext,
) -> None:
    """With its instrument, what the parts are sold as, and the dataset a value is read from."""
    ctx = authenticated_context
    powers, image = await _recorded(ctx)
    before = await models.Recording.objects.select_related("instrument").aget()
    assert before.instrument is not None
    signed = await _export(ctx, image)
    nodes = {
        entry.node.kind.removeprefix("@mikro/"): entry
        for entry in spec.Manifest.model_validate_json(signed.body()).entries
        if entry.node
    }
    recording, instrument = nodes["recording"].node, nodes["instrument"]
    assert recording is not None and instrument.node is not None
    assert recording.fields["started_at"] == "2026-03-01T09:00:00+00:00"
    (setting,) = recording.fields["root"]["settings"]
    assert setting["power"]["dataset"] == "lookup-0"
    (part,) = instrument.labels["parts"]
    assert (part["key"], part["manufacturer"]) == ("laser-7", "Coherent")

    # Held here already, nothing said of it is touched.
    held = await _commit(ctx, signed)
    assert {entry["outcome"] for entry in held.values()} == {"HELD", "SKIPPED"}

    await models.ArrayDataset.objects.filter(pk=image).adelete()
    await models.ArrayDataset.objects.filter(pk=powers).adelete()
    await models.Instrument.objects.all().adelete()
    await models.Part.objects.all().adelete()
    done = await _commit(ctx, signed, "image", "powers")
    assert {entry["outcome"] for entry in done.values()} == {"CREATED"}, done

    after = await models.Recording.objects.select_related(
        "instrument", "dataset"
    ).aget()
    assert after.instrument is not None and after.dataset is not None
    assert after.instrument.graph == before.instrument.graph
    assert (after.stated, after.started_at) == (before.stated, before.started_at)
    lookup = await models.RecordingLookup.objects.select_related("dataset").aget()
    assert (lookup.dataset.name, after.dataset.name) == ("powers", "image")
    assert after.root["settings"][0]["power"]["dataset"] == str(lookup.dataset.pk)
    laser = await models.Part.objects.aget(key="laser-7")
    assert laser.nominal and laser.manufacturer == "Coherent"
    # It is found by it, and exported again it is the same, down to the digest.
    assert await models.RecordedValue.objects.filter(name="LASER.wavelength").aexists()
    again = await _export(ctx, after.dataset.pk)
    entries = spec.Manifest.model_validate_json(again.body()).entries
    assert nodes["recording"].digest in {entry.digest for entry in entries}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_what_a_recording_reads_is_not_disclosed_past_the_cut(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    _, image = await _recorded(ctx)
    signed = spec.Manifest.model_validate_json((await _export(ctx, image, up=0)).body())
    shown = sorted(e.node.kind for e in signed.entries if e.node)
    assert shown == ["@mikro/arraydataset", "@mikro/instrument", "@mikro/recording"]
    assert sum(entry.node is None for entry in signed.entries) == 1
