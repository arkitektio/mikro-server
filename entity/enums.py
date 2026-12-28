"""The fixed verbs a mention says (RFC-13): labs add kinds, never verbs."""

from enum import Enum

import strawberry
from django.db import models


class InstanceVerbChoices(models.TextChoices):
    MEASURES = (
        "MEASURES",
        "This acquired data was taken of the specimen, in a measurement (an anchor or a scalar)",
    )
    MARKS = "MARKS", "The thing is here (a shape, an instance-mask label)"


class ClassVerbChoices(models.TextChoices):
    LABELS = "LABELS", "This data shows the kind (a channel's stain or reporter)"
    CLASSIFIES = (
        "CLASSIFIES",
        "Here is one of the kind (a shape, a semantic-mask label)",
    )
    DETECTS = (
        "DETECTS",
        "This channel detects the fluorophore (said only where the records do not decide)",
    )


class BehaviourTypeChoices(models.TextChoices):
    FLUORESCES = (
        "FLUORESCES",
        "Fluoresces: excited at one wavelength, emits at another (a dye, a fluorescent protein)",
    )
    STAINS = (
        "STAINS",
        "Stains: absorbs light, seen in transmitted light (hematoxylin, eosin, DAB)",
    )
    BINDS = (
        "BINDS",
        "Binds it by affinity: an antibody its antigen, DAPI DNA, streptavidin biotin",
    )
    BEARS = (
        "BEARS",
        "Bears it covalently: a conjugate its dye, an antibody its species' IgG",
    )
    ENCODES = (
        "ENCODES",
        "Encodes it: a stretch of DNA or RNA the protein or RNA made from it",
    )
    EXPIRES = (
        "EXPIRES",
        "Expires: every one on one day, or each (a lot, a prep) on its own",
    )
    RELATES = (
        "RELATES",
        "Relates by a curated relation type: every one to a kind, or each to entities of its own",
    )
    STORABLE = (
        "STORABLE",
        "Stored: how every one is kept (its temperature, a note); where each one is, is its placement",
    )
    ORDERABLE = (
        "ORDERABLE",
        "Orderable: from a vendor, under a catalogue number, in a pack size; one per vendor",
    )
    QUANTIFIED = (
        "QUANTIFIED",
        "Counted: each one (a lot, an aliquot) starts with its own amount, in the kind's unit; uses draw from it",
    )
    IDENTIFIABLE = (
        "IDENTIFIABLE",
        "Each one is a person: the server names it by a pseudonym; who it is, only a custodian may store and see",
    )
    BARCODED = (
        "BARCODED",
        "Labelled: each one carries a code of its own (a Data Matrix, a QR code), found by scanning it",
    )


class BarcodeSymbologyChoices(models.TextChoices):
    DATA_MATRIX = "DATA_MATRIX", "Data Matrix (ECC 200): the smallest, for tubes"
    QR = "QR", "QR code"


#: What a behaviour different for each entity marks: the type of the column holding each one's own value.
COLUMN_TYPES = {
    "FLUORESCES": "PEAKS",
    "STAINS": "STAIN",
    "BINDS": "KINDS",
    "BEARS": "KINDS",
    "EXPIRES": "DATE",
    "QUANTIFIED": "FLOAT",
}
#: The column it declares when none is named.
DEFAULT_COLUMNS = {
    "FLUORESCES": "peaks",
    "STAINS": "stain",
    "BINDS": "binds",
    "BEARS": "bears",
    "EXPIRES": "expires_on",
    "QUANTIFIED": "amount",
}


class BondVerbChoices(models.TextChoices):
    """Migration 0010's field choices; behaviours replaced bonds."""

    BINDS = "BINDS", "Binds it by affinity"
    BEARS = "BEARS", "Bears it covalently"


class KindSourceChoices(models.TextChoices):
    PUBCHEM = "PUBCHEM", "PubChem compound (CID): small molecules, dyes, drugs"
    UNIPROT = "UNIPROT", "UniProtKB entry (accession): proteins, antigens"
    FPBASE = "FPBASE", "FPbase fluorescent protein (slug) or dye (dye/slug)"
    ANTIBODY_REGISTRY = (
        "ANTIBODY_REGISTRY",
        "Antibody Registry (RRID AB_ number): antibodies",
    )


class KindCategoryChoices(models.TextChoices):
    SPECIMEN = (
        "SPECIMEN",
        "Measured: an animal, a patient, a slice, a well",
    )
    STRUCTURE = (
        "STRUCTURE",
        "Found in a specimen, never measured alone: a cell, the hippocampus, MAP2",
    )
    REAGENT = (
        "REAGENT",
        "Applied to a specimen: an antibody lot, a virus prep, a dye",
    )


class EventCategoryChoices(models.TextChoices):
    PROCEDURE = (
        "PROCEDURE",
        "A protocol done to its participants: a staining, a surgery",
    )
    MEASUREMENT = (
        "MEASUREMENT",
        "Data acquired: it only observes, so it has no participants; its MEASURES mentions say of what",
    )
    OCCURRENCE = (
        "OCCURRENCE",
        "Something that happened, done by no one: a birth, a death, a seizure",
    )


@strawberry.enum(
    description="What an event is: a PROCEDURE (a protocol done), a MEASUREMENT (data acquired), an OCCURRENCE (it happened)"
)
class PlanStatusChoices(models.TextChoices):
    PLANNED = "PLANNED", "Still to do"
    DONE = "DONE", "Done: its event is recorded"
    SKIPPED = "SKIPPED", "Not done this time; the plans after it stand"
    CANCELLED = "CANCELLED", "Not done, and not going to be"


@strawberry.enum(
    description="Where a plan stands: PLANNED, DONE (its event recorded), SKIPPED or CANCELLED"
)
class PlanStatus(str, Enum):
    PLANNED = "PLANNED"
    DONE = "DONE"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"


class EventCategory(str, Enum):
    PROCEDURE = "PROCEDURE"
    MEASUREMENT = "MEASUREMENT"
    OCCURRENCE = "OCCURRENCE"


@strawberry.enum(
    description="What a kind's entities are: SPECIMEN (measured), STRUCTURE (found in a specimen), REAGENT (applied to one)"
)
class KindCategory(str, Enum):
    SPECIMEN = "SPECIMEN"
    STRUCTURE = "STRUCTURE"
    REAGENT = "REAGENT"


@strawberry.enum(
    description="What a kind does, the same for every one of its entities or different for each (then a column holds each one's own): FLUORESCES (its peaks), STAINS (its absorbance, stain vector), BINDS a kind (affinity: antibody to antigen), BEARS a kind (covalent: conjugate to dye, antibody to its IgG; a reporter mouse its YFP, or, where it is known, the DNA encoding it), ENCODES a kind (DNA or RNA: the protein or RNA made from it), EXPIRES (a day), RELATES, STORABLE (how kept), ORDERABLE (a vendor's offer), QUANTIFIED (each one's starting amount, drawn from by uses), IDENTIFIABLE (a person: named by pseudonym), BARCODED (each carries a code on its label)"
)
class BehaviourType(str, Enum):
    FLUORESCES = "FLUORESCES"
    STAINS = "STAINS"
    BINDS = "BINDS"
    BEARS = "BEARS"
    ENCODES = "ENCODES"
    EXPIRES = "EXPIRES"
    RELATES = "RELATES"
    STORABLE = "STORABLE"
    ORDERABLE = "ORDERABLE"
    QUANTIFIED = "QUANTIFIED"
    IDENTIFIABLE = "IDENTIFIABLE"
    BARCODED = "BARCODED"


@strawberry.enum(
    description="How a label's code is drawn: DATA_MATRIX (ECC 200, the smallest: tubes), QR"
)
class BarcodeSymbology(str, Enum):
    DATA_MATRIX = "DATA_MATRIX"
    QR = "QR"


@strawberry.enum(
    description="A public database a kind can name its entry in: PUBCHEM (compounds), UNIPROT (proteins), FPBASE (fluorescent proteins, dyes), ANTIBODY_REGISTRY (antibodies, RRIDs)"
)
class KindSource(str, Enum):
    PUBCHEM = "PUBCHEM"
    UNIPROT = "UNIPROT"
    FPBASE = "FPBASE"
    ANTIBODY_REGISTRY = "ANTIBODY_REGISTRY"


@strawberry.enum(
    description="What an instance mention says about its entity: MEASURES (acquired data of a SPECIMEN, in a measurement), MARKS (where a thing is)"
)
class InstanceVerb(str, Enum):
    MEASURES = "MEASURES"
    MARKS = "MARKS"


@strawberry.enum(description="What a class mention says about its kind")
class ClassVerb(str, Enum):
    LABELS = "LABELS"
    CLASSIFIES = "CLASSIFIES"
    DETECTS = "DETECTS"


@strawberry.enum(
    description="Where a channel fact comes from: ASSERTED (a stored mention), SPECTRUM (its recorded light, and the fluorophores on the sample), NAME (a transmitted-light channel named after a stain), TRANSMITTED (a transmitted-light channel: the stains on the sample), DERIVED (the reagents that carried its fluorophore)"
)
class ChannelEvidence(str, Enum):
    ASSERTED = "ASSERTED"
    SPECTRUM = "SPECTRUM"
    NAME = "NAME"
    TRANSMITTED = "TRANSMITTED"
    DERIVED = "DERIVED"


class InferredLabelRoleChoices(models.TextChoices):
    FLUOROPHORE = "FLUOROPHORE", "What the channel detects"
    SHOWS = "SHOWS", "What the channel shows"


@strawberry.enum(
    description="How a role takes part: IN (taken in: the antibody, the fixative, the brains pooled, the egg; a helper when nothing is made from it), THROUGH (the subject, which carries on: the mouse injected, the slice stained, the patient operated on), OUT (made by the event: the slices cut, the pups)"
)
class RoleDirection(str, Enum):
    IN = "IN"
    THROUGH = "THROUGH"
    OUT = "OUT"


@strawberry.enum(
    description="The type of a parameter's or attribute's value: CHOICE is one of its `choices`, DATE an ISO date, PEAKS `{excitation?, emission}` and STAIN `{absorbance?, vector?}` in nm"
)
class ParameterType(str, Enum):
    FLOAT = "FLOAT"
    INT = "INT"
    STRING = "STRING"
    BOOL = "BOOL"
    CHOICE = "CHOICE"
    DATE = "DATE"
    KINDS = "KINDS"
    PEAKS = "PEAKS"
    STAIN = "STAIN"


#: Which source each verb takes.
#: The feature every kind has: the whole thing. Implicit, never removed; a kind may narrow it.
GENERAL_FEATURE = "general"

#: A feature key: one lowercase word, or a dotted path of them under a declared parent (`ais.start`).
FEATURE_KEY_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"

#: The verbs that say a place *is* the feature (a shape, a mask label): its linkables and
#: cardinality hold them. Data *about* a feature (MEASURES, LABELS) only names a declared one.
IS_VERBS = frozenset({"MARKS", "CLASSIFIES"})


class RuleModeChoices(models.TextChoices):
    SUGGESTION = "SUGGESTION", "Ranks what is offered; nothing is refused"
    RULE = "RULE", "Hides what does not meet it, and the server refuses it"


@strawberry.enum(description="Whether a curator's declaration suggests or rules")
class RuleMode(str, Enum):
    SUGGESTION = "SUGGESTION"
    RULE = "RULE"


class ProposalStatusChoices(models.TextChoices):
    OPEN = "OPEN", "Waiting for a curator"
    ACCEPTED = "ACCEPTED", "A curator made it so"
    DECLINED = "DECLINED", "A curator turned it down"


@strawberry.enum(description="Where a proposal stands")
class ProposalStatus(str, Enum):
    OPEN = "OPEN"
    ACCEPTED = "ACCEPTED"
    DECLINED = "DECLINED"


class FeatureCardinalityChoices(models.TextChoices):
    ONE = "ONE", "At most one place is it, per entity: a start, a soma"
    MANY = "MANY", "Any number of places are it: widths, puncta"


INSTANCE_SOURCES = {
    "MEASURES": {"anchor", "scalar"},
    "MARKS": {"annotation", "segmentation"},
}
CLASS_SOURCES = {
    "LABELS": {"anchor"},
    "DETECTS": {"anchor"},
    "CLASSIFIES": {"annotation", "segmentation"},
}


@strawberry.enum(description="Where a subject stands in a project's groups")
class AllocationStatus(str, Enum):
    ASSIGNED = "ASSIGNED"
    UNASSIGNED = "UNASSIGNED"
    CONFLICT = "CONFLICT"


@strawberry.enum(description="How much of a protocol's events a blinded user sees")
class BlindHide(str, Enum):
    USED = "USED"
    ALL = "ALL"


@strawberry.enum(
    description="How many places may be one entity's feature: ONE (a start, a soma) or MANY (widths, puncta)"
)
class FeatureCardinality(str, Enum):
    ONE = "ONE"
    MANY = "MANY"


@strawberry.enum(description="How a readout makes one value of the many it may find")
class ReadoutAggregate(str, Enum):
    MEAN = "MEAN"
    MEDIAN = "MEDIAN"
    MIN = "MIN"
    MAX = "MAX"
    SUM = "SUM"
    COUNT = "COUNT"
    LATEST = "LATEST"
    ONLY = "ONLY"


@strawberry.enum(
    description="Whose a readout measure reads: SELF, the row's own feature; INSIDE, the places inside the data it is of (an AIS marked on an image of the sample), by their kind and feature"
)
class ReadoutWithin(str, Enum):
    SELF = "SELF"
    INSIDE = "INSIDE"


@strawberry.enum(description="Where a readout's values come from")
class ReadoutSource(str, Enum):
    SCALAR = "SCALAR"
    ATTRIBUTE = "ATTRIBUTE"
    MARKS = "MARKS"
    TABLE = "TABLE"


@strawberry.enum(
    description="Which table a readout's row path reads when it ends at several: ONLY warns and reads none, FIRST the oldest, LATEST the newest"
)
class ReadoutPick(str, Enum):
    ONLY = "ONLY"
    FIRST = "FIRST"
    LATEST = "LATEST"


class SlotLabellingChoices(models.TextChoices):
    ALPHANUMERIC = "ALPHANUMERIC", "Rows as letters, columns as numbers: A1, C4, AA12"
    NUMERIC = "NUMERIC", "Slots counted row by row from 1: 1..81"
    COORDINATES = (
        "COORDINATES",
        "x,y (column, row) or x,y,z with levels, counted from 1",
    )


@strawberry.enum(
    description="How a storage writes its slots: ALPHANUMERIC (C4: rows as letters, columns as numbers), NUMERIC (row by row from 1), COORDINATES (x,y or x,y,z, from 1)"
)
class SlotLabelling(str, Enum):
    ALPHANUMERIC = "ALPHANUMERIC"
    NUMERIC = "NUMERIC"
    COORDINATES = "COORDINATES"


@strawberry.enum(description="What one save did: made it, changed it, or deleted it")
class ChangeKind(str, Enum):
    CREATED = "CREATED"
    CHANGED = "CHANGED"
    DELETED = "DELETED"


#: A history row's `history_type` → what it did.
HISTORY_TYPES = {
    "+": ChangeKind.CREATED,
    "~": ChangeKind.CHANGED,
    "-": ChangeKind.DELETED,
}


class IdentityActionChoices(models.TextChoices):
    READ = "READ", "Saw who it is"
    WRITE = "WRITE", "Stored who it is"
    ERASE = "ERASE", "Erased who it is"
    SEARCH = "SEARCH", "Searched by who it is"
