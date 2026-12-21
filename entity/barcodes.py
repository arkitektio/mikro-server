"""BARCODED kinds: every entity carries a code on its label, a QR code or a Data Matrix.

The code is the entity's `reference`, as `barcode:<what the label says>`: a scheme makes it
the organization's, so whichever app scans the label finds the one entity. A new entity
gets one unless it is made with a reference of its own; one made before its kind was
BARCODED is given one when its label is wanted (`issueBarcodes`).
"""

import secrets

from entity import enums, models

BARCODED = enums.BehaviourTypeChoices.BARCODED.value
SCHEME = "barcode:"

#: Crockford's base 32: no I, L, O or U, so a code read off a label by eye is typed in right.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
#: 40 bits: short enough for the smallest Data Matrix (10 x 10 holds 6 digits, 12 x 12 these 8).
_LENGTH = 8


def is_barcoded(kind: models.EntityKind) -> bool:
    return models.KindBehaviour.objects.filter(kind=kind, type=BARCODED).exists()


def issue(organization_id: int) -> str:
    """A reference nothing in the organization has, the trash included: a label outlives what it is on."""
    while True:
        code = SCHEME + "".join(secrets.choice(_ALPHABET) for _ in range(_LENGTH))
        if not models.Entity.all_objects.filter(
            organization_id=organization_id, reference=code
        ).exists():
            return code
