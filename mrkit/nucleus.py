"""The nuclei an MR scanner images, and how fast each precesses."""

from enum import Enum

import strawberry


@strawberry.enum(
    name="MrNucleus",
    description="The nucleus imaged, as DICOM (0018,9100) names it",
)
class Nucleus(str, Enum):
    """DICOM (0018,9100) ResonantNucleus; classic files say it in (0018,0085)."""

    H1 = "H1"
    H2 = "H2"
    HE3 = "HE3"
    LI7 = "LI7"
    C13 = "C13"
    O17 = "O17"
    F19 = "F19"
    NA23 = "NA23"
    P31 = "P31"
    XE129 = "XE129"
