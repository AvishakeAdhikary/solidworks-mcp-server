"""Fake curve-creation APIs of SolidWorks 2023 (helix, curve through XYZ points, split line,
projected and composite curves), installed on a ``FakeDoc``.

The quirks are the live ones (see ``solidworks_mcp/ops/curves.py``): every call creates
nothing unless the selection carries the right marks (split line: sketch 4, faces 1;
silhouette: faces 1, plane 2; composite: all 1), ``InsertHelix`` and the split calls return
nothing, and a projection only works in one direction (``needs_flip`` / ``needs_reverse``).
"""

from __future__ import annotations

from .sw import FakeComObject, FakeDefinition, FakeDoc, FakeFeature, FakeSegment, FakeSketch


class FakeMathPoint(FakeComObject):
    def __init__(self, point):
        super().__init__()
        self.ArrayData = tuple(point)


class FakeRefPoint(FakeComObject):
    """``IRefPoint``: ``GetRefPoint`` returns an ``IMathPoint`` (``ArrayData`` = x, y, z)."""

    def __init__(self, point):
        super().__init__()
        self.point = tuple(point)

    def GetRefPoint(self):
        return FakeMathPoint(self.point)


def add_ref_point(doc: FakeDoc, name: str, point) -> FakeFeature:
    return doc.add_feature(FakeFeature(name, "RefPoint", specific=FakeRefPoint(point)))


class FakeSketchSegment(FakeSegment):
    """A sketch segment that selects into its document (``FakeSegment.Select4`` does not)."""

    def __init__(self, doc: FakeDoc, kind: str, *points):
        super().__init__(kind, *points)
        self.doc = doc

    def Select4(self, append, data):
        self.doc._select(self, append, getattr(data, "Mark", 0) if data is not None else 0)
        return True


def add_sketch(doc: FakeDoc, name: str, segments: int = 3) -> FakeSketch:
    """A sketch feature (its own ``GetSpecificFeature2``) holding ``segments`` line segments."""
    sketch = FakeSketch(name)
    sketch.specific = sketch
    sketch.segments = [FakeSketchSegment(doc, "line", (i, 0), (i + 1, 0)) for i in range(segments)]
    return doc.add_feature(sketch)


class FakeCurves:
    def __init__(
        self,
        doc: FakeDoc,
        *,
        needs_flip: bool = False,
        needs_reverse: bool = False,
        error_code: int = 0,
        refuse: set[str] | None = None,
    ):
        self.doc = doc
        self.needs_flip = needs_flip
        self.needs_reverse = needs_reverse
        self.error_code = error_code
        self.refuse = set(refuse or ())
        self.calls: list[tuple] = []
        self.points: list[tuple] = []
        self.collecting = False
        self.created: list[FakeFeature] = []
        for name, func in (
            ("InsertHelix", self._helix),
            ("InsertCurveFileBegin", self._begin),
            ("InsertCurveFilePoint", self._point),
            ("InsertCurveFileEnd", self._end),
            ("InsertSplitLineProject", self._split_project),
            ("InsertSplitLineSil", self._split_sil),
            ("InsertProjectedSketch2", self._projected),
            ("InsertCompositeCurve", self._composite),
        ):
            doc.handle(name, func)

    # -- helpers ---------------------------------------------------------

    def _marks(self) -> list[int]:
        return [mark for _entity, mark in self.doc.SelectionManager.items]

    def _make(self, base: str, type_name: str, **extra) -> FakeFeature:
        feature = self.doc.new_feature(base, type_name)
        feature.error_code = self.error_code
        for key, value in extra.items():
            setattr(feature, key, value)
        self.created.append(feature)
        return feature

    # -- the calls -------------------------------------------------------

    def _helix(self, reverse, clockwise, tapered, outward, definition, height, pitch, revs, taper, start):
        self.calls.append(
            (
                "InsertHelix",
                (reverse, clockwise, tapered, outward, definition, height, pitch, revs, taper, start),
            )
        )
        if "helix" in self.refuse or not self.doc.SelectionManager.items:
            return None
        self._make(
            "Helix/Spiral",
            "Helix",
            definition=FakeDefinition(
                "Helix",
                DefinedBy=definition,
                Height=height,
                Pitch=pitch,
                Revolution=revs,
                Clockwise=clockwise,
                ReverseDirection=reverse,
                Taper=tapered,
                TaperAngle=taper,
                TaperOutward=outward,
                StartingAngle=start,
            ),
        )
        return None

    def _begin(self):
        self.collecting = True
        self.points = []

    def _point(self, x, y, z):
        self.points.append((x, y, z))
        return self.collecting and "xyz" not in self.refuse

    def _end(self):
        self.calls.append(("InsertCurveFileEnd", tuple(self.points)))
        self.collecting = False
        if len(self.points) >= 2 and "xyz" not in self.refuse:
            self._make("Curve", "CurveInFile")
        return True

    def _split_project(self, single, flip):
        self.calls.append(("InsertSplitLineProject", (single, flip)))
        marks = self._marks()
        if "split" in self.refuse or marks.count(4) != 1 or marks.count(1) < 1 or flip != self.needs_flip:
            return None
        self._make("Split Line", "PLine")
        return None

    def _split_sil(self):
        self.calls.append(("InsertSplitLineSil", ()))
        marks = self._marks()
        if "sil" in self.refuse or marks.count(2) != 1 or marks.count(1) < 1:
            return None
        self._make("Split Line", "PLine")
        return None

    def _projected(self, reverse):
        self.calls.append(("InsertProjectedSketch2", (reverse,)))
        if "projected" in self.refuse or len(self._marks()) < 2 or bool(reverse) != self.needs_reverse:
            return None
        return self._make("Curve", "RefCurve")

    def _composite(self):
        self.calls.append(("InsertCompositeCurve", ()))
        marks = self._marks()
        if "composite" in self.refuse or not marks or any(m != 1 for m in marks):
            return False
        self._make("CompCurve", "CompositeCurve")
        return True
