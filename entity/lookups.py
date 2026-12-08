"""Search public databases for an entry to name a kind by: PubChem, UniProt, FPbase, Antibody Registry.

Read only: answers are cached for a day; nothing is stored until a kind is ensured with one.
"""

import asyncio
import dataclasses
import hashlib
import urllib.parse
from collections.abc import Awaitable, Callable

import aiohttp
from django.core.cache import cache

from entity import enums

S = enums.KindSource
TIMEOUT = aiohttp.ClientTimeout(total=15)
TTL = 24 * 3600
NM = 1000  # pm per nm
FPBASE = "https://www.fpbase.org/graphql/"


@dataclasses.dataclass
class Candidate:
    source: enums.KindSource
    accession: str
    label: str
    description: str | None = None
    smiles: str | None = None
    formula: str | None = None
    molecular_weight: float | None = None
    excitation_peak: int | None = None
    emission_peak: int | None = None
    organism: str | None = None
    host: str | None = None
    target: str | None = None
    conjugate: str | None = None

    @property
    def url(self) -> str:
        return url_of(self.source, self.accession)


def url_of(source: enums.KindSource, accession: str) -> str:
    """The entry's page."""
    quoted = urllib.parse.quote(accession)
    if source == S.PUBCHEM:
        return f"https://pubchem.ncbi.nlm.nih.gov/compound/{quoted}"
    if source == S.UNIPROT:
        return f"https://www.uniprot.org/uniprotkb/{quoted}/entry"
    if source == S.FPBASE:
        if accession.startswith("dye/"):
            return (
                f"https://www.fpbase.org/spectra/?s={urllib.parse.quote(accession[4:])}"
            )
        return f"https://www.fpbase.org/protein/{quoted}/"
    return f"https://www.antibodyregistry.org/AB_{quoted}"


async def _get(session: aiohttp.ClientSession, url: str) -> dict | None:
    async with session.get(url) as response:
        if response.status == 404:
            return None
        response.raise_for_status()
        return await response.json(content_type=None)


async def _fpbase(session: aiohttp.ClientSession, query: str) -> dict:
    async with session.post(FPBASE, json={"query": query}) as response:
        response.raise_for_status()
        return (await response.json(content_type=None))["data"]


def _pm(nm: float | None) -> int | None:
    return round(nm * NM) if nm else None


async def _pubchem(
    session: aiohttp.ClientSession, search: str, limit: int
) -> list[Candidate]:
    """Autocomplete names, then each name's first compound with its properties.

    At most four names: PubChem allows about five requests a second and answers a burst with 503.
    A name that fails is skipped, not the search.
    """
    base = "https://pubchem.ncbi.nlm.nih.gov/rest"
    quoted = urllib.parse.quote(search, safe="")
    names = await _get(
        session, f"{base}/autocomplete/compound/{quoted}/json?limit={limit}"
    )
    terms = (names or {}).get("dictionary_terms", {}).get("compound", [])
    terms = [search, *(t for t in terms if t.lower() != search.lower())][
        : min(limit, 4)
    ]
    fields = "Title,MolecularFormula,MolecularWeight,SMILES,IUPACName"

    async def one(term: str) -> dict | None:
        url = f"{base}/pug/compound/name/{urllib.parse.quote(term, safe='')}/property/{fields}/JSON"
        try:
            found = await _get(session, url)
        except aiohttp.ClientResponseError:
            return None
        rows = (found or {}).get("PropertyTable", {}).get("Properties", [])
        return rows[0] if rows else None

    seen, out = set(), []
    for row in await asyncio.gather(*(one(t) for t in terms)):
        if row is None or row["CID"] in seen:
            continue
        seen.add(row["CID"])
        out.append(
            Candidate(
                S.PUBCHEM,
                str(row["CID"]),
                row.get("Title") or row.get("IUPACName") or str(row["CID"]),
                description=row.get("IUPACName"),
                smiles=row.get("SMILES"),
                formula=row.get("MolecularFormula"),
                molecular_weight=float(row["MolecularWeight"])
                if row.get("MolecularWeight")
                else None,
            )
        )
    return out


async def _uniprot(
    session: aiohttp.ClientSession, search: str, limit: int
) -> list[Candidate]:
    """Reviewed entries first: a gene name finds its protein in each organism."""
    query = urllib.parse.quote(f"({search}) AND reviewed:true")
    fields = "accession,protein_name,gene_primary,organism_name"
    found = await _get(
        session,
        f"https://rest.uniprot.org/uniprotkb/search?query={query}&fields={fields}&size={limit}&format=json",
    )
    out = []
    for row in (found or {}).get("results", []):
        names = row.get("proteinDescription", {}).get("recommendedName", {})
        protein = names.get("fullName", {}).get("value")
        genes = [
            g["geneName"]["value"] for g in row.get("genes", []) if "geneName" in g
        ]
        organism = row.get("organism", {})
        out.append(
            Candidate(
                S.UNIPROT,
                row["primaryAccession"],
                genes[0] if genes else protein or row["primaryAccession"],
                description=protein,
                organism=organism.get("commonName") or organism.get("scientificName"),
            )
        )
    return out


async def _fpbase_dyes(session: aiohttp.ClientSession) -> list[dict]:
    """FPbase's dyes cannot be searched by name: fetch all once a day, filter here."""
    dyes = await cache.aget("kind-lookup:fpbase-dyes")
    if dyes is None:
        dyes = (await _fpbase(session, "{ dyes { slug name exMax emMax } }"))["dyes"]
        await cache.aset("kind-lookup:fpbase-dyes", dyes, TTL)
    return dyes


async def _fpbase_search(
    session: aiohttp.ClientSession, search: str, limit: int
) -> list[Candidate]:
    """Fluorescent proteins by name, then dyes."""
    name = search.replace("\\", "").replace('"', "")
    query = (
        f'{{ allProteins(name_Icontains: "{name}", first: {limit}) '
        "{ edges { node { slug name defaultState { exMax emMax } } } } }"
    )
    proteins = (await _fpbase(session, query))["allProteins"]["edges"]
    out = [
        Candidate(
            S.FPBASE,
            p["slug"],
            p["name"],
            description="Fluorescent protein",
            excitation_peak=_pm((p.get("defaultState") or {}).get("exMax")),
            emission_peak=_pm((p.get("defaultState") or {}).get("emMax")),
        )
        for p in (e["node"] for e in proteins)
    ]
    wanted = search.lower()
    for dye in await _fpbase_dyes(session):
        if wanted in dye["name"].lower():
            out.append(
                Candidate(
                    S.FPBASE,
                    f"dye/{dye['slug']}",
                    dye["name"],
                    description="Dye",
                    excitation_peak=_pm(dye.get("exMax")),
                    emission_peak=_pm(dye.get("emMax")),
                )
            )
    # Exact names first: "DAPI" before "DAPI-like".
    out.sort(key=lambda c: (c.label.lower() != wanted, len(c.label)))
    return out[:limit]


async def _antibody_registry(
    session: aiohttp.ClientSession, search: str, limit: int
) -> list[Candidate]:
    """Full text over name, target, vendor and catalogue number; the accession is the RRID's number."""
    query = urllib.parse.quote(search)
    found = await _get(
        session,
        f"https://www.antibodyregistry.org/api/fts-antibodies?q={query}&page=1&size={limit}",
    )
    out = []
    for row in (found or {}).get("items", []):
        vendor = " ".join(
            x for x in (row.get("vendorName"), row.get("catalogNum")) if x
        )
        out.append(
            Candidate(
                S.ANTIBODY_REGISTRY,
                str(row["abId"]),
                row.get("abName") or f"AB_{row['abId']}",
                description=vendor or None,
                host=row.get("sourceOrganism"),
                target=row.get("abTarget"),
                conjugate=row.get("productConjugate"),
            )
        )
    return out


SEARCHES: dict[
    enums.KindSource,
    Callable[[aiohttp.ClientSession, str, int], Awaitable[list[Candidate]]],
] = {
    S.PUBCHEM: _pubchem,
    S.UNIPROT: _uniprot,
    S.FPBASE: _fpbase_search,
    S.ANTIBODY_REGISTRY: _antibody_registry,
}


async def lookup(
    source: enums.KindSource, search: str, limit: int = 8
) -> list[Candidate]:
    """Entries matching ``search``; the same question within a day is answered from the cache."""
    search = search.strip()
    if len(search) < 2:
        return []
    limit = max(1, min(limit, 20))
    digest = hashlib.sha1(
        f"{source.value}|{search.lower()}|{limit}".encode()
    ).hexdigest()
    key = f"kind-lookup:{digest}"
    cached = await cache.aget(key)
    if cached is not None:
        return cached
    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
            found = await SEARCHES[source](session, search, limit)
    except (aiohttp.ClientError, TimeoutError) as error:
        raise ValueError(
            f"{source.value} did not answer ({error}); try again"
        ) from error
    await cache.aset(key, found, TTL)
    return found
