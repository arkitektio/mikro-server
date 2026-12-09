"""The concrete element types the schema must register.

An `OpticalElement` subtype is referenced by no field -- the interface is what a query
selects -- so leaving one out of the schema's ``types=[...]`` erases it from the SDL
silently, and a graph containing that kind fails at resolution. The same failure mode as
the storage union: a parallel list of element kinds that nothing checks.

So this list is derived from :data:`lightpath.objects.models.ELEMENT_MODEL_BY_KIND` rather
than written beside it, and `test_lightpath_elements` asserts the mapping is total over
`ElementKind`. Adding a kind means adding its model and its type; forgetting either one
fails the suite instead of a client's query.
"""

from lightpath.objects import models, types
from lightpath.objects.models import ELEMENT_MODEL_BY_KIND

#: The strawberry type for each element model, keyed by the model it mirrors.
_TYPE_BY_MODEL = {
    models.ObjectiveElementModel: types.ObjectiveElement,
    models.LensElementModel: types.LensElement,
    models.MirrorElementModel: types.MirrorElement,
    models.BeamSplitterElementModel: types.BeamSplitterElement,
    models.DetectorElementModel: types.DetectorElement,
    models.OtherSourceElementModel: types.OtherSourceElement,
    models.LaserElementModel: types.LaserElement,
    models.LampElementModel: types.LampElement,
    models.SampleElementModel: types.SampleElement,
    models.CCDElementModel: types.CCDElement,
    models.OtherElementModel: types.OtherElement,
    models.FilterElementModel: types.FilterElement,
    models.PinholeElementModel: types.PinholeElement,
    models.ShutterElementModel: types.ShutterElement,
    models.PolarizerElementModel: types.PolarizerElement,
    models.WaveplateElementModel: types.WaveplateElement,
    models.ApertureElementModel: types.ApertureElement,
    models.CustomElementModel: types.CustomElement,
}

interface_types = [_TYPE_BY_MODEL[model] for model in ELEMENT_MODEL_BY_KIND.values()]
