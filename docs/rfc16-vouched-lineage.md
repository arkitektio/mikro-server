# RFC-16: Vouched lineage, export and import

**Status:** In progress (December 2026).

- Released: Phase 0 (arkitekt-datalayer 4.1.0); the statement, manifest and envelope format
  (`arkitekt_spec.vouch`, arkitekt-spec 14.12).
- Released (mikro-server 17.3, 17.4): `lineageManifest` and `exportLineage` for datasets,
  tables, sparse data, scalars, meshes, networks, fixtures and files (`core/logic/vouch.py`,
  `LineageExport`); `trustHub` and `planImport`.
- Released (17.5): `commitImport` for array datasets made from nothing or from other array
  datasets (`LineageImport`, `Attestation`).
- Built: pyramid levels, anchors with their recorded metadata, recordings and instruments as
  nodes of their own, exported and imported.
- Not built: import of the other kinds, placements in a statement, entities and events, drawing
  collections, full bundles and OME-Zarr, the coord's key statements, device signatures,
  reproduction, `vouchedBy`.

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
- **Identity is bytes.** A node digest uses the store's byte digest, never a logical one.
  Re-chunking or recompressing makes a new node with a COMPUTED edge to the original.
- **What is signed:** recorded provenance, plus the instrument and session facts of the root data
  (measuredWith, instrument), as recorded claims. No quality claims.
- **Trust:** each hub's coord certifies its instances' keys. An org admin pins which hubs' roots
  the org trusts. Nothing is trusted on first use.
- **Scope:** the full RFC-15 graph: data, derivation edges, entities, events and protocols, with
  blinding applied and IDENTIFIABLE entities as pseudonyms.
- **Imported rows stay editable.** Editable fields can change. The voucher stays pinned to the
  imported revision, and the row shows "changed since import" from ProvenanceField history.
  Immutable fields and bytes never change.
- **Growing and edited things pin a revision.** Annotation collections, appended tables and
  events (edited in place) have no lasting digest. An export digests the revision it sees, and
  a later export pins a newer one. An importer may hold both.
- **OME-Zarr target is NGFF 0.6** (RFC-5 coordinate systems), not 0.5.
- **Instrument facts live in the graph.** The MEASUREMENT event and its setup travel as nodes,
  and the root data names its measurement event as a parent. The predicate has no instrument
  field of its own.
- **Entities pin a revision at export,** like events: the digest covers kind, part_of, frame,
  reference and attributes at that revision. The name travels signed, outside the digest.
- **Protocols are digested per version:** document, roles, parameters, setup need, slots and
  duration. An event names its protocol version's digest.
- **Entities are never joined automatically.** An imported entity whose digest matches nothing
  stays its own row, even when it is clearly the same sample. A person may link it to a local
  one, and that link is recorded and signed on the next export.

## What is computed when

| what | when | stored |
|---|---|---|
| byte digest of a store | at `finish` (or owed to a job) | on the store |
| node digest of a row | at export, over the revision exported | in the bundle and the export log |
| signature | at export, once, over the bundle's subjects | in the bundle (and the export log) |

Only byte digests are computed ahead of time. A dataset keeps gaining anchors and edges after it
is made, and entities and events are edited in place, so every node digest is taken at export.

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
  `tests/test_store_digest.py` pins that RustFS refuses a wrong checksum.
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
  task:    {app, release, action_hash, args_hash},  # as koherent.Task recorded them
}))
```

- JCS (RFC 8785). The float, unit and enum spellings are fixed in arkitekt-spec with test vectors,
  so the Rust side gets the same digests.
- Editable fields (name, description, tags) are not part of the digest. They travel in the
  manifest, signed at export, and are ignored when matching.
- Kinds that grow or are edited in place (annotation collections, appended tables, events) have
  no digest of their own. An export pins one per revision instead.
- No `digest` column and no backfill: a node digest exists only in a bundle, the export log and
  a voucher.
- **A node's signed part must be computable by a client:** from the input it sent plus its
  parents' digests, with no server-assigned id. That keeps client signing possible (below).
  Store digests are already on the GraphQL store types.
- `args_hash` is hashed over local ids, so it is a recorded value and does not match across
  instances. Reproduction (Phase 4) needs rekuest to hash args with ids replaced by digests.
- `Entity` needs a `revision` counter like `Event`'s. A protocol version is the history row
  `Event.protocol_version` names (to confirm).
- Entity kinds travel as nodes too. An imported kind is never matched to a local one by name; a
  person maps it.
- A blinded stub's digest is salted, since a node with few fields could be guessed from its
  digest. The salt stays with the exporter.

## Phase 2: export

`exportLineage(roots: [ID!]!, cut: LineageCut, include: ExportInclude): LineageExport`

- The walk is the `derivedLineage` one: up to the roots, down as far as `cut` says.
- A cut ancestor becomes a **stub** (digest only). So does anything blinded. IDENTIFIABLE entities
  go out as their pseudonym.
- Envelope (DSSE):
  - subjects: the root digests;
  - predicate: instance, org, exporter, time, node count, stubs;
  - signed with the instance key (`INSTANCE.PRIVATE_KEY`);
  - `chain`: the coord's signed statement that the key belonged to this instance of this hub,
    from when to when, so verifying works offline. **Lok does not issue this yet:** it serves
    the current keys as a JWKS. It must also keep retired keys, or a bundle stops verifying
    when a key rotates.
- Export refuses a store whose byte digest is not final, so `digest_stores` must have run.
- The bundle has two layouts. **Thin**: the manifest and envelope, with data fetched from our
  stores through presigned URLs. **Full**: the same plus the stores, byte for byte (a zip, or an
  OCI artifact in lager).
- Every export is appended to a hash-chained `ExportLog`, so a backdated export shows. The log
  is ours, so only we would see it: the coord countersigns the log head now and then, which
  gives others a time to check against.

## Phase 2b: other layouts (OME-Zarr 0.6)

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
- **Coordinate systems map to mikro's spaces.** NGFF 0.6 (released 2026-09-14, RFC-5 adopted)
  lets an image declare several `coordinateSystems` in `attributes.ome.multiscales[i]`, and a
  `scene` group join images with transforms whose input and output name a system by
  `{name, path}`. Each mikro space becomes a named system, and each placement edge a scene
  transform. Readers MUST read identity, scale, translation and sequences of them, and SHOULD
  read mapAxis, affine, rotation and byDimension. Displacements and coordinates are optional.
  Two systems with the same axes are not the same system unless they have the same name and
  path, which matches mikro's rule.
- **What 0.6 still can't take, so it becomes a derivation.** Anything NGFF can't take as stored is
  a new node with a COMPUTED edge to the signed one, whose task is the exporter:
  - more than 5 dimensions (0.6 still allows 2 to 5);
  - other than 2 or 3 space axes (profile and 1D arrays);
  - an axis order other than time, then channel or one custom axis, then space;
  - levels that differ by more than scale and translation, or in dtype;
  - another shard shape.
  Axis names and units are free in 0.6, so mikro's names are kept.
- Not checked yet: the 0.6 labels section (read only as a summary), the JSON schemas, and which
  readers implement 0.6 today. 0.6 has no stated rule for vendor keys in `attributes`.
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
   - attaches parents to local rows by **byte digest of the store**, not by node digest: two
     labs' rows for one image never have the same node digest. The same source file's digest
     is the fallback. Independently converted copies whose bytes differ do not match.

A dataset is its level-0 bytes and how it was made. A pyramid level is a node made from it
(its bytes, with the method and the map on the step), and so is an anchor (its coordinates and
recorded facts: instrument states, metadata, label, segmentation, acquisition window). Either
can be left out or made again without the dataset's digest, or that of anything made from it,
changing. Histograms and display are computed or chosen, so they are not signed.

A recording is such a node too: its blocks, claims and times, made from what it is of and from
its instrument. A dataset it reads values from is a node of the bundle as well. The recording
calls it `lookup-0`, and the step of that name says which it is, so the statement holds no local
id. An instrument is its content. What its parts are sold as is not in that content and can be
corrected later, so it travels as the entry's `parts` label: signed, outside the digest. An
import makes the parts it does not know and leaves those it does as they are.

What counts as held: a root by its bytes alone. A derived node must also be the same step
(fields, map, slices) from parents held here, because equal bytes prove little: every empty
mask of one size is the same bytes. Two rows that state the same are one entry in a bundle.
Of several sources the step says which was `primary`, since parents are signed in digest order.

As built, the client drives it: it reads the plan, uploads the bytes of what is NEW through
the ordinary upload (which hashes them), and calls `commitImport(envelope, stores)` naming
which store holds which payload digest. The server checks each store's own digest against the
payload, replays the creation from the signed statement, and then states the new node again:
it must say what was signed (same fields, bytes and steps, from the nodes standing for its
parents here), or the whole import is rolled back. The import is not what made the data, so a later
export of an imported node states the task its exporter signed, not the importing app.

```
Attestation
  kind                INSTANCE_EXPORT | DEVICE (later) | REPRODUCED (Phase 4)
  envelope            verbatim, so anyone can verify it again
  signer, signer_org, keyid, trust_root
  node_digest, revision
  verified_at, imported_by, imported_via_client
```

`vouchedBy` reads this list. One table for every kind of signer, so a device's signature needs
no new model.

- The org's pinned hub roots are a new table (`TrustedHub`): today a service trusts only its own
  hub's bundle.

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
  adds a REPRODUCED attestation, signed by us. A JUDGED edge cannot be rerun.

## Schema sketch

```graphql
type Attestation { kind, signer, signerOrg, keyid, trustRoot, nodeDigest, revision, verifiedAt, importedBy }
ArrayDataset.vouchedBy: [Attestation!]!  # and the other six kinds, entities, events, LineageEdge
exportLineage(...) / planImport(bundle: Upload!) / commitImport(plan: ID!)
```

Client: `mikro.export_lineage(roots, path, full=True)` and `mikro.import_lineage(path)`.

## What a verified bundle says

It proves:

- **Integrity:** the bytes and rows are the ones signed.
- **Attribution:** an instance that a pinned hub vouched for signed them.
- **Structure:** each node names its parents by digest, so nothing was re-parented or swapped.

It does not prove:

- **Truth.** The server is the only signer. Whoever runs it or holds its key can make up rows,
  tasks, times and origins. The signature means "this instance says so".
- **Completeness.** An exporter may cut, or leave siblings out (the runs that failed).
- **Freshness.** A bundle cannot be retracted and a key cannot be revoked.
- **Who uploaded, and on what.** The user, client and instrument are what the server recorded.

## Later: device signatures

The app at the instrument signs what it made, and the export covers that signature too.

- **Key:** one Ed25519 key per device, enrolled with Lok and certified by the coord like an
  instance key. Per device, not per login (Lok gives a fresh login a new client id today).
- **Signed:** the store's byte digest, which the client can compute from the SHA-256 it already
  sends with each object, and the canonical JSON of its create input, with device, release,
  task and its clock.
- **Sent** as its own envelope after `finish` (`attest(dataset, envelope)`). The server keeps it
  verbatim as a DEVICE attestation and signs the time it arrived.
- **Adds:** the server can no longer change or invent acquired data unseen. An analysis agent
  signing its output the same way gives a COMPUTED edge a signer other than the server.
- **Does not add:** that the instrument imaged it (a software key can be copied unless it sits
  in a TPM), or anything the client did not send (edges and derived facts stay the server's).
- Needs the canonical JSON rules in arkitekt-spec, with test vectors for the Python, Rust and
  Kotlin runtimes.

## Open questions

1. Which readers open 0.6 scenes today (napari, ome-zarr-py, ngff-zarr, neuroglancer,
   Fiji/MoBIE). If few do, should the exporter also write a 0.5-readable copy of each image?
2. Where the `arkitekt` pointer to the envelope goes, given 0.6 says nothing about vendor keys.
3. Retraction: how an exporter withdraws a bundle, and how a hub revokes a key.
4. Whether `Event.protocol_version` is a history row that can be digested as it stands.

Prior art: in-toto/SLSA (statements), DSSE (envelope), C2PA (chained manifests), RO-Crate
(layout), git (hash tree with parents).
