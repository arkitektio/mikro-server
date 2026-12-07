# RFC-14: Atlases, and aligning samples to them

**Status:** Accepted (December 2026). Phases 1–2 built on the server, uncommitted: `atlas/`, the `CONSTANT` part, `tests/test_atlas.py`.

## Decided

- An **atlas is a bundle object**, not a space kind. Its frame stays a plain shared space found by
  `reference` (2026-10 decision: no ATLAS space type).
- **Structures are their own table**, not EntityKinds.
- **The annotation volume is a segmentation mask.** Its values are structure indices, and it keys the
  structure table the way any label mask keys its table (`docs/field-transforms-api.md`).
- **Every alignment tier is a Transformation.** There is no alignment row: an edge already has input,
  output, kind, provenance (`MadeWith`) and descriptors (`Described`: method, quality).
- **No hemisphere concept.** An atlas covers the whole brain. A side is a structure only when the atlas
  has one ("CA1, left" is its own index). A lateralised variant is a new bundle on the same frame,
  never a midline mask beside it, and never a `side` on a claim: an affine (a mirror, a registration
  across the midline) would leave such a flag wrong, while sided labels come out of the pixel route.
  The brainglobe importer's `--lateralize` numbers the sided trees 1.. under the unsided root, with
  `side` and the source id as table columns (GraphQL `Int` is 32-bit: no id arithmetic).
- **3D volumes first**: confocal stacks and MRI. True 2D images (rank-changing placement) are out of scope.

## The model

```
                       CONSTANT i = 382  (region tier)
  stack CS ───────────────────────────────────────────────▶ structure table CS (i)
     │                                                           ▲
     │ AFFINE / FIELD  (pixel tiers)                             │ FIELD, self (the mask's values)
     ▼                                SCALE 25 µm                │
  atlas frame CS ◀──────────────────────────────────── annotation volume CS
                 ◀── SCALE 25 µm ── template CS
```

New Django app `atlas/`. It depends on core only; core never imports it.

| Row | Holds |
|---|---|
| `Atlas` | `frame` → CoordinateSystem (PROTECT), `structures` → TableDataset (PROTECT), `name`, `version`, `source`, `reference` get-or-create |
| `AtlasVolume` | `atlas`, `dataset`, `role` (TEMPLATE, ANNOTATION), `resolution` |
| `AtlasStructure` | `atlas` (CASCADE), `index`, `acronym`, `name`, `color`, `parent` → self (part_of) |

- **The structure table** is an ordinary TableDataset. Columns: `i` (COORDINATE, `axisType: INDEX`),
  `acronym`, `name`, `color`, and `parent` (a plain column: a table cannot reference itself at creation). Its space is the **structure space**:
  one INDEX axis, one point per structure.
- **The annotation volume keys it** with the existing self-FIELD edge (volume CS → structure space).
  This already pays off with no server change: hovering an annotation layer in a scene returns the
  structure's row through `attributePlans`, and its `parent` hop up to `maxJoinDepth`.
- **`AtlasStructure` is the Postgres copy** of the same rows, for what a parquet cannot serve: the
  tree, search, the picker, and descendant filters. The importer writes both from one source, with
  `index` = `i`.
- **One frame, many atlases.** CCFv3 2017 and 2022 share a template, so both bundles point at one frame.
  Each has its own structure table and annotation volume.
- **Resolutions share the frame.** 10/25/50 µm volumes are datasets in one atlas, each registered into
  the frame by a scale. brainglobe ships them as separate atlases; the importer merges them.

## Tiers

| Tier | Edge | Output |
|---|---|---|
| region | `BY_DIMENSION` with a `CONSTANT` part: `i = 382` | structure space |
| affine | `AFFINE` (or any affine-family kind) | atlas frame |
| deformable | `BY_DIMENSION` with a `FIELD` part (composed field), plus a reverse edge frame → sample | atlas frame, and back |

The input is the data's own space: its intrinsic system, or the sample world it is registered into.
A claim therefore travels with the data, and derived data inherits it through lineage.

### Region tier: a `CONSTANT` part, the one core addition

"Every point of the input maps to these output coordinates." It is a BY_DIMENSION part, not a new edge
kind. Its output axes are given by values on the part (`values: [382]`), and it consumes no input axis.

- Onto an INDEX axis it is a **key**, like a FIELD into a table, so it places nothing: a key with a
  coarser grain. There is no `labels` parameter and no mask: the region is a point in the structure
  space.
- **One structure per claim.** "CA1 or CA3" is a claim on their common parent.
- **Built:**
  - Stored as `{"kind": "CONSTANT", "input_axes": [], "params": {"constant": [382], "dereference": true}}`;
    INDEX outputs only, non-negative ids.
  - `is_dereference` / `dereference_q` and the lineage SQL count it as a key, so it is never lineage,
    placement or fact-walk connectivity. Plans and `table_keys` stay FIELD-only.
  - Written by `claimAtlasStructure(dataset, structure)`, which rewrites the dataset's one claim
    per atlas. `updateTransformation` can't refine it (no updatable params).
- **Deferred:** a region-tier plan. It would make `SampleStep` nullable (breaking); a client reads
  `constant` off the edge.

### Pixel tiers

- **Affine** is one registration edge into the frame, walked both ways.
- **Deformable** is one FIELD edge whose field is the **composed** map (ANTs writes the affine and the
  warp as one composite displacement field). SEQUENCE is ingest-only, so the affine can't be authored
  as a separate step. A FIELD is never walked backwards (`graph.is_invertible`), so the inverse
  composed field is a second edge, frame → sample. ANTs and synthmorph emit both.
- **Refining:**
  - Re-running at the same tier updates the edge in place (RFC-6 Rule 1).
  - Affine → deformable changes the kind, which `updateTransformation` refuses, so the edge is replaced.
  - The region claim is never replaced: its output is the structure space, not the frame, so it is not
    a rival, and it stays as a check.

### What the walk does, and doesn't, do

`attributePlans` discovery **never crosses a registration and never stands on a shared system**
(RFC-7, "The walk"). `test_a_field_edge_is_payload_never_connectivity` pins exactly this case: a
moving image warped onto an atlas does not reach the atlas labels' plans. That fence stays: which
claims compose is a scene's call.

So the pixel route is composed by the client, from pieces that already exist:

1. Open a scene over the frame (`createSceneFromCoordinateSystem`).
2. Compose the stack layer's `pathToWorld` with the inverse of the annotation layer's `pathToWorld`
   (a scale, so invertible).
3. Run the annotation volume's plan at the resulting voxel.

The region route is one plan on the stack itself (the constant key).

### Confocal and MRI

- **MRI**: whole-brain volumes go straight to affine or deformable. The freesurfer app's `register`
  already writes the affine edge, and a synthmorph action adds deformable. Human MRI atlases
  (Harvard-Oxford, AAL) are bundles on the existing `nifti:mni152` frame.
- **Confocal**: a z-stack is a thin 3D volume, so a 3D affine places it. The usual route is a region
  claim at upload, then an aligned overview (tile scan, light sheet). The stack reaches the frame
  through its stage registration into the overview's world.

## Region assignment

An app action `assign_structures(collection, atlas)` runs the pixel route above per annotation, or the
constant key on a region-only path. It writes a table keyed by `Annotation.index` with columns
`structure`, `tier` and `edge_version`, derived from the collection. Where both routes exist, it
flags annotations whose pixel structure is not the claimed one or below it.

## Species

`Atlas.species` names the subject kind the atlas maps (Mouse). It is a fact about the atlas, so nothing is stored on a kind or an entity. An entity's atlases are found up its `part_of` chain: Slice 3 → Mouse 7 → kind Mouse.

`suggestedAtlases(dataset:|entity:)` returns them, the one already used first. "Used" counts the claims and frame edges of data measuring the same root subject's tree. "Register in atlas" preselects the first.

The importers set it: brainglobe's Latin species maps to a kind (`--species KEY` overrides), and Harvard-Oxford is Human. Rerunning an importer backfills an atlas without one.

Limit: kinds have no is-a. A subject of kind "Thy1-YFP mouse" doesn't find a Mouse atlas.

**An entity in its atlas.** `previewEntityAtlas(entity:, atlas:)` builds an unsaved scene over the atlas frame (`atlas/scene.py`). Its sources are picked, never everything registered into the frame, since atlases of one family share a frame:
- the atlas's finest annotation as a LABEL layer;
- the template at the same resolution as INTENSITY;
- datasets of the entity's tree with an edge straight into the frame.

The regions that tree's data claims are the label layer's `selected`, expanded down the tree because voxels hold leaves. `data` lists each dataset with its claims and whether it is placed. `createEntityAtlasScene` saves the same view.

## Queries

- `atlases`, `atlas { structures(roots, search) volumes structureTable }`, `atlasStructures(filters: {atlas, below, roots, search})`
- `transformations(filters: {output: frame})` lists the pixel-aligned spaces.
- `atlasStructure { claimedDatasets(below: true, coarser: false) }` finds region-tier claims on it
  (or below it). A claim on the hippocampus is not returned for CA1 unless `coarser: true`.
  `atlasStructures(filters: {claimedBy: dataset})` goes the other way. Both live on the atlas side:
  core never imports `atlas/`. Pixel-tier data is found through assignment tables.

## UI (orkestrator)

- An atlas page: template preview, structure tree, aligned samples.
- An atlas scene: `createSceneFromCoordinateSystem` over the frame, with a structure-tree picker. Hover
  names come from plans.
- "Claim region…" (writes the constant key) and "Align to atlas…" on a dataset.

## Phases

1. `Atlas`, `AtlasVolume`, `AtlasStructure`, and a brainglobe importer app (template, annotation volume
   + its key edge, structure table, meshes). Hover names work from here.
2. The `CONSTANT` part, its plan, and the structure filter with descendants.
3. Affine (freesurfer `register`, landmark affine), and `assign_structures`.
4. Deformable (an edge each way), and the atlas scene picker.

## Open questions

- **Two copies of the structures.** The parquet serves plans; Postgres serves trees and filters. Is
  an import-time check enough, or should the server write the parquet from `AtlasStructure`?
- **A region-only layer on the scene**: badge it, or draw the structure's mask as a stand-in?
- **Reverse edges.** Still to check: a frame → sample FIELD edge beside a sample → frame edge must
  give exactly one route each way (placement + scene tests).
- **Orientation.** Get-or-create matches axis name/type/unit/order, not anatomical direction (ASR vs
  RAS). Make orientation part of the frame's identity, or importers can create mirrored frames
  under one reference.
- **Frame reference strings** for brainglobe atlases: `brainglobe:allen_mouse` (family, no resolution)?
- **Staleness**: assignments record `edge_version`. Should anything flag them once the edge moves?
