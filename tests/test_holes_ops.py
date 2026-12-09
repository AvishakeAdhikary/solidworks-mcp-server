"""Hole Wizard and Advanced Hole ops, run against the fakes (the real ops, compat and selection)."""

from __future__ import annotations

import math

import pytest
from fakes import FakeHoleWizard, FakePart, box_body

from solidworks_mcp.ops import holes
from solidworks_mcp.util.result import ToolError

TOP = 1  # box_body face order: -Z, +Z, -Y, +Y, -X, +X
TOP_Z = 0.01
ON_TOP = [0.04, 0.03, TOP_Z]


def _part():
    doc = FakePart(bodies=[box_body(0.0, 0.0, 0.0, 0.08, 0.06, TOP_Z)])
    return doc, FakeHoleWizard(doc, top=TOP_Z)


def _wizard(sw, **kwargs):
    doc, wizard = _part()
    session = sw(doc)
    defaults = {"hole_type": "counterbore", "face_index": TOP, "positions": [ON_TOP], "unit": "m"}
    defaults.update(kwargs)
    result = session.com.call(holes.create_hole_wizard, session, **defaults)
    return doc, wizard, result


def _error(sw, **kwargs) -> ToolError:
    doc, _wizard_ = _part()
    session = sw(doc)
    defaults = {"hole_type": "counterbore", "face_index": TOP, "positions": [ON_TOP], "unit": "m"}
    defaults.update(kwargs)
    with pytest.raises(ToolError) as info:
        session.com.call(holes.create_hole_wizard, session, **defaults)
    return info.value


def _position_points(wizard):
    feature = wizard.features[-1]
    return [(p.X, p.Y) for p in feature.sub_features[0].points]


# ---------------------------------------------------------------------------
# names
# ---------------------------------------------------------------------------


def test_standard_and_fastener_names_are_matched_loosely():
    assert holes.resolve_standard("iso") == ("ISO", 8)
    assert holes.resolve_fastener("ISO", "socket head cap")[0] == "SocketHeadCap"
    with pytest.raises(ToolError) as info:
        holes.resolve_fastener("ISO", "nonsense")
    assert info.value.code == "INVALID_PARAMETER"


# ---------------------------------------------------------------------------
# Hole Wizard: the definition route
# ---------------------------------------------------------------------------


def test_counterbore_loads_the_standards_defaults_and_places_every_position(sw):
    positions = [[0.02, 0.015, TOP_Z], [0.04, 0.03, TOP_Z], [0.06, 0.045, TOP_Z]]
    _doc, wizard, result = _wizard(sw, positions=positions, size="M6", end="through_all")

    (data,) = wizard.data
    assert data.initialized == (0, 8, 139, "M6", 1)
    assert result["api"] == "CreateFeature(IWizardHoleFeatureData2)"
    assert (result["standard"], result["fastener"], result["holes"]) == ("ISO", "SocketHeadCap", 3)
    assert result["feature"] == wizard.features[0].Name
    # the first position is the snapped pick, moved onto the request; the others are new points
    assert _position_points(wizard) == [pytest.approx((p[0], p[1])) for p in positions]
    assert result["positions"] == [pytest.approx(p) for p in positions]
    assert result["positions_exact"] is True
    assert result["dimensions"]["cbore_diameter"] == pytest.approx(0.011)


def test_the_view_is_not_left_in_sketch_edit(sw):
    doc, _wizard_, _result = _wizard(sw, size="M6", end="through_all")
    assert doc.editing is False
    assert doc.SelectionManager.items == []


def test_blind_depth_diameter_and_options_become_data_properties(sw):
    _doc, wizard, result = _wizard(
        sw,
        size="M6",
        end="blind",
        depth=0.007,
        diameter=0.007,
        options={"cbore_diameter": 0.012, "cbore_depth": 0.003, "head_clearance": 0.001},
    )
    (data,) = wizard.data
    assert (data.HoleDepth, data.HoleDiameter) == (0.007, 0.007)
    assert (data.CounterBoreDiameter, data.CounterBoreDepth, data.HeadClearance) == (0.012, 0.003, 0.001)
    assert result["ignored_options"] == []


def test_lengths_are_converted_from_the_unit_and_angles_to_radians(sw):
    doc, wizard = _part()
    session = sw(doc)
    result = session.com.call(
        holes.create_hole_wizard,
        session,
        "countersink",
        TOP,
        [[40, 30, 10]],
        size="M6",
        end="through_all",
        options={"csink_angle": 100, "csink_diameter": 13},
        unit="mm",
    )
    (data,) = wizard.data
    assert data.CounterSinkDiameter == pytest.approx(0.013)
    assert data.CounterSinkAngle == pytest.approx(math.radians(100))
    assert result["unit"] == "mm"
    assert result["positions"][0] == pytest.approx([40, 30, 10])


def test_a_tapped_hole_gets_its_thread_written_back_through_modify_definition(sw):
    """2023: a tap from InitializeHole defaults is cut at 50.8 mm (warning 51) until
    ThreadDiameter and ThreadDepth are written through ModifyDefinition."""
    _doc, wizard, result = _wizard(sw, hole_type="tap", size="M6", end="blind", depth=0.006)
    (data,) = wizard.data
    (feature,) = wizard.features
    assert data.TapDrillDepth == 0.006
    assert data.ThreadDiameter == pytest.approx(0.006)
    assert data.ThreadDepth == pytest.approx(0.0045)  # 3/4 of the drill depth
    assert [c for c in feature.calls if c[0] == "ModifyDefinition"]
    assert (feature.error_code, feature.is_warning) == (0, False)
    assert result["warnings"] == []
    assert result["fastener"] == "TappedHole"


def test_tap_options_override_the_thread_defaults(sw):
    _doc, wizard, _result = _wizard(
        sw,
        hole_type="tap",
        size="M6",
        end="blind",
        depth=0.01,
        options={"thread_depth": 0.004, "tap_drill_diameter": 0.0052, "cosmetic_thread": True},
    )
    (data,) = wizard.data
    assert data.ThreadDepth == pytest.approx(0.004)
    assert data.TapDrillDiameter == pytest.approx(0.0052)
    assert data.CosmeticThreadType == 1


def test_a_through_tap_ends_its_thread_through(sw):
    _doc, wizard, _result = _wizard(sw, hole_type="tap", size="M6", end="through_all")
    (data,) = wizard.data
    assert data.ThreadEndCondition == 1


def test_fit_maps_to_the_hole_fit_property(sw):
    _doc, wizard, _result = _wizard(sw, hole_type="hole", size="M6", end="through_all", fit="loose")
    assert wizard.data[0].HoleFit == 2


def test_a_size_the_database_writes_with_a_diameter_sign_is_retried(sw):
    doc, wizard = _part()
    wizard.refuse_sizes = {"6.0"}
    session = sw(doc)
    result = session.com.call(
        holes.create_hole_wizard,
        session,
        "hole",
        TOP,
        [ON_TOP],
        fastener="DrillSizes",
        size="6.0",
        end="through_all",
        unit="m",
    )
    assert wizard.data[0].FastenerSize == "Ø6.0"
    assert result["size"] == "6.0"


def test_standard_and_default_fastener_follow_the_hole_type(sw):
    for hole_type, fastener in (
        ("countersink", "CTSKFlatHead"),
        ("hole", "ScrewClearances"),
        ("pipe_tap", "TaperedPipeTap"),
    ):
        _doc, _wizard_, result = _wizard(sw, hole_type=hole_type, size="M6", end="through_all")
        assert result["fastener"] == fastener


# ---------------------------------------------------------------------------
# Hole Wizard: the HoleWizard5 route (slots, legacy)
# ---------------------------------------------------------------------------


def test_a_slot_hole_uses_hole_wizard5_with_the_drill_angle_in_value5(sw):
    _doc, wizard, result = _wizard(
        sw, hole_type="hole_slot", size="M6", end="through_all", slot_length=0.015, positions=[ON_TOP]
    )
    (args,) = wizard.wizard5_calls
    assert args[:5] == (8, 8, 144, "M6", 1)
    assert args[5] == pytest.approx(0.0066)  # the standard's diameter, read from a round definition
    assert args[7] == 0.015  # Length
    values = args[8:20]
    assert values[4] == pytest.approx(math.radians(118))
    assert sum(1 for v in values if v) == 1
    assert result["api"] == "HoleWizard5"
    assert result["hole_type"] == "hole_slot"


def test_a_legacy_hole_takes_its_diameter_and_depth_directly(sw):
    _doc, wizard, result = _wizard(
        sw, hole_type="legacy", diameter=0.006, end="blind", depth=0.005, size=None
    )
    (args,) = wizard.wizard5_calls
    assert args[2:4] == (0, "")
    assert args[5:8] == (0.006, 0.005, 0.0)
    assert result["fastener"] == ""


# ---------------------------------------------------------------------------
# Hole Wizard: errors
# ---------------------------------------------------------------------------


def test_a_position_off_the_named_face_is_a_mismatch(sw):
    error = _error(sw, positions=[[0.04, 0.03, 0.0]], size="M6", end="through_all")
    assert error.code == "FACE_MISMATCH"


def test_a_position_off_the_body_is_face_not_found(sw):
    error = _error(sw, positions=[[0.5, 0.5, 0.5]], size="M6", end="through_all")
    assert error.code == "FACE_NOT_FOUND"


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"hole_type": "bolt"}, "INVALID_PARAMETER"),
        ({"end": "sideways"}, "INVALID_PARAMETER"),
        ({"end": "up_to_vertex"}, "UNSUPPORTED_CAPABILITY"),
        ({"end": "up_to_surface"}, "UNSUPPORTED_CAPABILITY"),
        ({"size": "M6", "end": "blind"}, "INVALID_PARAMETER"),  # blind needs depth
        ({"size": None, "end": "through_all"}, "INVALID_PARAMETER"),
        ({"size": "M6", "end": "through_all", "options": {"bogus": 1}}, "INVALID_PARAMETER"),
        ({"size": "M6", "end": "through_all", "fastener": "Nope"}, "INVALID_PARAMETER"),
        ({"size": "M6", "end": "through_all", "standard": "NoSuchStd"}, "INVALID_PARAMETER"),
        ({"size": "M6", "end": "through_all", "positions": []}, "INVALID_PARAMETER"),
        (
            {"hole_type": "hole_slot", "size": "M6", "end": "through_all"},
            "INVALID_PARAMETER",
        ),  # no slot_length
        ({"hole_type": "legacy", "end": "through_all"}, "INVALID_PARAMETER"),  # no diameter
        ({"size": "M6", "end": "through_all", "fit": "snug", "hole_type": "hole"}, "INVALID_PARAMETER"),
    ],
)
def test_bad_requests_are_rejected_before_solidworks(sw, kwargs, code):
    assert _error(sw, **kwargs).code == code


def test_solidworks_refusing_every_size_is_a_hole_wizard_error_with_the_attempts(sw):
    doc, wizard = _part()
    wizard.refuse_sizes = {"M77"}
    session = sw(doc)
    with pytest.raises(ToolError) as info:
        session.com.call(
            holes.create_hole_wizard, session, "hole", TOP, [ON_TOP], size="M77", end="through_all", unit="m"
        )
    assert info.value.code == "HOLE_WIZARD_FAILED"
    assert "M77" in str(info.value.details["attempts"])


def test_a_hard_feature_error_removes_the_feature(sw):
    doc, wizard = _part()
    session = sw(doc)
    original = wizard._hole_feature

    def broken(data, name):
        feature = original(data, name)
        feature.error_code, feature.is_warning = 12, False
        return feature

    wizard._hole_feature = broken
    with pytest.raises(ToolError) as info:
        session.com.call(
            holes.create_hole_wizard, session, "hole", TOP, [ON_TOP], size="M6", end="through_all", unit="m"
        )
    assert info.value.code == "HOLE_WIZARD_FAILED"
    assert wizard.features[0] not in doc.features


# ---------------------------------------------------------------------------
# Advanced Hole
# ---------------------------------------------------------------------------


def _advanced(sw, near, far=None, *, creates=True, results=(0, 0), positions=None):
    doc, wizard = _part()
    wizard.advanced_creates = creates
    wizard.advanced_results = results
    session = sw(doc)
    result = session.com.call(
        holes.create_advanced_hole,
        session,
        TOP,
        positions or [ON_TOP],
        near,
        far,
        unit="m",
    )
    return doc, wizard, result


def _props(element):
    return {k: v for k, v in vars(element).items() if k[:1].isupper()}


def test_an_advanced_hole_builds_near_and_far_elements(sw):
    near = [{"type": "counterbore", "size": "M6", "depth": 0.0064}]
    far = [{"type": "countersink", "size": "M6", "angle": 90}]
    _doc, wizard, result = _advanced(sw, near, far, positions=[[0.02, 0.015, TOP_Z], [0.05, 0.04, TOP_Z]])

    cbore, csink = wizard.elements
    assert cbore.ElementType == 0
    assert csink.ElementType == 1
    assert (cbore.Standard, cbore.FastenerType, cbore.Size) == (8, 139, "M6")
    assert cbore.Orientation == 0
    assert csink.Orientation == 1
    assert (cbore.BlindDepth, cbore.EndCondition) == (0.0064, 0)
    assert cbore.EndConditionOverride is True
    assert cbore.UseStandardDepth is False
    assert csink.Angle == pytest.approx(math.radians(90))
    assert csink.AngleOverride is True
    assert csink.FastenerType == 141  # CTSKFlatHead by default
    ((near_array, far_array, baseline, custom, tip),) = wizard.advanced_calls
    assert len(near_array.value) == 1
    assert len(far_array.value) == 1
    assert (baseline, custom, tip) == (False, False, False)
    assert result["holes"] == 2
    assert [e["type"] for e in result["near"]] == ["counterbore"]
    assert [e["fastener"] for e in result["far"]] == ["CTSKFlatHead"]
    assert result["positions"] == [pytest.approx([0.02, 0.015, TOP_Z]), pytest.approx([0.05, 0.04, TOP_Z])]


def test_an_advanced_hole_without_far_elements_passes_an_empty_array(sw):
    _doc, wizard, _result = _advanced(sw, [{"type": "straight", "size": "M6", "end": "through_all"}])
    ((_near, far_array, *_rest),) = wizard.advanced_calls
    assert far_array.value == []
    assert wizard.elements[0].EndCondition == 1


def test_element_diameter_overrides_and_custom_values(sw):
    near = [
        {
            "type": "counterbore",
            "diameter": 0.012,
            "custom": {"cbore_diameter": 0.013, "cbore_depth": 0.004, "unknown_key": 1},
        }
    ]
    _doc, wizard, result = _advanced(sw, near)
    element = wizard.elements[0]
    assert (element.Diameter, element.DiameterOverride) == (0.013, True)
    assert element.BlindDepth == 0.004
    assert result["near"][0]["ignored"] == ["unknown_key"]


def test_taps_take_a_numeric_thread_class_and_a_fit_goes_to_straight_elements(sw):
    near = [
        {"type": "straight_tap", "size": "M6", "depth": 0.006, "thread_class": "2"},
        {"type": "straight", "size": "M6", "fit": "close"},
    ]
    _doc, wizard, _result = _advanced(sw, near)
    tap, straight = wizard.elements
    assert (tap.ThreadClass, tap.ThreadClassOverride) == (2, True)
    assert straight.FitType == 0


def test_advanced_hole_element_errors(sw):
    doc, _wizard_ = _part()
    session = sw(doc)

    def run(near, far=None):
        with pytest.raises(ToolError) as info:
            session.com.call(holes.create_advanced_hole, session, TOP, [ON_TOP], near, far, unit="m")
        return info.value.code

    assert run([]) == "INVALID_PARAMETER"
    assert run([{"type": "bolt", "size": "M6"}]) == "INVALID_PARAMETER"
    assert run([{"type": "straight"}]) == "INVALID_PARAMETER"  # neither size nor diameter
    assert run([{"type": "straight", "size": "M6", "end": "up_to_surface"}]) == "UNSUPPORTED_CAPABILITY"
    assert run([{"type": "straight", "size": "M6", "standard": "Nope"}]) == "INVALID_PARAMETER"


def test_no_feature_from_advanced_hole2_names_the_rejected_elements(sw):
    doc, wizard = _part()
    wizard.advanced_creates = False
    wizard.advanced_results = (0, 1)
    session = sw(doc)
    with pytest.raises(ToolError) as info:
        session.com.call(
            holes.create_advanced_hole,
            session,
            TOP,
            [ON_TOP],
            [{"type": "counterbore", "size": "M6"}],
            [{"type": "straight", "size": "M6"}],
            unit="m",
        )
    error = info.value
    assert error.code == "ADVANCED_HOLE_FAILED"
    assert "[1]" in error.message
    assert error.details["element_results"] == [0, 1]
    assert "AdvancedHole2/6" in error.details["attempts"]


def test_advanced_hole_falls_back_to_the_older_api(sw):
    doc, wizard = _part()
    wizard.advanced_calls = []
    doc.FeatureManager.fail("AdvancedHole2", missing=True)
    doc.FeatureManager.handle(
        "AdvancedHole",
        lambda near, far, baseline, custom, results: wizard._hole_feature(
            __import__("fakes").FakeHoleData(), "Advanced Hole"
        ),
    )
    session = sw(doc)
    result = session.com.call(
        holes.create_advanced_hole,
        session,
        TOP,
        [ON_TOP],
        [{"type": "straight", "size": "M6"}],
        None,
        unit="m",
    )
    assert result["api"] == "AdvancedHole/5"
