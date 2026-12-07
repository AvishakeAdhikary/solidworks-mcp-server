"""Phase 1b: API-signature fixes for the existing tools, pinned offline.

Each test reproduces the *documented* signature with a strict fake (wrong
argument count raises ``TypeError``, as late-bound COM does) and checks the code
now calls it correctly, plus that the 2023-verified fallback still runs on
builds where the newer member is missing. Signatures are from the SOLIDWORKS
2025 API Help; the page for each is named in the test docstring.
"""

from __future__ import annotations

import pytest
from fakes import (
    FakeAssembly,
    FakeComObject,
    FakeComponent,
    FakeDoc,
    FakeEdge,
    FakeFeature,
    FakePart,
    box_body,
)

from solidworks_mcp.com import compat, enums, selection
from solidworks_mcp.ops import analysis, assemblies, documents, drawings, features, sketches


def strict(arity: int, result=True):
    """A COM method with exactly ``arity`` parameters."""

    def method(*args):
        if len(args) != arity:
            raise TypeError(f"Invalid number of parameters (expected {arity}, got {len(args)})")
        return result(*args) if callable(result) else result

    return method


class FakeDrawing(FakeDoc):
    DOC_TYPE = 3

    def __init__(self, title: str = "Draw1"):
        super().__init__(title, default_planes=False)


# ---------------------------------------------------------------------------
# Enum fallbacks (used when swconst.tlb cannot be read)
# ---------------------------------------------------------------------------


class TestEnumFallbacks:
    def test_values_match_the_api_help(self):
        assert enums.INSERT_DIMS_NOT_MARKED_FOR_DRAWING == 524288
        assert enums.END_UP_TO_SELECTION == 10
        assert enums.END_THROUGH_ALL_BOTH == 9
        assert enums.END_UP_TO_NEXT == 11
        assert enums.OPEN_VIEWONLY == 4
        assert enums.MATE_SYMMETRIC == 8
        assert enums.MATE_WIDTH == 11
        assert enums.MATE_LOCK == 16


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------


class TestSaveAs:
    """IModelDocExtension~SaveAs3: 7 parameters (… ExportData, AdvancedSaveAsOptions, Errors, Warnings)."""

    def test_save_as_uses_the_seven_argument_saveas3(self, sw, tmp_path):
        doc = FakePart()
        doc.Extension.handle("SaveAs3", strict(7))
        session = sw(doc)
        target = str(tmp_path / "out" / "part.SLDPRT")
        data = session.com.call(documents.save_document, session, target)
        assert data["path"] == target
        assert len(doc.Extension.called("SaveAs3")) == 1
        assert doc.called("SaveAs4") == []

    def test_builds_without_saveas3_fall_back_to_saveas_then_saveas4(self, sw, tmp_path):
        doc = FakePart()
        doc.Extension.fail("SaveAs3", missing=True)
        doc.Extension.fail("SaveAs", missing=True)
        doc.handle("SaveAs4", strict(5))
        session = sw(doc)
        session.com.call(documents.save_document, session, str(tmp_path / "p.SLDPRT"))
        assert len(doc.called("SaveAs4")) == 1


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------


class TestThinExtrusion:
    """IFeatureManager~FeatureExtrusionThin2: 30 parameters, thin group right after Merge."""

    def test_thin_group_follows_merge(self, sw):
        doc = FakePart()
        manager = doc.FeatureManager
        manager.creates("FeatureExtrusionThin2", "Extrusion", "Boss-Extrude", body=box_body())
        session = sw(doc)
        session.com.call(doc.SketchManager.InsertSketch, True)
        session.com.call(features.extrude_feature, session, "thin", 10.0, thickness=2.0, unit="mm")
        (args,) = manager.called("FeatureExtrusionThin2")
        assert len(args) == 30
        assert args[17] is True  # Merge
        assert args[18] == pytest.approx(0.002)  # Thk1
        assert args[21] == 0  # RevThinDir: one direction
        assert args[27] == enums.START_SKETCH_PLANE  # T0


class TestFillet:
    """IFeatureManager~FeatureFillet2: 11 parameters, Ftyp is the 4th (no R2 slot)."""

    def test_featurefillet2_vector_when_fillet3_is_missing(self, sw):
        body = box_body()
        doc = FakePart(bodies=[body])
        manager = doc.FeatureManager
        manager.fail("FeatureFillet3", missing=True)
        manager.handle("FeatureFillet2", strict(11, lambda *a: doc.new_feature("Fillet", "Fillet")))
        session = sw(doc)
        session.com.call(features.add_edge_feature, session, "fillet", 1.0, edge_indices=[0], unit="mm")
        (args,) = manager.called("FeatureFillet2")
        assert args[3] == enums.FILLET_TYPE_SIMPLE


class TestDimensionSetter:
    """IDimension~SetSystemValue3(NewValue, WhichConfigurations, Config_names) -> swSetValueReturnStatus_e."""

    def test_setsystemvalue3_is_preferred(self):
        dimension = FakeComObject()
        dimension.handle("SetSystemValue3", strict(3, 0))
        assert compat.set_dimension_value(dimension, 0.01) == "SetSystemValue3/3"
        (args,) = dimension.called("SetSystemValue3")
        assert args[:2] == (0.01, 1)  # swSetValue_InThisConfiguration

    def test_a_nonzero_status_falls_back_to_the_property(self):
        dimension = FakeComObject()
        dimension.handle("SetSystemValue3", strict(3, 2))
        assert compat.set_dimension_value(dimension, 0.02) == "SystemValue"
        assert dimension.SystemValue == 0.02

    def test_older_builds_use_the_property(self):
        dimension = FakeComObject()
        dimension.fail("SetSystemValue3", missing=True)
        compat.set_dimension_value(dimension, 0.03)
        assert dimension.SystemValue == 0.03


class TestDisplayDimensionWalk:
    def _chain(self, accessor: str, count: int):
        dims = [FakeComObject() for _ in range(count)]
        for current, following in zip(dims, [*dims[1:], None]):
            current.handle(accessor, lambda f=following: f)
        return dims

    def test_drawing_views_use_the_view_accessors(self):
        dims = self._chain("GetNext5", 3)
        view = FakeComObject()
        view.handle("GetFirstDisplayDimension5", lambda: dims[0])
        assert list(compat.iter_display_dimensions(view)) == dims

    def test_features_keep_the_2023_walk(self):
        dims = self._chain("GetNext3", 2)
        feature = FakeComObject()
        feature.fail("GetFirstDisplayDimension6", missing=True)
        feature.fail("GetFirstDisplayDimension5", missing=True)
        feature.handle("GetFirstDisplayDimension", lambda: dims[0])
        assert list(compat.iter_display_dimensions(feature)) == dims
        assert all(d.called("GetNext5") == [] for d in dims)


# ---------------------------------------------------------------------------
# Sketches
# ---------------------------------------------------------------------------


class TestSketchChamfer:
    """swSketchChamferType_e: DistanceAngle 0, DistanceDistance -1, DistanceEqual 2."""

    def test_equal_distance_type(self, sw):
        doc = FakePart()
        vertex = FakeComObject()

        def pick(*args):  # a real pick grows the selection
            doc._select(vertex, args[5], args[6])
            return True

        doc.Extension.handle("SelectByID2", pick)
        doc.SketchManager.handle("CreateChamfer", strict(3, True))
        session = sw(doc)
        session.com.call(doc.SketchManager.InsertSketch, True)
        session.com.call(
            sketches.add_entities,
            session,
            [{"entity_type": "chamfer", "distance": 2, "vx": 0, "vy": 0}],
            "mm",
        )
        (args,) = doc.SketchManager.called("CreateChamfer")
        assert args[0] == 2
        assert args[1] == pytest.approx(0.002)


class TestSpline:
    """ISketchManager~CreateSpline3(PointData, Surfs, Direction, SimulateNaturalEnds, ByRef Status), 2018+."""

    def test_createspline3_first(self, sw):
        doc = FakePart()
        doc.SketchManager.handle("CreateSpline3", strict(5, lambda *a: FakeComObject()))
        session = sw(doc)
        session.com.call(doc.SketchManager.InsertSketch, True)
        session.com.call(
            sketches.add_entities, session, [{"entity_type": "spline", "points": [0, 0, 10, 5, 20, 0]}], "mm"
        )
        assert len(doc.SketchManager.called("CreateSpline3")) == 1
        assert doc.SketchManager.called("CreateSpline") == []


# ---------------------------------------------------------------------------
# Topology and selection
# ---------------------------------------------------------------------------


class TestTopologyAccessors:
    def test_vertex_point_uses_getpoint(self):
        vertex = FakeComObject()
        vertex.handle("GetPoint", lambda: (0.001, 0.002, 0.003))
        assert selection.vertex_point(vertex) == [0.001, 0.002, 0.003]

    def test_curve_point_prefers_evaluate2_and_falls_back(self):
        modern = FakeComObject()
        modern.handle("Evaluate2", strict(2, (1.0, 2.0, 3.0, 0.0)))
        assert selection.curve_point(modern, 0.5)[:3] == [1.0, 2.0, 3.0]

        legacy = FakeComObject()
        legacy.fail("Evaluate2", missing=True)
        legacy.handle("Evaluate", strict(1, (4.0, 5.0, 6.0)))
        assert selection.curve_point(legacy, 0.5) == [4.0, 5.0, 6.0]

    def test_edge_midpoint_still_reported(self):
        edge = FakeEdge((0, 0, 0), (0.02, 0, 0))
        assert selection.edge_geometry(edge)["mid"] == [0.01, 0.0, 0.0]


class TestGetSelectionTypes:
    """swSelectType_e: SKETCHSEGS 10, BODYFEATURES 22, REFCURVES 23, SOLIDBODIES 76."""

    @pytest.mark.parametrize(
        ("code", "label"),
        [(10, "sketch_segment"), (22, "feature"), (23, "reference_curve"), (76, "body"), (6, "point")],
    )
    def test_codes_are_labelled_by_the_documented_values(self, sw, code, label):
        doc = FakePart(bodies=[box_body()])
        named = FakeFeature("Thing1")
        doc.SelectionManager.items.append((named, 0))
        doc.SelectionManager.handle("GetSelectedObjectType3", lambda index, mark: code)
        session = sw(doc)
        data = session.com.call(analysis.get_selection, session)
        record = data["selection"][0]
        assert record["type"] == label
        if code != 10:  # sketch segments have no tree name
            assert record["name"] == "Thing1"


# ---------------------------------------------------------------------------
# Assemblies and sheet metal
# ---------------------------------------------------------------------------


class TestAddComponent:
    """IAssemblyDoc~AddComponent5: ExistingConfigName only applies when UseConfigForPartReferences is True."""

    def _run(self, sw, tmp_path, configuration):
        path = tmp_path / "bracket.SLDPRT"
        path.write_bytes(b"")
        assembly = FakeAssembly()
        component = FakeComponent("bracket-1")
        assembly.handle("AddComponent5", strict(8, component))
        session = sw(assembly)
        session.app.handle("OpenDoc6", lambda *a: FakePart("bracket"))
        session.app.handle("ActivateDoc3", lambda *a: assembly)
        session.com.call(assemblies.insert_component, session, str(path), configuration=configuration)
        (args,) = assembly.called("AddComponent5")
        return args

    def test_configuration_is_honoured(self, sw, tmp_path):
        args = self._run(sw, tmp_path, "Long")
        assert args[3] is True
        assert args[4] == "Long"

    def test_no_configuration_keeps_the_default(self, sw, tmp_path):
        args = self._run(sw, tmp_path, None)
        assert args[3] is False


class TestDrawingCompat:
    def test_setdisplaymode4_first_then_the_2023_form(self):
        modern = FakeComObject()
        modern.handle("SetDisplayMode4", strict(5, True))
        assert drawings._apply_display_mode(modern, "hlr", "front") == "hlr"

        older = FakeComObject()
        older.fail("SetDisplayMode4", missing=True)
        older.handle("SetDisplayMode3", strict(4, True))
        assert drawings._apply_display_mode(older, "hlr", "front") == "hlr"

    def test_model_annotations_try_the_2024_signature_first(self, sw):
        doc = FakeDrawing()
        doc.handle("InsertModelAnnotations4", strict(8, ("a", "b")))
        session = sw(doc)
        data = session.com.call(drawings.annotate, session, "model_dimensions", include_unmarked=True)
        assert data["inserted"] == 2
        (args,) = doc.called("InsertModelAnnotations4")
        assert args[1] & 524288  # not-marked-for-drawing bit

    def test_model_annotations_on_2023(self, sw):
        doc = FakeDrawing()
        doc.fail("InsertModelAnnotations4", missing=True)
        doc.handle("InsertModelAnnotations3", strict(6, ("a",)))
        session = sw(doc)
        data = session.com.call(drawings.annotate, session, "model_dimensions")
        assert data["inserted"] == 1
