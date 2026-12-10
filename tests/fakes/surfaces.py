"""Fake surface-creation APIs of SolidWorks 2023, installed on a ``FakeDoc``.

The quirks are the live ones (see ``solidworks_mcp/ops/surfaces.py``):

* knit needs its bodies selected with mark 1 (mark 0 selects them and knits nothing);
* sweep needs the profile with mark 1 and the path with mark 4;
* radiate takes the edges with mark 2 and the direction plane with mark 1;
* flatten needs a *vertex* (an edge there creates nothing);
* ``InsertMidSurfaceExt`` makes an empty ``MidSurface`` feature, ``InsertMidSurface`` makes the body;
* ``InsertNetBlend2`` builds a surface only for ``Type`` 2 (0 and 1 build a solid);
* ``InsertRuledSurfaceFromEdge2`` returns a feature in error that never reaches the tree, and
  ``PreTrimSurface`` / ``PostTrimSurface`` create nothing, unless the test opts in
  (``ruled_works`` / ``trim_works``).
"""

from __future__ import annotations

from .geometry import FakeBody, FakeEdge, FakeFace, _Selectable
from .sw import FakeDoc, FakeFeature


class FakeSurfaceVertex(_Selectable):
    """A selectable vertex (the plain ``FakeVertex`` cannot be selected)."""

    is_vertex = True

    def __init__(self, point):
        super().__init__()
        self.point = tuple(point)

    def GetPoint(self):
        return self.point


class FakeSurfaceEdge(FakeEdge):
    def __init__(self, start, end):
        super().__init__(start, end)
        self.vertex = FakeSurfaceVertex(start)

    def GetStartVertex(self):
        self.vertex.owner = self.owner
        return self.vertex


class FakeSheetBody(FakeBody):
    """A sheet body: ``IBody2.Select(append, mark)``, ``GetType`` = 1 (swSheetBody)."""

    def __init__(self, faces, edges, name="Surface-Body"):
        super().__init__(faces, edges, volume=0.0, name=name)
        self.owner = None
        self._id = id(self)

    def GetType(self):
        return 1

    def Select(self, append, mark):
        if self.owner is not None:
            self.owner._select(self, append, mark)
        return True

    def __int__(self):
        return self._id


def sheet_body(x0=0.0, y0=0.0, z0=0.0, x1=0.08, y1=0.06, name="Surface-Body") -> FakeSheetBody:
    """A planar rectangular sheet: 1 face (normal +Z) and 4 straight edges with selectable vertices."""
    corners = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0)]
    edges = [FakeSurfaceEdge(corners[i], corners[(i + 1) % 4]) for i in range(4)]
    face = FakeFace(
        normal=(0, 0, 1),
        point=((x0 + x1) / 2, (y0 + y1) / 2, z0),
        area=(x1 - x0) * (y1 - y0),
        box=(x0, y0, z0, x1, y1, z0),
    )
    face.edges = list(edges)
    return FakeSheetBody([face], edges, name=name)


def add_sheet(doc: FakeDoc, **kwargs) -> FakeSheetBody:
    body = sheet_body(**kwargs)
    body.owner = doc
    doc._own(body)
    for edge in body.edges:
        edge.owner = doc
    doc.sheets = [*getattr(doc, "sheets", []), body]
    return body


class FakeSurfaces:
    """Install the surface calls on ``doc`` (``doc.FeatureManager`` and the document itself)."""

    def __init__(
        self,
        doc: FakeDoc,
        *,
        refuse: set[str] | None = None,
        error_code: int = 0,
        ruled_works: bool = False,
        trim_works: bool = False,
    ):
        self.doc = doc
        self.refuse = set(refuse or ())
        self.error_code = error_code
        self.ruled_works = ruled_works
        self.trim_works = trim_works
        self.calls: list[tuple] = []
        self.created: list[FakeFeature] = []
        doc.sheets = list(getattr(doc, "sheets", []))
        doc.handle("GetBodies2", self._bodies)
        for name in (
            "InsertLoftRefSurface2",
            "InsertPlanarRefSurface",
            "InsertOffsetSurface",
            "InsertRadiateSurface",
            "InsertMidSurfaceExt",
            "InsertExtendSurface",
            "InsertDeleteFace2",
            "InsertFeatureReplaceFace",
        ):
            doc.handle(name, getattr(self, "_" + name))
        manager = doc.FeatureManager
        for name in (
            "FeatureExtruRefSurface3",
            "FeatureExtruRefSurface2",
            "FeatureRevolve2",
            "InsertSweepSurface3",
            "InsertNetBlend2",
            "InsertFillSurface2",
            "InsertRuledSurfaceFromEdge2",
            "InsertMidSurface",
            "InsertFlattenSurface2",
            "InsertSewRefSurface",
            "InsertDeleteHoleForSurface",
            "InsertCutSurface",
            "FeatureBossThicken",
            "FeatureCutThicken",
            "PreTrimSurface",
            "PostTrimSurface",
            "InsertUntrimSurface",
        ):
            manager.handle(name, getattr(self, "_" + name))

    # -- helpers ---------------------------------------------------------

    def _bodies(self, body_type, _visible):
        bodies = self.doc.sheets if body_type == 1 else self.doc.bodies
        return tuple(bodies) if bodies else None

    def _marks(self) -> list[int]:
        return [mark for _entity, mark in self.doc.SelectionManager.items]

    def _selected(self) -> list:
        return [entity for entity, _mark in self.doc.SelectionManager.items]

    def _make(self, base: str, type_name: str, *, sheet: bool = False):
        feature = self.doc.new_feature(base, type_name)
        feature.error_code = self.error_code
        self.created.append(feature)
        if sheet:
            add_sheet(self.doc, z0=0.001 * len(self.doc.sheets), name=feature.Name)
        return feature

    def _record(self, name: str, *args) -> bool:
        self.calls.append((name, args))
        return name not in self.refuse and bool(self.doc.SelectionManager.items)

    # -- surface creation ------------------------------------------------

    def _FeatureExtruRefSurface3(self, *args):
        if not self._record("FeatureExtruRefSurface3", *args):
            return None
        return self._make("Surface-Extrude", "ExtruRefSurface", sheet=True)

    def _FeatureExtruRefSurface2(self, *args):
        if not self._record("FeatureExtruRefSurface2", *args):
            return None
        return self._make("Surface-Extrude", "ExtruRefSurface", sheet=True)

    def _FeatureRevolve2(self, *args):
        if not self._record("FeatureRevolve2", *args) or args[1]:  # IsSolid
            return None
        return self._make("Surface-Revolve", "RevolvRefSurf", sheet=True)

    def _InsertSweepSurface3(self, *args):
        marks = self._marks()
        if not self._record("InsertSweepSurface3", *args) or marks.count(1) != 1 or marks.count(4) != 1:
            return None
        return self._make("Surface-Sweep", "SweepRefSurface", sheet=True)

    def _InsertLoftRefSurface2(self, *args):
        if not self._record("InsertLoftRefSurface2", *args) or self._marks().count(1) < 2:
            return None
        self._make("Surface-Loft", "LoftRefSurface", sheet=True)

    def _InsertNetBlend2(self, kind, *args):
        marks = self._marks()
        if not self._record("InsertNetBlend2", kind, *args) or 1 not in marks:
            return None
        if kind != 2:  # types 0 and 1 build a solid, not a surface
            self.doc.bodies = [*self.doc.bodies, FakeBody([], [])]
            return self._make("Boundary", "NetBlend")
        return self._make("Boundary", "NetBlend", sheet=True)

    def _InsertFillSurface2(self, *args):
        marks = self._marks()
        if not self._record("InsertFillSurface2", *args) or set(marks) != {1}:
            return None
        return self._make("Surface-Fill", "FillRefSurface", sheet=True)

    def _InsertPlanarRefSurface(self):
        if not self._record("InsertPlanarRefSurface"):
            return False
        self._make("Surface-Plane", "PlanarSurface", sheet=True)
        return True

    def _InsertOffsetSurface(self, distance, reverse):
        if not self._record("InsertOffsetSurface", distance, reverse):
            return False
        self._make("Surface-Offset", "OffsetRefSurface", sheet=True)
        return True

    def _InsertRuledSurfaceFromEdge2(self, *args):
        if not self._record("InsertRuledSurfaceFromEdge2", *args):
            return None
        if not self.ruled_works:  # live: a feature in error that never reaches the tree
            bad = FakeFeature("Ruled Surface1", "RuledSrfFromEdge", error_code=51)
            bad.doc = self.doc
            return bad
        return self._make("Ruled Surface", "RuledSrfFromEdge", sheet=True)

    def _InsertRadiateSurface(self, distance, flip, tangent):
        marks = self._marks()
        ok = self._record("InsertRadiateSurface", distance, flip, tangent)
        # edges first (mark 2), then the direction plane (mark 1)
        if not ok or len(marks) < 2 or marks[-1] != 1 or any(mark != 2 for mark in marks[:-1]):
            return False
        self._make("Surface-Radiate", "RadiateRefSurface", sheet=True)
        return True

    def _InsertMidSurface(self, body, doc, placement, knit):
        if not self._record("InsertMidSurface", body, doc, placement, knit):
            return None
        return self._make("MidSurface", "MidSurface", sheet=True)

    def _InsertMidSurfaceExt(self, placement, knit):
        if not self._record("InsertMidSurfaceExt", placement, knit):
            return None
        self._make("MidSurface", "MidSurface")  # the quirk: no body
        return object()

    def _InsertFlattenSurface2(self, accuracy, tears):
        selected = self._selected()
        if not self._record("InsertFlattenSurface2", accuracy, tears) or not any(
            getattr(item, "is_vertex", False) for item in selected
        ):
            return None
        return self._make("Surface-Flatten", "SurfaceFlatten", sheet=True)

    # -- edits -----------------------------------------------------------

    def _InsertExtendSurface(self, linear, end, distance):
        if not self._record("InsertExtendSurface", linear, end, distance):
            return False
        self._make("Surface-Extend", "ExtendRefSurface")
        return True

    def _InsertSewRefSurface(self, *args):
        marks = self._marks()
        if not self._record("InsertSewRefSurface", *args) or set(marks) != {1}:
            return None
        count = len(self._selected())
        self.doc.sheets = self.doc.sheets[: max(0, len(self.doc.sheets) - count)]
        return self._make("Surface-Knit", "RefSurface", sheet=True)

    def _InsertDeleteFace2(self, option):
        if not self._record("InsertDeleteFace2", option):
            return False
        self._make("Delete Face", "DeleteFace")
        return True

    def _InsertFeatureReplaceFace(self):
        marks = self._marks()
        if not self._record("InsertFeatureReplaceFace") or 1 not in marks or 2 not in marks:
            return None
        self._make("Replace Face", "ReplaceFace")

    def _InsertDeleteHoleForSurface(self):
        if not self._record("InsertDeleteHoleForSurface"):
            return None
        return self._make("DeleteHole", "DelHole")

    def _InsertCutSurface(self, flip, keep, scope, auto, bodies, error):
        if not self._record("InsertCutSurface", flip, keep, scope, auto):
            return None
        return self._make("Surface-Cut", "SurfCut")

    def _PreTrimSurface(self, mutual, split_system, split_linear, remove):
        self.calls.append(("PreTrimSurface", (mutual, split_system, split_linear, remove)))
        return True

    def _PostTrimSurface(self, sew):
        self.calls.append(("PostTrimSurface", (sew,)))
        if not self.trim_works or "trim" in self.refuse or not self.doc.SelectionManager.items:
            return None
        return self._make("Surface-Trim", "TrimRefSurface")

    def _InsertUntrimSurface(self, face_type, edge_type, distance, merge):
        if not self._record("InsertUntrimSurface", face_type, edge_type, distance, merge):
            return None
        return self._make("Surface-Untrim", "UntrimRefSurface")

    # -- thicken ---------------------------------------------------------

    def _thicken(self, name: str, base: str, type_name: str, *args):
        if not self._record(name, *args):
            return None
        feature = self._make(base, type_name)
        if name == "FeatureBossThicken":
            self.doc.bodies = [*self.doc.bodies, FakeBody([], [])]
        return feature

    def _FeatureBossThicken(self, *args):
        return self._thicken("FeatureBossThicken", "Thicken", "BossThicken", *args)

    def _FeatureCutThicken(self, *args):
        return self._thicken("FeatureCutThicken", "Cut-Thicken", "CutThicken", *args)


__all__ = ["FakeSurfaces", "add_sheet", "sheet_body"]
