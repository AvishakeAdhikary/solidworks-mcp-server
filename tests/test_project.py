"""Projects: several documents in one plan -- preparation and orchestration, offline.

Preparation (layout, naming, families, @doc references, validation) is pure
Python. Orchestration drives the real ProjectRunner with a stub per-document
runner and the fake SolidWorks application; the per-document Runner itself is
covered by test_execution.py.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fakes import FakeApp, make_session

from solidworks_mcp import server
from solidworks_mcp.dsl import project as dsl_project
from solidworks_mcp.dsl.errors import DslError
from solidworks_mcp.dsl.normalizer import PlanInvalid
from solidworks_mcp.execution.checkpoint import CheckpointStore
from solidworks_mcp.execution.project import ProjectRunner, ProjectStore
from solidworks_mcp.util.result import ToolError

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "plans"

PART = {
    "features": [
        {"id": "Base_Sketch", "op": "sketch", "plane": "front",
         "entities": [{"type": "rectangle", "x1": 0, "y1": 0, "x2": "$w", "y2": 20}]},
        {"id": "Base_Plate", "op": "extrude", "profile": "Base_Sketch", "depth": 5},
    ]
}  # fmt: skip


def project(tmp_path, documents, **extra) -> dict:
    return {
        "version": 1,
        "project": {"name": "Test Rig", "code": "TR"},
        "units": "mm",
        "parameters": {"w": 40},
        "output_dir": str(tmp_path),
        "documents": documents,
        **extra,
    }


def prepare(tmp_path, documents, **extra):
    return dsl_project.prepare_project(project(tmp_path, documents, **extra), tmp_path)


def problems(exc: BaseException) -> list:
    return list(getattr(exc, "problems", None) or [exc])


# ---------------------------------------------------------------------------
# preparation
# ---------------------------------------------------------------------------


class TestPrepare:
    def test_gearbox_example_layout_numbers_and_order(self, tmp_path):
        shutil.copy(EXAMPLES / "project_gearbox.yaml", tmp_path)
        raw, base = dsl_project.load_source(str(tmp_path / "project_gearbox.yaml"))
        pir = dsl_project.prepare_project(raw, base)

        assert pir.order == ["housing", "cover", "shaft_100", "shaft_150", "gearbox", "gearbox_drawing"]
        paths = {d.id: d.path.relative_to(tmp_path).as_posix() for d in pir.documents}
        assert paths["housing"] == "GBX_Gearbox/01_Parts/GBX-P0001_Housing.SLDPRT"
        assert paths["shaft_150"] == "GBX_Gearbox/01_Parts/GBX-P0004_Shaft_150.SLDPRT"
        # Each type code has its own counter; a drawing shares its model's number and name.
        assert paths["gearbox"] == "GBX_Gearbox/02_Assemblies/GBX-A0001_Gearbox.SLDASM"
        assert paths["gearbox_drawing"] == "GBX_Gearbox/03_Drawings/GBX-A0001_Gearbox.SLDDRW"
        assert pir.document("gearbox_drawing").part_no == "GBX-A0001"
        assert pir.naming.source == "standard"

    def test_at_references_become_paths_and_dependencies(self, tmp_path):
        pir = prepare(
            tmp_path,
            [
                {"id": "plate", "name": "Plate", "plan": PART},
                {"id": "rig", "name": "Rig", "type": "assembly",
                 "plan": {"features": [
                     {"id": "Plate_1", "op": "component", "file": "@plate", "fixed": True}]}},
            ],
        )  # fmt: skip
        rig = pir.document("rig")
        assert rig.deps == ("plate",)
        component = next(n for n in rig.ir.nodes if n.op == "component")
        assert component.args["file"] == str(pir.document("plate").path)

    def test_documents_get_properties_save_and_export_ops(self, tmp_path):
        pir = prepare(tmp_path, [{"id": "plate", "name": "Base Plate", "exports": ["STEP"], "plan": PART}])
        ops = [n.op for n in pir.document("plate").ir.nodes]
        assert ops[-3:] == ["properties", "save", "export"]
        props = next(n for n in pir.document("plate").ir.nodes if n.op == "properties").args["properties"]
        assert props["PartNo"] == "TR-P0001"
        assert props["Revision"] == "A"
        export = next(n for n in pir.document("plate").ir.nodes if n.op == "export")
        assert export.args["path"].endswith("TR-P0001_Base_Plate_RevA.STEP")

    def test_family_members_get_suffixed_ids_and_their_parameter(self, tmp_path):
        pir = prepare(
            tmp_path,
            [{"id": "pin", "name": "Pin {d}", "for_each": {"as": "d", "values": [8, 12.5]}, "plan": PART}],
        )
        assert pir.order == ["pin_8", "pin_12_5"]
        assert pir.document("pin_12_5").path.name == "TR-P0002_Pin_12_5.SLDPRT"

    def test_document_parameters_override_project_parameters(self, tmp_path):
        pir = prepare(tmp_path, [{"id": "wide", "parameters": {"w": 90}, "plan": PART}])
        sketch = next(n for n in pir.document("wide").ir.nodes if n.op == "sketch")
        assert sketch.args["entities"][0]["x2"] == pytest.approx(0.09)

    def test_plan_file_resolves_next_to_the_project(self, tmp_path):
        (tmp_path / "plate.yaml").write_text(json.dumps(PART), encoding="utf-8")
        pir = prepare(tmp_path, [{"id": "plate", "plan_file": "plate.yaml"}])
        assert [n.op for n in pir.document("plate").ir.nodes][:2] == ["sketch", "extrude"]

    def test_explicit_save_wins(self, tmp_path):
        target = tmp_path / "custom" / "mine.SLDPRT"
        pir = prepare(tmp_path, [{"id": "plate", "save": str(target), "plan": PART}])
        assert pir.document("plate").path == target

    def test_every_problem_in_every_document_is_reported_together(self, tmp_path):
        bad = {"features": [{"id": "Base_Plate", "op": "extrude", "profile": "Nope", "depth": 5}]}
        with pytest.raises((PlanInvalid, DslError)) as error:
            prepare(
                tmp_path,
                [
                    {"id": "a", "plan": bad},
                    {"id": "a", "plan": PART},
                    {"id": "c", "type": "assembly",
                     "plan": {"features": [{"id": "X_1", "op": "component", "file": "@missing"}]}},
                ],
            )  # fmt: skip
        codes = {p.code for p in problems(error.value)}
        assert {"DSL_DUPLICATE_ID", "DSL_UNDEFINED_REFERENCE"} <= codes
        assert any(str(p.path).startswith("documents[0].plan.") for p in problems(error.value))

    def test_reference_cycles_are_refused(self, tmp_path):
        def asm(other):
            return {"features": [{"id": "C_1", "op": "component", "file": f"@{other}"}]}

        with pytest.raises((PlanInvalid, DslError)) as error:
            prepare(
                tmp_path,
                [
                    {"id": "a", "type": "assembly", "plan": asm("b")},
                    {"id": "b", "type": "assembly", "plan": asm("a")},
                ],
            )
        assert "DSL_CIRCULAR_DEPENDENCY" in {p.code for p in problems(error.value)}

    def test_existing_convention_is_followed(self, tmp_path):
        (tmp_path / "Parts").mkdir()
        (tmp_path / "Parts" / "ACME-P0041_Old.SLDPRT").touch()
        pir = prepare(tmp_path, [{"id": "plate", "name": "New Plate", "plan": PART}])
        assert pir.naming.source == "detected"
        assert pir.document("plate").path == tmp_path / "Parts" / "ACME-P0042_New_Plate.SLDPRT"

    def test_generic_ids_are_flagged_but_valid(self, tmp_path):
        generic = {
            "features": [{**PART["features"][0], "id": "s1"}, {**PART["features"][1], "profile": "s1"}]
        }
        pir = prepare(tmp_path, [{"id": "plate", "plan": generic}])
        assert any("s1" in line for line in pir.advice)


class TestTools:
    def test_inspect_and_dry_run_accept_a_project_path(self, tmp_path):
        shutil.copy(EXAMPLES / "drawing_package.yaml", tmp_path)
        path = str(tmp_path / "drawing_package.yaml")
        inspected = json.loads(server.inspect_cad_plan(path))
        assert inspected["ok"]
        assert inspected["data"]["valid"]
        assert inspected["data"]["kind"] == "project"
        dry = json.loads(server.execute_cad_plan(path, dry_run=True))
        assert dry["ok"], dry
        assert not (tmp_path / "BRK_Bracket").exists()  # inspection and dry runs never write


# ---------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------


class StubRunner:
    """Stands in for Runner.run: records calls, fails documents on request."""

    def __init__(self, fail: dict[str, dict] | None = None):
        self.fail = fail or {}
        self.calls: list[tuple[str, str | None]] = []

    def run(self, ir, steps, *, verify=True, resume_from=None, verbose=False):
        self.calls.append((ir.plan_id, resume_from))
        result = self.fail.pop(ir.plan_id, None)
        if result is not None:
            return {"ok": False, "status": "partial", "execution_id": f"exec-{len(self.calls)}", **result}
        return {"ok": True, "status": "done", "execution_id": f"exec-{len(self.calls)}"}


class OpenDocs:
    """GetOpenDocumentByName / CloseDoc over a dict of title -> dirty flag."""

    def __init__(self, app: FakeApp):
        self.open: dict[str, bool] = {}
        self.closed: list[str] = []
        app.handle("GetOpenDocumentByName", self.by_name)
        app.handle("CloseDoc", self.close)

    def by_name(self, path):
        title = Path(path).name
        if title not in self.open:
            return None
        doc = FakeApp()  # any fake COM object with the two members the runner reads
        doc.handle("GetTitle", lambda: title)
        doc.handle("GetSaveFlag", lambda: self.open[title])
        return doc

    def close(self, title):
        self.closed.append(title)
        self.open.pop(title, None)


@pytest.fixture
def env(tmp_path):
    app = FakeApp()
    docs = OpenDocs(app)
    session = make_session(app=app)
    store = ProjectStore(CheckpointStore(tmp_path / "state" / "executions"))
    yield session, docs, store
    session.shutdown()


def three_docs(tmp_path, **extra):
    return prepare(
        tmp_path,
        [
            {"id": "plate", "name": "Plate", "plan": PART},
            {"id": "cover", "name": "Cover", "plan": PART, "parameters": {"w": 50}},
            {"id": "rig", "name": "Rig", "type": "assembly",
             "plan": {"features": [{"id": "Plate_1", "op": "component", "file": "@plate", "fixed": True}]}},
        ],
        **extra,
    )  # fmt: skip


class TestRun:
    def test_runs_in_order_and_closes_finished_documents_except_the_last(self, tmp_path, env):
        session, docs, store = env
        pir = three_docs(tmp_path)
        for d in pir.documents:
            docs.open[d.path.name] = False  # saved
        runner = StubRunner()
        out = ProjectRunner(session, runner, store).run(pir)

        assert out["ok"]
        assert out["status"] == "done"
        assert out["execution_id"].startswith("prj-")
        assert [c[0] for c in runner.calls] == [pir.document(i).ir.plan_id for i in pir.order]
        assert docs.closed == ["TR-P0001_Plate.SLDPRT", "TR-P0002_Cover.SLDPRT"]
        assert out["documents"]["plate"]["closed"] is True
        assert (pir.naming.root / "07_Plans" / "project.yaml").exists()

    def test_unsaved_and_keep_open_documents_stay_open(self, tmp_path, env):
        session, docs, store = env
        pir = prepare(
            tmp_path,
            [
                {"id": "plate", "plan": PART, "keep_open": True},
                {"id": "cover", "plan": PART},
                {"id": "last", "plan": PART},
            ],
        )
        docs.open = {d.path.name: d.id == "cover" for d in pir.documents}  # cover is dirty
        ProjectRunner(session, StubRunner(), store).run(pir)
        assert docs.closed == []

    def test_failure_stops_and_resume_skips_finished_documents(self, tmp_path, env):
        session, docs, store = env
        pir = three_docs(tmp_path)
        cover = pir.document("cover").ir.plan_id
        failing = StubRunner(
            fail={cover: {"completed": ["Base_Sketch"], "error": {"code": "SELECTOR_NO_MATCH"}}}
        )
        first = ProjectRunner(session, failing, store).run(pir)

        assert not first["ok"]
        assert first["status"] == "partial"
        assert first["failed"] == "cover"
        assert first["error"]["code"] == "SELECTOR_NO_MATCH"
        assert first["not_run"] == ["rig"]
        assert "resume_from" in first["resume"]

        for d in pir.documents:  # the finished part is on disk
            d.path.parent.mkdir(parents=True, exist_ok=True)
            d.path.touch()
        resumed_runner = StubRunner()
        second = ProjectRunner(session, resumed_runner, store).run(pir, resume_from=first["execution_id"])
        assert second["ok"]
        assert second["documents"]["plate"]["skipped"] is True
        # The partial document resumes through its own execution id.
        assert resumed_runner.calls[0] == (cover, "exec-2")

    def test_resume_refuses_an_edited_finished_document(self, tmp_path, env):
        session, docs, store = env
        pir = three_docs(tmp_path)
        rig = pir.document("rig").ir.plan_id
        first = ProjectRunner(session, StubRunner(fail={rig: {"completed": []}}), store).run(pir)
        edited = three_docs(tmp_path, parameters={"w": 41})
        with pytest.raises(ToolError) as error:
            ProjectRunner(session, StubRunner(), store).run(edited, resume_from=first["execution_id"])
        assert error.value.code == "RESUME_MISMATCH"

    def test_unknown_project_execution_is_refused(self, tmp_path, env):
        session, docs, store = env
        with pytest.raises(ToolError):
            ProjectRunner(session, StubRunner(), store).run(
                three_docs(tmp_path), resume_from="prj-000000000000"
            )
