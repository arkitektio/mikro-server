from enum import Enum

import strawberry
from django.db import models


class VolumeRoleChoices(models.TextChoices):
    TEMPLATE = "TEMPLATE", "A reference image to register against"
    ANNOTATION = "ANNOTATION", "A label mask whose values are structure indices"


@strawberry.enum(
    description="What an atlas volume is: TEMPLATE (to register against) or ANNOTATION (structure indices)"
)
class VolumeRole(str, Enum):
    TEMPLATE = "TEMPLATE"
    ANNOTATION = "ANNOTATION"
