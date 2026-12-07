"""Fixes found by the live run on SolidWorks 2023 SP5, pinned offline.

Each fake reproduces the behaviour observed on the real install, so the suite
keeps running without SolidWorks.
"""

from __future__ import annotations

import sys

import pytest
from fakes import FakeApp, FakeComObject, FakePart, FakeSketch

from solidworks_mcp.com import enums
from solidworks_mcp.com.connection import SolidWorksError
from solidworks_mcp.ops import sketches
from solidworks_mcp.util.result import ToolError

# Top Plane: sketch X -> model X, sketch Y -> model -Z (read_sketch_plane layout:
# x_axis, y_axis, normal, origin, scale).
TOP_PLANE = (1.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)


class _Transform(FakeComObject):
    def __init__(self, data):
        super().__init__()
        self.ArrayData = data
        self.Inverse = self


class _SketchOnTop(FakeSketch):
    def __init__(self, name="Sketch1", status=2):
        super().__init__(name)
        self.ModelToSketchTransform = _Transform(TOP_PLANE)
        self._status = status

    def GetConstrainedStatus(self):
        return self._status


def _top_plane_part(status=2):
    """A part with an open Top-plane sketch; SelectByID2 records model coordinates."""
    doc = FakePart()
    sketch = doc.add_feature(_SketchOnTop(status=status))
    doc.SketchManager.ActiveSketch = sketch
    picks = []

    def select(name, kind, x, y, z, append, mark, callout, option):
        picks.append((name, kind, round(x, 9), round(y, 9), round(z, 9)))
        if not append:
            doc.SelectionManager.items.clear()
        doc.SelectionManager.items.append((doc.find(name) if name else object(), mark))
        return True

    doc.Extension.handle("SelectByID2", select)
    return doc, sketch, picks


class TestSketchPicksUseTheSketchFrame:
    """On 2023 a pick at sketch (x, y) on the Top plane found nothing, or the wrong
    line: the point was passed to SelectByID2 as model (x, y, 0)."""

    def test_constraint_points_are_mapped_to_model_coordinates(self, sw):
        doc, _sketch, picks = _top_plane_part()
        doc.handle("SketchAddConstraints", lambda token: None)
        session = sw(doc)
        session.com.call(sketches.add_constraint, session, "horizontal", [[15, 1.5]], unit="mm")
        assert picks == [("", "SKETCHSEGMENT", 0.015, 0.0, -0.0015)]

    def test_front_plane_frame_is_unchanged(self, sw):
        doc = FakePart()
        sketch = doc.add_feature(FakeSketch("Sketch1"))
        doc.SketchManager.ActiveSketch = sketch  # no transform exposed: identity
        picks = []
        doc.Extension.handle(
            "SelectByID2",
            lambda n, k, x, y, z, a, m, c, o: (
                picks.append((x, y, z)) or doc.SelectionManager.items.append((1, m))
            ),
        )
        doc.handle("SketchAddConstraints", lambda token: None)
        session = sw(doc)
        session.com.call(sketches.add_constraint, session, "vertical", [[10, 20]], unit="mm")
        assert picks == [(pytest.approx(0.01), pytest.approx(0.02), 0.0)]


class TestDimensionKeepsTheSketchOpen:
    """On 2023 EditRebuild3 closes the sketch, so a second add_sketch_dimension (or a
    revolve after one) failed with SKETCH_NOT_ACTIVE."""

    def test_sketch_is_reopened_after_the_rebuild(self, sw):
        doc, sketch, picks = _top_plane_part()
        manager = doc.SketchManager
        dimension = FakeComObject()
        dimension.handle("SetSystemValue3", lambda value, which, names: 0)
        dimension.SystemValue = 0.02
        dimension.FullName = "D1@Sketch1@Part1.Part"
        display = FakeComObject()
        display.handle("GetDimension2", lambda index: dimension)
        doc.handle("AddDimension2", lambda x, y, z: display)

        def rebuild():
            manager.ActiveSketch = None  # what 2023 does
            return True

        def edit_sketch():
            manager.ActiveSketch = sketch
            return None

        doc.handle("EditRebuild3", rebuild)
        doc.handle("EditSketch", edit_sketch)
        session = sw(doc)
        data = session.com.call(sketches.add_dimension, session, [10, 0], 20, unit="mm")
        assert data["sketch_open"] is True
        assert manager.ActiveSketch is sketch
        # The pick and the label position are both in model coordinates.
        assert picks[0] == ("", "SKETCHSEGMENT", 0.01, 0.0, 0.0)
        (label,) = doc.called("AddDimension2")
        assert label == pytest.approx((0.01, 0.0, 0.015))
        assert picks[-1][0] == "Sketch1"  # reselected by name before EditSketch


class TestConstrainedStatus:
    """swConstrainedStatus_e on 2023: a free circle reports 2, a fixed one 3."""

    def test_values_follow_the_api_help(self):
        assert enums.constrained_status_name(2) == "under_defined"
        assert enums.constrained_status_name(3) == "fully_defined"
        assert enums.constrained_status_name(4) == "over_defined"
        assert enums.constrained_status_name(1) == "unknown"
        assert enums.constrained_status_name(None) is None

    @pytest.mark.parametrize(("raw", "label"), [(2, "under_defined"), (3, "fully_defined")])
    def test_constraint_reports_the_right_label(self, sw, raw, label):
        doc, _sketch, _picks = _top_plane_part(status=raw)
        doc.handle("SketchAddConstraints", lambda token: None)
        session = sw(doc)
        data = session.com.call(sketches.add_constraint, session, "fix", [[0, 0]], unit="mm")
        assert data["fully_defined"] == label


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------


def _strict(arity, result):
    def method(*args):
        if len(args) != arity:
            raise TypeError(f"expected {arity} arguments, got {len(args)}")
        return result(*args) if callable(result) else result

    return method


class TestEqualDistanceChamfer:
    """On 2023 InsertFeatureChamfer(swChamferEqualDistance=16) made a Chamfer that
    removed nothing. Distance-distance with equal setbacks is the same geometry."""

    def test_uses_distance_distance_with_both_setbacks(self, sw):
        from fakes import box_body

        from solidworks_mcp.ops import features

        doc = FakePart(bodies=[box_body()])
        doc.FeatureManager.handle(
            "InsertFeatureChamfer", _strict(8, lambda *a: doc.new_feature("Chamfer", "Chamfer"))
        )
        session = sw(doc)
        session.com.call(
            features.add_edge_feature,
            session,
            "chamfer",
            1.0,
            edge_indices=[0],
            chamfer_type="equal_distance",
            unit="mm",
        )
        (args,) = doc.FeatureManager.called("InsertFeatureChamfer")
        assert args[1] == enums.CHAMFER_DISTANCE_DISTANCE
        assert args[2] == pytest.approx(0.001)
        assert args[4] == pytest.approx(0.001)


class TestReferencePointAtVertex:
    """On 2023 InsertReferencePoint with only the vertex selected returned an empty
    array (nothing created) and the tool still reported success."""

    def _doc(self):
        from fakes import box_body

        return FakePart(bodies=[box_body()])  # 80 x 60 x 10 mm

    def test_selects_two_edges_meeting_at_the_vertex(self, sw):
        from solidworks_mcp.ops import features

        doc = self._doc()
        made = []

        def insert(kind, along, distance, count):
            selected = [entity for entity, _mark in doc.SelectionManager.items]
            made.append(selected)
            return (doc.new_feature("Point", "RefPoint"),) if len(selected) == 2 else ()

        doc.FeatureManager.handle("InsertReferencePoint", insert)
        session = sw(doc)
        data = session.com.call(
            features.add_reference_geometry, session, "point", point=[80, 60, 10], unit="mm"
        )
        assert data["feature"] == "Point1"
        (selected,) = made
        assert len(selected) == 2
        for edge in selected:
            assert (0.08, 0.06, 0.01) in (edge.start, edge.end)

    def test_an_empty_result_is_a_failure(self, sw):
        from solidworks_mcp.com.connection import SolidWorksError
        from solidworks_mcp.ops import features

        doc = self._doc()
        doc.FeatureManager.handle("InsertReferencePoint", lambda *a: ())
        session = sw(doc)
        with pytest.raises(SolidWorksError) as info:
            session.com.call(features.add_reference_geometry, session, "point", point=[80, 60, 10], unit="mm")
        assert info.value.code == "REFERENCE_GEOMETRY_FAILED"


class TestLinearPatternSecondDirection:
    """On 2023 count2 > 1 returned null from both signatures: no Direction 2
    reference was selected at mark 2."""

    def _run(self, sw, **kwargs):
        from fakes import box_body

        from solidworks_mcp.ops import features

        doc = FakePart(bodies=[box_body()])
        doc.new_feature("Boss-Extrude", "Extrusion")
        marks = {}

        def pattern(*args):
            for entity, mark in doc.SelectionManager.items:
                marks.setdefault(mark, []).append(getattr(entity, "Name", entity))
            return doc.new_feature("LPattern", "LPattern")

        doc.FeatureManager.handle("FeatureLinearPattern3", _strict(10, pattern))
        session = sw(doc)
        session.com.call(
            features.create_pattern, session, "linear", features=["Boss-Extrude1"], unit="mm", **kwargs
        )
        (args,) = doc.FeatureManager.called("FeatureLinearPattern3")
        return marks, args

    def test_direction_two_is_selected_at_mark_two(self, sw):
        marks, args = self._run(sw, count=3, spacing=15, count2=2, spacing2=8, direction="X")
        assert marks[1] == ["Right Plane"]
        assert marks[2] == ["Top Plane"]
        assert args[2] == 2
        assert args[3] == pytest.approx(0.008)

    def test_negative_spacing2_flips_direction_two(self, sw):
        _marks, args = self._run(sw, count=3, spacing=15, count2=2, spacing2=-8, direction="X")
        assert args[3] == pytest.approx(0.008)
        assert args[5] is True  # FlipDir2

    def test_single_direction_selects_no_mark_two(self, sw):
        marks, args = self._run(sw, count=3, spacing=15, direction="Y")
        assert marks[1] == ["Top Plane"]
        assert 2 not in marks
        assert args[5] is False


# ---------------------------------------------------------------------------
# Topology
# ---------------------------------------------------------------------------


class TestEdgeMidpoint:
    """On 2023 a base-flange edge from (100, 60) to (0, 60) mm has curve parameters
    [-0.1, 0]; ICurve.Evaluate2(-0.05) returns x = 150 mm, IEdge.Evaluate2 50 mm."""

    def test_edge_evaluation_is_preferred_over_the_curve(self):
        from fakes.geometry import FakeEdge

        from solidworks_mcp.com import selection

        class ReversedEdge(FakeEdge):
            @property
            def GetCurveParams2(self):
                return (0.1, 0.06, 0.0, 0.0, 0.06, 0.0, -0.1, 0.0, 0, 0, 0)

            def Evaluate2(self, parameter, derivatives):
                return (0.1 + parameter, 0.06, 0.0)

        edge = ReversedEdge((0.1, 0.06, 0.0), (0.0, 0.06, 0.0))
        edge.curve.Evaluate2 = lambda parameter, derivatives: (0.1 - parameter, 0.06, 0.0)
        info = selection.edge_geometry(edge)
        assert info["mid"] == [0.05, 0.06, 0.0]

    def test_builds_without_edge_evaluate2_use_the_curve(self):
        from fakes.geometry import FakeEdge

        from solidworks_mcp.com import selection

        info = selection.edge_geometry(FakeEdge((0.0, 0.0, 0.0), (0.08, 0.0, 0.0)))
        assert info["mid"] == [0.04, 0.0, 0.0]


# ---------------------------------------------------------------------------
# Sheet metal
# ---------------------------------------------------------------------------


class TestSketchedBendFixedPoint:
    """On 2023 a FACE pick at fixed_point selects nothing while the bend-line sketch
    is open on that face, and the tool raised FACE_NOT_FOUND instead of trying its
    second selection order (exit the sketch, then pick)."""

    def test_point_miss_in_sketch_falls_through_to_the_exited_order(self, sw):
        from solidworks_mcp.ops import sheetmetal

        doc = FakePart()
        manager = doc.SketchManager
        sketch = doc.add_feature(FakeSketch("Sketch2"))
        manager.ActiveSketch = sketch
        face = FakeComObject()
        orders = []

        def select(name, kind, x, y, z, append, mark, callout, option):
            if kind == "FACE" and manager.ActiveSketch is not None:
                return False  # 2023: nothing is picked while the sketch is open
            target = doc.find(name) if name else face
            doc.SelectionManager.items.append((target, mark))
            return True

        def insert_sketch(update):
            manager.ActiveSketch = None
            return None

        def bend(*args):
            orders.append([getattr(e, "Name", "face") for e, _m in doc.SelectionManager.items])
            return doc.new_feature("Sketched Bend", "SM3dBend")

        doc.Extension.handle("SelectByID2", select)
        manager.handle("InsertSketch", insert_sketch)
        doc.FeatureManager.handle("InsertSheetMetal3dBend", bend)
        session = sw(doc)
        data = session.com.call(
            sheetmetal.sheet_metal_feature, session, "sketched_bend", fixed_point=[30, 30, 0], unit="mm"
        )
        assert data["feature"] == "Sketched Bend1"
        assert orders == [["Sketch2", "face"]]

    def test_a_miss_in_both_orders_is_face_not_found(self, sw):
        from solidworks_mcp.ops import sheetmetal
        from solidworks_mcp.util.result import ToolError

        doc = FakePart()
        doc.SketchManager.ActiveSketch = doc.add_feature(FakeSketch("Sketch2"))
        doc.Extension.handle("SelectByID2", lambda *a: False)
        session = sw(doc)
        with pytest.raises(ToolError) as info:
            session.com.call(
                sheetmetal.sheet_metal_feature, session, "sketched_bend", fixed_point=[30, 30, 0], unit="mm"
            )
        assert info.value.code == "FACE_NOT_FOUND"


# ---------------------------------------------------------------------------
# Drawings
# ---------------------------------------------------------------------------


class _Drawing(FakePart):
    DOC_TYPE = 3

    def __init__(self):
        super().__init__("Draw1", default_planes=False)
        self.views = []
        sheet = FakeComObject()
        sheet.Name = "Sheet1"
        self._chain = [sheet]
        self._link()

    def _link(self):
        for current, following in zip(self._chain, self._chain[1:] + [None]):
            current.handle("GetNextView", lambda f=following: f)

    def add_view(self, name):
        view = FakeComObject()
        view.Name = name
        view.handle("SetDisplayMode4", lambda *a: True)
        self._chain.append(view)
        self._link()
        return view

    def GetFirstView(self):
        return self._chain[0]


class TestFlatPatternView:
    """On 2023 CreateFlatPatternViewFromModelView3 returns null unless the part is
    open; the 2 form then returned True (not a view) and added nothing, and the tool
    reported success with view null."""

    MODEL = r"C:\parts\sheet.SLDPRT"

    def _session(self, sw, doc, *, model_open):
        from fakes.sw import FakeApp

        app = FakeApp(doc)
        part = FakePart("sheet.SLDPRT")
        part.path = self.MODEL
        part.handle("GetPathName", lambda: part.path)
        opened = []

        def open_doc(path, kind, options, config, errors, warnings):
            opened.append(path)
            return part

        app.handle("GetDocuments", lambda: (doc, part) if model_open or opened else (doc,))
        app.handle("OpenDoc6", open_doc)
        app.handle("ActivateDoc3", lambda *a: doc)
        return sw(doc, app), opened

    def test_a_closed_part_is_loaded_before_the_view_is_created(self, sw):
        from solidworks_mcp.ops import drawings

        doc = _Drawing()
        session, opened = self._session(sw, doc, model_open=False)

        def create(path, config, x, y, z, hide, flip):
            return doc.add_view("Drawing View1") if opened else None

        doc.handle("CreateFlatPatternViewFromModelView3", create)
        data = session.com.call(drawings.add_view, session, "flat_pattern", model_path=self.MODEL)
        assert opened == [self.MODEL]
        assert data["view"] == "Drawing View1"
        assert data["model_loaded"] is True

    def test_an_open_part_is_not_reopened(self, sw):
        from solidworks_mcp.ops import drawings

        doc = _Drawing()
        session, opened = self._session(sw, doc, model_open=True)
        doc.handle("CreateFlatPatternViewFromModelView3", lambda *a: doc.add_view("Drawing View1"))
        data = session.com.call(drawings.add_view, session, "flat_pattern", model_path=self.MODEL)
        assert opened == []
        assert data["model_loaded"] is False

    def test_a_bool_result_resolves_to_the_added_view(self, sw):
        from solidworks_mcp.ops import drawings

        doc = _Drawing()
        session, _opened = self._session(sw, doc, model_open=True)
        doc.handle("CreateFlatPatternViewFromModelView3", lambda *a: None)
        doc.handle("CreateFlatPatternViewFromModelView2", lambda *a: doc.add_view("Drawing View1") and True)
        data = session.com.call(drawings.add_view, session, "flat_pattern", model_path=self.MODEL)
        assert data["view"] == "Drawing View1"

    def test_true_with_no_view_added_is_an_error(self, sw):
        from solidworks_mcp.com.connection import SolidWorksError
        from solidworks_mcp.ops import drawings

        doc = _Drawing()
        session, _opened = self._session(sw, doc, model_open=True)
        doc.handle("CreateFlatPatternViewFromModelView3", lambda *a: None)
        doc.handle("CreateFlatPatternViewFromModelView2", lambda *a: True)
        with pytest.raises(SolidWorksError) as info:
            session.com.call(drawings.add_view, session, "flat_pattern", model_path=self.MODEL)
        assert info.value.code == "VIEW_CREATION_FAILED"


class _HolePoint(FakeComObject):
    """``ISketchPoint``: ``SetCoords`` returns False unless the sketch is open (2023)."""

    def __init__(self, doc, x, y):
        super().__init__()
        self._doc = doc
        self.X, self.Y = x, y

    def SetCoords(self, x, y, z):
        if not self._doc.editing:
            return False
        self.X, self.Y = x, y
        return True


class TestHoleIsPlacedExactly:
    """On 2023 SelectByID2 snapped the pick to the screen, and SimpleHole2 places
    the hole at the pick: (30, 20) mm became (29.933, 20.053) mm."""

    def _run(self, sw, snapped=(0.029933, 0.020053)):
        from fakes import box_body

        from solidworks_mcp.ops import features

        body = box_body(0.0, 0.0, 0.0, 0.06, 0.04, 0.02)
        doc = FakePart(bodies=[body])
        top = body.faces[1]  # +Z
        doc.Extension.handle("SelectByID2", lambda *a: doc._select(top, a[5], a[6]) or True)
        doc.editing = False
        view = FakeComObject()
        view.Orientation3, view.Scale2, view.Translation3 = "iso", 3.0, "pan"
        doc.ActiveView = view

        def edit_sketch():
            doc.editing = True
            view.Orientation3, view.Scale2 = "normal-to-sketch", 4.0

        doc.handle("EditSketch", edit_sketch)
        doc.SketchManager.handle("InsertSketch", lambda update: setattr(doc, "editing", False))
        point = _HolePoint(doc, *snapped)
        hole = doc.new_feature("Hole", "SketchHole")
        sketch = hole.add_sub_feature(FakeSketch("Sketch2"))
        sketch.specific = sketch  # IFeature -> ISketch
        # Top face at z = 20 mm: sketch X, Y are model X, Y.
        sketch.ModelToSketchTransform = _Transform(
            (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.02, 1.0)
        )
        sketch.handle("GetSketchPoints2", lambda: (point,))
        doc.FeatureManager.handle("SimpleHole2", lambda *a: hole)
        session = sw(doc)
        data = session.com.call(
            features.create_hole,
            session,
            1,
            [30, 20, 20],
            10,
            through_all=True,
            unit="mm",
        )
        return data, point, view

    def test_the_placement_point_is_moved_onto_the_request(self, sw):
        data, point, _view = self._run(sw)
        moved_to = [point.X, point.Y]
        assert moved_to == pytest.approx([0.03, 0.02])
        assert data["position_corrected"] is True
        assert data["centre"]["value"] == pytest.approx([30.0, 20.0, 20.0])

    def test_the_view_turned_by_edit_sketch_is_restored(self, sw):
        _data, _point, view = self._run(sw)
        assert (view.Orientation3, view.Scale2, view.Translation3) == ("iso", 3.0, "pan")

    def test_an_exact_pick_is_left_alone(self, sw):
        data, _point, view = self._run(sw, snapped=(0.03, 0.02))
        assert data["position_corrected"] is False
        assert view.Orientation3 == "iso"


class TestSymmetricAndWidthMates:
    """On 2023 both failed through AddMate5: it selects only the two entities, and a
    symmetric mate needs its plane and a width mate four faces. They now go through
    CreateMateData, verified live (symmetric about Right Plane, centred width)."""

    def _doc(self):
        from fakes import FakeAssembly, FakeComponent, FakeDefinition, box_body

        doc = FakeAssembly(components=[FakeComponent(n, box_body()) for n in ("Block-1", "Block-2")])
        doc.handle("FeatureByName", doc.find)
        data = {}
        for attr in ("MATE_SYMMETRIC", "MATE_WIDTH"):
            code = getattr(enums, attr)
            data[attr] = doc.mate_data[code] = FakeDefinition("MateData", mate_type=code)
        return doc, data

    def _mate(self, sw, doc, kind, *indices, **kwargs):
        from solidworks_mcp.ops import assemblies

        owners = ["Block-1", "Block-1", "Block-2", "Block-2"] if kind == "width" else ["Block-1", "Block-2"]
        specs = [{"component": owner, "index": i} for owner, i in zip(owners, indices, strict=False)]
        session = sw(doc)
        return session.com.call(
            assemblies.add_mate, session, kind, specs[0], specs[1], entities=specs[2:] or None, **kwargs
        )

    def test_symmetric_sets_the_named_assembly_plane(self, sw):
        doc, data = self._doc()
        result = self._mate(sw, doc, "symmetric", 5, 4, options={"plane": "Right Plane"})
        sym = data["MATE_SYMMETRIC"]
        assert sym.SymmetryPlane is doc.find("Right Plane")
        assert sym.EntitiesToMate is not None
        assert result["api"] == "CreateMateData/CreateMate"
        assert not doc.called("AddMate5")

    def test_symmetric_without_a_plane_is_rejected(self, sw):
        from solidworks_mcp.util.result import ToolError

        doc, _data = self._doc()
        with pytest.raises(ToolError) as info:
            self._mate(sw, doc, "symmetric", 5, 4)
        assert info.value.code == "MISSING_PARAMETER"
        with pytest.raises(ToolError) as info:
            self._mate(sw, doc, "symmetric", 5, 4, options={"plane": "Nope"})
        assert info.value.code == "ENTITY_NOT_FOUND"

    def test_width_splits_width_and_tab_and_defaults_to_centred(self, sw):
        from fakes.sw import unwrap

        doc, data = self._doc()
        self._mate(sw, doc, "width", 2, 3, 2, 3)
        width = data["MATE_WIDTH"]
        assert len(unwrap(width.WidthSelection)) == 2
        assert len(unwrap(width.TabSelection)) == 2
        assert width.ConstraintType == enums.MATE_WIDTH_CENTERED
        assert not hasattr(width, "EntitiesToMate")

    def test_width_percent_sets_the_constraint_type(self, sw):
        doc, data = self._doc()
        self._mate(sw, doc, "width", 2, 3, 2, 3, options={"percent_from_end": 25})
        width = data["MATE_WIDTH"]
        assert width.ConstraintType == enums.MATE_WIDTH_PERCENT
        assert width.PercentDistanceFromEnd == 25.0

    def test_width_needs_at_least_three_entities(self, sw):
        from solidworks_mcp.util.result import ToolError

        doc, _data = self._doc()
        with pytest.raises(ToolError) as info:
            self._mate(sw, doc, "width", 2, 3)
        assert info.value.code == "INVALID_PARAMETER"
        assert "3 or 4" in info.value.message


class TestInsertComponentTransform:
    """On 2023 a rotated insert landed unrotated at the origin while reporting
    transform_applied: CreateTransform, reached through pywin32's attribute
    lookup, was invoked without its array and returned an identity transform."""

    ROTATED = [0.866025, 0.5, 0.0, -0.5, 0.866025, 0.0, 0.0, 0.0, 1.0, 0.3, 0.3, 0.0, 1.0]

    def _run(self, sw, tmp_path, component):
        from fakes import FakeAssembly
        from fakes.sw import FakeTransform, unwrap

        from solidworks_mcp.ops import assemblies

        path = tmp_path / "block.SLDPRT"
        path.write_bytes(b"")
        assembly = FakeAssembly()
        assembly.handle("AddComponent5", lambda *a: component)
        session = sw(assembly)
        session.app.handle("OpenDoc6", lambda *a: FakePart("block"))
        session.app.handle("ActivateDoc3", lambda *a: assembly)
        math_utility = FakeComObject()
        math_utility.handle("CreateTransform", lambda array: FakeTransform(unwrap(array)))
        session.app.handle("GetMathUtility", lambda: math_utility)
        data = session.com.call(assemblies.insert_component, session, str(path), transform=self.ROTATED)
        return data, math_utility

    def test_the_array_reaches_create_transform_and_is_applied(self, sw, tmp_path):
        from fakes import FakeComponent
        from fakes.sw import unwrap

        component = FakeComponent("block-1")
        data, math_utility = self._run(sw, tmp_path, component)
        ((array,),) = math_utility.called("CreateTransform")
        assert list(unwrap(array))[:13] == self.ROTATED
        assert data["transform_applied"] is True
        assert data["transform"][:12] == pytest.approx(self.ROTATED[:12])

    def test_a_placement_that_did_not_take_is_an_error(self, sw, tmp_path):
        from fakes import FakeComponent
        from fakes.sw import FakeTransform

        from solidworks_mcp.com.connection import SolidWorksError

        class Stuck(FakeComponent):
            Transform2 = property(lambda self: FakeTransform(), lambda self, value: None)

        with pytest.raises(SolidWorksError) as info:
            self._run(sw, tmp_path, Stuck("block-1"))
        assert info.value.code == "TRANSFORM_FAILED"


@pytest.mark.skipif(not __import__("importlib").util.find_spec("pythoncom"), reason="needs pywin32")
def test_call_method_invokes_by_dispid_with_the_arguments():
    import pythoncom

    from solidworks_mcp.com.compat import PyWin32Variants

    class Ole:
        def __init__(self):
            self.invoked = []

        def GetIDsOfNames(self, name):
            return 42

        def Invoke(self, dispid, lcid, flags, want_result, *args):
            self.invoked.append((dispid, flags, args))
            return "result"

    target = type("Target", (), {})()
    target._oleobj_ = Ole()
    assert PyWin32Variants().call_method(target, "CreateTransform", ([1.0],)) == "result"
    assert target._oleobj_.invoked == [(42, pythoncom.DISPATCH_METHOD, ([1.0],))]


class TestExternalSketchSelection:
    """On 2023 a sketch line or point selected outside sketch editing reported 24
    (swSelEXTSKETCHSEGS) or 25 (swSelEXTSKETCHPOINTS), labelled code_24 and code_25."""

    @pytest.mark.parametrize(("code", "label"), [(24, "sketch_segment"), (25, "sketch_point")])
    def test_external_sketch_entities_are_labelled(self, sw, code, label):
        from fakes import box_body

        from solidworks_mcp.ops import analysis

        doc = FakePart(bodies=[box_body()])
        doc.SelectionManager.items.append((FakeComObject(), 0))
        doc.SelectionManager.handle("GetSelectedObjectType3", lambda index, mark: code)
        session = sw(doc)
        data = session.com.call(analysis.get_selection, session)
        assert data["selection"][0]["type"] == label


class TestFeatureErrorFlag:
    """On 2023 IFeature.GetErrorCode2 raised "Type mismatch" for a VT_BYREF|VT_VARIANT
    flag and "Parameter not optional" without one, so every feature and mate read as
    (None, None): mate errors were never reported and mate_diagnostics said "ok"."""

    @staticmethod
    def _is_byref_bool(arg) -> bool:
        if type(arg).__name__ == "FakeVariant":
            return arg.kind == "byref_bool"
        import pythoncom

        return getattr(arg, "varianttype", None) == pythoncom.VT_BYREF | pythoncom.VT_BOOL

    def test_the_flag_is_passed_as_a_byref_bool(self):
        from solidworks_mcp.com import compat

        feature = FakeComObject()

        def get_error_code2(*args):
            if not args:
                raise RuntimeError("Parameter not optional.")
            if not self._is_byref_bool(args[0]):
                raise TypeError("Type mismatch.")
            args[0].value = True
            return 51

        feature.handle("GetErrorCode2", get_error_code2)
        assert compat.feature_error(feature) == (51, True)


class TestInsertComponentPath:
    """On 2023 a forward-slash path (as CAD plans write them) made AddComponent5 and
    AddComponent4 return null, and the legacy AddComponent returned a non-component,
    so the plan step "finished" with no component inserted."""

    def _run(self, sw, tmp_path, add_component5):
        from fakes import FakeAssembly

        from solidworks_mcp.ops import assemblies

        (tmp_path / "block.SLDPRT").write_bytes(b"")
        assembly = FakeAssembly()
        assembly.handle("AddComponent5", add_component5)
        assembly.fail("AddComponent4", returns=None)
        assembly.handle("AddComponent", lambda *a: True)
        session = sw(assembly)
        session.app.handle("OpenDoc6", lambda *a: FakePart("block"))
        session.app.handle("ActivateDoc3", lambda *a: assembly)
        path = (tmp_path / "block.SLDPRT").as_posix()  # C:/.../block.SLDPRT
        return session.com.call(assemblies.insert_component, session, path), assembly

    @pytest.mark.skipif(__import__("os").sep != "\\", reason="Windows path separators")
    def test_the_path_reaches_add_component5_with_backslashes(self, sw, tmp_path):
        from fakes import FakeComponent

        component = FakeComponent("block-1")
        data, assembly = self._run(sw, tmp_path, lambda path, *rest: component if "/" not in path else None)
        assert data["component"] == "block-1"
        ((path, *_rest),) = assembly.called("AddComponent5")
        assert "/" not in path

    def test_a_non_component_result_is_a_failure(self, sw, tmp_path):
        from solidworks_mcp.com.connection import SolidWorksError

        with pytest.raises(SolidWorksError) as info:
            self._run(sw, tmp_path, lambda *a: None)
        assert info.value.code == "INSERT_FAILED"


# --- Hem position ------------------------------------------------------------
# On 2023 SP5 the Help page's Inside=1 / Outside=2 was wrong: "inside" built an
# outside hem and "outside" (2) built nothing. The type library says 0 / 1.


class TestHemPosition:
    @pytest.mark.parametrize(("position", "raw"), [("inside", 0), ("outside", 1)])
    def test_position_uses_the_type_library_values(self, sw, position, raw):
        from fakes import box_body

        from solidworks_mcp.ops import sheetmetal

        doc = FakePart(bodies=[box_body(z1=0.002)])
        doc.FeatureManager.creates("InsertSheetMetalHem2", "Hem")
        session = sw(doc)
        session.com.call(
            sheetmetal.sheet_metal_feature,
            session,
            "hem",
            unit="mm",
            edge_indices=[0],
            options={"type": "closed", "length": 5, "position": position},
        )
        assert doc.FeatureManager.called("InsertSheetMetalHem2")[0][1] == raw

    def test_enum_sync_updates_the_hem_adapter_tables_in_place(self, monkeypatch):
        from solidworks_mcp.ops import definitions

        adapter_choices = definitions.FEATURE_ADAPTERS["Hem"].fields["position"].choices
        monkeypatch.setattr(enums, "HEM_POSITION_OUTSIDE", 7)
        try:
            enums.rebuild_derived_tables()
            assert adapter_choices["outside"] == 7
        finally:
            monkeypatch.undo()
            enums.rebuild_derived_tables()
        assert adapter_choices == {"inside": 0, "outside": 1}


# --- Mechanical mates on 2023 ------------------------------------------------


def _mate_assembly():
    from fakes import FakeAssembly, FakeComponent, box_body

    return FakeAssembly(components=[FakeComponent(name, box_body()) for name in ("A-1", "B-1")])


def _mate_data(doc, attr, **props):
    from fakes import FakeDefinition

    code = getattr(enums, attr)
    data = FakeDefinition("MateData", mate_type=code, **props)
    doc.mate_data[code] = data
    return data


def _add_mate(sw, doc, kind, count=2, **kwargs):
    from solidworks_mcp.ops import assemblies

    names = ["A-1", "B-1"] * 3
    specs = [{"component": names[i], "index": 0} for i in range(count)]
    session = sw(doc)
    return session.com.call(
        assemblies.add_mate, session, kind, specs[0], specs[1], entities=specs[2:] or None, **kwargs
    )


class TestIndexedMateEntities:
    # Live on 2023: setattr(EntitiesToMate) was refused for rack and pinion, and the
    # mark-1 pre-selection made CreateMate return null (hinge) or throw (cam).

    def test_cam_sets_one_entity_per_slot(self, sw):
        doc = _mate_assembly()
        data = _mate_data(doc, "MATE_CAMFOLLOWER")
        _add_mate(sw, doc, "cam")
        assert set(data.EntitiesToMate) == {enums.CAM_ENTITY_PATH, enums.CAM_ENTITY_FOLLOWER}
        assert all(type(v).__name__ != "FakeVariant" for v in data.EntitiesToMate.values())

    def test_rack_and_pinion_sets_the_rack_and_pinion_slots(self, sw):
        doc = _mate_assembly()
        data = _mate_data(doc, "MATE_RACKPINION")
        _add_mate(sw, doc, "rack_pinion", options={"pitch_diameter": 10}, unit="mm")
        assert set(data.EntitiesToMate) == {enums.RACK_ENTITY_RACK, enums.RACK_ENTITY_PINION}
        assert data.DiameterVal == pytest.approx(0.01)

    def test_nothing_is_preselected(self, sw):
        doc = _mate_assembly()
        _mate_data(doc, "MATE_CAMFOLLOWER")
        marks = []
        original = type(doc).CreateMate

        def create(data):
            marks.extend(doc.SelectionManager.items)
            return original(doc, data)

        doc.handle("CreateMate", create)
        _add_mate(sw, doc, "cam")
        assert marks == []


class _SwappingGearData:
    """Mimics 2023: a write of numerator a / denominator b reads back as b:a."""

    @staticmethod
    def swap(data):
        data.GearRatioNumerator, data.GearRatioDenominator = (
            data.GearRatioDenominator,
            data.GearRatioNumerator,
        )


class TestGearRatioReadBack:
    def _assembly_that_swaps(self, sw):
        doc = _mate_assembly()
        data = _mate_data(doc, "MATE_GEAR")
        original = type(doc).CreateMate

        def create(mate_data):
            feature = original(doc, mate_data)
            _SwappingGearData.swap(mate_data)
            feature.type_name = "MateGear"

            def modify(definition, top, component):
                _SwappingGearData.swap(definition)
                return True

            feature.handle("ModifyDefinition", modify)
            return feature

        doc.handle("CreateMate", create)
        return doc, data

    def test_create_corrects_a_reversed_ratio(self, sw):
        doc, data = self._assembly_that_swaps(sw)
        result = _add_mate(sw, doc, "gear", options={"ratio_numerator": 2, "ratio_denominator": 1})
        assert result["ratio_corrected"] is True
        assert result["ratio"] == [2.0, 1.0]
        assert (data.GearRatioNumerator, data.GearRatioDenominator) == (2.0, 1.0)

    def test_create_leaves_a_correct_ratio_alone(self, sw):
        doc = _mate_assembly()
        _mate_data(doc, "MATE_GEAR")
        result = _add_mate(sw, doc, "gear", options={"ratio_numerator": 2, "ratio_denominator": 1})
        assert result["ratio_corrected"] is False
        assert result["ratio"] == [2.0, 1.0]

    def test_modify_keeps_the_ratio_when_only_reverse_changes(self, sw):
        from solidworks_mcp.ops import features

        doc, data = self._assembly_that_swaps(sw)
        _add_mate(sw, doc, "gear", options={"ratio_numerator": 2, "ratio_denominator": 7})
        session = sw(doc)
        result = session.com.call(
            features.edit_feature, session, "modify", feature="Mate1", parameters={"reverse": True}
        )
        assert result["ratio_corrected"] is True
        assert (data.GearRatioNumerator, data.GearRatioDenominator) == (2.0, 7.0)
        assert data.Reverse is True

    def test_modify_applies_a_new_numerator(self, sw):
        from solidworks_mcp.ops import features

        doc, data = self._assembly_that_swaps(sw)
        _add_mate(sw, doc, "gear", options={"ratio_numerator": 2, "ratio_denominator": 1})
        session = sw(doc)
        session.com.call(
            features.edit_feature, session, "modify", feature="Mate1", parameters={"ratio_numerator": 5}
        )
        assert (data.GearRatioNumerator, data.GearRatioDenominator) == (5.0, 1.0)


class TestMateModifyWithoutAccessSelections:
    # Mate feature data has no AccessSelections; on 2023 calling it raised and every
    # mate modify failed with MODIFY_FAILED.

    def test_mate_modify_does_not_call_access_selections(self, sw):
        from solidworks_mcp.ops import features

        doc = _mate_assembly()
        data = _mate_data(doc, "MATE_SCREW")

        def missing(*args):
            raise AttributeError("<unknown>.AccessSelections")

        data.AccessSelections = missing
        _add_mate(sw, doc, "screw")
        doc.mate_group.sub_features[0].type_name = "MateScrew"
        session = sw(doc)
        result = session.com.call(
            features.edit_feature, session, "modify", feature="Mate1", parameters={"revolution_value": 4}
        )
        assert result["modified"] == ["revolution_value"]
        assert data.RevolutionVal == 4.0


class TestStandardMateError:
    def test_addmate5_mate_in_error_raises_mate_error(self, sw):
        from solidworks_mcp.com.connection import SolidWorksError

        doc = _mate_assembly()
        doc.next_mate_error = 51  # what 2023 reported for a contradictory coincident mate
        with pytest.raises(SolidWorksError) as excinfo:
            _add_mate(sw, doc, "coincident")
        assert excinfo.value.code == "MATE_ERROR"
        assert excinfo.value.details["mate"] == "Mate1"

    def test_addmate5_mate_without_error_reports_ok(self, sw):
        doc = _mate_assembly()
        result = _add_mate(sw, doc, "coincident")
        assert result["status"] == "ok"
        assert result["mate"] == "Mate1"


# --- Exploded view steps -----------------------------------------------------


class TestExplodeStepComponentSelection:
    # Live on 2023, CreateSelectData was already invoked by pywin32's attribute
    # lookup; calling the result raised, the select data fell back to None and
    # every add_step failed with SELECTION_FAILED.

    def test_select_data_resolved_by_the_lookup_still_carries_mark_1(self, sw):
        from fakes.sw import _SelectData
        from test_exploded import ExplodingAssembly

        from solidworks_mcp.ops import exploded

        doc = ExplodingAssembly()
        doc.views.append("ExplView1")
        doc.SelectionManager.CreateSelectData = _SelectData()  # a value, as late binding returns
        seen = []

        def select_lid(append, data, popup):
            seen.append(getattr(data, "Mark", None))
            doc._select(doc.components[1], append, data.Mark)
            return True

        doc.components[1].Select4 = select_lid
        session = sw(doc)
        data = session.com.call(
            exploded.exploded_view,
            session,
            "add_step",
            unit="mm",
            name="ExplView1",
            components=["Lid-1"],
            direction={"component": "Base-1", "kind": "edge", "index": 0},
            distance=40,
        )
        assert seen == [1]
        assert data["step"] == "Explode Step1"

    def test_direction_index_is_left_unset_for_the_entity(self, sw):
        # 0 is swExplodeDirectionIndex_XAxis: live on 2023 it overrode a Z edge and
        # the component moved along X.
        from test_exploded import ExplodingAssembly

        from solidworks_mcp.ops import exploded

        doc = ExplodingAssembly()
        doc.views.append("ExplView1")
        indices = []
        original = doc.config.AddExplodeStep2

        def record(*args):
            indices.append(args[1])
            return original(*args)

        doc.config.handle("AddExplodeStep2", record)
        session = sw(doc)
        session.com.call(
            exploded.exploded_view,
            session,
            "add_step",
            unit="mm",
            name="ExplView1",
            components=["Lid-1"],
            direction={"component": "Base-1", "kind": "edge", "index": 0},
            distance=40,
        )
        assert indices == [enums.EXPLODE_DIRECTION_UNSET] == [-1]


# --- Removing .p2m appearances ----------------------------------------------


def _array_kind(variant) -> str:
    """'int_array' / 'dispatch_array' for a fake or a pywin32 VARIANT."""
    kind = getattr(variant, "kind", None)
    if kind:
        return kind
    import pythoncom

    return {
        pythoncom.VT_ARRAY | pythoncom.VT_I4: "int_array",
        pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH: "dispatch_array",
    }.get(getattr(variant, "varianttype", None), "other")


def test_render_material_delete_passes_integer_id_arrays(sw, tmp_path):
    # On 2023 pm() returned the zero-argument lookup result (False) and the ids went
    # as a VT_DISPATCH array, so nothing was ever removed.
    from fakes.sw import unwrap
    from test_rendering import _part

    from solidworks_mcp.ops import rendering

    p2m = tmp_path / "red.p2m"
    p2m.write_text("x")
    doc = _part()
    seen = []
    original = doc.Extension.DeleteDisplayStateSpecificRenderMaterial

    def record(ids1, ids2):
        seen.append((unwrap(ids1), unwrap(ids2), _array_kind(ids1)))
        return original(ids1, ids2)

    doc.Extension.DeleteDisplayStateSpecificRenderMaterial = record
    session = sw(doc)
    session.com.call(rendering.appearance, session, "apply", target="face", index=1, p2m=str(p2m))
    removed = session.com.call(rendering.appearance, session, "remove", p2m="")
    assert removed["removed_render_materials"] == [str(p2m)]
    ((ids1, ids2, kind),) = seen
    # One id per array, as an integer array (GetMaterialIds' values), not a dispatch array.
    assert [type(v) for v in list(ids1) + list(ids2)] == [int, int]
    assert kind == "int_array"


# --- Scene update ------------------------------------------------------------


class _StagedScene:
    """ISwScene as seen on 2023: a property reads back its old value until Modify."""

    _PROPS = ("BackgroundType", "FloorOffset", "EnvironmentRotation", "FloorShadows")

    def __init__(self):
        object.__setattr__(self, "_committed", dict.fromkeys(self._PROPS, 0.0))
        object.__setattr__(self, "_pending", {})

    def __getattr__(self, name):
        if name in self._PROPS:
            return self._committed[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        self._pending[name] = value

    def Modify(self):
        self._committed.update(self._pending)
        self._pending.clear()
        return True


def test_scene_update_reads_values_back_after_modify(sw):
    from test_rendering import _part

    from solidworks_mcp.ops import rendering

    doc = _part()
    doc.config.scene = _StagedScene()
    session = sw(doc)
    data = session.com.call(
        rendering.scene,
        session,
        "scene",
        "update",
        settings={"floor_offset": 0.01, "environment_rotation": 0.5},
    )
    assert data["updated"] == ["environment_rotation", "floor_offset"]
    assert doc.config.scene.FloorOffset == 0.01


# --- Decal creation: IRenderMaterial through the vtable ------------------------


def test_decal_create_sets_the_render_material_and_reads_the_image_back(sw, tmp_path):
    # Live on 2023 the decal's IDispatch refused TextureFilename; the members are
    # reached through the dual interface's vtable (com/vtable.py). Fakes are served
    # by plain attribute access, so this pins the order and the read-back.
    from test_rendering import _part

    from solidworks_mcp.ops import rendering

    image = tmp_path / "logo.png"
    image.write_bytes(b"x")
    doc = _part()
    session = sw(doc)
    data = session.com.call(rendering.decal, session, "create", image=str(image), face_indices=[0])
    item = doc.Extension.decals[data["decal_id"]]
    assert item.TextureFilename == str(image)
    assert item.FitWidth is True
    assert data["decals"] == 1
    assert data["verification"] == "live-verified on 2023"


def test_decal_image_that_does_not_take_is_an_error(sw, tmp_path):
    from test_rendering import FakeDecal, _part

    from solidworks_mcp.ops import rendering

    class Ignoring(FakeDecal):
        def __setattr__(self, name, value):
            if name == "TextureFilename" and value is not None:
                return
            super().__setattr__(name, value)

    image = tmp_path / "logo.png"
    image.write_bytes(b"x")
    doc = _part()
    doc.Extension.CreateDecal = Ignoring
    session = sw(doc)
    with pytest.raises(SolidWorksError) as excinfo:
        session.com.call(rendering.decal, session, "create", image=str(image), face_indices=[0])
    assert excinfo.value.code == "DECAL_FAILED"
    assert doc.Extension.decals == {}


def test_decals_are_found_by_id_not_by_get_decal_with_an_empty_configuration(sw, tmp_path):
    # Live on 2023 GetDecal(id, "") returned null for an existing decal.
    from test_rendering import _part

    from solidworks_mcp.ops import rendering

    image = tmp_path / "logo.png"
    image.write_bytes(b"x")
    doc = _part()
    doc.Extension.GetDecal = lambda decal_id, config: None
    session = sw(doc)
    created = session.com.call(rendering.decal, session, "create", image=str(image), face_indices=[0])
    read = session.com.call(rendering.decal, session, "read", decal_id=created["decal_id"])
    assert read["image"] == str(image)
    session.com.call(rendering.decal, session, "delete", decal_id=created["decal_id"])
    assert doc.Extension.decals == {}


# --- vtable module -------------------------------------------------------------


def test_vtable_calls_fall_back_to_attributes_for_non_com_objects():
    from solidworks_mcp.com import vtable

    class Plain:
        Value = 1

        def Twice(self, x):
            return 2 * x

    obj = Plain()
    assert vtable.call(obj, "IAnything", "Value", vtable.GET) == 1
    vtable.call(obj, "IAnything", "Value", vtable.PUT, 5)
    assert obj.Value == 5
    assert vtable.call_with_refs(obj, "IAnything", "Twice", vtable.METHOD, 4) == (8, [])


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows COM")
def test_vtable_pointer_offset_is_calibrated_against_a_known_address():
    pytest.importorskip("pythoncom")
    import ctypes

    import pythoncom

    from solidworks_mcp.com import vtable

    assert vtable.available()
    raw = ctypes.c_void_p()
    assert ctypes.windll.ole32.CreateBindCtx(0, ctypes.byref(raw)) == 0
    wrapped = pythoncom.ObjectFromAddress(raw.value, pythoncom.IID_IBindCtx)
    assert vtable._raw(wrapped) == raw.value
    vtable._release(raw.value)


# --- Tab and slot / double hem: unsupported on 2023, reported as such ------------


def test_tab_and_slot_whose_edge_does_not_take_is_unsupported(sw, monkeypatch):
    from fakes import FakeDefinition
    from test_sheetmetal_ext import _part, _run

    from solidworks_mcp.com import constants as swconst
    from solidworks_mcp.util.result import ToolError

    monkeypatch.setattr(swconst, "_table", {"swFmTabAndSlot": 902})

    class IgnoresEdge(FakeDefinition):
        def __setattr__(self, name, value):
            if name == "SelectionTabEdge":
                value = None
            super().__setattr__(name, value)

    doc = _part()
    group = IgnoresEdge("TabAndSlotGroup")
    data_object = FakeDefinition("TabAndSlot")
    data_object.handle("SelectionAddNewGroup", lambda: group)
    doc.FeatureManager.definitions[902] = data_object
    with pytest.raises(ToolError) as excinfo:
        _run(sw, doc, "tab_and_slot", edge_index=0, options={"slot_face_index": 1})
    assert excinfo.value.code == "UNSUPPORTED_CAPABILITY"
    assert not doc.FeatureManager.called("CreateFeature")


def test_double_hem_that_creates_nothing_is_unsupported(sw):
    from test_sheetmetal_ext import _part, _run

    from solidworks_mcp.util.result import ToolError

    doc = _part()  # InsertSheetMetalHem2 is not set up to create anything
    with pytest.raises(ToolError) as excinfo:
        _run(sw, doc, "hem", edge_index=0, options={"type": "double", "length": 5, "gap": 1})
    assert excinfo.value.code == "UNSUPPORTED_CAPABILITY"


# ---------------------------------------------------------------------------
# Add-ins: LoadAddIn can raise for an add-in that does load (2023 SP5)
# ---------------------------------------------------------------------------


class _ThrowingLoadApp(FakeApp):
    """LoadAddIn raises like RPC_E_SERVERFAULT; ``loads`` says whether the add-in loaded anyway."""

    GUID = "3cda64dc-4024-4497-8d28-9985e7a50ec0"
    DLL = "C:/Program Files/SOLIDWORKS Corp/SOLIDWORKS/sldPresMgr.dll"

    def __init__(self, doc, loads):
        super().__init__(doc)
        self.loads = loads
        self.loaded = False

    def LoadAddIn(self, dll):
        self.loaded = self.loads
        raise RuntimeError("(-2147417851, 'The server threw an exception.', None, None)")

    def GetAddInObject(self, clsid):
        return object() if self.loaded and clsid == "{" + self.GUID + "}" else None


@pytest.mark.parametrize("loads", [True, False])
def test_addin_load_that_raises_is_decided_by_get_addin_object(sw, monkeypatch, loads):
    from solidworks_mcp.ops import addins

    entry = {"guid": _ThrowingLoadApp.GUID, "title": "Presentation Manager", "dll": _ThrowingLoadApp.DLL}
    monkeypatch.setattr(addins, "_read_registry", lambda: [dict(entry)])
    doc = FakePart()
    app = _ThrowingLoadApp(doc, loads)
    session = sw(doc, app=app)
    if loads:
        data = session.com.call(addins.add_addin, session, "Presentation Manager")
        assert data["loaded"] is True
        assert data["result"] == "Exception"
        assert "server threw an exception" in data["warning"]
    else:
        with pytest.raises(SolidWorksError) as excinfo:
            session.com.call(addins.add_addin, session, "Presentation Manager")
        assert excinfo.value.code == "ADDIN_LOAD_FAILED"
        assert "raised" in excinfo.value.message


# --- Appearance copy, paste and removal ----------------------------------------


def _face_part():
    from test_rendering import _part

    from solidworks_mcp.com import selection

    doc = _part()
    face = selection.flatten_faces(doc)[0]
    return doc, face


def test_paste_runs_with_the_target_selected_and_reads_the_appearance_back(sw, monkeypatch):
    # Live on 2023 PasteAppearance returned true and changed nothing unless the face
    # was selected while it ran; the paste result carries what was read back.
    from solidworks_mcp.ops import rendering

    doc, face = _face_part()
    real = rendering.compat.is_com_object
    monkeypatch.setattr(rendering.compat, "is_com_object", lambda v: v is face or real(v))
    selected_during = []

    def paste(entity, target):
        selected_during.append([item for item, _mark in doc.SelectionManager.items])
        entity.MaterialPropertyValues = (1.0, 0.0, 0.0, 1, 1, 0.5, 0.4, 0.0, 0.0)
        return True

    app = FakeApp(doc)
    app.handle("PasteAppearance", paste)
    session = sw(doc, app=app)
    data = session.com.call(rendering.appearance, session, "paste", target="face", index=0)
    assert selected_during == [[face]]
    assert doc.SelectionManager.items == []
    assert data["read_back"]["color"] == [255, 0, 0]


def test_copy_that_returns_false_is_an_error_and_clears_the_selection(sw):
    from solidworks_mcp.ops import rendering

    doc, _face = _face_part()
    app = FakeApp(doc)
    app.handle("CopyAppearance", lambda entity: False)
    session = sw(doc, app=app)
    with pytest.raises(SolidWorksError) as excinfo:
        session.com.call(rendering.appearance, session, "copy", target="face", index=0)
    assert excinfo.value.code == "APPEARANCE_FAILED"
    assert doc.SelectionManager.items == []


def test_removing_a_face_colour_is_verified_by_reading_it_back(sw):
    from solidworks_mcp.ops import rendering

    doc, face = _face_part()
    face.MaterialPropertyValues = (0.0, 1.0, 0.0, 1, 1, 0.5, 0.4, 0.0, 0.0)

    def remove(config, names):
        face.MaterialPropertyValues = None
        return True

    face.RemoveMaterialProperty2 = remove
    session = sw(doc)
    data = session.com.call(rendering.appearance, session, "remove", target="face", index=0)
    assert data["removed"] is True
    assert face.MaterialPropertyValues is None


def test_removing_a_face_colour_that_stays_is_an_error(sw):
    from solidworks_mcp.ops import rendering

    doc, face = _face_part()
    face.MaterialPropertyValues = (0.0, 1.0, 0.0, 1, 1, 0.5, 0.4, 0.0, 0.0)
    face.RemoveMaterialProperty2 = lambda config, names: True
    session = sw(doc)
    with pytest.raises(SolidWorksError) as excinfo:
        session.com.call(rendering.appearance, session, "remove", target="face", index=0)
    assert excinfo.value.code == "APPEARANCE_FAILED"


def test_removing_a_colour_that_was_never_set_reports_nothing_removed(sw):
    from solidworks_mcp.ops import rendering

    doc, face = _face_part()
    calls = []
    face.RemoveMaterialProperty2 = lambda *args: calls.append(args) or True
    session = sw(doc)
    data = session.com.call(rendering.appearance, session, "remove", target="face", index=0)
    assert data["removed"] is False
    assert calls == []


def test_component_p2m_left_by_delete_is_removed_with_remove_material_property2(sw, tmp_path):
    from test_rendering import FakeRenderMaterial

    from solidworks_mcp.ops import rendering

    p2m = tmp_path / "red.p2m"
    p2m.write_text("x")
    doc, _face = _face_part()
    # The delete returns true and leaves the material listed, as live for a component.
    doc.Extension.handle("DeleteDisplayStateSpecificRenderMaterial", lambda a, b: True)
    rendering_material = FakeRenderMaterial(str(p2m))
    doc.Extension.materials.append(rendering_material)
    component = FakeComObject()

    def remove(config, names):
        doc.Extension.materials.remove(rendering_material)
        return True

    component.handle("RemoveMaterialProperty2", remove)
    result = rendering._remove_appearance(doc, "component", component, "")
    assert result["removed_render_materials"] == [str(p2m)]
    assert "RemoveMaterialProperty2" in result["note"]


# --- Hinge angle and modify read-back --------------------------------------------


def _hinge_assembly(store_angle=None):
    """An assembly whose CreateMate, like 2023's, keeps its own hinge angle."""
    import math

    doc = _mate_assembly()
    data = _mate_data(doc, "MATE_HINGE")
    original = doc.CreateMate

    def create(mate_data):
        if store_angle is not None:
            # 2023: the angle stays at the default and the limits become offsets.
            requested = mate_data.Angle
            mate_data.MinVal, mate_data.MaxVal = (
                mate_data.MaxVal - requested,
                mate_data.MinVal - requested,
            )
            mate_data.Angle = math.radians(store_angle)
        return original(mate_data)

    doc.CreateMate = create
    return doc, data


def test_hinge_whose_angle_does_not_take_is_removed_and_unsupported(sw):
    doc, _data = _hinge_assembly(store_angle=30)
    with pytest.raises(ToolError) as excinfo:
        _add_mate(sw, doc, "hinge", count=6, options={"angle": 45, "min_angle": 0, "max_angle": 90})
    assert excinfo.value.code == "UNSUPPORTED_CAPABILITY"
    details = excinfo.value.details
    assert details["requested_degrees"] == {"angle": 45.0, "min_angle": 0.0, "max_angle": 90.0}
    assert details["read_back_degrees"]["angle"] == pytest.approx(30.0)
    assert details["read_back_degrees"]["min_angle"] == pytest.approx(45.0)
    assert doc.called("EditDelete")


def test_hinge_whose_angle_takes_is_kept(sw):
    doc, _data = _hinge_assembly()
    result = _add_mate(sw, doc, "hinge", count=6, options={"angle": 45, "min_angle": 0, "max_angle": 90})
    assert result["status"] == "ok"
    assert not doc.called("EditDelete")


def test_modify_whose_value_does_not_take_is_an_error(sw):
    from fakes import FakeDefinition, FakeFeature, FakePart, box_body

    from solidworks_mcp.ops import features

    doc = FakePart(bodies=[box_body()])
    definition = FakeDefinition("Hem", Length=0.005)
    hem = doc.add_feature(FakeFeature("Hem1", "Hem", definition=definition))
    # ModifyDefinition says true, but the feature keeps its old length.
    hem.handle("ModifyDefinition", lambda d, top, comp: setattr(d, "Length", 0.005) or True)
    session = sw(doc)
    with pytest.raises(SolidWorksError) as excinfo:
        session.com.call(
            features.edit_feature, session, "modify", feature="Hem1", parameters={"length": 8}, unit="mm"
        )
    assert excinfo.value.code == "MODIFY_FAILED"
    assert excinfo.value.details["not_kept"]["Length"]["read_back"] == pytest.approx(0.005)


def test_linear_coupler_leaves_the_reference_components_to_solidworks(sw):
    # Live on 2023 setting ReferenceComponent1/2 to the entities' own components
    # coupled nothing (warning 51); left unset, a 1:2 coupler moved the blocks 1:2.
    doc = _mate_assembly()
    data = _mate_data(doc, "MATE_LINEARCOUPLER")
    _add_mate(sw, doc, "linear_coupler", options={"ratio_numerator": 1, "ratio_denominator": 2})
    assert data.MateEntity1 is not None
    assert data.MateEntity2 is not None
    assert not hasattr(data, "ReferenceComponent1")
    assert not hasattr(data, "ReferenceComponent2")


def test_an_unknown_unit_is_an_invalid_parameter_not_a_crash():
    import json

    from solidworks_mcp.util import result, units

    try:
        units.parse_unit("deg")
    except units.UnknownUnitError as exc:
        payload = json.loads(result.from_exception("modify_dimension", exc))
    assert payload["error"]["code"] == "INVALID_PARAMETER"


# --- Camera position ---------------------------------------------------------------


class _Camera:
    """ICamera as on 2023: the spherical read-back follows SetPositionCartesian."""

    def __init__(self, moves=True):
        import math

        self.math = math
        self.moves = moves
        self.Type = enums.CAMERA_TYPE_AIMED
        self.PositionType = enums.CAMERA_POSITION_SPHERICAL
        self.FieldOfViewAngle = 0.5
        self.TargetPointPosition = type("Point", (), {"ArrayData": (0.03, 0.03, 0.01)})()
        self.spherical = (0.25, 0.4, 0.5)

    def SetPositionCartesian(self, x, y, z):
        if not self.moves:
            return
        dx, dy, dz = x - 0.03, y - 0.03, z - 0.01
        distance = self.math.sqrt(dx * dx + dy * dy + dz * dz)
        self.spherical = (distance, self.math.atan2(dx, dz), self.math.asin(dy / distance))

    def GetPositionSpherical(self):
        return self.spherical


_MOVE = {"id": 0, "position": [200, 150, 100]}


def _camera_part(camera):
    from test_rendering import _part

    doc = _part()
    doc.Extension.GetCameraCount = lambda: 1
    doc.Extension.GetCameraById = lambda i: camera
    return doc


def test_camera_position_is_set_cartesian_and_checked_through_the_spherical_read_back(sw):
    from solidworks_mcp.ops import rendering

    camera = _Camera()
    session = sw(_camera_part(camera))
    data = session.com.call(
        rendering.scene,
        session,
        "camera",
        "update",
        settings={"id": 0, "position": [200, 150, 100]},
        unit="mm",
    )
    assert camera.PositionType == enums.CAMERA_POSITION_CARTESIAN
    assert data["position"]["distance_from_target"] == pytest.approx(0.2267, abs=1e-4)
    assert data["verification"] == "live-verified on 2023"


def test_camera_position_that_does_not_take_is_an_error(sw):
    from solidworks_mcp.ops import rendering

    session = sw(_camera_part(_Camera(moves=False)))
    with pytest.raises(SolidWorksError) as excinfo:
        session.com.call(
            rendering.scene,
            session,
            "camera",
            "update",
            settings={"id": 0, "position": [200, 150, 100]},
            unit="mm",
        )
    assert excinfo.value.code == "CAMERA_FAILED"


def test_part_colour_uses_full_ambient_and_diffuse(sw):
    # Live on 2023 ambient 0.5 / diffuse 0.8 made #3a6ea5 look near black.
    from test_rendering import _part

    from solidworks_mcp.ops import rendering

    doc = _part()
    session = sw(doc)
    session.com.call(rendering.appearance, session, "apply", color="#3a6ea5")
    assert doc.Extension.color[3:5] == [1.0, 1.0]
