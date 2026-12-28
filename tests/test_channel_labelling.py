"""Channel labelling (RFC-13): what a channel shows is computed from stains, never stored."""

import pytest
from kante.context import HttpContext

from core import models as core_models
from entity import spectra
from entity.labelling import Behaviours, reaches
from mikro_server.schema import schema
from tests import seed
from tests.test_recording import _state, cut, edge, hold, loop, of, q, read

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
    dyes { kind { key } events { start } carriedBy { name } }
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


async def lit(
    ctx: HttpContext,
    dataset: core_models.ArrayDataset,
    *channels: tuple[int, int, int],
    sold: str | None = None,
) -> None:
    """Record a dataset: per channel the laser line and the band its detector saw, in nm. ``sold``: the key of the first laser's part."""
    elements: list[dict] = [{"kind": "SAMPLE", "id": "sample"}]
    edges, reads = [], []
    for index, (line, low, high) in enumerate(channels):
        laser, band, eye = f"laser{index}", f"band{index}", f"eye{index}"
        source = {
            "kind": "LASER",
            "id": laser,
            "nominal": {"wavelength": f"{line} nm"},
        }
        if sold and index == 0:
            source["identifiers"] = [{"scope": "PRODUCT", "value": sold}]
        elements += [
            source,
            {"kind": "FILTER", "id": band},
            {"kind": "DETECTOR", "id": eye},
        ]
        edges += [
            edge(laser, "sample", "EXCITATION"),
            edge("sample", band, "EMISSION"),
            edge(band, eye, "EMISSION"),
        ]
        reads.append(
            hold(
                of("LASER", laser, power=q("1 mW")),
                of("FILTER", band, bandMin=q(f"{low} nm"), bandMax=q(f"{high} nm")),
                do=[read(eye, gives=["x"], into=[cut("c", index, index + 1)])],
            )
        )
    await _state(
        ctx,
        str(dataset.pk),
        recordedWith={"elements": elements, "edges": edges},
        recording=loop("y", how="IN_TURN", do=reads),
    )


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
    """Slice 3, stained chicken anti-MAP2 then goat anti-chicken AF488, imaged in c0 (its light), c1 (DAPI's, which nothing applied) and c2, of which nobody said how."""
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
                        {
                            "key": "subject",
                            "kinds": [slice_kind],
                            "min": 1,
                            "max": 1,
                            "madeFrom": ["reagent"],
                        },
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
    # Named the wrong way round: names decide nothing.
    await core_models.ChannelLabel.objects.acreate(anchor=c0, label="DAPI")
    await core_models.ChannelLabel.objects.acreate(anchor=c1, label="AF488")
    await lit(ctx, stack, (488, 500, 550), (405, 430, 470))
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

    labelling = (await run(ctx, READ, {"d": str(stack.pk)}))["channelLabelling"]
    channels = labelling["channels"]

    assert labelling["dyes"] == [
        {
            "kind": {"key": "AF488"},
            "events": [{"start": "2026-11-01T09:00:00+00:00"}],
            "carriedBy": [],
        }
    ], "put on once, in the secondary; DAPI is known but not on the slice"
    assert channels[0]["fluorophores"] == [
        {"kind": {"key": "AF488"}, "source": "SPECTRUM"}
    ]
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
    assert channels[1]["fluorophores"] == channels[1]["candidates"] == [], (
        "nothing applied DAPI to the slice, and AF488 is not seen in its light"
    )
    assert channels[2]["fluorophores"] == channels[2]["candidates"] == [], (
        "the one dye on the sample is c0's"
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


async def test_the_light_decides_between_the_dyes_on_a_sample() -> None:
    """Dataset 1111 (Alexa 488 and 568 at 488 and 543.5 nm): 34 nm off its peak, 568 is still the one."""
    dyes = {
        488: [spectra.Spectrum.of(495_000, 519_000)],
        568: [spectra.Spectrum.of(578_000, 603_000)],
    }

    def light(nm: float, low: float, high: float) -> spectra.Light:
        return spectra.Light(
            (spectra.Lit(f"{nm} nm laser", nm),), (spectra.Band(low, high),)
        )

    def shown(lights: list[spectra.Light | None], among: dict) -> list[int | None]:
        return [
            m.shows.dye if m.shows else None for m in spectra.match(lights, among, {})
        ]

    lights: list[spectra.Light | None] = [light(488, 510, 560), light(543.5, 565, 615)]
    assert shown(lights, dyes) == [488, 568]
    # Nobody said which light: both stay possible.
    [unsaid] = spectra.match([None], dyes, {})
    assert unsaid.shows is None and {f.dye for f in unsaid.candidates} == {488, 568}


async def test_a_curve_is_kept_beside_the_peaks(
    authenticated_context: HttpContext,
) -> None:
    """Ensuring a dye again adds its curves, and without them changes nothing; a second fluorescence is never made."""
    ctx = authenticated_context
    peaks = {"excitation": "495 nm", "emission": "519 nm"}
    curve = [
        {"wavelength": "519 nm", "value": 50.0},
        {"wavelength": "500 nm", "value": 10.0},
        {"wavelength": "560 nm", "value": -1.0},
    ]
    await kind(ctx, "AF488", "REAGENT", behaviours=[{"fluoresces": peaks}])
    measured = {**peaks, "emissionCurve": curve}
    await kind(ctx, "AF488", "REAGENT", behaviours=[{"fluoresces": measured}])
    dye = await kind(ctx, "AF488", "REAGENT", behaviours=[{"fluoresces": peaks}])

    asked = "query K($id: ID!) { entityKind(id: $id) { behaviours { excitationCurve { value } emissionCurve { wavelength value } } } }"
    assert (await run(ctx, asked, {"id": dye}))["entityKind"]["behaviours"] == [
        {
            "excitationCurve": None,
            "emissionCurve": [
                {"wavelength": "500 nm", "value": 0.2},
                {"wavelength": "519 nm", "value": 1.0},
                {"wavelength": "560 nm", "value": 0.0},
            ],
        }
    ]


async def test_each_state_of_a_dye_is_seen_in_its_own_channel(
    authenticated_context: HttpContext,
) -> None:
    """Dendra2: matched green, it is still the one in the red channel. Said without its state, a fluorescence keeps it."""
    ctx = authenticated_context
    green = {"excitation": "490 nm", "emission": "507 nm"}
    red = {"excitation": "553 nm", "emission": "573 nm"}
    said = [{**green, "state": "green"}, {**red, "state": "red"}]
    states = [{"key": "green"}, {"key": "red", "description": "after 405 nm light"}]
    glows = [{"fluoresces": one} for one in said]
    await kind(ctx, "Dendra2", "REAGENT", states=states, behaviours=glows)
    curve = [{"wavelength": "507 nm", "value": 1}, {"wavelength": "560 nm", "value": 0}]
    again = [{"fluoresces": {**green, "emissionCurve": curve}}]
    dye = await kind(ctx, "Dendra2", "REAGENT", behaviours=again)

    asked = "query K($id: ID!) { entityKind(id: $id) { states { key label } behaviours { state emissionCurve { value } } } }"
    assert (await run(ctx, asked, {"id": dye}))["entityKind"] == {
        "states": [{"key": "green", "label": "green"}, {"key": "red", "label": "red"}],
        "behaviours": [
            {"state": "green", "emissionCurve": [{"value": 1.0}, {"value": 0.0}]},
            {"state": "red", "emissionCurve": None},
        ],
    }

    dyes = {
        1: [
            spectra.Spectrum.of(490_000, 507_000, state="green"),
            spectra.Spectrum.of(553_000, 573_000, state="red"),
        ]
    }
    lights: list[spectra.Light | None] = [
        spectra.Light((spectra.Lit("laser", nm),), (spectra.Band(low, high),))
        for nm, low, high in ((488, 500, 540), (561, 575, 625))
    ]
    seen = [m.shows.glow if m.shows else None for m in spectra.match(lights, dyes, {})]
    assert seen == [(1, "green"), (1, "red")]
