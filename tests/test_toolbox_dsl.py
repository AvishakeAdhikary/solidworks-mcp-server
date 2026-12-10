"""Toolbox fasteners and add-ins: the ``fastener`` and ``addin`` ops, the ``browse_toolbox``
tool, and the way a fastener id feeds ``mate``. ``ops/toolbox.py`` and ``ops/addins.py`` are never
called for real here; the tests monkeypatch them."""

# ruff: noqa: E501, PT018 -- one-line YAML plan fragments and compact assertions read best unwrapped

from __future__ import annotations

import json

import pytest

from solidworks_mcp import dsl
from solidworks_mcp.dsl import steps as dsl_steps
from solidworks_mcp.dsl.describe import EXAMPLES, GROUPS, describe
from solidworks_mcp.dsl.errors import DslError
from solidworks_mcp.dsl.steps import TARGETS, NodeName, StepResult
from solidworks_mcp.execution import runner
from solidworks_mcp.execution.checkpoint import CheckpointStore
from solidworks_mcp.ops import toolbox

HEAD = "version: 1\ndocument: {type: assembly, mode: active}\nunits: mm\nfeatures:\n"
BOLT = "standard: ISO, category: 'Bolts and Screws/Hex Head', part: 'Hex Bolt - Grade AB ISO 4014', size: M8"
FASTENER = f"  - {{id: Bolt_1, op: fastener, {BOLT}, length: 30, position: [20, 20, 40]}}\n"
PLATE = "  - {id: Plate_1, op: component, file: 'C:/parts/plate.SLDPRT', fixed: true}\n"
MATE = "  - {id: Bolt_Seat, op: mate, type: coincident, entities: [{of: Bolt_1, kind: face, index: 0}, {of: Plate_1, kind: face, index: 1}]}\n"


def prepared(features: str, head: str = HEAD):
    ir, steps = dsl.prepare(head + features)
    return {n.id: n for n in ir.nodes}, {s.node_id: s for s in steps}


def error_of(features: str, head: str = HEAD) -> DslError:
    with pytest.raises(DslError) as error:
        dsl.prepare(head + features)
    return error.value


def problem_text(error: DslError) -> str:
    found = error.details.get("problems") if error.details else None
    return (
        " ".join(f"{p.get('path', '')} {p['message']}" for p in found)
        if found
        else f"{error.path} {error.message}"
    )


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------


def test_targets_are_registered_and_in_parity():
    assert {"toolbox.prepare_fastener", "addins.add_addin"} <= TARGETS
    assert set(runner.TARGETS) == set(TARGETS)
    assert runner.TARGETS["toolbox.prepare_fastener"] is toolbox.prepare_fastener


def test_examples_and_groups_cover_the_new_ops():
    assert "fastener" in GROUPS["assembly"] and "addin" in GROUPS["output"]
    for op in ("fastener", "addin"):
        assert op in EXAMPLES
    doc = describe(["fastener", "addin"])["ops"]
    assert doc["fastener"]["documents"] == ["assembly"] and doc["fastener"]["creates"] == "component"
    assert doc["fastener"]["fields"]["length"]["unit"] == "plan units"
    assert doc["fastener"]["fields"]["standard"]["required"] is True
    assert (
        doc["addin"]["documents"] == ["assembly", "drawing", "part"] and doc["addin"]["creates"] == "action"
    )
    assert "Toolbox" in describe()["ops"]["assembly"]["fastener"]


@pytest.mark.parametrize("op", ["fastener", "addin"])
def test_the_examples_validate_in_their_document(op):
    doc_type = "assembly" if op == "fastener" else "part"
    head = f"version: 1\ndocument: {{type: {doc_type}, mode: active}}\nunits: mm\nfeatures:\n"
    report = dsl.inspect(head + "  - " + EXAMPLES[op] + "\n")
    assert report["valid"], report


# ---------------------------------------------------------------------------
# fastener: compile shape
# ---------------------------------------------------------------------------


def test_a_fastener_compiles_to_prepare_then_insert_chained_by_step_result():
    nodes, steps = prepared(FASTENER)
    step = steps["Bolt_1"]
    prepare, insert = step.calls
    assert [c.target for c in step.calls] == ["toolbox.prepare_fastener", "assemblies.insert_component"]
    assert prepare.kwargs == {
        "standard": "ISO",
        "category": "Bolts and Screws/Hex Head",
        "part": "Hex Bolt - Grade AB ISO 4014",
        "size": "M8",
        "length": pytest.approx(0.030),
        "target_dir": None,
        "unit": "m",
    }
    assert insert.kwargs["file_path"] == StepResult(0, "file_path")
    assert insert.kwargs["configuration"] == StepResult(0, "configuration")
    assert insert.kwargs["position"] == pytest.approx([0.020, 0.020, 0.040])
    assert insert.kwargs["fixed"] is None and insert.kwargs["unit"] == "m"
    # It is a component, named by the second call, like the component op.
    assert (step.result_call, step.result_key, step.kind) == (1, "component", "component")
    component = prepared(PLATE)[1]["Plate_1"]
    assert (component.result_call, component.result_key, component.kind) == (0, "component", "component")


def test_optional_fields_pass_through():
    _, steps = prepared(
        f"  - {{id: Bolt_1, op: fastener, {BOLT}, fixed: true, target_dir: 'C:/work/Toolbox Parts'}}\n"
    )
    prepare, insert = steps["Bolt_1"].calls
    assert prepare.kwargs["length"] is None and prepare.kwargs["target_dir"] == "C:/work/Toolbox Parts"
    assert insert.kwargs["position"] is None and insert.kwargs["fixed"] is True


def test_length_and_position_follow_plan_units_and_expressions():
    head = (
        "version: 1\ndocument: {type: assembly, mode: active}\nunits: in\nparameters: {len: 1.5}\nfeatures:\n"
    )
    _, steps = prepared(
        f"  - {{id: Bolt_1, op: fastener, {BOLT}, length: $len, position: [1, 0, '10mm']}}\n", head
    )
    prepare, insert = steps["Bolt_1"].calls
    assert prepare.kwargs["length"] == pytest.approx(0.0381)
    assert insert.kwargs["position"] == pytest.approx([0.0254, 0.0, 0.010])


def test_the_step_result_wiring_survives_describe():
    _, steps = prepared(FASTENER)
    described = steps["Bolt_1"].describe()
    assert described["calls"][1]["args"]["file_path"] == "<result 'file_path' of call 0>"
    assert described["calls"][1]["args"]["configuration"] == "<result 'configuration' of call 0>"


# ---------------------------------------------------------------------------
# fastener: validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("missing", ["standard", "category", "part", "size"])
def test_each_toolbox_word_is_required(missing):
    fields = {
        "standard": "ISO",
        "category": "Nuts",
        "part": "Hex Nut ISO 4032",
        "size": "M8",
    }
    del fields[missing]
    body = ", ".join(f"{k}: '{v}'" for k, v in fields.items())
    error = error_of(f"  - {{id: N, op: fastener, {body}}}\n")
    assert missing in problem_text(error)


def test_empty_words_and_non_string_sizes_are_refused():
    assert "empty" in problem_text(
        error_of("  - {id: N, op: fastener, standard: ISO, category: Nuts, part: P, size: ''}\n")
    )
    assert "size" in problem_text(
        error_of("  - {id: N, op: fastener, standard: ISO, category: Nuts, part: P, size: 8}\n")
    )


def test_unknown_fields_and_wrong_types_are_refused():
    assert "colour" in problem_text(error_of(f"  - {{id: N, op: fastener, {BOLT}, colour: red}}\n"))
    assert "fixed" in problem_text(error_of(f"  - {{id: N, op: fastener, {BOLT}, fixed: maybe}}\n"))
    error = error_of(f"  - {{id: N, op: fastener, {BOLT}, position: [1, 2]}}\n")
    assert "position" in problem_text(error)


def test_a_fastener_only_applies_to_assemblies():
    for doc_type in ("part", "drawing"):
        head = f"version: 1\ndocument: {{type: {doc_type}, mode: active}}\nunits: mm\nfeatures:\n"
        error = error_of(FASTENER, head)
        assert error.code == "DSL_UNSUPPORTED_OP" and f"a {doc_type} document" in problem_text(error)


# ---------------------------------------------------------------------------
# fastener and mate
# ---------------------------------------------------------------------------


def test_a_mate_references_a_fastener_id_like_a_component():
    ir, steps = dsl.prepare(HEAD + PLATE + FASTENER + MATE)
    order = [s.node_id for s in steps]
    assert order.index("Bolt_1") < order.index("Bolt_Seat") and order.index("Plate_1") < order.index(
        "Bolt_Seat"
    )
    mate = next(s for s in steps if s.node_id == "Bolt_Seat").calls[0]
    assert mate.target == "assemblies.add_mate"
    assert mate.kwargs["entity_a"]["component"] == NodeName("Bolt_1")
    assert mate.kwargs["entity_b"]["component"] == NodeName("Plate_1")


def test_a_mate_to_a_fastener_declared_later_is_ordered_after_it():
    ir, steps = dsl.prepare(HEAD + PLATE + MATE + FASTENER)
    order = [s.node_id for s in steps]
    assert order.index("Bolt_1") < order.index("Bolt_Seat")


def test_a_mate_may_not_use_a_feature_id_as_a_component():
    plan = (
        "version: 1\ndocument: {type: assembly, mode: active}\nunits: mm\nfeatures:\n"
        + PLATE
        + "  - {id: P_Prop, op: properties, properties: {A: b}}\n"
        + "  - {id: M, op: mate, type: coincident, entities: [{of: P_Prop, kind: face, index: 0}, {of: Plate_1, kind: face, index: 1}]}\n"
    )
    with pytest.raises(DslError) as error:
        dsl.prepare(plan)
    assert error.value.code == "DSL_REFERENCE_KIND" or "component" in problem_text(error.value)


class _Doc:
    def GetTitle(self):
        return "Assembly1"

    def GetPathName(self):
        return ""


class _Com:
    def call(self, func, *args, **kwargs):
        return func(*args)


class _Session:
    com = _Com()

    def active_doc(self):
        return _Doc()

    def require_doc(self, kind):
        return _Doc()


class _Store(CheckpointStore):
    def save(self, record):
        pass


def _quiet_runner(monkeypatch):
    monkeypatch.setattr(runner.compat, "last_feature_name", lambda doc: None)
    monkeypatch.setattr(runner.compat, "feature_names", lambda doc: [])
    monkeypatch.setattr(runner.compat, "find_feature", lambda doc, name: None)
    monkeypatch.setattr(runner.Runner, "_rename_closed_sketches", lambda self, ir, record, doc: None)
    monkeypatch.setattr(runner.Runner, "_finish_sketches", lambda self, ir, record: None)


def test_a_fastener_and_its_mate_run_end_to_end_against_stubbed_ops(monkeypatch):
    """prepare_fastener's file and configuration reach insert_component; the mate sees the instance name."""
    ir, steps = dsl.prepare(HEAD + PLATE + FASTENER + MATE)
    seen: dict = {}

    def prepare(session, **kw):
        seen["prepare"] = kw
        return {
            "file_path": "C:/Toolbox Parts/Hex Bolt M8x30.SLDPRT",
            "configuration": "M8x30",
            "route": "copy",
        }

    def insert(session, file_path, **kw):
        seen.setdefault("inserts", []).append((file_path, kw))
        return {"component": "Plate-1" if "plate" in file_path else "Hex Bolt M8x30-1"}

    def add_mate(session, **kw):
        seen["mate"] = kw
        return {"mate": "Coincident1"}

    monkeypatch.setitem(runner.TARGETS, "toolbox.prepare_fastener", prepare)
    monkeypatch.setitem(runner.TARGETS, "assemblies.insert_component", insert)
    monkeypatch.setitem(runner.TARGETS, "assemblies.add_mate", add_mate)
    _quiet_runner(monkeypatch)

    out = runner.Runner(_Session(), _Store()).run(ir, steps, verify=False)
    assert out["status"] == "done", out
    assert seen["prepare"]["size"] == "M8" and seen["prepare"]["unit"] == "m"
    (_, plate_kw), (bolt_path, bolt_kw) = seen["inserts"]
    assert plate_kw["fixed"] is True
    assert bolt_path == "C:/Toolbox Parts/Hex Bolt M8x30.SLDPRT"
    assert bolt_kw["configuration"] == "M8x30" and bolt_kw["unit"] == "m"
    assert bolt_kw["position"] == pytest.approx([0.020, 0.020, 0.040])
    assert seen["mate"]["entity_a"]["component"] == "Hex Bolt M8x30-1"
    assert seen["mate"]["entity_b"]["component"] == "Plate-1"


def test_a_prepare_result_without_a_file_stops_the_step(monkeypatch):
    ir, steps = dsl.prepare(HEAD + FASTENER)
    monkeypatch.setitem(
        runner.TARGETS, "toolbox.prepare_fastener", lambda session, **kw: {"configuration": "x"}
    )
    monkeypatch.setitem(
        runner.TARGETS, "assemblies.insert_component", lambda session, **kw: pytest.fail("no file")
    )
    _quiet_runner(monkeypatch)
    out = runner.Runner(_Session(), _Store()).run(ir, steps, verify=False)
    assert out["status"] != "done"
    assert "file_path" in json.dumps(out)


# ---------------------------------------------------------------------------
# addin
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("doc_type", ["part", "assembly", "drawing"])
def test_an_addin_applies_to_every_document_type(doc_type):
    head = f"version: 1\ndocument: {{type: {doc_type}, mode: active}}\nunits: mm\nfeatures:\n"
    _, steps = prepared("  - {id: Tb, op: addin, name: 'SOLIDWORKS Toolbox Library'}\n", head)
    (call,) = steps["Tb"].calls
    assert call.target == "addins.add_addin"
    assert call.kwargs == {"identifier": "SOLIDWORKS Toolbox Library"}
    assert steps["Tb"].kind == "action" and steps["Tb"].result_key is None


def test_load_at_startup_is_passed_only_when_given():
    _, steps = prepared("  - {id: Tb, op: addin, name: Toolbox, load_at_startup: true}\n")
    assert steps["Tb"].calls[0].kwargs == {"identifier": "Toolbox", "load_at_startup": True}
    _, steps = prepared("  - {id: Tb, op: addin, name: Toolbox, load_at_startup: false}\n")
    assert steps["Tb"].calls[0].kwargs["load_at_startup"] is False


def test_an_addin_needs_a_name_and_a_boolean_startup_flag():
    assert "name" in problem_text(error_of("  - {id: Tb, op: addin}\n"))
    assert "load_at_startup" in problem_text(
        error_of("  - {id: Tb, op: addin, name: T, load_at_startup: soon}\n")
    )
    assert "colour" in problem_text(error_of("  - {id: Tb, op: addin, name: T, colour: red}\n"))


def test_an_addin_runs_through_the_add_addin_ops_function(monkeypatch):
    ir, steps = dsl.prepare(HEAD + "  - {id: Tb, op: addin, name: 'Toolbox'}\n")
    seen = []
    monkeypatch.setitem(
        runner.TARGETS,
        "addins.add_addin",
        lambda session, identifier, **kw: seen.append((identifier, kw)) or {"action": "load"},
    )
    _quiet_runner(monkeypatch)
    out = runner.Runner(_Session(), _Store()).run(ir, steps, verify=False)
    assert out["status"] == "done" and seen == [("Toolbox", {})]


def test_runner_targets_match_the_real_ops_functions():
    from solidworks_mcp.ops import addins

    assert runner.TARGETS["addins.add_addin"] is addins.add_addin
    assert {"toolbox.prepare_fastener", "addins.add_addin"} <= dsl_steps.TARGETS


# ---------------------------------------------------------------------------
# inspect and dry run
# ---------------------------------------------------------------------------

ASSEMBLY_PLAN = (
    "version: 1\ndocument: {type: assembly, mode: new}\nunits: mm\nfeatures:\n"
    + "  - {id: Toolbox_On, op: addin, name: 'SOLIDWORKS Toolbox Library'}\n"
    + PLATE
    + FASTENER
    + "  - {id: Nut_1, op: fastener, standard: ISO, category: Nuts, part: 'Hex Nut ISO 4032', size: M8, position: [20, 20, 5]}\n"
    + MATE
)


def test_inspect_cad_plan_accepts_an_assembly_with_fasteners():
    from solidworks_mcp import server

    out = json.loads(server.inspect_cad_plan(ASSEMBLY_PLAN))
    assert out["ok"] and out["data"]["valid"], out
    assert not out["data"].get("problems")


def test_inspect_reports_a_fastener_in_a_part_plan():
    from solidworks_mcp import server

    out = json.loads(server.inspect_cad_plan(HEAD.replace("assembly", "part") + FASTENER))
    problems = out["data"]["problems"] if out["ok"] else out["error"]["details"]["problems"]
    assert any("assembly" in p["message"] or "does not apply" in p["message"] for p in problems)


def test_dry_run_compiles_every_toolbox_call_without_solidworks():
    from solidworks_mcp import server

    out = json.loads(server.execute_cad_plan(ASSEMBLY_PLAN, dry_run=True, verbose=True))
    assert out["ok"] and out["status"] == "dry_run", out
    targets = [c["call"] for step in out["compiled"] for c in step["calls"]]
    assert targets == [
        "addins.add_addin",
        "assemblies.insert_component",
        "toolbox.prepare_fastener",
        "assemblies.insert_component",
        "toolbox.prepare_fastener",
        "assemblies.insert_component",
        "assemblies.add_mate",
    ]
    bolt_insert = out["compiled"][3]["calls"][1]["args"]
    assert bolt_insert["file_path"] == "<result 'file_path' of call 0>"
    assert bolt_insert["configuration"] == "<result 'configuration' of call 0>"


# ---------------------------------------------------------------------------
# browse_toolbox
# ---------------------------------------------------------------------------

PATHS = {"data": "C:/ProgramData/SOLIDWORKS/Toolbox", "browser": "C:/ProgramData/SOLIDWORKS/Toolbox/browser"}


def fake_browse(seen):
    def browse(session, standard=None, category=None, part=None, size=None):
        seen.append((standard, category, part, size))
        data = {"paths": PATHS, "addin": {"loaded": False}, "standards": ["ANSI Inch", "ISO"]}
        if standard is None:
            return dict(data, note="SolidWorks is not running; showing the default Toolbox folder.")
        data["categories"] = ["Bolts and Screws/Hex Head", "Nuts"]
        if category is None:
            return data
        data["parts"] = [{"name": "Hex Bolt - Grade AB ISO 4014", "path": "C:/t/Hex Bolt.sldprt"}]
        if part is None:
            return data
        data.update(sizes=["M6", "M8"], configurations=["M8x30"])
        if size is None:
            return data
        return dict(data, lengths=[20, 25, 30], snippet="{id: Bolt_1, op: fastener, ...}")

    return browse


def test_browse_toolbox_walks_the_tree_without_solidworks(monkeypatch):
    from solidworks_mcp import server

    seen = []
    monkeypatch.setattr(toolbox, "browse", fake_browse(seen))
    monkeypatch.setattr(server.SESSION, "_app", None)

    top = json.loads(server.browse_toolbox())
    assert top["ok"] and top["op"] == "browse_toolbox" and "note" in top["data"]
    assert "2 Toolbox standard" in top["message"]
    cats = json.loads(server.browse_toolbox(standard="ISO"))
    assert "2 category" in cats["message"]
    parts = json.loads(server.browse_toolbox(standard="ISO", category="Nuts"))
    assert parts["data"]["parts"][0]["name"].startswith("Hex Bolt") and "1 part" in parts["message"]
    sizes = json.loads(server.browse_toolbox("ISO", "Nuts", "Hex Nut"))
    assert sizes["data"]["sizes"] == ["M6", "M8"] and "2 size" in sizes["message"]
    one = json.loads(server.browse_toolbox("ISO", "Nuts", "Hex Nut", "M8"))
    assert "snippet" in one["data"] and "3 length" in one["message"]
    assert seen == [
        (None, None, None, None),
        ("ISO", None, None, None),
        ("ISO", "Nuts", None, None),
        ("ISO", "Nuts", "Hex Nut", None),
        ("ISO", "Nuts", "Hex Nut", "M8"),
    ]


@pytest.mark.parametrize(
    ("kwargs", "needs"),
    [
        ({"category": "Nuts"}, "standard"),
        ({"part": "Hex Nut"}, "category"),
        ({"size": "M8"}, "part"),
        ({"standard": "ISO", "size": "M8"}, "part"),
        ({"standard": "ISO", "part": "Hex Nut"}, "category"),
    ],
)
def test_browse_toolbox_checks_the_argument_order(monkeypatch, kwargs, needs):
    from solidworks_mcp import server

    monkeypatch.setattr(toolbox, "browse", lambda *a, **k: pytest.fail("must not be called"))
    bad = json.loads(server.browse_toolbox(**kwargs))
    assert not bad["ok"] and bad["error"]["code"] == "INVALID_PARAMETER"
    assert f"needs {needs}" in bad["error"]["message"] and "browse_toolbox" in bad["error"]["hint"]


def test_browse_toolbox_reports_ops_errors(monkeypatch):
    from solidworks_mcp import server
    from solidworks_mcp.util.result import ToolError

    def browse(session, **kw):
        raise ToolError("TOOLBOX_NOT_FOUND", "No standard 'DINN'.", hint="Standards: ANSI Inch, ISO.")

    monkeypatch.setattr(toolbox, "browse", lambda session, *a: browse(session))
    monkeypatch.setattr(server.SESSION, "_app", None)
    bad = json.loads(server.browse_toolbox(standard="DINN"))
    assert not bad["ok"] and bad["error"]["code"] == "TOOLBOX_NOT_FOUND" and "ISO" in bad["error"]["hint"]


def test_browse_toolbox_works_inside_run_batch(monkeypatch):
    from solidworks_mcp import server

    monkeypatch.setattr(toolbox, "browse", fake_browse([]))
    monkeypatch.setattr(server.SESSION, "_app", None)
    batch = json.loads(
        server.run_batch(
            [
                {"id": "std", "tool": "browse_toolbox", "args": {}},
                {
                    "id": "sizes",
                    "tool": "browse_toolbox",
                    "args": {"standard": "ISO", "category": "Nuts", "part": "Hex Nut"},
                },
            ]
        )
    )
    assert batch["ok"]
    assert batch["results"][0]["data"]["standards"] == ["ANSI Inch", "ISO"]
    assert batch["results"][1]["data"]["sizes"] == ["M6", "M8"]


def test_browse_toolbox_runs_on_the_sta_thread_when_connected(monkeypatch):
    from solidworks_mcp import server

    on_thread = []

    class Com:
        def call(self, func, *args, **kwargs):
            on_thread.append((func, kwargs.get("timeout")))
            return func(*args)

    monkeypatch.setattr(toolbox, "browse", fake_browse([]))
    monkeypatch.setattr(server.SESSION, "_app", object())
    monkeypatch.setattr(server.SESSION, "com", Com(), raising=False)
    out = json.loads(server.browse_toolbox(standard="ISO"))
    assert out["ok"] and len(on_thread) == 1 and on_thread[0][1] == 30.0


def test_browse_toolbox_documents_its_arguments():
    from solidworks_mcp import server

    doc = server.browse_toolbox.__doc__
    for word in ("standard", "category", "part", "size", "fastener", "run_batch"):
        assert word in doc


def test_project_fasteners_default_to_the_project_toolbox_folder(tmp_path):
    from solidworks_mcp.dsl import project as dsl_project

    raw = {
        "version": 1,
        "project": {"name": "Rig", "code": "RIG"},
        "units": "mm",
        "output_dir": str(tmp_path),
        "documents": [
            {
                "id": "rig",
                "type": "assembly",
                "name": "Rig",
                "plan": {
                    "features": [
                        {"repeat": {"count": 2, "as": "i"}, "features": [
                            {"id": "Bolt_{i}", "op": "fastener", "standard": "ISO", "category": "Bolts",
                             "part": "Hex Bolt", "size": "M8", "length": 30}]},
                        {"id": "Nut", "op": "fastener", "standard": "ISO", "category": "Nuts", "part": "Nut",
                         "size": "M8", "target_dir": "mine"},
                    ]
                },
            }
        ],
    }  # fmt: skip
    pir = dsl_project.prepare_project(raw, tmp_path)
    calls = [c for step in pir.document("rig").steps for c in step.calls]
    dirs = [c.kwargs["target_dir"] for c in calls if c.target == "toolbox.prepare_fastener"]
    expected = str(tmp_path / "RIG_Rig" / "01_Parts" / "Toolbox Parts")
    assert dirs == [expected, expected, "mine"]
