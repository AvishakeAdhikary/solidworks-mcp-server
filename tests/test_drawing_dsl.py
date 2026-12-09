"""``sheet`` and ``table``: compile shapes, validation, variants, the generated reference,
the ``list_drawing_resources`` tool, and a dry run of a drawing plan. ``ops/sheets.py`` and
``ops/tables.py`` are never called for real here; the tool test monkeypatches them."""

# ruff: noqa: E501, PT018 -- one-line YAML plan fragments and compact assertions read best unwrapped

from __future__ import annotations

import json
from pathlib import Path

import pytest

from solidworks_mcp import dsl
from solidworks_mcp.dsl import project as dsl_project
from solidworks_mcp.dsl.describe import EXAMPLES, GROUPS, describe
from solidworks_mcp.dsl.errors import DslError
from solidworks_mcp.dsl.ops_drawing import TYPE_FIELDS
from solidworks_mcp.dsl.steps import TARGETS, RefName
from solidworks_mcp.execution import runner
from solidworks_mcp.ops import sheets, tables

HEAD = "version: 1\ndocument: {type: drawing, mode: active}\nunits: mm\nfeatures:\n"
VIEW = "  - {id: Front_View, op: view, view: front, position: [100, 150]}\n"


def prepared(features: str, head: str = HEAD):
    ir, steps = dsl.prepare(head + features)
    return {n.id: n for n in ir.nodes}, {s.node_id: s for s in steps}


def error_of(features: str) -> DslError:
    with pytest.raises(DslError) as error:
        dsl.prepare(HEAD + features)
    return error.value


def sheet_kwargs(body: str = "") -> dict:
    _, steps = prepared(f"  - {{id: S, op: sheet{body}}}\n")
    (call,) = steps["S"].calls
    assert call.target == "sheets.setup_sheet"
    return call.kwargs


def table_kwargs(body: str, view: bool = True) -> dict:
    _, steps = prepared((VIEW if view else "") + f"  - {{id: T, op: table, {body}}}\n")
    (call,) = steps["T"].calls
    assert call.target == "tables.insert_table"
    return call.kwargs


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------


def test_targets_are_registered_and_in_parity():
    for name in ("sheets.setup_sheet", "tables.insert_table"):
        assert name in TARGETS and name in runner.TARGETS
    assert set(TARGETS) == set(runner.TARGETS)
    assert runner.TARGETS["sheets.setup_sheet"] is sheets.setup_sheet
    assert runner.TARGETS["tables.insert_table"] is tables.insert_table


def test_examples_and_groups():
    assert {"sheet", "table"} <= set(EXAMPLES)
    assert GROUPS["drawing"] == ("sheet", "view", "annotate", "table")
    for op in ("sheet", "table"):
        features = f"  - {EXAMPLES[op]}\n"
        dsl.prepare(HEAD + features)


def test_ops_apply_to_drawings_only():
    for feature in ("{id: S, op: sheet}", "{id: T, op: table, type: revision}"):
        with pytest.raises(DslError) as error:
            dsl.prepare("version: 1\ndocument: {type: part, mode: active}\nfeatures:\n  - " + feature)
        assert error.value.code == "DSL_UNSUPPORTED_OP"


# ---------------------------------------------------------------------------
# sheet
# ---------------------------------------------------------------------------


def test_sheet_defaults_are_a3_first_angle():
    kw = sheet_kwargs()
    assert kw == {
        "name": None,
        "size": "A3",
        "width": None,
        "height": None,
        "format": None,
        "show_format": None,
        "scale": None,
        "projection": "first",
        "new": False,
        "unit": "m",
    }


def test_sheet_full_compile_in_metres():
    kw = sheet_kwargs(
        ", name: Sheet2, size: custom, width: 420, height: 297, format: 'a3 - iso', show_format: false, "
        "scale: [1, 2], projection: third, new: true"
    )
    assert kw["width"] == pytest.approx(0.42) and kw["height"] == pytest.approx(0.297)
    assert kw["scale"] == [1.0, 2.0]
    assert (kw["name"], kw["format"], kw["show_format"]) == ("Sheet2", "a3 - iso", False)
    assert kw["projection"] == "third" and kw["new"] is True


def test_sheet_format_none_and_path_pass_through():
    assert sheet_kwargs(", format: none")["format"] == "none"
    assert sheet_kwargs(", format: 'C:/fmt/co.slddrt'")["format"] == "C:/fmt/co.slddrt"


def test_sheet_accepts_every_paper_size():
    for size in sheets.PAPER_SIZES:
        extra = ", width: 100, height: 100" if size == "custom" else ""
        assert sheet_kwargs(f", size: {size}{extra}")["size"] == size


@pytest.mark.parametrize(
    ("body", "text"),
    [
        (", size: custom", "needs width and height"),
        (", size: custom, width: 100", "needs width and height"),
        (", size: A3, width: 100, height: 50", "custom only"),
        (", size: Tabloid", "size"),
        (", projection: second", "projection"),
        (", scale: [1]", "numerator"),
        (", scale: [0, 2]", "positive"),
        (", scale: [1, 2, 3]", "numerator"),
        (", scale: 0.5", "list"),
        (", name: ''", "empty"),
        (", new: yes_please", "new"),
    ],
)
def test_sheet_validation(body, text):
    error = error_of(f"  - {{id: S, op: sheet{body}}}\n")
    assert error.code == "DSL_SCHEMA_INVALID"
    assert text in _problems(error)


def test_sheet_custom_width_accepts_units_and_expressions():
    kw = sheet_kwargs(", size: custom, width: '12in', height: '2 * 100'")
    assert kw["width"] == pytest.approx(0.3048) and kw["height"] == pytest.approx(0.2)


# ---------------------------------------------------------------------------
# table: compile and variants
# ---------------------------------------------------------------------------


def test_table_bom_compiles_with_a_view_reference_and_orders_after_the_view():
    nodes, steps = prepared(
        VIEW
        + "  - {id: T, op: table, type: bom, view: Front_View, bom_kind: parts_only, configuration: Default, "
        "template: bom-standard, anchor: top_right, at: [400, 280]}\n"
    )
    kw = steps["T"].calls[0].kwargs
    assert kw["table_type"] == "bom"
    assert kw["view"] == RefName("Front_View")
    assert kw["bom_kind"] == "parts_only" and kw["configuration"] == "Default"
    assert kw["template"] == "bom-standard" and kw["anchor"] == "top_right"
    assert kw["at"] == [pytest.approx(0.4), pytest.approx(0.28)]
    assert "Front_View" in nodes["T"].deps


def test_table_view_may_be_an_existing_view_name():
    nodes, _ = prepared("  - {id: T, op: table, type: weld, view: 'Drawing View1'}\n")
    assert nodes["T"].deps == ()


def test_general_table_from_rows_and_columns():
    kw = table_kwargs("type: general, rows: 3, columns: 2, title: Notes, anchor: bottom_left", view=False)
    assert (kw["rows"], kw["columns"], kw["data"], kw["title"]) == (3, 2, None, "Notes")
    assert kw["view"] is None and kw["at"] is None


def test_general_table_from_data_derives_the_size_and_stringifies_cells():
    kw = table_kwargs("type: general, data: [[Item, Qty], [Bolt, 4], [Washer, ~, 2.5]]", view=False)
    assert kw["data"] == [["Item", "Qty"], ["Bolt", "4"], ["Washer", "", "2.5"]]
    assert (kw["rows"], kw["columns"]) == (3, 3)


def test_general_table_data_keeps_a_larger_declared_size():
    kw = table_kwargs("type: general, rows: 5, columns: 4, data: [[a, b]]", view=False)
    assert (kw["rows"], kw["columns"]) == (5, 4)


def test_hole_table_datum_and_faces():
    kw = table_kwargs("type: hole, view: Front_View, datum: {edges: [3, 7]}, faces: [2, 5]")
    assert kw["datum"] == {"edges": [3, 7]} and kw["faces"] == [2, 5]
    assert table_kwargs("type: hole, datum: {vertex: 4}", view=False)["datum"] == {"vertex": 4}


@pytest.mark.parametrize("kind", ["weldment_cut_list", "weld", "bend", "punch"])
def test_view_tables(kind):
    kw = table_kwargs(f"type: {kind}, view: Front_View, template: mine, at: [10, 20]")
    assert kw["table_type"] == kind and kw["view"] == RefName("Front_View")
    assert kw["template"] == "mine"


def test_revision_table_takes_only_the_common_fields():
    kw = table_kwargs("type: revision, anchor: top_right", view=False)
    assert kw["table_type"] == "revision" and kw["anchor"] == "top_right"


def test_general_tolerance_defaults_to_medium():
    assert table_kwargs("type: general_tolerance", view=False)["tolerance_class"] == "m"
    assert table_kwargs("type: general_tolerance, tolerance_class: c", view=False)["tolerance_class"] == "c"


def test_every_table_type_has_a_variant_and_a_rule():
    assert set(TYPE_FIELDS) == set(tables.TABLE_TYPES)
    types = describe(["table"])["ops"]["table"]["types"]
    assert set(types) == set(tables.TABLE_TYPES)


# ---------------------------------------------------------------------------
# table: validation
# ---------------------------------------------------------------------------


def _problems(error: DslError) -> str:
    items = error.details.get("problems") if error.details else None
    return " ".join(f"{p.get('path')}: {p['message']}" for p in items) if items else error.message


@pytest.mark.parametrize(
    ("body", "text"),
    [
        ("type: general", "rows and columns, or data"),
        ("type: general, rows: 3", "rows and columns, or data"),
        ("type: general, rows: 0, columns: 2", "at least 1"),
        ("type: general, rows: 1, columns: 1, data: [[a], [b]]", "data has 2 rows"),
        ("type: general, columns: 1, data: [[a, b]]", "data has 2 columns"),
        ("type: general, data: []", "list of rows"),
        ("type: general, data: [[]]", "non-empty"),
        ("type: general, data: [[{a: 1}]]", "text or a number"),
        ("type: general, rows: 100, columns: 100", "too large"),
        ("type: bom, bom_kind: flat", "bom_kind"),
        ("type: bom, rows: 2, columns: 2", "rows does not apply to a bom table"),
        ("type: bom, tolerance_class: m", "tolerance_class does not apply"),
        ("type: general_tolerance, tolerance_class: x", "tolerance_class"),
        ("type: general_tolerance, view: Front_View", "view does not apply"),
        ("type: revision, view: Front_View", "view does not apply"),
        ("type: hole, bom_kind: top_level", "bom_kind does not apply"),
        ("type: hole, datum: {vertex: -1}", "index"),
        ("type: hole, datum: {vertex: 1, edges: [1, 2]}", "datum is"),
        ("type: hole, datum: {edges: [1]}", "two edge indices"),
        ("type: hole, datum: {corner: 1}", "datum is"),
        ("type: hole, faces: [-2]", "index"),
        ("type: hole, faces: []", "at least one"),
        ("type: general, rows: 1, columns: 1, faces: [1]", "faces does not apply"),
        ("type: pivot", "type"),
        ("type: bom, anchor: middle", "anchor"),
        ("type: bom, at: [1]", "2 lengths"),
        ("", "type"),
    ],
)
def test_table_validation(body, text):
    error = error_of(VIEW + f"  - {{id: T, op: table{', ' if body else ''}{body}}}\n")
    assert error.code == "DSL_SCHEMA_INVALID"
    assert text in _problems(error)


def test_table_errors_name_the_feature_path():
    error = error_of(VIEW + "  - {id: T, op: table, type: hole, datum: {vertex: -1}}\n")
    assert error.details["problems"][0]["path"] == "features[1].datum.vertex"


# ---------------------------------------------------------------------------
# describe and the generated reference
# ---------------------------------------------------------------------------


def test_describe_lists_both_ops_in_the_drawing_group():
    overview = describe()["ops"]["drawing"]
    assert list(overview) == ["sheet", "view", "annotate", "table"]
    detail = describe(["sheet", "table"])["ops"]
    assert detail["sheet"]["documents"] == ["drawing"]
    assert detail["sheet"]["fields"]["size"]["default"] == "A3"
    assert detail["sheet"]["fields"]["projection"]["default"] == "first"
    assert detail["sheet"]["fields"]["width"]["unit"] == "plan units"
    assert detail["table"]["fields"]["type"]["required"] is True
    assert "bom" in detail["table"]["types"]["bom"] or "bom_kind" in detail["table"]["types"]["bom"]
    assert detail["table"]["example"] == EXAMPLES["table"]


# ---------------------------------------------------------------------------
# dry run of a drawing plan
# ---------------------------------------------------------------------------

PLAN = """\
version: 1
document: {type: drawing, mode: new, name: bracket_drawing}
units: mm
features:
  - {id: Sheet_Setup, op: sheet, size: A3, scale: [1, 2], format: 'a3 - iso'}
  - {id: Front_View, op: view, view: front, model: 'C:/work/bracket.SLDPRT', position: [100, 150]}
  - {id: Flat_View, op: view, view: flat_pattern, model: 'C:/work/bracket.SLDPRT', position: [250, 150]}
  - {id: Parts_List, op: table, type: bom, view: Front_View, bom_kind: parts_only, anchor: top_right}
  - {id: Bend_Table, op: table, type: bend, view: Flat_View, at: [20, 270]}
  - {id: Holes, op: table, type: hole, view: Front_View, datum: {vertex: 0}}
  - {id: Revisions, op: table, type: revision, anchor: top_right}
  - {id: Notes, op: table, type: general, data: [[Note, Text], [1, "Break sharp edges"]], at: [20, 60]}
  - {id: ISO_2768, op: table, type: general_tolerance, tolerance_class: m, anchor: bottom_left}
"""


def test_inspect_reports_the_sheet_and_every_table():
    report = dsl.inspect(PLAN)
    assert report["valid"], report
    assert report["order"][0] == "Sheet_Setup"
    assert report["order"].index("Parts_List") > report["order"].index("Front_View")
    assert report["order"].index("Bend_Table") > report["order"].index("Flat_View")


def test_dry_run_through_the_tool(monkeypatch):
    from solidworks_mcp import server

    called = []
    monkeypatch.setattr(sheets, "setup_sheet", lambda *a, **k: called.append("sheet"))
    monkeypatch.setattr(tables, "insert_table", lambda *a, **k: called.append("table"))
    out = json.loads(server.execute_cad_plan(PLAN, dry_run=True, verbose=True))
    assert out["ok"], out
    assert called == []
    text = json.dumps(out)
    assert "sheets.setup_sheet" in text and "tables.insert_table" in text
    assert "<tree name of 'Front_View' (plan id or existing name)>" in text


def test_runner_calls_the_ops_with_resolved_view_names(monkeypatch):
    """The runner passes a view's tree name (RefName resolves a plan id) and metres."""
    from solidworks_mcp.execution.checkpoint import ExecutionRecord

    calls: list[tuple[str, dict]] = []
    monkeypatch.setitem(
        runner.TARGETS, "sheets.setup_sheet", lambda s, **k: calls.append(("sheet", k)) or {"sheet": "Sheet1"}
    )
    monkeypatch.setitem(
        runner.TARGETS, "tables.insert_table", lambda s, **k: calls.append(("table", k)) or {"table": "T1"}
    )
    ir, steps = dsl.prepare(PLAN)
    record = ExecutionRecord.new(ir.plan_id, [(n.id, n.node_hash) for n in ir.ordered_nodes()])
    record.nodes["Front_View"].sw_name = "Drawing View1"
    engine = runner.Runner.__new__(runner.Runner)
    nodes = {n.id: n for n in ir.nodes}
    for step in steps:
        if step.op not in ("sheet", "table"):
            continue
        for call in step.calls:
            kwargs = engine._materialize(call, nodes[step.node_id], record)
            runner.TARGETS[call.target](None, **kwargs)
    by_kind = dict(calls)
    assert by_kind["sheet"]["scale"] == [1.0, 2.0] and by_kind["sheet"]["unit"] == "m"
    assert [v["view"] for k, v in calls if k == "table" and v["view"]] == [
        "Drawing View1",
        "Flat_View",
        "Drawing View1",
    ]


# ---------------------------------------------------------------------------
# list_drawing_resources
# ---------------------------------------------------------------------------


def test_list_drawing_resources_tool(monkeypatch):
    from solidworks_mcp import server

    seen = []

    def fake(session, kind=None):
        seen.append(kind)
        return (
            {"paper_sizes": ["A4", "A3"]}
            if kind in (None, "paper_sizes")
            else {kind: [{"name": "a3", "path": "x"}]}
        )

    monkeypatch.setattr(sheets, "list_resources", fake)
    monkeypatch.setattr(server.SESSION, "_app", None)
    out = json.loads(server.list_drawing_resources())
    assert out["ok"] and out["op"] == "list_drawing_resources"
    assert out["data"]["paper_sizes"] == ["A4", "A3"]
    one = json.loads(server.list_drawing_resources(kind="sheet_formats"))
    assert one["data"] == {"sheet_formats": [{"name": "a3", "path": "x"}]}
    assert seen == [None, "sheet_formats"]


def test_list_drawing_resources_rejects_an_unknown_kind(monkeypatch):
    from solidworks_mcp import server

    monkeypatch.setattr(sheets, "list_resources", lambda *a, **k: pytest.fail("must not be called"))
    bad = json.loads(server.list_drawing_resources(kind="fonts"))
    assert not bad["ok"] and bad["error"]["code"] == "INVALID_PARAMETER"
    assert "sheet_formats" in bad["error"]["hint"]


def test_list_drawing_resources_works_inside_run_batch(monkeypatch):
    from solidworks_mcp import server

    monkeypatch.setattr(sheets, "list_resources", lambda session, kind=None: {"paper_sizes": ["A3"]})
    monkeypatch.setattr(server.SESSION, "_app", None)
    batch = json.loads(
        server.run_batch([{"tool": "list_drawing_resources", "args": {"kind": "paper_sizes"}, "id": "r"}])
    )
    assert batch["ok"] and batch["results"][0]["data"]["paper_sizes"] == ["A3"]


def test_list_drawing_resources_runs_on_the_sta_thread_when_connected(monkeypatch):
    from solidworks_mcp import server

    on_thread = []

    class Com:
        def call(self, func, *args, **kwargs):
            on_thread.append(func)
            return func(*args)

    monkeypatch.setattr(sheets, "list_resources", lambda session, kind=None: {"paper_sizes": ["A3"]})
    monkeypatch.setattr(server.SESSION, "_app", object())
    monkeypatch.setattr(server.SESSION, "com", Com(), raising=False)
    out = json.loads(server.list_drawing_resources())
    assert out["ok"] and len(on_thread) == 1


# ---------------------------------------------------------------------------
# projects: an entry's sheet
# ---------------------------------------------------------------------------

PROJECT = """\
version: 1
project: {name: Bracket, code: BRK}
units: mm
documents:
  - id: bracket
    name: Bracket
    plan: {features: [{id: Base_Sketch, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}, {id: Base, op: extrude, profile: Base_Sketch, depth: 5}]}
  - id: bracket_drawing
    drawing_of: bracket
    %s
    plan: {features: [{id: Front_View, op: view, view: front}]}
"""


def test_project_entry_sheet_prepends_a_sheet_op_without_changing_other_ids():
    plain = dsl.inspect(PROJECT % "")
    with_sheet = dsl.inspect(PROJECT % "sheet: {size: A2, scale: [1, 5], projection: third}")
    assert plain["valid"] and with_sheet["valid"], with_sheet
    ids = {d["id"]: d for d in plain["documents"]}
    ids2 = {d["id"]: d for d in with_sheet["documents"]}
    assert ids["bracket"]["plan_id"] == ids2["bracket"]["plan_id"]
    assert ids["bracket_drawing"]["plan_id"] != ids2["bracket_drawing"]["plan_id"]
    assert ids2["bracket_drawing"]["features"] == ids["bracket_drawing"]["features"] + 1
    prj = dsl_project.prepare_project(dsl.load_plan(PROJECT % "sheet: {size: A2, scale: [1, 5]}"), Path("."))
    drawing = prj.document("bracket_drawing")
    first = drawing.steps[0]
    assert first.op == "sheet" and first.calls[0].kwargs["size"] == "A2"
    assert first.calls[0].kwargs["scale"] == [1.0, 5.0]


def test_project_entry_sheet_is_for_drawings_only():
    text = PROJECT.replace("drawing_of: bracket\n    %s", "drawing_of: bracket\n    %s") % ""
    report = dsl.inspect(
        text.replace("name: Bracket\n    plan", "name: Bracket\n    sheet: {size: A3}\n    plan", 1)
    )
    assert not report["valid"]
    assert "sheet applies to drawing documents" in json.dumps(report)


def test_project_entry_sheet_errors_point_into_the_sheet():
    report = dsl.inspect(PROJECT % "sheet: {size: custom}")
    assert not report["valid"]
    assert "needs width and height" in json.dumps(report)
