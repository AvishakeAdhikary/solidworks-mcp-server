"""``hole_wizard`` and ``advanced_hole``: compile shapes, validation, the generated
reference, and the ``browse_hole_wizard`` catalog (against a tiny Toolbox database)."""

# ruff: noqa: E501, PT018 -- one-line YAML plan fragments and compact assertions read best unwrapped

from __future__ import annotations

import json
import sqlite3

import pytest

from solidworks_mcp import dsl
from solidworks_mcp.com import constants
from solidworks_mcp.dsl.describe import EXAMPLES, GROUPS, describe
from solidworks_mcp.dsl.errors import DslError
from solidworks_mcp.dsl.ops_holes import ELEMENT_KEYS, OPTION_KEYS
from solidworks_mcp.dsl.steps import SelectorArg
from solidworks_mcp.ops import hole_catalog, holes
from solidworks_mcp.util.result import ToolError

HEAD = "version: 1\ndocument: {mode: active}\nunits: mm\nfeatures:\n"
BASE = (
    "  - {id: Base_Sketch, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}\n"
    "  - {id: Base_Plate, op: extrude, profile: Base_Sketch, depth: 10}\n"
)
ON = "on: {of: Base_Plate, select: front}"


def prepared(features: str):
    ir, steps = dsl.prepare(HEAD + BASE + features)
    return {n.id: n for n in ir.nodes}, {s.node_id: s for s in steps}


def error_of(features: str) -> DslError:
    with pytest.raises(DslError) as error:
        dsl.prepare(HEAD + BASE + features)
    return error.value


def wizard(extra: str = "", *, kind: str = "counterbore", at: str = "[[10, 10, 10], [70, 50, 10]]") -> str:
    return f"  - {{id: H, op: hole_wizard, type: {kind}, {ON}, at: {at}, {extra}}}\n"


# ---------------------------------------------------------------------------
# hole_wizard: compile
# ---------------------------------------------------------------------------


def test_hole_wizard_compiles_one_call_in_metres():
    nodes, steps = prepared(
        wizard(
            "standard: ISO, fastener: SocketHeadCap, size: M6, end: blind, depth: 12, "
            "options: {cbore_diameter: 11, cbore_depth: 6.5, head_clearance: 0.5, csink_angle: 90, "
            "thread_class: 6H, reverse: true}"
        )
    )
    (call,) = steps["H"].calls
    assert call.target == "holes.create_hole_wizard"
    kw = call.kwargs
    assert kw["hole_type"] == "counterbore"
    assert kw["face_index"] == SelectorArg("on")
    assert kw["positions"] == [
        [pytest.approx(0.01), pytest.approx(0.01), pytest.approx(0.01)],
        [pytest.approx(0.07), pytest.approx(0.05), pytest.approx(0.01)],
    ]
    assert (kw["standard"], kw["fastener"], kw["size"], kw["end"]) == ("ISO", "SocketHeadCap", "M6", "blind")
    assert kw["depth"] == pytest.approx(0.012)
    assert kw["diameter"] is None and kw["fit"] is None and kw["slot_length"] is None
    assert kw["unit"] == "m"
    assert kw["options"]["cbore_diameter"] == pytest.approx(0.011)
    assert kw["options"]["cbore_depth"] == pytest.approx(0.0065)
    assert kw["options"]["head_clearance"] == pytest.approx(0.0005)
    assert kw["options"]["csink_angle"] == 90  # angles stay in degrees
    assert kw["options"]["thread_class"] == "6H" and kw["options"]["reverse"] is True
    assert "Base_Plate" in nodes["H"].deps
    assert set(nodes["H"].selectors) == {"on"}


def test_hole_wizard_defaults_and_units():
    _nodes, steps = prepared(wizard("size: M8, end: through_all", kind="hole"))
    kw = steps["H"].calls[0].kwargs
    assert kw["standard"] == "ISO" and kw["end"] == "through_all" and kw["depth"] is None
    assert kw["options"] is None
    _nodes, steps = prepared(
        wizard('size: "#10-24", depth: 0.5in, standard: AnsiInch, fastener: TappedHole', kind="tap")
    )
    kw = steps["H"].calls[0].kwargs
    assert kw["size"] == "#10-24" and kw["standard"] == "AnsiInch"
    assert kw["depth"] == pytest.approx(0.0127)


def test_hole_wizard_slot_and_fit_and_diameter():
    _nodes, steps = prepared(
        wizard(
            "size: M5, fit: loose, end: through_all, slot_length: 12, diameter: 5.5",
            kind="hole_slot",
            at="[[20, 20, 10]]",
        )
    )
    kw = steps["H"].calls[0].kwargs
    assert kw["fit"] == "loose"
    assert kw["slot_length"] == pytest.approx(0.012)
    assert kw["diameter"] == pytest.approx(0.0055)


def test_hole_wizard_legacy_needs_diameter_not_size():
    _nodes, steps = prepared(wizard("diameter: 6, depth: 8", kind="legacy", at="[[5, 5, 10]]"))
    kw = steps["H"].calls[0].kwargs
    assert kw["hole_type"] == "legacy" and kw["size"] is None and kw["diameter"] == pytest.approx(0.006)


def test_hole_wizard_parameters_and_expressions():
    ir, steps = dsl.prepare(
        "version: 1\ndocument: {mode: active}\nunits: mm\nparameters: {d: 8}\nfeatures:\n"
        + BASE
        + wizard("size: M8, depth: $d * 2, options: {cbore_diameter: $d + 5}", at="[[$d, $d, 10]]")
    )
    kw = {s.node_id: s for s in steps}["H"].calls[0].kwargs
    assert kw["depth"] == pytest.approx(0.016)
    assert kw["options"]["cbore_diameter"] == pytest.approx(0.013)
    assert kw["positions"][0][0] == pytest.approx(0.008)


# ---------------------------------------------------------------------------
# hole_wizard: validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("features", "needle"),
    [
        (wizard("size: M6, depth: 5", kind="drilled"), "type"),
        (wizard("size: M6, depth: 5", kind="counterbore_slot"), "slot_length"),
        (wizard("size: M6, depth: 5, slot_length: 10", kind="counterbore"), "slot_length"),
        (wizard("depth: 5"), "size"),
        (wizard("size: M6, depth: 5", kind="legacy"), "diameter"),
        (wizard("size: M6, end: sideways"), "end"),
        (wizard("size: M6, depth: 5, fit: snug", kind="hole"), "fit"),
        (wizard("size: M6, end: blind"), "depth"),
        (wizard("size: M6, end: offset_from_surface"), "depth"),
        (wizard("size: M6, depth: 5, standard: ACME"), "standard"),
        (wizard("size: M6, depth: 5, options: {warp_factor: 9}"), "option"),
        (wizard("size: M6, depth: 5, options: {cbore_depth: wide}"), "cbore_depth"),
        (wizard("size: M6, depth: 5, options: {reverse: 1}"), "reverse"),
        (wizard("size: M6, depth: 5", at="[]"), "at"),
        (wizard("size: M6, depth: 5", at="[[1, 2]]"), "3"),
        ("  - {id: H, op: hole_wizard, type: hole, size: M6, depth: 5, at: [[0, 0, 0]]}\n", "on"),
    ],
)
def test_hole_wizard_rejects_bad_input(features, needle):
    error = error_of(features)
    texts = [error.message, error.hint or "", error.path or ""]
    texts += [p["message"] + p.get("path", "") for p in error.details.get("problems", [])]
    assert needle in " ".join(texts)


def test_through_all_needs_no_depth():
    prepared(wizard("size: M6, end: through_all"))


# ---------------------------------------------------------------------------
# advanced_hole
# ---------------------------------------------------------------------------


def advanced(near: str, far: str = "", at: str = "[[40, 30, 10]]") -> str:
    far_part = f", far: {far}" if far else ""
    return f"  - {{id: A, op: advanced_hole, {ON}, at: {at}, near: {near}{far_part}}}\n"


def test_advanced_hole_compiles_near_and_far():
    nodes, steps = prepared(
        advanced(
            "[{type: counterbore, standard: ISO, fastener: SocketHeadCap, size: M6, depth: 6, custom: {cbore_diameter: 11}}, "
            "{type: straight, diameter: 6.6, end: through_all, fit: normal}]",
            "[{type: countersink, size: M6, angle: 90, custom: {csink_diameter: 12.5, gap: tight}}]",
        )
    )
    (call,) = steps["A"].calls
    assert call.target == "holes.create_advanced_hole"
    kw = call.kwargs
    assert kw["face_index"] == SelectorArg("on")
    assert kw["positions"] == [[pytest.approx(0.04), pytest.approx(0.03), pytest.approx(0.01)]]
    assert kw["unit"] == "m"
    first, second = kw["near"]
    assert first["type"] == "counterbore" and first["fastener"] == "SocketHeadCap"
    assert first["depth"] == pytest.approx(0.006)
    assert first["custom"] == {"cbore_diameter": pytest.approx(0.011)}
    assert second["diameter"] == pytest.approx(0.0066) and second["end"] == "through_all"
    (far,) = kw["far"]
    assert far["angle"] == 90  # degrees
    assert far["custom"] == {"csink_diameter": pytest.approx(0.0125), "gap": "tight"}
    assert set(nodes["A"].selectors) == {"on"}


def test_advanced_hole_without_far_passes_none():
    _nodes, steps = prepared(
        advanced("[{type: straight_tap, standard: ISO, fastener: TappedHole, size: M6, depth: 15}]")
    )
    assert steps["A"].calls[0].kwargs["far"] is None


@pytest.mark.parametrize(
    ("features", "needle"),
    [
        (advanced("[]"), "near"),
        (advanced("[{type: bore, size: M6}]"), "bore"),
        (advanced("[{type: straight}]"), "size"),
        (advanced("[{type: straight, size: M6, flavour: mint}]"), "flavour"),
        (advanced("[{type: straight, size: M6, end: sideways}]"), "end"),
        (advanced("[{type: straight, size: M6, fit: snug}]"), "fit"),
        (advanced("[{type: straight, size: M6, standard: ACME}]"), "standard"),
        (advanced("[{type: straight, size: M6, depth: deep}]"), "depth"),
        (advanced("[{type: straight, size: M6}]", far="[]"), "far"),
        (advanced("[{type: straight, size: M6}]", at="[]"), "at"),
        (advanced("[5]"), "dictionary"),
    ],
)
def test_advanced_hole_rejects_bad_input(features, needle):
    error = error_of(features)
    texts = [error.message, error.hint or "", error.path or ""]
    texts += [p["message"] + p.get("path", "") for p in error.details.get("problems", [])]
    assert needle in " ".join(texts)


def test_option_keys_match_the_documented_kinds():
    assert {"length", "angle", "bool", "str"} >= set(OPTION_KEYS.values())
    for key in (
        "cbore_diameter",
        "cbore_depth",
        "csink_diameter",
        "csink_angle",
        "head_clearance",
        "near_csink_diameter",
        "near_csink_angle",
        "far_csink_diameter",
        "far_csink_angle",
        "tap_drill_diameter",
        "thread_depth",
        "drill_angle",
        "thread_class",
        "reverse",
    ):
        assert key in OPTION_KEYS
    assert ELEMENT_KEYS["custom"] == "mapping"


# ---------------------------------------------------------------------------
# describe
# ---------------------------------------------------------------------------


def test_describe_lists_the_holes_group_and_both_ops():
    assert GROUPS["holes"] == ("hole_wizard", "advanced_hole")
    overview = describe()["ops"]["holes"]
    assert set(overview) == {"hole_wizard", "advanced_hole"}
    full = describe(["hole_wizard", "advanced_hole"])["ops"]
    fields = full["hole_wizard"]["fields"]
    assert fields["type"]["required"] and fields["on"]["required"] and fields["at"]["required"]
    assert fields["on"]["type"] == "face selector"
    assert fields["depth"]["unit"] == "plan units"
    assert fields["standard"]["default"] == "ISO"
    assert set(full["hole_wizard"]["types"]) == set(holes.HOLE_TYPES)
    assert set(full["advanced_hole"]["types"]) == set(holes.ADVANCED_ELEMENT_TYPES)
    assert full["advanced_hole"]["documents"] == ["part"]
    assert full["advanced_hole"]["fields"]["near"]["required"]


def test_examples_are_valid_plans():
    for name in ("hole_wizard", "advanced_hole"):
        _nodes, steps = prepared("  - " + EXAMPLES[name] + "\n")
        (step,) = [s for s in steps.values() if s.calls[0].target.startswith("holes.")]
        assert step.calls[0].target == f"holes.create_{name}"


def test_simple_hole_op_is_untouched():
    _nodes, steps = prepared(
        f"  - {{id: Plain, op: hole, {ON}, at: [10, 10, 10], diameter: 5, through_all: true}}\n"
    )
    assert steps["Plain"].calls[0].target == "features.create_hole"


# ---------------------------------------------------------------------------
# browse_hole_wizard
# ---------------------------------------------------------------------------


@pytest.fixture
def fallback_constants(monkeypatch):
    """No type library: standards and fasteners come from the built-in fallbacks."""
    monkeypatch.setattr(constants, "_table", {})
    monkeypatch.setattr(constants, "_by_enum", {})


def _toolbox(root):
    (root / "browser").mkdir(parents=True)
    database = root / "lang" / "english" / "swbrowser.sldedb"
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as db:
        db.execute(
            "create table Standards (Name text, TableNamePrefix text, DefaultUnits text, "
            "SWCONST_ENUM_VALUE integer, ScrewClearancesTable text)"
        )
        db.execute(
            "insert into Standards values ('ISO', 'ISO_', 'MILLIMETER', 8, 'ISO_DATA_HW_ScrewClearances')"
        )
        db.execute(
            "insert into Standards values ('Ansi Inch', 'AI_', 'INCH', 0, 'AI_DATA_HW_ScrewClearances')"
        )
        type_columns = "Name text, Title text, DataTable text, SWConst_Enum_Value integer, ValidHoleTypes integer, enabled integer"
        db.execute(f"create table ISO_TYPE_BS ({type_columns})")
        db.executemany(
            "insert into ISO_TYPE_BS values (?, ?, ?, ?, ?, 1)",
            [
                ("Cap (4762)", "Hex Socket Head ISO 4762", "+DATA_BS_SHCSCREW4762", 139, 1),
                ("CTSK (10642)", "Hex Socket CTSK Head ISO 10642", "+DATA_BS_SCHSCREW10642", 140, 2),
                ("Set screw", "Socket Set Screw", "+DATA_BS_SSCUPSKT4029", 0, 0),
            ],
        )
        db.execute(f"create table ISO_Type_Holes ({type_columns})")
        db.executemany(
            "insert into ISO_Type_Holes values (?, ?, ?, ?, ?, 1)",
            [
                ("Screw Clearances", "Screw Clearances", "+DATA_HW_ScrewClearances", 144, 4),
                ("Tapped hole", "Tapped hole", "+DATA_HW_TappedHole", 147, 8),
                ("Missing table", "Dowel Holes", "+DATA_HW_NoSuchTable", 710, 4),
            ],
        )
        db.execute(
            "create table ISO_DATA_BS_SHCSCREW4762 (SIZE text, PITCH text, DIAMETER text, HEAD_DIA text, "
            "CBORE_DIA text, CBORE_DEPTH text, head_clearance text, enabled integer, key integer)"
        )
        db.executemany(
            "insert into ISO_DATA_BS_SHCSCREW4762 values (?, ?, ?, ?, ?, ?, '0', ?, 1)",
            [
                ("M5", "0.8", "5", "8.5", "9.5", "5.4", 1),
                ("M6", "1", "6", "10", "11", "6.5", 1),
                ("M8", "1.25", "8", "13", "14", "8.6", 1),
                ("M99", "9", "99", "9", "9", "9", 0),
            ],
        )
        db.execute(
            "create table ISO_DATA_HW_ScrewClearances (SIZE text, CLOSE_FIT text, NORMAL_FIT text, LOOSE_FIT text, enabled integer)"
        )
        db.execute("insert into ISO_DATA_HW_ScrewClearances values ('M6', '6.4', '6.6', '7', 1)")
        db.execute(
            "create table ISO_DATA_HW_TappedHole (SIZE text, Pitch text, DIAMETER text, enabled integer)"
        )
        db.executemany(
            "insert into ISO_DATA_HW_TappedHole values (?, ?, ?, 1)",
            [("M3", "0.5", "3"), ("M8", "1.25", "8")],
        )
    return database


def test_browse_overview_without_a_standard(fallback_constants, tmp_path):
    database = _toolbox(tmp_path)
    data = hole_catalog.browse(None, data_dir=str(tmp_path))
    assert data["database"] == str(database)
    assert set(data["hole_types"]) == set(holes.HOLE_TYPES)
    assert data["standards"]["ISO"] == 8
    assert data["end_conditions"][0] == "blind" and data["fits"] == ["close", "normal", "loose"]
    assert "sizes" not in data and "fasteners" not in data


def test_browse_lists_fasteners_and_narrows_by_hole_type(fallback_constants, tmp_path):
    _toolbox(tmp_path)
    data = hole_catalog.browse(None, standard="iso", data_dir=str(tmp_path))
    assert data["standard"] == "ISO" and data["units"] == "mm"
    by_name = {f["name"]: f for f in data["fasteners"]}
    assert by_name["SocketHeadCap"]["hole_types"] == ["counterbore"]
    assert by_name["SocketCTSKFlatHead"]["hole_types"] == ["countersink"]
    assert by_name["ScrewClearances"]["value"] == 144
    only = hole_catalog.browse(None, hole_type="countersink", standard="ISO", data_dir=str(tmp_path))
    assert [f["name"] for f in only["fasteners"]] == ["SocketCTSKFlatHead"]


def test_browse_sizes_and_snippet(fallback_constants, tmp_path):
    _toolbox(tmp_path)
    data = hole_catalog.browse(
        None, hole_type="counterbore", standard="ISO", fastener_type="socket head cap", data_dir=str(tmp_path)
    )
    assert data["fastener"] == "SocketHeadCap" and data["fastener_value"] == 139
    assert data["sizes_table"] == "ISO_DATA_BS_SHCSCREW4762"
    assert [row["size"] for row in data["sizes"]] == ["M5", "M6", "M8"]  # the disabled M99 is skipped
    assert data["sizes"][1] == {
        "size": "M6",
        "diameter": 6,
        "pitch": 1,
        "cbore_dia": 11,
        "cbore_depth": 6.5,
        "head_clearance": 0,
        "head_dia": 10,
    }
    snippet = data["snippet"]
    assert "op: hole_wizard" in snippet and "type: counterbore" in snippet
    assert "fastener: SocketHeadCap" in snippet and "size: M8" in snippet
    # the snippet is a valid plan fragment
    prepared("  " + snippet.replace("on: {of: Base_Plate, select: front}", ON) + "\n")


def test_browse_snippets_fit_the_hole_type(fallback_constants, tmp_path):
    _toolbox(tmp_path)
    clearance = hole_catalog.browse(
        None, standard="ISO", fastener_type="ScrewClearances", data_dir=str(tmp_path)
    )
    assert "type: hole" in clearance["snippet"] and "fit: normal" in clearance["snippet"]
    assert clearance["sizes"] == [{"size": "M6", "close_fit": 6.4, "normal_fit": 6.6, "loose_fit": 7}]
    tap = hole_catalog.browse(None, standard="ISO", fastener_type="TappedHole", data_dir=str(tmp_path))
    assert "type: tap" in tap["snippet"] and "end: blind, depth: 20" in tap["snippet"]
    prepared("  " + tap["snippet"].replace("on: {of: Base_Plate, select: front}", ON) + "\n")


def test_browse_warns_when_the_fastener_does_not_fit_the_hole_type(fallback_constants, tmp_path):
    _toolbox(tmp_path)
    data = hole_catalog.browse(
        None, hole_type="tap", standard="ISO", fastener_type="SocketHeadCap", data_dir=str(tmp_path)
    )
    assert any("not offered for tap" in note for note in data["notes"])


def test_browse_notes_a_fastener_without_a_size_table(fallback_constants, tmp_path):
    _toolbox(tmp_path)
    data = hole_catalog.browse(None, standard="ISO", fastener_type="DowelHole", data_dir=str(tmp_path))
    assert data["sizes"] == []
    assert any("No size table" in note for note in data["notes"])


def test_browse_without_a_database(fallback_constants, monkeypatch):
    monkeypatch.setattr(
        hole_catalog.libraries,
        "toolbox_paths",
        lambda app=None, data_dir=None: {"data": None, "browser": None, "database": None},
    )
    overview = hole_catalog.browse(None)
    assert overview["database"] is None
    assert any("swbrowser.sldedb" in note for note in overview["notes"])
    data = hole_catalog.browse(None, standard="ISO", fastener_type="SocketHeadCap")
    assert data["sizes"] == []
    assert any("not found" in note for note in data["notes"])
    assert "fastener: SocketHeadCap" in data["snippet"] and "size: M8" in data["snippet"]
    assert data["standard"] == "ISO" and data["fasteners"]  # names still come from the constants


def test_browse_validates_names(fallback_constants, tmp_path):
    _toolbox(tmp_path)
    for kwargs, code in [
        ({"hole_type": "drilled"}, "INVALID_PARAMETER"),
        ({"standard": "ACME"}, "INVALID_PARAMETER"),
        ({"fastener_type": "Cap"}, "MISSING_PARAMETER"),
        ({"standard": "ISO", "fastener_type": "Nonsense"}, "INVALID_PARAMETER"),
    ]:
        with pytest.raises(ToolError) as error:
            hole_catalog.browse(None, data_dir=str(tmp_path), **kwargs)
        assert error.value.code == code


def test_browse_reports_an_unreadable_database(fallback_constants, tmp_path):
    database = _toolbox(tmp_path)
    database.write_bytes(b"this is not a database")
    data = hole_catalog.browse(None, standard="ISO", data_dir=str(tmp_path))
    assert any("could not be read" in note for note in data["notes"])


def test_the_tool_works_offline_and_inside_run_batch(fallback_constants, tmp_path, monkeypatch):
    from solidworks_mcp import server

    _toolbox(tmp_path)
    monkeypatch.setenv("SOLIDWORKS_TOOLBOX_DATA", str(tmp_path))
    out = json.loads(server.browse_hole_wizard(standard="ISO", fastener_type="SocketHeadCap"))
    assert out["ok"] and out["op"] == "browse_hole_wizard"
    assert [row["size"] for row in out["data"]["sizes"]] == ["M5", "M6", "M8"]
    assert "3 size(s)" in out["message"]
    bad = json.loads(server.browse_hole_wizard(hole_type="nope"))
    assert not bad["ok"] and bad["error"]["code"] == "INVALID_PARAMETER"
    batch = json.loads(
        server.run_batch([{"tool": "browse_hole_wizard", "args": {"standard": "ISO"}, "id": "iso"}])
    )
    assert batch["ok"] and batch["results"][0]["data"]["standard"] == "ISO"
