"""Executing CAD plans against fake SolidWorks: success, failure, timeout, resume.

These drive the real runner, the real ops functions and the real selector
resolution; only SolidWorks itself is faked.
"""

from __future__ import annotations

import json
import threading

import pytest
from fakes import FakeComError, FakePart, box_body

from solidworks_mcp import dsl
from solidworks_mcp.dsl.steps import TARGETS as ALLOWED_TARGETS
from solidworks_mcp.execution import TARGETS, CheckpointStore, ExecutionRecord, Runner
from solidworks_mcp.util.result import ToolError

PLAN = """
version: 1
document: {mode: active}
units: mm
features:
  - {id: base_sketch, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}
  - {id: base, op: extrude, profile: base_sketch, depth: 5}
  - id: hole_sketch
    op: sketch
    on: {of: base, select: front}
    entities: [{type: circle, cx: 40, cy: 30, radius: 4}]
  - {id: hole, op: cut, profile: hole_sketch, through_all: true}
verification:
  expect: {bodies: 1}
"""


def part() -> FakePart:
    doc = FakePart()
    doc.FeatureManager.creates("FeatureExtrusion3", "Extrusion", "Boss-Extrude", body=box_body(z1=0.005))
    doc.FeatureManager.creates("FeatureCut4", "Cut", "Cut-Extrude")
    return doc


@pytest.fixture
def store(tmp_path):
    return CheckpointStore(tmp_path / "executions")


def run(session, store, plan=PLAN, **kwargs):
    ir, steps = dsl.prepare(plan)
    return Runner(session, store).run(ir, steps, **kwargs)


class TestTargets:
    def test_runner_table_matches_the_allowed_targets(self):
        assert set(TARGETS) == set(ALLOWED_TARGETS)


class TestSuccess:
    def test_bracket_builds_and_features_take_their_plan_ids(self, sw, store):
        doc = part()
        result = run(sw(doc), store)
        assert result["ok"] is True
        assert result["status"] == "done"
        assert result["completed"] == ["base_sketch", "base", "hole_sketch", "hole"]
        assert result["features"] == {i: i for i in result["completed"]}
        assert [f.Name for f in doc.features][-4:] == ["base_sketch", "base", "hole_sketch", "hole"]
        assert result["verify"]["ok"] is True

    def test_the_face_selector_resolved_to_the_top_face(self, sw, store):
        doc = part()
        run(sw(doc), store)
        selected = [entity for entity, _mark in doc.SelectionManager.items]
        front = doc.bodies[0].faces[1]  # box_body order: -Z, +Z, ...
        assert front.selected or front in selected

    def test_result_is_compact(self, sw, store):
        result = run(sw(part()), store)
        assert len(json.dumps(result, separators=(",", ":"))) < 600

    def test_name_features_off_keeps_solidworks_names(self, sw, store):
        plan = PLAN + "execution: {name_features: false}\n"
        result = run(sw(part()), store, plan)
        assert result["features"]["base"] == "Boss-Extrude1"


class TestFailures:
    def test_partial_failure_keeps_completed_work_and_reports_the_step(self, sw, store):
        doc = part()
        doc.FeatureManager.fail("FeatureCut4", returns=None)
        doc.FeatureManager.fail("FeatureCut3", missing=True)
        result = run(sw(doc), store)
        assert result["ok"] is False
        assert result["status"] == "partial"
        assert result["completed"] == ["base_sketch", "base", "hole_sketch"]
        assert result["failed"] == "hole"
        assert result["error"]["code"] == "FEATURE_FAILED"
        assert "resume_from" in result["resume"]
        assert doc.find("base") is not None  # no rollback

    def test_ambiguous_selector_fails_with_candidates(self, sw, store):
        plan = PLAN.replace("select: front", "select: largest")
        result = run(sw(part()), store, plan)
        assert result["failed"] == "hole_sketch"
        assert result["error"]["code"] == "FACE_SELECTION_AMBIGUOUS"
        assert len(result["error"]["details"]["candidates"]) == 2
        assert result["not_run"] == ["hole"]

    def test_com_exception_is_a_failed_step(self, sw, store):
        doc = part()
        doc.FeatureManager.fail("FeatureExtrusion3", raises=FakeComError())
        doc.FeatureManager.fail("FeatureExtrusion2", missing=True)
        result = run(sw(doc), store)
        assert result["status"] == "partial"
        assert result["failed"] == "base"

    def test_first_step_failure_is_status_failed(self, sw, store):
        plan = PLAN.replace("plane: front", "plane: Nowhere Plane")
        result = run(sw(part()), store, plan)
        assert result["status"] == "failed"
        assert result["error"]["code"] == "PLANE_NOT_FOUND"

    def test_existing_feature_names_are_a_collision(self, sw, store):
        doc = part()
        doc.new_feature("base", "Extrusion")
        doc.features[-1].Name = "base"
        with pytest.raises(ToolError) as exc:
            run(sw(doc), store)
        assert exc.value.code == "FEATURE_NAME_COLLISION"

    def test_verification_failure(self, sw, store):
        plan = PLAN.replace("bodies: 1", "bodies: 2")
        result = run(sw(part()), store, plan)
        assert result["ok"] is False
        assert result["status"] == "verify_failed"
        assert result["error"]["code"] == "VERIFICATION_FAILED"
        assert result["verify"]["failed"][0]["check"] == "bodies"

    def test_volume_expectation(self, sw, store):
        good = PLAN.replace("bodies: 1", "bodies: 1, volume: {value: 24000, tolerance: 0.01}")
        assert run(sw(part()), store, good)["ok"] is True
        bad = PLAN.replace("bodies: 1", "bodies: 1, volume: {value: 30000}")
        assert run(sw(part()), store, bad)["verify"]["failed"][0]["check"] == "volume"


class TestTimeoutAndResume:
    def _hang_on_cut(self, doc, release: threading.Event):
        original = doc.FeatureManager._handlers["FeatureCut4"]

        def slow(*args):
            release.wait(5)
            return original(*args)

        doc.FeatureManager.handle("FeatureCut4", slow)

    def test_timeout_marks_the_step_unknown_and_resume_adopts_it(self, sw, store):
        doc = part()
        release = threading.Event()
        self._hang_on_cut(doc, release)
        session = sw(doc, call_timeout=0.3)
        first = run(session, store)
        assert first["status"] == "partial"
        assert first["failed"] == "hole"
        assert first["error"]["code"] == "STEP_OUTCOME_UNKNOWN"
        assert store.load(first["execution_id"]).nodes["hole"].status in {"unknown", "done"}

        release.set()  # SolidWorks finishes the cut after the timeout
        second = run(session, store, resume_from=first["execution_id"])
        assert second["ok"] is True
        assert "hole" in second["completed"]
        assert len(doc.FeatureManager.called("FeatureCut4")) == 1  # not run twice

    def test_resume_retries_a_failed_step_and_skips_done_ones(self, sw, store):
        doc = part()
        doc.FeatureManager.fail("FeatureCut4", returns=None)
        doc.FeatureManager.fail("FeatureCut3", missing=True)
        session = sw(doc)
        first = run(session, store)
        assert first["failed"] == "hole"

        doc.FeatureManager.restore("FeatureCut4")
        doc.FeatureManager.creates("FeatureCut4", "Cut", "Cut-Extrude")
        second = run(session, store, resume_from=first["execution_id"])
        assert second["ok"] is True
        assert len(doc.FeatureManager.called("FeatureExtrusion3")) == 1  # base not rebuilt

    def test_resume_refuses_a_changed_plan(self, sw, store):
        doc = part()
        doc.FeatureManager.fail("FeatureCut4", returns=None)
        doc.FeatureManager.fail("FeatureCut3", missing=True)
        session = sw(doc)
        first = run(session, store)
        with pytest.raises(ToolError) as exc:
            run(session, store, PLAN.replace("depth: 5", "depth: 6"), resume_from=first["execution_id"])
        assert exc.value.code == "RESUME_MISMATCH"

    def _failed_hole(self, sw, store):
        doc = part()
        doc.FeatureManager.fail("FeatureCut4", returns=None)
        doc.FeatureManager.fail("FeatureCut3", missing=True)
        session = sw(doc)
        first = run(session, store)
        doc.FeatureManager.restore("FeatureCut4")
        doc.FeatureManager.creates("FeatureCut4", "Cut", "Cut-Extrude")
        return doc, session, first

    def test_resume_accepts_an_edit_to_the_failed_step(self, sw, store):
        # Verified on 2023: fixing the failing step's selector is the usual fix, and
        # was refused because plan_id covers every node.
        doc, session, first = self._failed_hole(sw, store)
        edited = PLAN.replace("through_all: true", "depth: 3")
        second = run(session, store, edited, resume_from=first["execution_id"])
        assert second["ok"] is True
        assert second["plan_id"] == dsl.prepare(edited)[0].plan_id
        assert len(doc.FeatureManager.called("FeatureExtrusion3")) == 1  # base not rebuilt

    def test_resume_accepts_steps_added_at_the_end(self, sw, store):
        _doc, session, first = self._failed_hole(sw, store)
        longer = PLAN.replace(
            "verification:",
            "  - {id: extra, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 1}]}"
            "\nverification:",
        )
        second = run(session, store, longer, resume_from=first["execution_id"])
        assert second["ok"] is True
        assert second["completed"][-2:] == ["hole", "extra"]

    def test_resume_refuses_a_new_step_before_completed_ones(self, sw, store):
        _doc, session, first = self._failed_hole(sw, store)
        earlier = PLAN.replace(
            "  - {id: base, op: extrude",
            "  - {id: extra, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 1}]}\n"
            "  - {id: base, op: extrude",
        )
        with pytest.raises(ToolError) as exc:
            run(session, store, earlier, resume_from=first["execution_id"])
        assert exc.value.code == "RESUME_MISMATCH"
        assert "extra" in exc.value.message

    def test_resume_refuses_when_completed_work_disappeared(self, sw, store):
        doc = part()
        doc.FeatureManager.fail("FeatureCut4", returns=None)
        doc.FeatureManager.fail("FeatureCut3", missing=True)
        session = sw(doc)
        first = run(session, store)
        doc.features.remove(doc.find("base"))
        with pytest.raises(ToolError) as exc:
            run(session, store, resume_from=first["execution_id"])
        assert exc.value.code == "RESUME_MISMATCH"
        assert "base" in exc.value.details["missing"]

    def test_unknown_execution_id(self, sw, store):
        with pytest.raises(ToolError) as exc:
            run(sw(part()), store, resume_from="0123456789ab")
        assert exc.value.code == "RESUME_MISMATCH"


class TestCheckpoints:
    def test_round_trip_through_disk(self, sw, store, tmp_path):
        result = run(sw(part()), store)
        fresh = CheckpointStore(tmp_path / "executions")
        record = fresh.load(result["execution_id"])
        assert isinstance(record, ExecutionRecord)
        assert record.status == "done"
        assert record.features() == result["features"]

    @pytest.mark.parametrize("bad", ["../../etc/passwd", "short", "ZZZZZZZZZZZZ", None])
    def test_ids_never_reach_the_file_system_unchecked(self, store, bad):
        assert store.load(bad) is None

    def test_unwritable_directory_still_runs(self, sw, tmp_path):
        blocker = tmp_path / "file"
        blocker.write_text("x")
        result = run(sw(part()), CheckpointStore(blocker / "sub"))
        assert result["ok"] is True
        assert "checkpoint_warning" in result


class TestTools:
    def test_inspect_cad_plan_tool(self):
        from solidworks_mcp import server

        payload = json.loads(server.inspect_cad_plan(PLAN))
        assert payload["ok"] is True
        assert payload["data"]["valid"] is True
        bad = json.loads(server.inspect_cad_plan("version: 1\nfeatures: [{id: x, op: nope}]"))
        assert bad["data"]["valid"] is False

    def test_dry_run_never_connects(self, monkeypatch):
        from solidworks_mcp import server

        def explode(*a, **k):
            raise AssertionError("dry_run must not connect")

        monkeypatch.setattr(server.SESSION, "ensure", explode)
        payload = json.loads(server.execute_cad_plan(PLAN, dry_run=True, verbose=True))
        assert payload["ok"] is True
        assert payload["status"] == "dry_run"
        assert payload["order"][0] == "base_sketch"
        assert payload["compiled"][1]["calls"][0]["call"] == "features.extrude_feature"

    def test_invalid_plan_is_reported_not_executed(self, monkeypatch):
        from solidworks_mcp import server

        monkeypatch.setattr(server.SESSION, "ensure", lambda *a, **k: pytest.fail("connected"))
        payload = json.loads(server.execute_cad_plan("version: 1\nfeatures: [{id: x, op: nope}]"))
        assert payload["ok"] is False
        assert payload["error"]["code"] == "DSL_UNSUPPORTED_OP"


class TestReconcile:
    def _record(self, doc_title="Part1"):
        record = ExecutionRecord.new("p", [("s", "h1"), ("e", "h2")])
        record.document = {"title": doc_title}
        record.nodes["s"].status, record.nodes["s"].sw_name = "done", "s"
        record.nodes["e"].status, record.nodes["e"].before_last = "unknown", "s"
        return record

    def test_a_timed_out_step_that_finished_is_adopted(self, sw):
        from solidworks_mcp.execution import reconcile

        doc = FakePart()
        doc.new_feature("s", "ProfileFeature").Name = "s"
        doc.new_feature("Boss-Extrude", "Extrusion")
        session = sw(doc)
        record = self._record()
        report = session.com.call(reconcile.reconcile, session, record)
        assert record.nodes["e"].status == "done"
        assert record.nodes["e"].sw_name == "Boss-Extrude1"
        assert "adopted" in report["e"]

    def test_a_timed_out_step_that_never_happened_runs_again(self, sw):
        from solidworks_mcp.execution import reconcile

        doc = FakePart()
        doc.new_feature("s", "ProfileFeature").Name = "s"
        session = sw(doc)
        record = self._record()
        session.com.call(reconcile.reconcile, session, record)
        assert record.nodes["e"].status == "pending"

    def test_a_different_document_is_refused(self, sw):
        from solidworks_mcp.execution import reconcile

        session = sw(FakePart("Other"))
        with pytest.raises(ToolError) as exc:
            session.com.call(reconcile.reconcile, session, self._record())
        assert exc.value.code == "RESUME_MISMATCH"


class TestPlanDocumentStaysActive:
    def test_a_step_that_activates_another_document_does_not_break_the_next(self, sw, store):
        doc = part()
        other = FakePart("Assem7")
        session = sw(doc)
        app = session.app
        titles = {doc.title: doc, other.title: other}
        app.handle("ActivateDoc3", lambda title, use_ui, option, errors: app.activate(titles[title]))
        original = doc.FeatureManager.FeatureExtrusion3

        def extrude_then_switch(*args):  # as a drawing view of an open model can do
            made = original(*args)
            app.activate(other)
            return made

        doc.FeatureManager.handle("FeatureExtrusion3", extrude_then_switch)
        result = run(session, store)
        assert result["ok"] is True, result
        assert app.ActiveDoc is doc

    def test_resume_ignores_completed_actions_that_name_nothing(self, sw, store):
        from solidworks_mcp.execution import reconcile

        doc = part()
        session = sw(doc)
        record = ExecutionRecord.new("p", [("_sheet", "h1")])
        record.document = {"title": doc.title, "path": None}
        record.nodes["_sheet"].status = "done"  # sheet, material, save: no sw_name
        assert session.com.call(reconcile.reconcile, session, record) == {}
