"""Channel labelling (RFC-13): what a channel shows is computed from stains, never stored."""

import pytest
from kante.context import HttpContext

from core import models as core_models
from mikro_server.schema import schema
from tests import seed

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
PROTOCOL = (
    "mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { id } }"
)
EVENT = "mutation V($input: RecordProtocolEventInput!) { recordProtocolEvent(input: $input) { id } }"
INSTANCE = "mutation M($input: CreateInstanceMentionInput!) { createInstanceMention(input: $input) { id } }"
CLASS = "mutation C($input: CreateClassMentionInput!) { createClassMention(input: $input) { id } }"
READ = """
query R($d: ID!) {
  channelLabelling(dataset: $d) {
    channels {
      index
      fluorophores { kind { key } source }
      shows { kind { key } source via { key } asserted }
      conflict
    }
  }
}
"""


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    return result.data


async def kind(ctx: HttpContext, key: str, **facts: object) -> str:
    data = await run(ctx, KIND, {"input": {"key": key, **facts}})
    return data["ensureEntityKind"]["id"]


async def _stained_stack(ctx: HttpContext) -> tuple[core_models.ArrayDataset, dict]:
    """Slice 3, stained chicken anti-MAP2 then goat anti-chicken AF488, imaged in c0 (488/520) and c1 ('DAPI')."""
    af488 = await kind(ctx, "AF488", excitationPeak="495 nm", emissionPeak="519 nm")
    dna = await kind(ctx, "DNA")
    await kind(ctx, "DAPI", excitationPeak="358 nm", emissionPeak="461 nm", targets=dna)
    chicken = await kind(ctx, "Chicken")
    map2 = await kind(ctx, "MAP2")
    await kind(ctx, "AntiMAP2", category="REAGENT", targets=map2, host=chicken)
    await kind(
        ctx,
        "GoatAntiChicken488",
        category="REAGENT",
        targets=chicken,
        fluorophore=af488,
    )

    async def entity(kind_key: str, name: str) -> str:
        data = await run(ctx, ENTITY, {"input": {"kindKey": kind_key, "name": name}})
        return data["createEntity"]["id"]

    slice_ = await entity("Slice", "Slice 3")
    primary = await entity("AntiMAP2", "lot 11")
    secondary = await entity("GoatAntiChicken488", "lot 22")
    staining = (
        await run(
            ctx,
            PROTOCOL,
            {
                "input": {
                    "name": "Immunostaining",
                    "roles": [
                        {"key": "subject", "kinds": ["Slice"], "min": 1, "max": 1},
                        {
                            "key": "reagent",
                            "categories": ["REAGENT"],
                            "min": 1,
                            "max": 4,
                        },
                    ],
                }
            },
        )
    )["createProtocol"]["id"]
    await run(
        ctx,
        EVENT,
        {
            "input": {
                "protocol": staining,
                "start": "2026-11-01T09:00:00Z",
                "participants": [
                    {"role": "subject", "entity": slice_},
                    {"role": "reagent", "entity": primary},
                    {"role": "reagent", "entity": secondary},
                ],
            }
        },
    )

    stack = await seed.create_array_dataset(ctx, "stained", shapes=[[2, 8, 8]])
    org = ctx.request.organization
    whole = await core_models.CoordinateAnchor.objects.acreate(
        dataset=stack, organization=org, coordinates={}
    )
    c0 = await core_models.CoordinateAnchor.objects.acreate(
        dataset=stack, organization=org, coordinates={"c": 0}
    )
    c1 = await core_models.CoordinateAnchor.objects.acreate(
        dataset=stack, organization=org, coordinates={"c": 1}
    )
    await core_models.OptikitState.objects.acreate(
        anchor=c0, state={"channel": {"excitation": 488_000, "emission": 520_000}}
    )
    await core_models.ChannelLabel.objects.acreate(anchor=c1, label="DAPI")
    await run(
        ctx,
        INSTANCE,
        {
            "input": {
                "verb": "MEASURES",
                "entity": slice_,
                "source": {"anchor": str(whole.pk)},
            }
        },
    )
    return stack, {"c0": c0, "gfap": await kind(ctx, "GFAP"), "secondary": secondary}


async def test_a_channel_shows_what_its_stain_binds(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    stack, _ = await _stained_stack(ctx)

    channels = (await run(ctx, READ, {"d": str(stack.pk)}))["channelLabelling"][
        "channels"
    ]

    assert channels[0]["fluorophores"] == [
        {"kind": {"key": "AF488"}, "source": "SPECTRUM"}
    ]
    assert channels[0]["shows"] == [
        {
            "kind": {"key": "MAP2"},
            "source": "DERIVED",
            "via": {"key": "AF488"},
            "asserted": False,
        }
    ], "the secondary passes on the primary whose host it binds"
    assert channels[1]["fluorophores"] == [{"kind": {"key": "DAPI"}, "source": "NAME"}]
    assert [s["kind"]["key"] for s in channels[1]["shows"]] == ["DNA"], (
        "a dye binds without an event"
    )


async def test_a_stored_label_the_stain_contradicts_is_reported(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    stack, said = await _stained_stack(ctx)
    source = {"anchor": str(said["c0"].pk)}
    await run(
        ctx,
        CLASS,
        {"input": {"verb": "LABELS", "kind": said["gfap"], "source": source}},
    )

    channels = (await run(ctx, READ, {"d": str(stack.pk)}))["channelLabelling"][
        "channels"
    ]
    assert "GFAP" in channels[0]["conflict"] and "MAP2" in channels[0]["conflict"]

    secondary_kind = await kind(ctx, "GoatAntiChicken488")
    refused = await schema.execute(
        CLASS,
        context_value=ctx,
        variable_values={
            "input": {"verb": "DETECTS", "kind": secondary_kind, "source": source}
        },
    )
    assert refused.errors and "no emission peak" in refused.errors[0].message
