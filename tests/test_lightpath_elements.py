"""Every element kind is buildable, storable and readable -- checked, not assumed.

`ElementKind` had seventeen members and the storage union had thirteen. The four missing
ones were not merely unsupported: the enum is published in the SDL, so the schema
*advertised* SHUTTER, POLARIZER, WAVEPLATE and APERTURE as things a client could send. And
ingest never built the storage model at all -- it dumped the input model straight into the
JSON column -- so such an element was accepted, written, and blew up much later, on a
*query*, as a raw pydantic union-tag report:

    Input tag 'SHUTTER' found using 'kind' does not match any of the expected tags: ...

Two properties keep that from recurring, and both are asserted here rather than reviewed:
the four lists of element kinds (the enum, the storage table, the input members, the
registered read types) are **each total over `ElementKind`**, and ingest **builds the
storage model**, so the column cannot hold a shape the read side cannot rebuild.
"""

import pytest
import strawberry

from lightpath.constants import interface_types
from lightpath.enums import ElementKind
from lightpath.inputs.models import (
    ELEMENT_MEMBERS,
    CustomElementInputModel,
    LensElementInputModel,
    LightpathGraphInputModel,
)
from lightpath.inputs.types import OpticalElementInput, OpticalSurfaceInput
from lightpath.objects.models import ELEMENT_MODEL_BY_KIND, LightpathGraphModel


def test_every_element_kind_has_a_storage_model() -> None:
    """The enum is the SDL's promise; the table is what can keep it."""
    assert set(ELEMENT_MODEL_BY_KIND) == set(ElementKind), (
        "an ElementKind with no storage model is advertised in the SDL and unbuildable"
    )


def test_every_element_kind_has_an_input_member() -> None:
    """A kind a client cannot send is as broken as one the server cannot store."""
    assert {member for member in ELEMENT_MEMBERS} == {
        kind.value for kind in ElementKind
    }


def test_every_element_kind_has_a_registered_read_type() -> None:
    """An unregistered `OpticalElement` subtype vanishes from the SDL silently.

    It is referenced by no field -- the interface is what a query selects -- so dropping
    one from `types=[...]` is invisible until a graph containing that kind is read.
    """
    assert len(interface_types) == len(list(ElementKind))
    assert len({t.__name__ for t in interface_types}) == len(interface_types), (
        "no duplicates"
    )


@pytest.mark.parametrize("kind", list(ElementKind))
def test_each_kind_round_trips_from_input_to_storage_and_back(
    kind: ElementKind,
) -> None:
    """Build the minimal element of every kind, store it, and read it back.

    Parametrized over the enum rather than over a hand-written list, so a new kind is
    covered the moment it is declared.
    """
    element: dict = {
        "id": kind.value.lower(),
        "label": f"a {kind.value}",
        "kind": kind.value,
        "ports": [],
    }
    if kind is ElementKind.LASER:
        element["nominal_wavelength"] = "488 nm"  # its one required field
    if kind is ElementKind.CUSTOM:
        element["custom_kind"] = "SLM"  # its one required field

    graph = LightpathGraphInputModel(elements=[element], edges=[])
    stored = graph.to_graph().model_dump(mode="json")

    rebuilt = LightpathGraphModel(**stored)
    assert rebuilt.elements[0].kind == kind
    assert isinstance(rebuilt.elements[0], ELEMENT_MODEL_BY_KIND[kind])


def test_a_field_that_contradicts_the_kind_is_an_error_not_a_passenger() -> None:
    """The union's whole point: `kind` selects a member, and strays are named.

    Before this the input was one fat model that read `kind` and checked nothing against
    it, so a `numericalAperture` on a shutter was carried into the stored JSON and read
    back by nothing.

    Asserted on the *wire* type, which is where a client's element arrives and where
    `to_pydantic` routes it through `parse_union_member` -- the same seam the transform
    union uses, and the reason the message is a sentence rather than a pydantic report.
    """
    element = OpticalElementInput(
        id=strawberry.ID("aotf"),
        label="AOTF",
        kind=ElementKind.SHUTTER,
        numerical_aperture=0.8,
    )

    with pytest.raises(ValueError, match="does not read `numericalAperture`") as raised:
        element.to_pydantic()
    assert "A SHUTTER optical element" in str(raised.value), (
        "the message names the kind as well as the field"
    )


def test_the_reported_payload_is_accepted_and_reads_back() -> None:
    """The shape from the bug report: an AOTF gate, sent as a SHUTTER (its gain is now state)."""
    graph = LightpathGraphInputModel.model_validate(
        {
            "elements": [
                {
                    "id": "aotf-640",
                    "label": "AOTF 640",
                    "kind": "SHUTTER",
                    "ports": [],
                    "shutter_type": "AOTF",
                }
            ],
            "edges": [],
        }
    )
    rebuilt = LightpathGraphModel(**graph.to_graph().model_dump(mode="json"))

    element = rebuilt.elements[0]
    assert element.id == "aotf-640" and element.shutter_type == "AOTF"


def test_a_posed_element_converts_from_the_wire_input() -> None:
    """`pose` is the one nested input among the flat wire fields.

    The round trip above validates dicts, so it never met the strawberry instance the wire
    hands over. Passed through raw, `model_validate` refused it ("`pose`: Input should be a
    valid dictionary or instance of Pose3DInputModel") and every posed element was rejected.
    """
    from lightpath.inputs.types import Pose3DInput, Vec3Input

    element = OpticalElementInput(
        id=strawberry.ID("lens"),
        label="a lens",
        kind=ElementKind.LENS,
        pose=Pose3DInput(position=Vec3Input(x=1.0, y=0.0, z=-0.3)),
        ports=[],
    ).to_pydantic()

    assert element.pose is not None and element.pose.position.z == -0.3


def test_a_prescription_reads_back_and_ends_at_its_edge() -> None:
    """Surfaces round-trip; the last one leaves the gap and medium to the edge."""
    surfaces = [
        {"radius": "62.8 mm", "thickness": "4 mm", "material": "N-BAF10"},
        {"radius": "-45.7 mm", "thickness": "2.5 mm", "material": "N-SF6HT"},
        {"radius": "-128.2 mm"},
    ]
    element = OpticalElementInput(
        id=strawberry.ID("ac254"),
        label="AC254-100-A",
        kind=ElementKind.LENS,
        surfaces=[OpticalSurfaceInput(**surface) for surface in surfaces],
    ).to_pydantic()
    assert isinstance(element, LensElementInputModel)
    graph = LightpathGraphInputModel(elements=[element], edges=[])
    rebuilt = LightpathGraphModel(**graph.to_graph().model_dump(mode="json"))
    assert [s.material for s in rebuilt.elements[0].surfaces] == [
        "N-BAF10",
        "N-SF6HT",
        None,
    ]

    mirror = OpticalElementInput(
        id=strawberry.ID("fold"),
        label="curved fold",
        kind=ElementKind.CUSTOM,
        custom_kind="fold mirror",
        surfaces=[OpticalSurfaceInput(radius="-200 mm", reflects=True)],
    ).to_pydantic()
    assert isinstance(mirror, CustomElementInputModel)
    assert mirror.surfaces[0].reflects, "a lone mirror surface needs no material"

    surfaces[-1]["thickness"] = "10 mm"
    with pytest.raises(ValueError, match="edge's"):
        OpticalElementInput(
            id=strawberry.ID("prism"),
            label="past its edge",
            kind=ElementKind.CUSTOM,
            custom_kind="prism",
            surfaces=[OpticalSurfaceInput(**surface) for surface in surfaces],
        ).to_pydantic()


def test_an_asset_and_its_pose_reach_storage_unresolved() -> None:
    """`asset` and `assetPose` survive the wire; the ref needs no uploaded model."""
    from lightpath.inputs.types import Pose3DInput, Vec3Input

    ref = "sha256:" + "ab" * 32
    element = OpticalElementInput(
        id=strawberry.ID("ac254"),
        label="AC254-100-A",
        kind=ElementKind.LENS,
        asset=ref,
        asset_pose=Pose3DInput(position=Vec3Input(x=0.0, y=0.0, z=-3.0)),
    ).to_pydantic()
    assert isinstance(element, LensElementInputModel)
    graph = LightpathGraphInputModel(elements=[element], edges=[])
    stored = LightpathGraphModel(**graph.to_graph().model_dump(mode="json"))
    assert stored.elements[0].asset == ref
    assert stored.elements[0].asset_pose.position.z == -3.0

    with pytest.raises(ValueError, match="asset"):
        OpticalElementInput(
            id=strawberry.ID("url"),
            label="by url",
            kind=ElementKind.LENS,
            asset="https://x/lens.glb",
        ).to_pydantic()
