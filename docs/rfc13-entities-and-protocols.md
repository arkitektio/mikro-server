# RFC-13: Entities, mentions, scalars and protocols

**Status:** Accepted (December 2026). Server and client built, uncommitted.
**Replaces, for now:** kraph as the place where "what was measured, and what happened to it" lives.
kraph is shelved, not deleted.

## The model

Everything measured is data in a space, joined by lineage. Things in the world are entities.
Data points at things and kinds through **mentions**, which have a fixed set of verbs:

| Says | Row | Example |
|---|---|---|
| there is a kind of thing | `EntityKind` | Animal, Slice, Cell, Nucleus, MAP2 |
| there is a thing | `Entity` (of a kind) | Mouse 7, Slice 3, Cell 12, AAV lot 2291 |
| this data is about that thing | `InstanceMention` MEASURES | stack_01 `{}` → Slice 3; a recording's `{c: 1}` → Cell 12 |
| that thing is here | `InstanceMention` MARKS | ROI #4 → Cell 12; label 37 of seg_02 → Cell 12 |
| this channel shows that kind | `ClassMention` LABELS | stack_01 `{c: 1}` → MAP2 |
| here is one of that kind | `ClassMention` CLASSIFIES | label 2 of a semantic mask → Nucleus; ROI #9 → Dendrite |
| one number about something | `ScalarDataset`, derived by lineage | Mouse 7's weight; Cell 12's AIS length, derived from ROI #4 |
| something was done to things | `Event` (PROCEDURE) + `Participant` | AAV injection: Mouse 7 as subject, lot 2291 as reagent (1 µl) |

Plus `part_of` between entities (Cell 12 → Slice 3 → Mouse 7).

Rules:

- **A space is never an entity.** A coordinate system stays a frame: what describes a measurement
  travels with the dataset, never with a shared space. An entity *may have* a frame (`Entity.frame`).
- **A shape is never an entity.** The same cell is drawn many times; each drawing MARKS it, and
  that shared target is what makes "the same cell across datasets" queryable.
- **Instance or class: which this one, or which kind.** An instance mention names one thing (Cell 12).
  A class mention names only the kind (a nucleus, the MAP2 stain). An instance mask's labels take
  instance mentions; a semantic mask's labels take class mentions.
- **Verbs are a fixed enum**, each accepting only the source kinds listed below. Labs cannot add verbs:
  open-ended relation types would be kraph again.
- **Derived data does not repeat a mention.** A crop, a table or a scalar computed from mentioned data
  reaches its entity through lineage (`derivedFrom`), the same as every other derived thing.
- **A physical split makes new entities; a treatment does not.** Slicing a mouse produces slices
  (outputs, `part_of` the mouse). Fixing a slice leaves it the same slice, with one more event.

## Placement

- **`entity/`**, a new Django app beside `chart/`, holds EntityKind, Entity, both mentions, Protocol,
  Event and Participant. Core never imports it; its models point into core.
- **`ScalarDataset`** is a container kind, so it lives in **core**, beside the array, table and sparse datasets.
- **`metric/`** is removed (see below). Only its tables' drop migration stays.

Every new model has a required `organization` FK (scoping walks only required FKs). It is
`Described` (GIN on `stored_descriptors`, `requires` on its list filter), carries the `Made` columns,
and is hosted and announced in `mikro_server/contract.py` / `service.py`, with entries in
`mikro_server/vocabulary.py`.

## Entities

### `EntityKind`

The org's vocabulary: `key` (unique per org, one word), `label`, `description`. A table, not an enum:
labs add kinds without a release. A kind may have no entities at all (MAP2, Nucleus): class mentions
are enough for it. Flat, with no `is_a` between kinds. Hosted as `@mikro/entitykind`.
`attributes` declares what its entities record (genotype, sex, date of birth), as protocol parameters do.
Once a value is held, its key keeps its type, unit and choices; a dropped key's values stay, shown as undeclared.

### `Entity`

- `kind` → EntityKind (PROTECT), `name`, `description`.
- `part_of` → Entity, nullable, PROTECT. One parent: a tree.
- `frame` → CoordinateSystem, nullable, SET_NULL.
- `reference` / `reference_app`: get-or-create identity, copied from `CoordinateSystem.reference`
  (a URI is global per org, a plain key belongs to the calling app; the same two conditional unique
  constraints). Ingest scripts create through it so they can run again.
- `attributes`: values of what its kind declares; `updateEntity` merges, a null removes one. Fixed facts only:
  what changes (weight) is measured, what happens (a treatment) is an event. History by provenance.
- Hosted as `@mikro/entity`.

## Mentions

Both mention models have the same source columns, with a check constraint that exactly one source is set:

- `anchor` → CoordinateAnchor (CASCADE): a dataset, or a position in it;
- `annotation` → Annotation (CASCADE): a shape;
- `segmentation` → CoordinateAnchor carrying a `Segmentation` spoke (CASCADE) + `label` (positive int):
  one value of a mask. Parallel to `DerivationShape.label`.

Deleting the data deletes its mentions; it never deletes the entity or the kind.

### `InstanceMention` → `Entity` (PROTECT)

| Verb | Sources | Unique |
|---|---|---|
| MEASURES | anchor | (anchor, entity) |
| MARKS | annotation; segmentation label of an INSTANCE mask | one per annotation; one per (anchor, label) |

MEASURES is an FK, not a OneToOne like the other spokes: a dual patch on one channel, or a pooled
sample, has two subjects. It sits on the anchor, so `{c: 1}` / `{p: 3}` can be about something
other than `{}`.

### `ClassMention` → `EntityKind` (PROTECT)

| Verb | Sources | Unique |
|---|---|---|
| LABELS | anchor (a channel shows this kind: a stain, a reporter) | (anchor, kind) |
| CLASSIFIES | annotation; segmentation label of a SEMANTIC mask | one per annotation; one per (anchor, label) |

A shape may carry both: ROI #4 CLASSIFIES as Dendrite and MARKS Cell 12. An instance mention never
contradicts a class mention. If both exist, the entity's kind must equal the class, and the second
write is refused otherwise.

### Writing them

`createInstanceMention(verb, entity, source)` / `createClassMention(verb, kind|kindKey, source)`, where
`source` is one of `anchor`, `annotation`, `segmentation` + `label`, `scalar`; a verb refuses a source it
is not said from. `mentionLabels(segmentation, instances: {label → entity}, classes: {label → kind})`
does a whole mask in one call. An instance and a class mention on the same place must agree on the kind.

## Scalars

A **scalar dataset** is one value about one thing: a container in a space with **zero axes**, made from
its sources by ordinary derivation edges.

- **Its edges are UNMAPPABLE.** A space with no axes maps nothing, so `derivedFrom` names the sources
  without a `transform`, and lineage alone is claimed. A shape it was computed from is an ANNOTATION
  source, as for any derived data.
- **Its own space**, one per scalar: a derivation edge identifies its child by what lives in the
  output space, so a shared zero-axis space would make every scalar each other's sibling.
- **Fields:** `key` (`<namespace>/<name>`: `ais_suite/ais_length`, `user:<sub>/weight`), and either
  `magnitude` + `unit` (pint) or `code`, never both (check constraint). Immutable; a correction
  `supersedes` (PROTECT) with the same key.
- **No lens and no anchor.** It is a lineage kind (deletes, `LineageNodeKind.SCALAR_DATASET`, `Resident`),
  with descriptors and made-by columns. An InstanceMention points at it directly (`source.scalar`).
- **Mentioned directly only when nothing measured it**: Mouse 7's weight is a scalar that MEASURES Mouse 7.
  Cell 12's AIS length is derived from ROI #4, which MARKS Cell 12, and repeats nothing.
- **One value per object is not a scalar.** It is a table keyed by the annotation collection index or by
  the instance mask. A scalar costs three rows (dataset, space, edge per source).
- Hosted as `@mikro/scalardataset`. `createScalarDataset`, `createScalarDatasets` (≤ 1000, one transaction),
  `deleteScalarDataset`, `scalarDatasets(filters: {key, code, current, derivedFrom: {kind, id}, ...})`.
  `Entity.scalars(key)` reaches scalars about an entity: its own, and those one hop below data that
  measures or marks it.

### `Metric` is removed

- `metric/` (Metric, MetricTarget, the `@mikro/metric` feed and signal) is gone; `metric/0003` drops
  its tables. **No data migration**: the user chose to drop existing metrics.
- It removes `createMetric(s)` and the `@mikro/metric` structure; the user chose to ship it as a `feat:` minor.
- **Callers to port:** `apps/ais-organelles-app` (app + test); `testing/christ_masterlist.py`,
  `full_master_list.py`, `ais_folder_analysis.py`, `max.py`. kraph's feed reader is shelved with kraph.

## Protocols

### `Protocol`

- `name`, `description`, `roles` (list of `{key, direction: ACTED_ON|APPLIED|OUT, kinds: [EntityKind key], categories, min, max, parameters}`;
  `categories: [REAGENT]` admits any reagent; every protocol also takes an implicit optional `applied`
  role (APPLIED, any kind: a cell line can be applied too), `roles` lists it as `implicit`, so what was
  used is always recordable; migration `entity/0018` renamed the former implicit `reagent` where no
  protocol declared one),
  `parameters` (`{key, type, unit, choices}`; types FLOAT, INT, STRING, BOOL, CHOICE, DATE). A role's
  `parameters` are what each of its participants carries.
- `document` (optional): the written steps, a rich-text document (Plate nodes); its text is stored as
  `description`, so search and plain clients read that.
- **Edited in place, versioned by provenance**: every `updateProtocol` save is a history row
  (`versions`, with who, when and an optional `change` note). An event or measurement pins the version
  current when it was recorded (`protocolVersion`) and is checked and read against it; a correction keeps
  the original's pin. Never reconstructed from timestamps: a record entered late would get the wrong one.
- `action` (optional): the rekuest action that performs it.
- Hosted as `@mikro/protocol`.

### Role directions

Whether a thing is a subject or a reagent depends on the event, not on the thing: a cell line is
acted on when passaged and applied in a transplant, an AAV lot is applied in an injection and acted
on in its titration. So it is the **role's** `direction`, never a table or the kind:

- `ACTED_ON`: the event happens to it and it carries on (the mouse injected, the slice stained).
- `APPLIED`: put in or used up (the virus lot, the antibody, the fixative).
- `OUT`: made by the event (the slices cut); only an OUT role makes a new entity.

A role declared without one is APPLIED when everything it admits is a reagent (its `categories` and
its kinds' categories), ACTED_ON otherwise. The kind's category is that default and the pickers'
hint, never a rule. Readers ask the role: blinding's USED withholds every APPLIED role of the
version an event followed (plus listed `roles`); labelling counts only APPLIED participants as put
onto the sample, and the measured sample itself never. Subject/applied is not
independent/dependent: a project's groups (its rules) are the independent variables, whether they
pick by what was applied or by the subject's attributes; measurements are the dependent ones.
Migration `entity/0015` split the former `IN`, history rows included.

### `Event` and `Participant`

- `Event`: `category`, `name`, `protocol` (PROTECT; a PROCEDURE has one, an OCCURRENCE none), `start`,
  `end` (nullable, `start <= end`), `parameters` (validated against the protocol), `note`. When an app
  performs it, `created_through` is its task. `recordEvent`, edited in place (`updateEvent`, `revision`
  refuses a stale edit) or deleted (`deleteEvent`); a provenance history keeps every version, and the
  participants' too. A user blind to what it used cannot edit it.
- A MEASUREMENT has no participants: it only observes. A contrast agent given first is a PROCEDURE.
- An OCCURRENCE (a birth, a death) has a name and no protocol; its participants name their own roles,
  OUT when new (a litter), else ACTED_ON, and carry no parameters.
- `Participant`: `event` (CASCADE), `entity` (PROTECT), `role`, `parameters` (validated against its role's:
  the reagent's volume, the slice's thickness). `unique(event, entity, role)`.
- `recordEvent(participants: [{role, kind, name, partOf}])` creates OUT entities in the same transaction.
- Hosted as `@mikro/event`.

### Behaviours that give entities a field

Most per-entity values are attributes: the kind declares them, the entity fills them, nothing reads
their meaning. A behaviour is for a field mikro *does* something with, so its meaning is fixed in
code. Two give each of the kind's entities a field (`KindBehaviour.perEntity`):

- **EXPIRES**: each entity has `expiresOn` (a date column, indexed). `entities(filters: {expiresBefore},
  ordering: {expiresOn})` is the "expiring soon" list across every kind, never `category = REAGENT`.
- **CARRIES**: each entity bears kinds of its own (`CarriedKind`, `carries`), chosen per entity: a
  reporter mouse from a vendor, a transfected line. Labelling counts them as borne by the entity's kind
  for that sample (the measured entities, their ancestors, and what was applied to them), so a slice of
  Mouse 7 shows YFP. `entities(filters: {carries})` finds them. Only for what no recorded event
  explains: an injection keeps its fluorophore on the event, which knows when it happened.

### DNA and what is made from it

A mouse line, a virus and a plasmid have a stretch of DNA in them; the protein is made from that. So
the DNA is a kind of its own, and says what is made from it:

- **ENCODES** (on the DNA or RNA, never on a specimen): its `product`; the `promoter` built in front of
  it; and what it was built to `need` before anything is made (Cre for a floxed one, tamoxifen). One row
  for each product: a bicistronic construct has two.
- What has it in it **BEARS** it: the line, one mouse of its own, the virus. `BEARS GFP` on a mouse says
  less, not otherwise: the DNA is not known.
- A fusion protein is a kind that BEARS both of its parts, so `AnkG-GFP` is found under GFP and under
  AnkyrinG. A dye that sticks to an expressed tag BINDS the tag (JF646 → HaloTag).

It says what was built, not what came of it. Where a promoter is active is an observation (Thy1-YFP-H
glows in a few neurons, not in all that have Thy1), so nothing here is read off a promoter. `needs` is
the same: a parent's Cre may have cut the DNA for good, so a thing without Cre is not known to be dark.
Mikro stores this and finds by it, `entities` and `entityKinds(filters: {encodes: {product, promoter}})`;
which of it glows in a picture is for an app to work out.

Not modelled: where in a genome it sits (the integrated DNA is a kind of its own, not the plasmid's),
how many copies, and a gene that was knocked out.

A value is refused while the kind lacks the behaviour, and a kind keeps the behaviour while any entity
holds the field. Not blinded yet: a carried reporter can reveal a group.

## Kind categories and measurements

Specimens, structures and reagents are not separate tables: `part_of`, mentions, participants and
behaviours all cross them. They are a kind's `category`, given when it is made: SPECIMEN (measured),
STRUCTURE (found in a specimen, only marked), REAGENT (applied to one). `updateEntityKind` changes it.
A category is a shelf label for pickers; what the data means goes through role
directions and behaviours. It is read only as a default: a role admitting only reagents is APPLIED unless
it says otherwise, and the implicit `applied` role is offered (`playableBy`) to REAGENT kinds.

A MEASUREMENT event is one time data was acquired (a Head CT, a confocal session): `start`/`end`, an
optional `protocol` as recipe whose parameters it is checked against, `note`. Of what is on its MEASURES
mentions, each carrying the `event`; where in an animal is a specimen `part_of` it, or an atlas claim.
`recordEvent(category: MEASUREMENT, measured:)` writes the event and its mentions at once; an edit leaves
them in place, a delete takes them with it. `Entity.measurements(inherited, parts)` and
`events(filters: {category: [MEASUREMENT], entity|project})` list them. Instrument state stays on the dataset's anchor.

## Projects

A `Project` (name, description) is one piece of work, such as a study. Entities are added to it
(`addToProject`, many-to-many: an animal can be in two studies); what they are made of comes along,
as protocol history does. `entities(filters: {project: {project, inherited}})` lists them,
`projects(filters: {entity})` finds the projects holding an entity or anything it is part of.
Events (`events(filters: {project})`) cover its entities, their parts, and what its members
are part of; mentions and `Project.scalars` cover its entities and their parts. Deleting a project
keeps its entities.

## Channel labelling

"c1 shows MAP2" is computed, never stored. Each fact has one home:

- **Behaviours** of kinds (`KindBehaviour`): a kind FLUORESCES (excitation, emission; several for a tandem dye, or one per state of the kind: `EntityKind.states`, Dendra2 green and red), BINDS another by affinity (anti-MAP2 → MAP2, goat anti-mouse → MouseIgG, DAPI → DNA, streptavidin → biotin) or BEARS it covalently (a conjugate its dye, an antibody the IgG of the species it was raised in, a reporter line its fluorescent protein). The types are fixed in code, each with its rule in the walk; labs add rows, not types. What labelling never reads is an attribute.
- **Staining event**: which reagents touched the sample.
- **MEASURES**: which entity the data is about.
- **Channel**: its name, a `ChannelLabel` on its `{c: i}` anchor. How it was lit and read is the dataset's `Recording`.

`channelLabelling(dataset:)` reads them per `c` index:

1. Candidates: events on the measured entities and their ancestors, started before acquisition. Unknown time counts every event, and says so. The sample's own kinds count too (a reporter line), and what its entities and the applied ones carry (CARRIES).
2. The walk is directed: fluorophore → each applied reagent bearing it → what that reagent binds → the next applied reagent bearing *that* → … until a kind no applied reagent bears, which is shown. Two secondaries both bearing GoatIgG never pass through it, since nothing binds it. A dye's own binds count without an event (DAPI → DNA); a sample kind bearing the fluorophore shows itself (a Thy1-YFP mouse). `path` lists the chain.
3. Channel → fluorophore: an asserted `DETECTS`; else its recorded light: how well the laser excites each fluorophore on the sample, times how much of its emission the filters let through, over the kind's measured curves or, without, curves drawn around its peaks (`entity/spectra.py`). All channels at once: what one clearly shows is no question for the others. Never the name. Otherwise the candidates are listed for a `DETECTS`.
4. Shows = where the walks from that fluorophore end.

`LABELS` is the fallback where nothing derives. When the records derive something else, a conflict is reported, never resolved. `DETECTS` takes only a kind that fluoresces, so a conjugate cannot be "detected".

Bleed-through and unmixing are analysis apps writing derived datasets; no photophysics here. Not yet: lineage reach (a derived dataset reads nothing).

### Structure and database entries

A kind may carry `smiles` (a small molecule's structure; clients derive formula and weight from it) and
`identifiers`: entries in PubChem (CID), UniProt (accession), FPbase (protein slug, `dye/<slug>`) and the
Antibody Registry (the number of `RRID:AB_…`). `lookupKinds(database, search)` searches those databases
through the server and returns candidates with the facts they bring (structure, peaks, host, target,
conjugate). It stores nothing and caches answers for a day. `entityKinds(filters: {identifier})` finds the
kind already naming an entry.

## Queries

`part_of` is walked with recursive CTEs, capped at depth 16. The trees are shallow: animal → region → slice → cell.

- `entities(filters: {kind, kindKey, search, partOf: {entity, depth}, underwent, measuredIn: dataset, markedIn: collection})`
- `underwent: {protocol, role, after, before, inherited: true}`. Any version of the protocol counts;
  deleted events don't. `inherited` counts an ancestor's events: Cell 12 was
  injected because Mouse 7 was.
- `Entity.history(inherited)`, `Entity.mentions(verb)`, `Entity.parts`, `Entity.scalars(key)`.
- `EntityKind.mentions(verb)`: every channel stained for MAP2, every shape classified as Nucleus.
- From data: `instanceMentions` / `classMentions(filters: {verb, entity|kind, dataset, tableDataset, sparseDataset, anchor, annotation, annotationCollection, scalar, underwent})`.
  Core never imports `entity/`, so data-side queries live on the mentions, not on the datasets.
- `InstanceMention.acquiredAt` (when its recording says the anchor was read). Days
  post-injection at imaging is the client's to compute from it and the event's `start`.
- `events(filters: {category, protocol (whole family), entity, after, before})`.

## Deletes

- Scalars are a lineage kind: deleting a source refuses while scalars derived from it stand, unless `cascade`.
- Deleting data (anchor, shape, mask anchor, scalar) deletes its mentions.
- `deleteEntity` refuses while it has parts, mentions or participations; `cascade` takes them, leaves first.
- `deleteEntityKind` refuses while entities or class mentions name it; `deleteProtocol` while an event cites it.
- `prune_organizations` handles all of it: it deletes in passes, the protected rows last.

## Client (`packages/mikro`)

New documents and a regen. The new structures are `@mikro/entity`, `@mikro/entitykind`,
`@mikro/protocol`, `@mikro/event` and `@mikro/scalardataset`. Helpers (proposed):

```python
mouse = Entity.get_or_create(kind="Animal", reference="mgi:animal/4411", name="Mouse 7")
inject.record(at=t, subject=mouse, reagent=(lot, {"volume": "1 µl"}))
slices = slicing.record(
    at=t2, subject=mouse, outputs=[("Slice", f"S{i}") for i in range(4)]
)

dataset.measures(slices[2])  # {} anchor
dataset.labels({"c": 1}, "MAP2")  # a channel shows a kind
seg.mention(instances={37: cell12, 38: cell13})
semantic.mention(classes={1: "Soma", 2: "Nucleus"})
roi.marks(cell12)
roi.classifies("Dendrite")

create_scalar("ais_suite/ais_length", 31.2, "µm", derived_from=roi)
create_scalar("lab/weight", 24.1, "g", about=mouse)  # the scalar MEASURES mouse
cells = Entity.list(kind="Cell", underwent=inject, part_of=mouse)
```

## Kraph

- Shelved: the server and client stay as they are. No port.
- kare / zellpose: their planned `PairsQueryRun[src, tgt]` input becomes a mikro query (mentions +
  lineage), frozen as a table dataset when a training set must not move. Decided per app, when ported.

## Build order

Built in one change each, server and client (uncommitted): `entity/` app, ScalarDataset, Metric
removal; migrations core 0033, entity 0001, metric 0003. The client has documents and structures,
no helpers beyond the generated methods; `ais-organelles-app` and `testing/ais_folder_analysis.py`
record scalars derived from the drawn path. Not built yet: the helpers above, anchor-spoke and
`createAnnotation(marks:, classifies:)` shortcuts, `exportScalars`, preflights for entity deletes,
`Protocol.action` linking, a masterlist ingest through `reference`.

## Open decisions

1. **`part_of`: tree (built) or DAG?** A pool from three animals is then an OUT entity of a pooling event.
2. **`Protocol.action`:** link to a rekuest action now, or later?
3. **Reagents and lots:** entities of a kind (built), or a separate model with stock and expiry?
4. **`is_a` between kinds** (PyramidalCell is_a Neuron): flat for now; a nullable `EntityKind.parent`
   can come later without breaking anything.

## Project design: layout, groups, blinding

- **Layout** (`Project.layout`): slots `{key, label, kinds, categories, min, max, include?}`. An entity goes in the
  one slot admitting it (slots never overlap); `addToProject` refuses one no slot takes, or a full slot. `include`
  is an event rule: whom it picks joins without being added, worked out on every read (`projectEntityIds`).
- **Event rule**: `{protocol?, role?, where?: [{parameter, equals}], has?: [{attribute, equals}], with?: {kind|entity}, after?, before?}`
  over current events; `where` matches the event's or the participant's values, `with` another participant (a lot),
  `has` the entity's attributes. Without a protocol, `has` alone picks (genotype = KO).
- **Groups** (`Project.groups`): `{key, label, rule, slot?}`. A slot's members fall in a group when a matching event
  involved them or what they are part of; `allocation` flags UNASSIGNED and CONFLICT. Nothing is stored.
- **Blinding** (`ProjectBlinding`, by lok sub, owner only, every lifting recorded). A blind user sees members and
  their parts by code (`S-07`, `S-07.1`; shuffled once, `Project.codes`) unless `codeNames` is off, and no groups.
  `blindTo` names what else they miss, per protocol: USED (default) shows its events without parameters and
  without reagent participants (or other listed `roles`); ALL hides its events. `blindAttributes` `{kind, attributes}`
  leaves those attributes out of members and their parts. Data and measurements stay visible.
- `designProject` makes or changes all of it in one transaction; `previewProjectDesign` runs it and rolls back.
  Only the owner changes layout and groups; a design names existing kinds only; a blind user can neither
  redesign the project nor write a rule on a protocol its groups are decided by. Not blinded: ordering by name.
