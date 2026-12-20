# RFC-16: Vouched lineage, export and import

**Status:** Proposed (December 2026). Phase 0 released (arkitekt-datalayer 4.1.0); the rest not built.

Export a lineage tree with a signature from this instance. Import someone else's tree, check
it, and hang it under the data it was made from. A row brought in this way says who vouched
for it.

## Decided

- **The main case is someone else's analysis.** Their derived data attaches under our sources
  when the parent digests match. Publishing (a paper's lineage, verifiable offline) is the same
  mechanism.
- **Not a backup.** A bundle is a snapshot of claims: no history, users, permissions, comments or
  trash. pg_dump is the backup.
- **Bytes are never signed themselves.** A byte digest is recorded when the upload finishes.
  Export signs once, over a manifest that lists those digests.

## What is computed when

| what | when | stored |
|---|---|---|
| byte digest of a store | at `finish` (or owed to a job) | on the store |
| node digest of a row | when the row is created (parents exist first) | on the row |
| signature | at export, once, over the bundle's subjects | in the bundle (and the export log) |

The import side recomputes all of it from what was uploaded. Nothing in a bundle is taken on
trust except the signature.

## Phase 0: every store knows its bytes

**Released (2026-12-20):** arkitekt-datalayer 4.1.0 (migration `0005_store_digest`), and the mikro and elektro clients.

- **Every store kind** has `digest`, `digest_algorithm`, `digested_at`, `digest_newest_at` and
  `digest_final_at` on the base table (migration `0005_store_digest`, which moves the big-file
  columns without re-hashing). An `ObjectManifest` row (zlib'd `key\tsize\tetag\tdigest` lines)
  sits beside each store and is never loaded with it.
- **An object's digest** is `sha256-composite` (`arkitekt_datalayer.digest`). **A prefix store's**
  (zarr, sparse, fabriks, konnektion) is `sha256-manifest`: SHA-256 over sorted
  `<key>\t<object digest>\n` lines. The objects are the 16 MiB shards plus `zarr.json`; inner
  chunks are never hashed one by one.
- **Clients write with checksums.** `ChecksummedObjectStore` replaces zarr's obstore adapter:
  each object goes up in `part_size_for` parts (one request up to 8 MiB) with a SHA-256
  checksum. Without it, zarr took obstore's defaults (multipart above 5 MiB, no checksum).
  Parquet, media and big files use the same parts; fabriks/konnektion parts get the checksum
  and keep their library's part size. The server's own writes (`put_file`) send one too.
- **Finish:** one listing, a HEAD per object (32 in parallel), and the digests read off the
  store's verified checksums. Objects without one are streamed only when the store is small
  (64 MiB). Stores over 256 objects are left to the job (256 HEADs cost ~0.3-0.5 s of boto3 at
  finish; 2,000 would be seconds). The listing `measured_size` used to make is reused.
- **`digest_stores`** (replaces `digest_bigfiles`; mikro, elektro, kraph and kuvert schedule it): first makes digests final (one listing each), then hashes what is owed, streaming
  only objects without a checksum.
- **Trust:** the client's checksum is never read. The object store verifies it on arrival and
  the server reads the store's value. A client that sends none only costs a server-side hash.
  `tests/test_store_digest.py` pins that RustFS refuses a wrong checksum (written, not run).
- **Hole, closed:** a grant cannot be revoked, so bytes can change until `upload_expires_at`. A
  digest is final only after that, when a listing shows the same keys, sizes and ETags and no
  `LastModified` newer than `digest_newest_at` (the store's own clock, so no skew). ETags alone
  would not do: MD5 collisions can be crafted. Export refuses a digest that isn't final.
- **Cost:** boto3 spends ~1-2 ms of Python per HEAD, so a 1 TB zarr (~65k shards) is a few
  minutes in the job (estimate, not measured).

## Phase 1: node digests

```
node_digest = sha256(JCS({
  kind, schema: 1,
  fields:  {…immutable fields only…},
  payload: "<algorithm>:<hex>",
  parents: [{digest, role, origin, key, shape}],   # the derivation edges, sorted
  task:    {app, release, action_hash, args},       # args: local ids replaced by digests
}))
```

- JCS (RFC 8785). The float, unit and enum spellings are fixed in arkitekt-spec with test vectors,
  so the Rust side gets the same digests.
- Editable fields (name, description, tags) are not part of the digest. They travel in the
  manifest, signed at export, and are ignored when matching.
- Kinds that grow (annotation collections, appended tables) have no digest of their own. An
  export pins one per revision instead.
- A `digest` column on the seven derived kinds, plus a backfill for existing rows. Matching joins
  on it, and a digest is reliably unique, so matching never merges anything by name.

## Phase 2: export

`exportLineage(roots: [ID!]!, cut: LineageCut, include: ExportInclude): LineageExport`

- The walk is the `derivedLineage` one: up to the roots, down as far as `cut` says.
- A cut ancestor becomes a **stub** (digest only). So does anything blinded. IDENTIFIABLE entities
  go out as their pseudonym.
- Envelope (DSSE):
  - subjects: the root digests;
  - predicate: instance, org, exporter, time, node count, stubs;
  - signed with the instance key (`INSTANCE.PRIVATE_KEY`);
  - `chain`: the coord's statement that the key belongs to this instance, so verifying works
    offline.
- The bundle has two layouts. **Thin**: the manifest and envelope, with data fetched from our
  stores through presigned URLs. **Full**: the same plus the stores, byte for byte (a zip, or an
  OCI artifact in lager).
- Every export is appended to a hash-chained `ExportLog`, so a backdated export shows.

## Phase 2b: other layouts (OME-Zarr)

The signature covers objects by digest, not by path, so an exporter may lay the same objects out
in another format and they stay verifiable.

- The manifest gains `files: {path: digest}` for the layout actually written. A verifier hashes
  every file in the tree and checks it against that map. A file missing from the map is
  unsigned.
- **Moved bytes are still the signed bytes.** For OME-Zarr, a level's ZarrStore becomes the array
  `<image>/<n>/`: its shards keep their relative keys (`c/…`) and their digests, unchanged.
- **New metadata is signed at export.** The group `zarr.json` with `ome.multiscales` (axes, and
  scale/translation from the level edges), `labels/`, and any rewritten array `zarr.json`
  (`dimension_names`) are written by the exporter. The same envelope covers them, as claims
  made by exporter version N from node X.
- **New bytes are a derivation.** Anything NGFF can't take as stored is a new node with a COMPUTED
  edge to the signed one, whose task is the exporter: an axis order other than
  t, c/custom, z, y, x; more than 5 dimensions; profile axes; another shard shape. A verifier
  sees "made from X by transposing", not a silent copy.
- The envelope sits beside the tree (`arkitekt/lineage.dsse.json`), never inside a signed file:
  a file cannot carry its own signature. The root `zarr.json` may point to it in an `arkitekt`
  attribute. OME readers ignore that.
- The same idea works for other targets: parquet tables stay as they are; RO-Crate wraps the
  tree with a PROV view of the manifest.
- Importing an OME-Zarr export is the same import, keyed on the manifest's digests, not on the
  layout.

## Phase 3: import

1. `planImport(bundle) → ImportPlan`:
   - verifies the signature and the chain against the org's trust store (roots an admin pinned;
     nothing is trusted on first use);
   - re-hashes every uploaded byte and recomputes every node digest;
   - lists which digests exist here already, which are new and which are stubs.
2. `commitImport(plan) → ImportReport`:
   - creates the new rows, with stores written byte for byte;
   - sets `vouched_by` on each row and edge;
   - attaches parents that match local digests to those rows.

```
Voucher
  envelope            verbatim, so anyone can verify it again
  signer_instance, signer_org, keyid, trust_root
  node_digest, revision
  verified_at, imported_by, imported_via_client
```

- Origins are kept: COMPUTED stays COMPUTED and JUDGED stays JUDGED. An imported root is
  `imported`, and its original root origin stays in the predicate.
- The foreign creator is kept as the voucher's string, not as a local user. Permissions are ours.
- Importing the same bundle twice is a no-op. Overlapping bundles share rows.
- `derivationKeys` hides imported keys unless asked (`vouched: true`).
- A stub is filled when a later bundle brings that digest.

## Phase 4: chains and reproduction

- Instance B exports what it built on A's nodes. Its nodes name A's by digest, and B signs only
  its own. `vouchedBy` is a list along the path.
- Rerunning a COMPUTED edge here (same action hash and release) and matching the output digest
  adds a `reproduced_by` voucher, signed by us. A JUDGED edge cannot be rerun.

## Schema sketch

```graphql
type Voucher { signerInstance, signerOrg, keyid, trustRoot, nodeDigest, revision, verifiedAt, importedBy, reproduced: Boolean! }
ArrayDataset.vouchedBy: [Voucher!]!      # and the other six kinds, LineageEdge
ArrayDataset.digest: String              # node digest
exportLineage(...) / planImport(bundle: Upload!) / commitImport(plan: ID!)
```

Client: `mikro.export_lineage(roots, path, full=True)` and `mikro.import_lineage(path)`.

## Open questions

1. **What is signed:** recorded-as provenance only, or also claims about origin quality
   (measured on a specific instrument)?
2. **Trust roots:** the hub coord, per org, or both, with admins pinning other hubs?
3. **Bytes or logical content:** byte-identical stores (proposed) break when an importer
   re-chunks. A logical digest survives that but costs a full decode.
4. **Editing imported rows:** read-only, or a voucher pinned to a revision with "changed since
   import" (proposed, reuses ProvenanceField history)?
5. **Scope:** datasets and derivation edges only, or entities, events and protocols too (RFC-15's
   `madeFrom` graph, blinding)?
6. Collections that grow: a pinned revision per export, or a sealed state that refuses appends?
7. OME-Zarr target: NGFF 0.5 (5D, fixed axis order) or 0.6 (RFC-5 coordinate systems, closer
   to mikro's spaces and edges, so fewer derived copies)? Not checked against the specs yet.

Prior art: in-toto/SLSA (statements), DSSE (envelope), C2PA (chained manifests), RO-Crate
(layout), git (hash tree with parents).
