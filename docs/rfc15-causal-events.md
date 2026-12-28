# RFC-15: Causal events, instruments, quantities, and plans

**Status:** Built (December 2026): phases 1, 2, 3, 5 and 6, as minors. Phase 4 deferred.

An event said who took part, but not what was made from what. This RFC gives events their causal
shape, the machine they happened on, an estimate of how much of a stock is left, and a lab
calendar of planned events.

## Decided

- **A role is IN, THROUGH or OUT.** IN: taken in. THROUGH: the subject, which carries on (the
  stained section). OUT: made by the event. THROUGH is its own side, so the common case is the
  cheapest and a forgotten marker leaves a thing "still there", never "gone".
- **`madeFrom` is declared on an OUT or THROUGH role:** `slice ← brain`, `pup ← mother, father`.
  An IN role no `madeFrom` names is a helper (a buffer); the structure says so, no label does.
- **Consumption is not modelled.** Whether a lot ran dry is a fact about the entity, not the
  protocol.
- **Identity rules** (documentation): same kind and name → THROUGH; a kind change, split, merge or
  new strain → a new OUT made from its inputs; a stock drawn from → IN, named in a `madeFrom`.
- **The machine is a field on the event (`Event.setup`), not a role.**
- **Quantities:** a QUANTIFIED behaviour, a dedicated `Participant.amount`, stock checks as their
  own record, and a leftover computed on read.
- **A plan is not an event.** Everything that reads events relies on them having happened, so plans
  are their own model, and doing one records an ordinary event.
- **The rename shipped as a minor** (`ACTED_ON`/`APPLIED` → `THROUGH`/`IN` in inputs and outputs),
  by the maintainer's decision.

## Phase 1: directions and made-from

- `RoleDirection`: `IN`, `THROUGH`, `OUT`. The implicit `applied` role is IN.
- `RoleInput.madeFrom: [role key]` on OUT and THROUGH roles: other roles of the protocol, never OUT.
- `ParticipantSource(participant, source)`, Trashable, materialized when an event is recorded or
  edited:
  - with a protocol, each OUT/THROUGH participant is made from every participant of its role's
    `madeFrom`;
  - `ParticipantInput.key` + `madeFrom` override that per participant (two brains sectioned at
    once);
  - an occurrence: every OUT made from every THROUGH (pups from their parents).
- **Unknown participants (0073):** a role with `allowUnknown` (IN or THROUGH, off by default) also takes a
  participant that is only a `kind`: a lot no one wrote down, the mouse a slice came from. No shared
  "unknown" entity: one entity is one thing.
  - An event corrected later asks the version it followed and the protocol as it is today.
  - `ParticipantInput.id` names the row an edit is about: filling in the `entity` keeps its parameters'
    history.
  - `Participant.entity` is null, `Participant.kind` always says what it was. It counts for labelling,
    kind filters and rules; it is no node of a graph, no ancestor and draws from no stock.
  - Data still measures an entity. An occurrence has no protocol to allow it.
- **Migration 0056 (a heuristic, to be checked):** directions renamed in protocols, their versions
  and participants. Default `madeFrom`: OUT ← every IN and THROUGH role; THROUGH ← every IN role and
  `applied`. Existing events were linked by it.
- Reads: `Participant.madeFrom` / `madeInto`, `Entity.madeFrom` / `madeInto` (one hop),
  `EntityFilter.descendedFrom` / `ancestorsOf` (transitive), `entityGraph` `MADE_FROM` edges (made
  entity → source, with `role`, `sourceRole`, `event`).

## Phase 2: the machine

- `Event.setup` → core `Setup` (`RecordEventInput` / `UpdateEventInput.setup`).
- A MEASUREMENT left without one takes the setup its data's instrument is a revision of. If it
  names another setup, the event is refused.
- `Setup.category` ("vibratome", "confocal"): a machine with no instrument revisions is a setup
  too.
- `EventFilter.setups` / `setupCategory`; entityGraph event nodes carry `setup` / `setupName`.

## Phase 3: quantities

- `QUANTIFIED` (each-own): a FLOAT column (`amount`) holds each lot's starting amount, in the
  column's unit (set by `EachOwnInput.unit`). Once uses or stock checks are stored, that unit
  cannot change.
- `Participant.amount` (`ParticipantInput.amount {value, unit}`): converted with pint. It is refused
  for a kind that is not counted, or an amount in another dimension.
- `StockCheck(entity, amount, at, note)`, Trashable, takes comments; `recordStockCheck`,
  `deleteStockCheck`.
- `Entity.stock {unit, amount, since, sinceCheck, used, uses, uncountedUses, leftover,
  probablyEmpty}`:
  - after a stock check, the leftover is that check less the uses since;
  - without one, it is the starting amount less every use;
  - uses with no amount are counted separately.

## Phase 4 (deferred): `becomes` and an entity status

A THROUGH role's `becomes` (a transplant, a mounting) and an entity status (used up, deceased) wait
on one question: does `becomes: part of X` re-parent the entity, or does part-of stay anatomical
origin?

## Phase 5: planned events

- `PlannedEvent`:
  - category, protocol, parameters;
  - `start` / `end`, or `afterPlan` / `afterEvent` + `offsetDays`;
  - setup, assignee, project, note;
  - status PLANNED / DONE / SKIPPED / CANCELLED, with a `reason`;
  - `event`, one live plan per event;
  - `series`.
- `PlannedParticipant`: an entity, or `count` of a kind still to be made. A plan never makes
  entities.
- Times are stored. When a plan moves, or its event is recorded, the open plans after it move to
  its time (`reflow`).
- `createPlannedEvent`: one plan, or a repeat (`everyDays` + `count`, one series).
  `updatePlannedEvent` (including `afterPlan`, with a cycle refused), `setPlannedEventStatus`,
  `deletePlannedEvent` (the plans after it keep their times).
- **Doing a plan:** `recordEvent(input: {plan})`, or `updateEvent(input: {plan})` for an event
  recorded without it (an uploaded measurement). In the same transaction:
  - it checks the plan is still to do and of the same category;
  - it sets DONE and moves the plans after it.
  - Correcting that event's `start` moves them again. Deleting it reopens the plan.
  - A planned measurement's participants are targets: the client fills `measured`, and the event
    gets no participants.
- **Reads:**
  - `plannedEvents(filters: from, to, status, category, overdue, setups, assignees, projects,
    protocols, entities, series)`, `plannedEvent`;
  - `Entity.planned`;
  - `PlannedEvent.overdue`, `followers`, and `conflicts`: overlapping open plans on its setup, where
    a plan with no end books an hour. A conflict is a warning.
- **Blinding:** plans of protocols a blinded user may not name are hidden.

## Phase 6: schedule templates

- `ScheduleTemplate(name, steps)`. Each step is a plan (category, protocol, parameters, setup,
  participants), timed `offsetDays` after an earlier step or the anchor. Its participants are the
  `subject`, or `count` of a kind. Steps are checked like plans when the template is saved.
- `applySchedule(template, entities, start?)` plans each entity's chain, from `start` or from the
  event the entity came OUT of (its birth). The plans are ordinary afterwards: editing the template
  leaves them as they are.

## Not built (yet)

- Plans as PLANNED nodes in `entityGraph`. (`CONTINUES`, lineage direction, partner and event filters, and `entityGraphUnfold` came after; collapsing events is `include` without PARTICIPATES.)
- `Setup.events` and `Setup.planned`: a core type cannot return entity types (strawberry_django
  resolves lazy types eagerly). Use `events` / `plannedEvents(filters: {setups})`.
- QUANTIFIED `low_at` with `Stock.low`, `Event.stockWarnings`, `EntityFilter.stock`, and a role's
  suggested `amount`.
- An iCal feed of plans; matching uploaded measurements to plans automatically (by hand, with
  `plan`, for now).
- `performPlannedEvent` and `skip`/`cancel` as separate mutations: `recordEvent.plan` and
  `setPlannedEventStatus` cover them. Reasons are a field, not a comment.
