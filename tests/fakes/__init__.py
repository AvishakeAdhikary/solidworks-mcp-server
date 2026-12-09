"""Fake SolidWorks COM objects for offline tests.

These stand in for SolidWorks only. Tests drive the *real* ``SolidWorksSession``
(with a fake application handle), the real ``ops`` functions and the real
``compat`` / ``selection`` helpers, so what is exercised is the code that ships.
"""

from .geometry import FakeBody, FakeCurve, FakeEdge, FakeFace, FakeSurface, box_body
from .sw import (
    FakeApp,
    FakeAssembly,
    FakeComError,
    FakeComObject,
    FakeComponent,
    FakeDefinition,
    FakeDoc,
    FakeExtension,
    FakeFeature,
    FakeFeatureManager,
    FakeHoleData,
    FakeHoleWizard,
    FakeMate,
    FakePart,
    FakeSelectionManager,
    FakeSketch,
    FakeSketchManager,
    FakeSketchPoint,
    FakeVariant,
    FakeVariants,
    make_session,
)

__all__ = [
    "FakeApp",
    "FakeAssembly",
    "FakeBody",
    "FakeComError",
    "FakeComObject",
    "FakeComponent",
    "FakeCurve",
    "FakeDefinition",
    "FakeDoc",
    "FakeEdge",
    "FakeExtension",
    "FakeFace",
    "FakeFeature",
    "FakeFeatureManager",
    "FakeHoleData",
    "FakeHoleWizard",
    "FakeMate",
    "FakePart",
    "FakeSelectionManager",
    "FakeSketch",
    "FakeSketchManager",
    "FakeSketchPoint",
    "FakeSurface",
    "FakeVariant",
    "FakeVariants",
    "box_body",
    "make_session",
]
