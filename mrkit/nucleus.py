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


#: Gyromagnetic ratio over 2 pi, in MHz per tesla, without its sign.
GYROMAGNETIC_RATIO: dict[Nucleus, float] = {
    Nucleus.H1: 42.577,
    Nucleus.H2: 6.536,
    Nucleus.HE3: 32.434,
    Nucleus.LI7: 16.546,
    Nucleus.C13: 10.708,
    Nucleus.O17: 5.772,
    Nucleus.F19: 40.078,
    Nucleus.NA23: 11.262,
    Nucleus.P31: 17.235,
    Nucleus.XE129: 11.777,
}
