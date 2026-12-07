"""Offline tests for the mate engine, mate diagnostics and typed feature editing.

All routes are mock-tested: the fakes stand in for SolidWorks and record what the
production code sends.
"""

from __future__ import annotations

import pytest
from fakes import FakeAssembly, FakeComponent, FakeDefinition, FakeFeature, FakePart, box_body
from fakes.sw import unwrap

from solidworks_mcp.com import enums
from solidworks_mcp.com.connection import SolidWorksError
from solidworks_mcp.ops import assemblies, features
from solidworks_mcp.util.result import ToolError


def _assembly(names=("Gear-1", "Gear-2")) -> FakeAssembly:
    return FakeAssembly(components=[FakeComponent(name, box_body()) for name in names])


def _entity(component, index=0, kind="face"):
    return {"component": component, "kind": kind, "index": index}


def _mate(sw, doc, mate_type, *entities, **kwargs):
    session = sw(doc)
    first, second, *rest = list(entities) + [None, None]
    return session.com.call(
        assemblies.add_mate,
        session,
        mate_type,
        first,
        second,
        entities=[e for e in rest if e is not None] or None,
        **kwargs,
    )


def _data(doc, attr) -> FakeDefinition:
    code = getattr(enums, attr)
    data = FakeDefinition("MateData", mate_type=code)
    doc.mate_data[code] = data
    return data


class TestMateEngine:
    def test_gear_mate_fills_the_typed_data(self, sw):
        doc = _assembly()
        data = _data(doc, "MATE_GEAR")
        result = _mate(
            sw,
            doc,
            "gear",
            _entity("Gear-1"),
            _entity("Gear-2"),
            options={"ratio_numerator": 2, "ratio_denominator": 1},
        )
        assert data.GearRatioNumerator == 2.0
        assert data.GearRatioDenominator == 1.0
        assert data.EntitiesToMate is not None
        assert result["api"] == "CreateMateData/CreateMate"
        assert result["status"] == "ok"
        assert result["mate"] == "Mate1"
        assert set(result["transforms"]) == {"Gear-1", "Gear-2"}

    def test_gear_falls_back_to_addmate5_with_the_ratio(self, sw):
        doc = _assembly()
        result = _mate(sw, doc, "gear", _entity("Gear-1"), _entity("Gear-2"), options={"ratio_numerator": 3})
        args = doc.called("AddMate5")[0]
        assert args[0] == enums.MATE_GEAR
        assert args[6] == 3.0
        assert args[7] == 1.0
        assert result["api"] == "AddMate5/15"

    def test_hinge_takes_four_entities_in_two_indexed_slots(self, sw):
        doc = _assembly()
        data = _data(doc, "MATE_HINGE")
        pairs = [_entity("Gear-1", 0), _entity("Gear-2", 0), _entity("Gear-1", 1), _entity("Gear-2", 1)]
        _mate(sw, doc, "hinge", *pairs)
        # Indexed property: the concentric pair in slot 0, the coincident pair in slot 1.
        assert sorted(data.EntitiesToMate) == [enums.HINGE_ENTITY_CONCENTRIC, enums.HINGE_ENTITY_COINCIDENT]
        assert all(len(unwrap(pair)) == 2 for pair in data.EntitiesToMate.values())
        assert not hasattr(data, "AngleSelection")
        assert data.MateAlignment == enums.ALIGN_CLOSEST

    def test_hinge_angle_limits_use_the_angle_pair(self, sw):
        doc = _assembly()
        data = _data(doc, "MATE_HINGE")
        pairs = [_entity("Gear-1", 0), _entity("Gear-2", 0)] * 3
        _mate(sw, doc, "hinge", *pairs, options={"max_angle": 90, "min_angle": 0})
        assert data.AngleSelection is True
        assert sorted(data.EntitiesToMate) == [
            enums.HINGE_ENTITY_CONCENTRIC,
            enums.HINGE_ENTITY_COINCIDENT,
            enums.HINGE_ENTITY_ANGLE,
        ]
        assert data.MaxVal == pytest.approx(1.5707963, rel=1e-6)

    @pytest.mark.parametrize("count", [4, 5])
    def test_hinge_angle_options_without_the_angle_pair_are_rejected(self, sw, count):
        doc = _assembly()
        _data(doc, "MATE_HINGE")
        pairs = ([_entity("Gear-1", 0), _entity("Gear-2", 0)] * 3)[:count]
        with pytest.raises(ToolError) as excinfo:
            _mate(sw, doc, "hinge", *pairs, options={"max_angle": 90})
        assert excinfo.value.code == "INVALID_PARAMETER"

    def test_hinge_with_two_entities_is_rejected(self, sw):
        doc = _assembly()
        _data(doc, "MATE_HINGE")
        with pytest.raises(ToolError) as excinfo:
            _mate(sw, doc, "hinge", _entity("Gear-1"), _entity("Gear-2"))
        assert excinfo.value.code == "INVALID_PARAMETER"
        assert "4 or 6 entities" in excinfo.value.message

    def test_linear_coupler_sets_both_entities(self, sw):
        doc = _assembly()
        data = _data(doc, "MATE_LINEARCOUPLER")
        _mate(sw, doc, "linear_coupler", _entity("Gear-1"), _entity("Gear-2"))
        assert data.MateEntity1 is not None
        assert data.MateEntity2 is not None
        assert not hasattr(data, "EntitiesToMate")

    def test_path_mate_is_unsupported(self, sw):
        with pytest.raises(ToolError) as excinfo:
            _mate(sw, _assembly(), "path", _entity("Gear-1"), _entity("Gear-2"))
        assert excinfo.value.code == "UNSUPPORTED_CAPABILITY"

    def test_null_mate_data_means_unsupported(self, sw):
        with pytest.raises(ToolError) as excinfo:
            _mate(sw, _assembly(), "cam", _entity("Gear-1"), _entity("Gear-2"))
        assert excinfo.value.code == "UNSUPPORTED_CAPABILITY"
        assert "2019" in excinfo.value.message

    def test_flip_and_value_belong_to_standard_mates(self, sw):
        doc = _assembly()
        _data(doc, "MATE_SCREW")
        with pytest.raises(ToolError) as excinfo:
            _mate(sw, doc, "screw", _entity("Gear-1"), _entity("Gear-2"), flip=True)
        assert excinfo.value.code == "INVALID_PARAMETER"

    def test_options_are_rejected_on_standard_mates(self, sw):
        with pytest.raises(ToolError) as excinfo:
            _mate(sw, _assembly(), "coincident", _entity("Gear-1"), _entity("Gear-2"), options={"x": 1})
        assert excinfo.value.code == "INVALID_PARAMETER"

    def test_mate_in_error_is_reported_and_left_in_place(self, sw):
        doc = _assembly()
        _data(doc, "MATE_SLOT")
        doc.next_mate_error = 46  # MateOverdefined
        with pytest.raises(SolidWorksError) as excinfo:
            _mate(sw, doc, "slot", _entity("Gear-1"), _entity("Gear-2"))
        assert excinfo.value.code == "MATE_ERROR"
        assert "MateOverdefined" in excinfo.value.message
        assert "edit_feature" in excinfo.value.details["hint"]
        assert [m.Name for m in doc.mate_group.sub_features] == ["Mate1"]

    def test_null_create_mate_reports_the_error_status(self, sw):
        doc = _assembly()
        data = _data(doc, "MATE_SCREW")
        data.ErrorStatus = 4
        doc.fail("CreateMate", returns=None)
        with pytest.raises(SolidWorksError) as excinfo:
            _mate(sw, doc, "screw", _entity("Gear-1"), _entity("Gear-2"))
        assert excinfo.value.details["error_status"] == "IncorrectSelections"

    def test_standard_mates_keep_the_addmate5_route(self, sw):
        doc = _assembly()
        result = _mate(sw, doc, "concentric", _entity("Gear-1"), _entity("Gear-2"))
        assert result["api"] == "AddMate5/15"
        assert not doc.called("CreateMateData")


class TestMateDiagnostics:
    def test_counts_statuses_and_names_errors(self, sw):
        doc = _assembly()
        doc.AddMate5(enums.MATE_COINCIDENT, 0, False)
        doc.next_mate_error = 47
        doc.AddMate5(enums.MATE_GEAR, 2, False)
        doc.mate_group.sub_features[1].is_warning = False
        session = sw(doc)
        data = session.com.call(assemblies.analyze_assembly, session, "mate_diagnostics")
        assert data["status_counts"] == {"ok": 1, "warning": 0, "error": 1, "suppressed": 0}
        assert data["mates"][1]["error"] == "MateIlldefined"
        assert data["mates"][1]["type"] == "gear"
        assert data["mates"][0]["alignment"] == "aligned"

    def test_mates_listing_names_mechanical_types(self, sw):
        doc = _assembly()
        doc.AddMate5(enums.MATE_SCREW, 2, False)
        session = sw(doc)
        data = session.com.call(assemblies.analyze_assembly, session, "mates")
        assert data["mates"][0]["type"] == "screw"


class TestEditFeatureDefinitions:
    def test_inspect_and_modify_a_gear_mate_by_name(self, sw):
        doc = _assembly()
        data = _data(doc, "MATE_GEAR")
        session = sw(doc)
        session.com.call(
            assemblies.add_mate,
            session,
            "gear",
            _entity("Gear-1"),
            _entity("Gear-2"),
            options={"ratio_numerator": 2, "ratio_denominator": 1},
        )
        mate = doc.mate_group.sub_features[0]
        mate.type_name = "MateGear"
        inspected = session.com.call(features.edit_feature, session, "inspect", feature="Mate1")
        assert inspected["mate_type"] == "gear"
        assert inspected["parameters"]["ratio_numerator"] == 2.0

        changed = session.com.call(
            features.edit_feature, session, "modify", feature="Mate1", parameters={"ratio_numerator": 4}
        )
        assert changed["modified"] == ["ratio_numerator"]
        assert data.GearRatioNumerator == 4.0

    def test_delete_finds_a_mate_inside_the_mate_group(self, sw):
        doc = _assembly()
        doc.AddMate5(enums.MATE_COINCIDENT, 0, False)
        session = sw(doc)
        session.com.call(features.edit_feature, session, "delete", feature="Mate1")
        assert doc.mate_group.sub_features == []

    def test_hem_modify_releases_access_when_modify_fails(self, sw):
        doc = FakePart(bodies=[box_body()])
        definition = FakeDefinition("Hem", Length=0.005)
        hem = doc.add_feature(FakeFeature("Hem1", "Hem", definition=definition))
        hem.fail("ModifyDefinition", returns=False)
        session = sw(doc)
        with pytest.raises(SolidWorksError) as excinfo:
            session.com.call(
                features.edit_feature, session, "modify", feature="Hem1", parameters={"length": 8}, unit="mm"
            )
        assert excinfo.value.code == "MODIFY_FAILED"
        assert definition.released

    def test_hem_inspect_reports_typed_values(self, sw):
        doc = FakePart(bodies=[box_body()])
        definition = FakeDefinition("Hem", Length=0.005, Type=1, BendPosition=1, Angle=None)
        doc.add_feature(FakeFeature("Hem1", "Hem", definition=definition))
        session = sw(doc)
        data = session.com.call(features.edit_feature, session, "inspect", feature="Hem1", unit="mm")
        assert data["interface"] == "IHemFeatureData"
        assert data["parameters"]["type"] == "closed"
        assert data["parameters"]["position"] == "outside"
        assert data["parameters"]["length"]["value"] == pytest.approx(5.0)

    def test_modify_without_an_adapter_is_unsupported(self, sw):
        doc = FakePart(bodies=[box_body()])
        doc.add_feature(FakeFeature("Boss-Extrude1", "Extrusion"))
        session = sw(doc)
        with pytest.raises(ToolError) as excinfo:
            session.com.call(
                features.edit_feature, session, "modify", feature="Boss-Extrude1", parameters={"depth": 1}
            )
        assert excinfo.value.code == "UNSUPPORTED_CAPABILITY"
        inspected = session.com.call(features.edit_feature, session, "inspect", feature="Boss-Extrude1")
        assert inspected["definition_supported"] is False

    def test_unknown_modify_parameter_is_rejected(self, sw):
        doc = FakePart(bodies=[box_body()])
        doc.add_feature(FakeFeature("Hem1", "Hem", definition=FakeDefinition("Hem")))
        session = sw(doc)
        with pytest.raises(ToolError) as excinfo:
            session.com.call(
                features.edit_feature, session, "modify", feature="Hem1", parameters={"lenght": 8}
            )
        assert excinfo.value.code == "INVALID_PARAMETER"
