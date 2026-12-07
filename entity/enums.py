"""The fixed verbs a mention says (RFC-13): labs add kinds, never verbs."""

from enum import Enum

import strawberry
from django.db import models


class InstanceVerbChoices(models.TextChoices):
    MEASURES = "MEASURES", "This data is about the thing (an anchor or a scalar)"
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


class BondVerbChoices(models.TextChoices):
    BINDS = (
        "BINDS",
        "Binds it by affinity: an antibody its antigen, DAPI DNA, streptavidin biotin",
    )
    BEARS = (
        "BEARS",
        "Bears it covalently: a conjugate its dye, an antibody its species' IgG",
    )


class KindCategoryChoices(models.TextChoices):
    SUBJECT = "SUBJECT", "A whole thing studied: an animal, a patient, a cell line"
    SPECIMEN = (
        "SPECIMEN",
        "A physical part or derivative taken for measuring: a slice, a biopsy, a well",
    )
    STRUCTURE = "STRUCTURE", "A part found within: a cell, a nucleus, a synapse"
    REGION = (
        "REGION",
        "A place in a body, named by measurements: the hippocampus, the head",
    )
    REAGENT = (
        "REAGENT",
        "Used up or applied in a protocol: an antibody lot, a virus prep, a fixative",
    )
    OTHER = "OTHER", "Anything else: a marker, a device"


@strawberry.enum(
    description="What a kind's entities are: SUBJECT (studied whole), SPECIMEN (taken for measuring), STRUCTURE (found within), REGION (a place a measurement names), REAGENT (used in a protocol), OTHER"
)
class KindCategory(str, Enum):
    SUBJECT = "SUBJECT"
    SPECIMEN = "SPECIMEN"
    STRUCTURE = "STRUCTURE"
    REGION = "REGION"
    REAGENT = "REAGENT"
    OTHER = "OTHER"


@strawberry.enum(
    description="How one kind holds another: BINDS (affinity: antibody to antigen) or BEARS (covalent: conjugate to dye, antibody to its IgG)"
)
class BondVerb(str, Enum):
    BINDS = "BINDS"
    BEARS = "BEARS"


@strawberry.enum(description="What an instance mention says about its entity")
class InstanceVerb(str, Enum):
    MEASURES = "MEASURES"
    MARKS = "MARKS"


@strawberry.enum(description="What a class mention says about its kind")
class ClassVerb(str, Enum):
    LABELS = "LABELS"
    CLASSIFIES = "CLASSIFIES"
    DETECTS = "DETECTS"


@strawberry.enum(
    description="Where a channel fact comes from: ASSERTED (a stored mention), NAME (its label), SPECTRUM (its wavelengths against the sample's fluorophores), DERIVED (the reagents that carried its fluorophore)"
)
class ChannelEvidence(str, Enum):
    ASSERTED = "ASSERTED"
    NAME = "NAME"
    SPECTRUM = "SPECTRUM"
    DERIVED = "DERIVED"


@strawberry.enum(description="Whether a role takes entities in, or brings them out")
class RoleDirection(str, Enum):
    IN = "IN"
    OUT = "OUT"


@strawberry.enum(description="The type of a protocol parameter's value")
class ParameterType(str, Enum):
    FLOAT = "FLOAT"
    INT = "INT"
    STRING = "STRING"
    BOOL = "BOOL"


#: Which source each verb takes.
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
