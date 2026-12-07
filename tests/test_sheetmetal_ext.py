"""Offline tests for the sheet-metal feature types added in the 2018-2027 expansion.

Every route here is checked against fakes only (mock-tested). The fakes record the
exact argument vectors, so these tests pin the documented signatures from the
SolidWorks 2025 API Help.
"""

from __future__ import annotations

import pytest
from fakes import FakeDefinition, FakeFeature, FakePart, box_body

from solidworks_mcp.com import constants as swconst
from solidworks_mcp.com.connection import SolidWorksError
from solidworks_mcp.ops import sheetmetal
from solidworks_mcp.util.result import ToolError


def _part(flat_pattern: bool = True) -> FakePart:
    doc = FakePart(bodies=[box_body(z1=0.002)])
    if flat_pattern:
        doc.add_feature(FakeFeature("Flat-Pattern1", "FlatPattern"))
    return doc


def _run(sw, doc, feature_type, **kwargs):
    session = sw(doc)
    return session.com.call(sheetmetal.sheet_metal_feature, session, feature_type, unit="mm", **kwargs)


@pytest.fixture
def constants(monkeypatch):
    """Pretend the type library was read and exposes the given members."""

    def install(**members):
        monkeypatch.setattr(swconst, "_table", dict(members))

    return install


class TestHem:
    def test_closed_hem_passes_the_16_argument_vector(self, sw):
        doc = _part()
        doc.FeatureManager.creates("InsertSheetMetalHem2", "Hem")
        data = _run(sw, doc, "hem", edge_indices=[0, 1], options={"type": "closed", "length": 5})

        args = doc.FeatureManager.called("InsertSheetMetalHem2")[0]
        assert len(args) == 16
        assert args[0] == 1  # swHemTypes_e closed
        assert args[1] == 0  # swHemPositionTypeInside (type library; the Help page says 1)
        assert args[3] == pytest.approx(0.005)
        assert data["feature"] == "Hem1"
        assert data["edge_count"] == 2
        assert data["verification"] == "live-verified on 2023"

    def test_rolls_back_before_flat_pattern_and_forward_again(self, sw):
        doc = _part()
        doc.FeatureManager.creates("InsertSheetMetalHem2", "Hem")
        _run(sw, doc, "hem", edge_index=0, options={"type": "closed", "length": 5})
        modes = [args[0] for args in doc.FeatureManager.called("EditRollback")]
        assert len(modes) == 2

    def test_rolled_hem_needs_angle_and_radius(self, sw):
        with pytest.raises(ToolError) as excinfo:
            _run(sw, _part(), "hem", edge_indices=[0], options={"type": "rolled", "radius": 1})
        assert excinfo.value.code == "MISSING_PARAMETER"
        assert "angle" in excinfo.value.message

    def test_unknown_option_is_rejected(self, sw):
        with pytest.raises(ToolError) as excinfo:
            _run(sw, _part(), "hem", edge_indices=[0], options={"lenght": 5})
        assert excinfo.value.code == "INVALID_PARAMETER"
        assert "lenght" in excinfo.value.message

    def test_out_of_range_edge(self, sw):
        with pytest.raises(ToolError) as excinfo:
            _run(sw, _part(), "hem", edge_indices=[99], options={"length": 5})
        assert excinfo.value.code == "EDGE_NOT_FOUND"

    def test_void_return_with_no_new_feature_is_a_failure(self, sw):
        doc = _part()
        doc.FeatureManager.fail("InsertSheetMetalHem2", returns=None)
        with pytest.raises(SolidWorksError) as excinfo:
            _run(sw, doc, "hem", edge_indices=[0], options={"length": 5})
        assert excinfo.value.code == "SHEET_METAL_FAILED"


class TestMiterFlange:
    def test_uses_the_open_sketch_and_marks_edges_1(self, sw):
        doc = _part()
        doc.FeatureManager.creates("InsertSheetMetalMiterFlange", "MiterFlange")
        session = sw(doc)
        session.com.call(doc.SketchManager.InsertSketch, True)
        data = session.com.call(
            sheetmetal.sheet_metal_feature,
            session,
            "miter_flange",
            edge_indices=[0],
            options={"gap": 0.2},
            unit="mm",
        )
        args = doc.FeatureManager.called("InsertSheetMetalMiterFlange")[0]
        assert len(args) == 14
        assert args[2] == pytest.approx(0.0002)
        assert data["profile"] == "Sketch1"
        assert data["selection_marks"] == "sketch 0, edges 1"
        assert doc.SketchManager.ActiveSketch is None

    def test_retries_with_mark_0_when_mark_1_creates_nothing(self, sw):
        doc = _part()
        doc.add_feature(FakeFeature("Profile", "ProfileFeature"))
        attempts = []

        def create(*args):
            marks = [mark for _entity, mark in doc.SelectionManager.items]
            attempts.append(marks)
            if 1 in marks:
                return None
            return doc.new_feature("MiterFlange", "MiterFlange")

        doc.FeatureManager.handle("InsertSheetMetalMiterFlange", create)
        data = _run(sw, doc, "miter_flange", edge_indices=[0], options={"sketch": "Profile"})
        assert attempts == [[0, 1], [0, 0]]
        assert data["selection_marks"] == "sketch 0, edges 0"

    def test_needs_a_sketch(self, sw):
        with pytest.raises(ToolError) as excinfo:
            _run(sw, _part(), "miter_flange", edge_indices=[0])
        assert excinfo.value.code == "SKETCH_NOT_ACTIVE"


class TestSweptFlange:
    def test_populates_the_definition(self, sw, constants):
        constants(swFmSweptFlange=901)
        doc = _part()
        doc.add_feature(FakeFeature("Profile", "ProfileFeature"))
        definition = FakeDefinition("SweptFlange")
        doc.FeatureManager.definitions[901] = definition
        data = _run(
            sw, doc, "swept_flange", edge_indices=[0, 1], bend_radius=2, options={"sketch": "Profile"}
        )
        assert definition.Profile.Name == "Profile"
        assert definition.BendRadius == pytest.approx(0.002)
        assert definition.FlattenAlongPath is False
        assert data["path_edges"] == 2

    def test_unverified_constant_is_never_guessed(self, sw, constants):
        constants()
        doc = _part()
        with pytest.raises(ToolError) as excinfo:
            _run(sw, doc, "swept_flange", edge_indices=[0])
        assert excinfo.value.code == "CONSTANT_UNVERIFIED"
        assert not doc.FeatureManager.called("CreateDefinition")

    def test_null_definition_means_unsupported(self, sw, constants):
        constants(swFmSweptFlange=901)
        doc = _part()
        doc.add_feature(FakeFeature("Profile", "ProfileFeature"))
        with pytest.raises(ToolError) as excinfo:
            _run(sw, doc, "swept_flange", edge_indices=[0], options={"sketch": "Profile"})
        assert excinfo.value.code == "UNSUPPORTED_CAPABILITY"


class TestTabAndSlot:
    def test_fills_one_group(self, sw, constants):
        constants(swFmTabAndSlot=902)
        doc = _part()
        group = FakeDefinition("TabAndSlotGroup")
        data_object = FakeDefinition("TabAndSlot")
        data_object.handle("SelectionAddNewGroup", lambda: group)
        doc.FeatureManager.definitions[902] = data_object
        data = _run(
            sw,
            doc,
            "tab_and_slot",
            edge_index=0,
            options={"slot_face_index": 1, "tab_length": 10, "instances": 3},
        )
        assert group.TabLength == pytest.approx(0.01)
        assert group.SpacingNumberOfInstances == 3
        assert group.SelectionSlotFace is not None
        assert data["feature_type"] == "tab_and_slot"

    def test_needs_a_slot_face(self, sw):
        with pytest.raises(ToolError) as excinfo:
            _run(sw, _part(), "tab_and_slot", edge_index=0)
        assert excinfo.value.code == "MISSING_PARAMETER"

    def test_instances_must_be_whole(self, sw):
        with pytest.raises(ToolError) as excinfo:
            _run(sw, _part(), "tab_and_slot", edge_index=0, options={"slot_face_index": 1, "instances": 2.5})
        assert excinfo.value.code == "INVALID_PARAMETER"


class TestFormingToolAndVent:
    def test_forming_tool_legacy_route(self, sw, tmp_path):
        tool_file = tmp_path / "louver.sldftp"
        tool_file.write_text("x")
        doc = _part()
        doc.FeatureManager.creates("InsertFormToolFeature", "FormToolInstance")
        data = _run(
            sw,
            doc,
            "forming_tool",
            flip=True,
            options={"path": str(tool_file), "face_index": 1, "rotation": 90},
        )
        args = doc.FeatureManager.called("InsertFormToolFeature")[0]
        assert len(args) == 9
        assert args[1] is True
        assert args[2] == pytest.approx(1.5707963, rel=1e-6)
        assert data["feature_type"] == "forming_tool"

    def test_forming_tool_missing_file(self, sw):
        with pytest.raises(ToolError) as excinfo:
            _run(sw, _part(), "forming_tool", options={"path": "C:/nope.sldftp", "face_index": 1})
        assert excinfo.value.code == "FILE_NOT_FOUND"

    def test_vent_is_unsupported_and_says_why(self, sw):
        with pytest.raises(ToolError) as excinfo:
            _run(sw, _part(), "vent")
        assert excinfo.value.code == "UNSUPPORTED_CAPABILITY"
        assert "edit_feature" in excinfo.value.hint
