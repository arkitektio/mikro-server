"""Channel labelling (RFC-13): what a channel shows is computed from stains, never stored."""

import pytest
from kante.context import HttpContext

from core import models as core_models
from entity import labelling, models
from entity.labelling import Behaviours, reaches
from mikro_server.schema import schema
from tests import seed

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
PROTOCOL = (
    "mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { id } }"
)
EVENT = "mutation V($input: RecordEventInput!) { recordEvent(input: $input) { id } }"
INSTANCE = "mutation M($input: CreateInstanceMentionInput!) { createInstanceMention(input: $input) { id } }"
CLASS = "mutation C($input: CreateClassMentionInput!) { createClassMention(input: $input) { id } }"
READ = """
query R($d: ID!) {
  channelLabelling(dataset: $d) {
    channels {
      index
      fluorophores { kind { key } source }
      shows { kind { key } source via { key } path { key } asserted }
      candidates { key }
      conflict
    }
  }
}
"""


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def kind(
    ctx: HttpContext,
    key: str,
    category: str,
    glows: tuple[str, str] | None = None,
    binds: tuple[str, ...] = (),
    bears: tuple[str, ...] = (),
    **facts: object,
) -> str:
    behaviours: list[dict[str, str | dict[str, str]]] = [{"binds": k} for k in binds]
    behaviours.extend({"bears": k} for k in bears)
    if glows:
        behaviours.append(
            {"fluoresces": {"excitation": glows[0], "emission": glows[1]}}
        )
    if behaviours:
        facts["behaviours"] = behaviours
    given = {"key": key, "category": category, **facts}
    data = await run(ctx, KIND, {"input": given})
    return data["ensureEntityKind"]["id"]


async def _stained_stack(ctx: HttpContext) -> tuple[core_models.ArrayDataset, dict]:
    """Slice 3, stained chicken anti-MAP2 then goat anti-chicken AF488, imaged in c0 ('AF488'), c1 ('DAPI') and c2, which nobody named."""
    af488 = await kind(ctx, "AF488", "REAGENT", glows=("495 nm", "519 nm"))
    dna = await kind(ctx, "DNA", "STRUCTURE")
    await kind(ctx, "DAPI", "REAGENT", glows=("358 nm", "461 nm"), binds=(dna,))
    chicken_igg = await kind(ctx, "ChickenIgG", "STRUCTURE")
    map2 = await kind(ctx, "MAP2", "STRUCTURE")
    await kind(ctx, "AntiMAP2", category="REAGENT", binds=(map2,), bears=(chicken_igg,))
    await kind(
        ctx,
        "GoatAntiChicken488",
        category="REAGENT",
        binds=(chicken_igg,),
        bears=(af488,),
    )

    async def entity(kind_key: str, name: str) -> str:
        data = await run(ctx, ENTITY, {"input": {"kindKey": kind_key, "name": name}})
        return data["createEntity"]["id"]

    slice_kind = await kind(ctx, "Slice", category="SPECIMEN")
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
                        {"key": "subject", "kinds": [slice_kind], "min": 1, "max": 1},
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

    stack = await seed.create_array_dataset(ctx, "stained", shapes=[[3, 8, 8]])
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
    await core_models.ChannelLabel.objects.acreate(anchor=c0, label="AF488")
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
    return stack, {
        "c0": c0,
        "gfap": await kind(ctx, "GFAP", "STRUCTURE"),
        "secondary": secondary,
    }


async def test_a_channel_shows_what_its_stain_binds(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    stack, _ = await _stained_stack(ctx)

    channels = (await run(ctx, READ, {"d": str(stack.pk)}))["channelLabelling"][
        "channels"
    ]

    assert channels[0]["fluorophores"] == [{"kind": {"key": "AF488"}, "source": "NAME"}]
    assert channels[0]["shows"] == [
        {
            "kind": {"key": "MAP2"},
            "source": "DERIVED",
            "via": {"key": "AF488"},
            "path": [
                {"key": "AF488"},
                {"key": "GoatAntiChicken488"},
                {"key": "AntiMAP2"},
            ],
            "asserted": False,
        }
    ], "the secondary binds the IgG the primary bears"
    assert channels[1]["fluorophores"] == [{"kind": {"key": "DAPI"}, "source": "NAME"}]
    assert channels[1]["shows"] == [], (
        "nothing applied DAPI to the slice: named, but it shows nothing"
    )
    assert channels[2]["fluorophores"] == []
    assert channels[2]["candidates"] == [{"key": "AF488"}], (
        "nobody said which it is: what glows on the sample is offered"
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

    secondary_kind = await kind(ctx, "GoatAntiChicken488", "REAGENT")
    refused = await schema.execute(
        CLASS,
        context_value=ctx,
        variable_values={
            "input": {"verb": "DETECTS", "kind": secondary_kind, "source": source}
        },
    )
    assert (
        refused.errors and "neither fluoresces nor stains" in refused.errors[0].message
    )


async def test_a_brightfield_picture_shows_what_its_stains_bind(
    authenticated_context: HttpContext,
) -> None:
    """An H&E slide in red, green and blue: every channel detects both stains, and shows what each binds."""
    ctx = authenticated_context
    chromatin = await kind(ctx, "Chromatin", "STRUCTURE")
    cytoplasm = await kind(ctx, "Cytoplasm", "STRUCTURE")
    hematoxylin_stains = {"stains": {"vector": [0.65, 0.70, 0.29]}}
    hematoxylin = await kind(
        ctx,
        "Hematoxylin",
        category="REAGENT",
        behaviours=[{"binds": chromatin}, hematoxylin_stains],
    )
    # Ensured again: the stored, normalized vector is the same behaviour, not a second one.
    await kind(ctx, "Hematoxylin", "REAGENT", behaviours=[hematoxylin_stains])
    await kind(
        ctx,
        "Eosin",
        category="REAGENT",
        behaviours=[{"binds": cytoplasm}, {"stains": {"absorbance": "525 nm"}}],
    )
    slide_kind = await kind(ctx, "Slide", category="SPECIMEN")

    async def entity(kind_key: str, name: str) -> str:
        data = await run(ctx, ENTITY, {"input": {"kindKey": kind_key, "name": name}})
        return data["createEntity"]["id"]

    slide = await entity("Slide", "Slide 1")
    protocol = (
        await run(
            ctx,
            PROTOCOL,
            {
                "input": {
                    "name": "H&E",
                    "roles": [
                        {"key": "subject", "kinds": [slide_kind], "min": 1, "max": 1},
                        {
                            "key": "reagent",
                            "categories": ["REAGENT"],
                            "min": 1,
                            "max": 2,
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
                "protocol": protocol,
                "start": "2026-11-01T09:00:00Z",
                "participants": [
                    {"role": "subject", "entity": slide},
                    {"role": "reagent", "entity": await entity("Hematoxylin", "lot 1")},
                    {"role": "reagent", "entity": await entity("Eosin", "lot 2")},
                ],
            }
        },
    )
    picture = await seed.create_array_dataset(ctx, "he", shapes=[[3, 8, 8]])
    org = ctx.request.organization
    whole = await core_models.CoordinateAnchor.objects.acreate(
        dataset=picture, organization=org, coordinates={}
    )
    for index, name in enumerate(("Red", "Green", "Blue")):
        anchor = await core_models.CoordinateAnchor.objects.acreate(
            dataset=picture, organization=org, coordinates={"c": index}
        )
        await core_models.ChannelLabel.objects.acreate(anchor=anchor, label=name)
    await run(
        ctx,
        INSTANCE,
        {
            "input": {
                "verb": "MEASURES",
                "entity": slide,
                "source": {"anchor": str(whole.pk)},
            }
        },
    )

    channels = (await run(ctx, READ, {"d": str(picture.pk)}))["channelLabelling"][
        "channels"
    ]

    for channel in channels:
        assert sorted(d["kind"]["key"] for d in channel["fluorophores"]) == [
            "Eosin",
            "Hematoxylin",
        ]
        assert {d["source"] for d in channel["fluorophores"]} == {"TRANSMITTED"}
        assert sorted(s["kind"]["key"] for s in channel["shows"]) == [
            "Chromatin",
            "Cytoplasm",
        ]
    read = "query K($id: ID!) { entityKind(id: $id) { stains behaviours { type stainVector } } }"
    stained = (await run(ctx, read, {"id": hematoxylin}))["entityKind"]
    assert stained["stains"]
    assert [
        b["stainVector"] for b in stained["behaviours"] if b["type"] == "STAINS"
    ] == [[0.6511, 0.7012, 0.2905]]


async def test_a_shared_bond_does_not_leak_between_stains() -> None:
    """Goat anti-mouse 488 and goat anti-rabbit 568 both bear GoatIgG; 488 must not reach rabbit's target."""
    af488, af568, mouse, rabbit, goat, a, b, gam, gar, anti_a, anti_b = range(1, 12)
    bonds = Behaviours()
    for subject, object_, verb in [
        (anti_a, a, "BINDS"),
        (anti_a, mouse, "BEARS"),
        (anti_b, b, "BINDS"),
        (anti_b, rabbit, "BEARS"),
        (gam, mouse, "BINDS"),
        (gam, goat, "BEARS"),
        (gam, af488, "BEARS"),
        (gar, rabbit, "BINDS"),
        (gar, goat, "BEARS"),
        (gar, af568, "BEARS"),
    ]:
        bonds.add(subject, verb, object_)
    applied = {k: {1} for k in (anti_a, anti_b, gam, gar)}

    found = reaches(af488, applied, set(), bonds)

    assert [(r.target, r.path) for r in found] == [(a, (af488, gam, anti_a))]


async def test_a_kind_keeps_its_structure_and_database_entries(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    dapi = await kind(
        ctx,
        "DAPI",
        "REAGENT",
        smiles="C1=CC(=CC=C1C2=CC3=C(N2)C=C(C=C3)C(=N)N)C(=N)N",
        identifiers=[{"source": "PUBCHEM", "accession": "2954"}],
    )
    await kind(
        ctx,
        "DAPI",
        "REAGENT",
        identifiers=[{"source": "FPBASE", "accession": "dye/dapi-default"}],
    )
    read = """
    query F($i: KindIdentifierInput!) {
      entityKinds(filters: { identifier: $i }) {
        smiles
        identifiers { source accession url }
      }
    }
    """
    found = (await run(ctx, read, {"i": {"source": "PUBCHEM", "accession": "2954"}}))[
        "entityKinds"
    ]
    assert len(found) == 1 and found[0]["smiles"].startswith("C1=CC")
    assert [i["source"] for i in found[0]["identifiers"]] == ["FPBASE", "PUBCHEM"], (
        "ensuring adds entries"
    )
    assert found[0]["identifiers"][1]["url"].endswith("/compound/2954")

    update = "mutation U($input: UpdateEntityKindInput!) { updateEntityKind(input: $input) { identifiers { source } } }"
    kept = await run(
        ctx,
        update,
        {
            "input": {
                "id": dapi,
                "identifiers": [{"source": "PUBCHEM", "accession": "2954"}],
            }
        },
    )
    assert kept["updateEntityKind"]["identifiers"] == [{"source": "PUBCHEM"}], (
        "updating replaces them"
    )


async def test_lookup_kinds_answers_through_the_schema(
    authenticated_context: HttpContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The resolver, not the network: a candidate's peaks leave as lengths, its url is derived."""
    from entity import enums, lookups

    async def found(session: object, search: str, limit: int) -> list:
        return [
            lookups.Candidate(
                enums.KindSource.FPBASE,
                "mcherry",
                "mCherry",
                excitation_peak=587_000,
                emission_peak=610_000,
            )
        ]

    monkeypatch.setitem(lookups.SEARCHES, enums.KindSource.FPBASE, found)
    query = """
    query L { lookupKinds(database: FPBASE, search: "mcherry-test") {
      accession label url emissionPeak
    } }
    """
    data = await run(authenticated_context, query, {})
    assert data["lookupKinds"] == [
        {
            "accession": "mcherry",
            "label": "mCherry",
            "url": "https://www.fpbase.org/protein/mcherry/",
            "emissionPeak": "610 nm",
        }
    ]


async def test_a_channel_name_spells_a_kind_on_whole_words_only() -> None:
    """Dataset 587's "Leica/ECFP" once detected a conjugate keyed "A": a substring of it."""
    conjugate = models.EntityKind(key="A", label="antiRBAlexa468")
    assert labelling._named(conjugate, "Leica/ECFP") is None
    assert labelling._named(models.EntityKind(key="ECFP", label="ECFP"), "Leica/ECFP")
    alexa = models.EntityKind(key="AF568", label="Alexa 568")
    assert labelling._named(alexa, "Leica/ALEXA 568") == "Alexa 568"
