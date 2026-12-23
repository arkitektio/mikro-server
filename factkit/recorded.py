"""What a dataset was recorded with: a union of the instruments we know how to describe."""

from enum import Enum
from typing import Annotated, Literal

import strawberry
from pydantic import BaseModel, BeforeValidator, ConfigDict

from factkit.facts import Fact
from optikit.path import LightPathModel, said


@strawberry.enum(
    description="What sort of instrument recorded a dataset. LIGHT_PATH: A microscope, as what its light went through"
)
class InstrumentKind(str, Enum):
    LIGHT_PATH = "LIGHT_PATH"


class LightPathInstrument(BaseModel):
    """A microscope. A second kind of instrument makes this the member of a union."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal[InstrumentKind.LIGHT_PATH] = InstrumentKind.LIGHT_PATH
    light_path: LightPathModel


#: As sent: flat GraphQL inputs, read into the strict members.
RecordedWithSent = Annotated[LightPathInstrument, BeforeValidator(said)]
FactSent = Annotated[Fact, BeforeValidator(said)]
