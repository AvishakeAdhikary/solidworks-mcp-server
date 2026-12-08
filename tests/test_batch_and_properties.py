"""run_batch (offline tools, $ref chaining, errors) and set_custom_properties (fakes)."""

from __future__ import annotations

import json

import pytest
from fakes import FakeComObject, FakePart, make_session

from solidworks_mcp import server
from solidworks_mcp.ops import documents
from solidworks_mcp.util.result import ToolError


def batch(calls, **kwargs) -> dict:
    return json.loads(server.run_batch(calls, **kwargs))


class TestRunBatch:
    def test_runs_calls_in_order_and_chains_results_with_ref(self):
        out = batch(
            [
                {"id": "list", "tool": "get_skill", "args": {}},
                {"id": "first", "tool": "get_skill", "args": {"name": {"$ref": "list.data.skills.0.name"}}},
                {"tool": "describe_cad_ops", "args": {"ops": ["hole"]}},
            ]
        )
        assert out["ok"]
        assert [r["ok"] for r in out["results"]] == [True, True, True]
        assert out["results"][1]["data"]["file"] == "SKILL.md"
        assert out["results"][2]["id"] == "2"  # default id: the position

    def test_accepts_a_json_string(self):
        out = batch(json.dumps([{"tool": "describe_cad_ops", "args": {}}]))
        assert out["ok"]

    def test_stops_at_the_first_failure_by_default(self):
        out = batch(
            [{"tool": "get_skill", "args": {"name": "nope"}}, {"tool": "describe_cad_ops", "args": {}}]
        )
        assert not out["ok"]
        assert len(out["results"]) == 1
        assert out["results"][0]["error"]["code"] == "SKILL_NOT_FOUND"
        assert "stopped at call 0" in out["message"]

    def test_can_run_past_failures(self):
        out = batch(
            [{"tool": "get_skill", "args": {"name": "nope"}}, {"tool": "describe_cad_ops", "args": {}}],
            stop_on_error=False,
        )
        assert [r["ok"] for r in out["results"]] == [False, True]

    def test_unknown_tools_bad_args_and_nesting_are_refused(self):
        out = batch(
            [
                {"tool": "format_disk", "args": {}},
                {"tool": "describe_cad_ops", "args": {"no_such_arg": 1}},
                {"tool": "run_batch", "args": {"calls": []}},
                {"args": {}},
            ],
            stop_on_error=False,
        )
        codes = [r["error"]["code"] for r in out["results"]]
        assert codes == ["UNKNOWN_TOOL", "INVALID_PARAMETER", "UNKNOWN_TOOL", "INVALID_PARAMETER"]

    def test_bad_refs_name_the_problem(self):
        out = batch([{"tool": "get_skill", "args": {"name": {"$ref": "missing.data.x"}}}])
        assert out["results"][0]["error"]["code"] == "BATCH_REF_INVALID"

    def test_summary_mode_drops_data(self):
        out = batch([{"tool": "describe_cad_ops", "args": {}}], include_data=False)
        assert "data" not in out["results"][0]

    def test_empty_and_oversized_batches(self):
        assert batch([])["error"]["code"] == "MISSING_PARAMETER"
        too_many = [{"tool": "describe_cad_ops", "args": {}}] * 201
        assert batch(too_many)["error"]["code"] == "INVALID_PARAMETER"


class PropertyManager(FakeComObject):
    def __init__(self, add3_result=0):
        super().__init__()
        self.values: dict[str, str] = {}
        self.add3_result = add3_result

    def Add3(self, name, kind, value, option):
        if self.add3_result == 0:
            self.values[name] = value
        return self.add3_result

    def Set2(self, name, value):
        self.values[name] = value
        return 0


@pytest.fixture
def part_with_properties():
    doc = FakePart("Bracket.SLDPRT")
    managers: dict[str, PropertyManager] = {}

    def manager(configuration):
        return managers.setdefault(configuration, PropertyManager())

    doc.Extension.handle("CustomPropertyManager", manager)
    session = make_session(doc)
    yield session, managers
    session.shutdown()


class TestCustomProperties:
    def test_writes_file_level_text_properties(self, part_with_properties):
        session, managers = part_with_properties
        out = documents.set_custom_properties(session, {"PartNo": "BRK-P0001", "Mass": 1.5})
        assert out["properties"] == ["PartNo", "Mass"]
        assert out["configuration"] == ""
        assert managers[""].values == {"PartNo": "BRK-P0001", "Mass": "1.5"}

    def test_configuration_specific_set(self, part_with_properties):
        session, managers = part_with_properties
        documents.set_custom_properties(session, {"Description": "Long"}, configuration="Long")
        assert managers["Long"].values == {"Description": "Long"}

    def test_falls_back_to_set2_when_add3_fails(self):
        doc = FakePart("Old.SLDPRT")
        manager = PropertyManager(add3_result=1)  # swCustomInfoAddResult_FailedToAdd
        doc.Extension.handle("CustomPropertyManager", lambda _cfg: manager)
        session = make_session(doc)
        try:
            out = documents.set_custom_properties(session, {"Revision": "B"})
        finally:
            session.shutdown()
        assert out["properties"] == ["Revision"]
        assert manager.values == {"Revision": "B"}

    def test_empty_properties_are_refused(self, part_with_properties):
        session, _ = part_with_properties
        with pytest.raises(ToolError):
            documents.set_custom_properties(session, {})
