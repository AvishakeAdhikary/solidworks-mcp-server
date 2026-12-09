"""Drawing sheets and tables, run against the fakes (the real ops, compat and selection)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fakes import (
    FakeAssembly,
    FakeDrawingDoc,
    FakeEdge,
    FakeFace,
    FakePart,
    FakeTable,
    FakeVertexBody,
    box_body,
)

from solidworks_mcp.com.connection import SolidWorksError
from solidworks_mcp.ops import sheets, tables
from solidworks_mcp.util import units
from solidworks_mcp.util.result import ToolError

MM = units.UnitConverter("mm")

#: user file-location preference ids (``libraries.PREFERENCES`` fallbacks)
SHEET_FORMATS, BOM, HOLE, REVISION, CUT_LIST, BEND, PUNCH, GENERAL = 7, 22, 33, 35, 34, 79, 80, 108
DEFAULT_DRAWING_TEMPLATE, DOCUMENT_TEMPLATES = 10, 6


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _touch(folder, *names):
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_text("x")


@pytest.fixture
def library(tmp_path):
    """File-location folders with a few sheet formats and table templates."""
    formats = tmp_path / "sheetformat"
    _touch(
        formats, "a3 - iso.slddrt", "a3 - landscape.slddrt", "a4 - landscape.slddrt", "custom frame.slddrt"
    )
    lang = tmp_path / "lang"
    _touch(
        lang,
        "bom-standard.sldbomtbt",
        "bom-material.sldbomtbt",
        "standard hole table--letters.sldholtbt",
        "standard hole table--numbers.sldholtbt",
        "standard revision block.sldrevtbt",
        "cut list.sldwldtbt",
        "weldtable-standard.sldwldtbt",
        "bendtable-standard.sldbndtbt",
        "punchtable-standard.sldpuntbt",
    )
    templates = tmp_path / "templates"
    _touch(templates, "Drawing.drwdot", "Other.drwdot")
    return SimpleNamespace(
        formats=formats,
        lang=lang,
        templates=templates,
        prefs={
            SHEET_FORMATS: str(formats),
            BOM: str(lang),
            HOLE: str(lang),
            REVISION: str(lang),
            CUT_LIST: str(lang),
            BEND: str(lang),
            PUNCH: str(lang),
            GENERAL: str(lang),
            DOCUMENT_TEMPLATES: str(templates),
            DEFAULT_DRAWING_TEMPLATE: str(templates / "Drawing.drwdot"),
            78: str(lang),  # weld table templates
        },
    )


def _setup(sw, library=None):
    doc = FakeDrawingDoc()
    session = sw(doc)
    if library is not None:
        session.app.handle("GetUserPreferenceStringValue", lambda pref: library.prefs.get(pref, ""))
    return doc, session


def _sheet(session, **kwargs):
    return session.com.call(sheets.setup_sheet, session, converter=MM, **kwargs)


def _table(session, table_type, **kwargs):
    return session.com.call(tables.insert_table, session, table_type, converter=MM, **kwargs)


def _error(session, func, *args, **kwargs) -> ToolError:
    with pytest.raises(ToolError) as info:
        session.com.call(func, session, *args, converter=MM, **kwargs)
    return info.value


# ---------------------------------------------------------------------------
# setup_sheet
# ---------------------------------------------------------------------------


def test_default_sheet_is_a3_first_angle_with_the_iso_format(sw, library):
    doc, session = _setup(sw, library)
    result = _sheet(session)
    assert result["size"] == "A3"
    assert result["projection"] == "first"
    assert result["format"] == "a3 - iso"
    assert (result["width"], result["height"]) == (420.0, 297.0)
    assert result["api"] == "SetupSheet6"
    assert result["sheet"] == "Sheet1"
    assert doc.current.template_name.endswith("a3 - iso.slddrt")
    assert doc.current.first_angle is True
    assert doc.current.paper == 8
    assert doc.current.template == 12


def test_standard_format_falls_back_to_the_paper_size_template(sw):
    doc, session = _setup(sw)  # no sheet-format folder known
    result = _sheet(session, size="A4")
    assert doc.current.template == 6
    assert doc.current.paper == 6
    assert result["size"] == "A4"
    assert result["format"] == "<standard 6>"


def test_format_none_names_a_format_or_a_path(sw, library):
    doc, session = _setup(sw, library)
    assert _sheet(session, format="none")["format"] == "none"
    assert doc.current.template == 13
    assert _sheet(session, format="custom frame")["format"] == "custom frame"
    assert doc.current.template_name.endswith("custom frame.slddrt")
    path = str(library.formats / "a4 - landscape.slddrt")
    assert _sheet(session, size="A4", format=path)["format"] == "a4 - landscape"


def test_custom_size_takes_width_and_height_in_the_unit(sw):
    doc, session = _setup(sw)
    result = _sheet(session, size="custom", width=500, height=300, unit="mm", format="none")
    assert (doc.current.width, doc.current.height) == (0.5, 0.3)
    assert (result["width"], result["height"]) == (500.0, 300.0)
    assert result["size"] == "custom"
    metres = _sheet(session, size="custom", width=0.6, height=0.4, unit="m", format="none")
    assert (metres["width"], metres["height"]) == (0.6, 0.4)
    assert _error(session, sheets.setup_sheet, size="custom").code == "MISSING_PARAMETER"


def test_scale_projection_name_and_show_format(sw, library):
    doc, session = _setup(sw, library)
    result = _sheet(session, scale=[1, 2], projection="third", name="Main", show_format=False)
    assert result["scale"] == [1.0, 2.0]
    assert result["projection"] == "third"
    assert result["sheet"] == "Main"
    assert doc.current.first_angle is False
    assert doc.current.SheetFormatVisible is False
    kept = _sheet(session)  # no scale: the sheet's own stays
    assert kept["scale"] == [1.0, 2.0]
    assert kept["sheet"] == "Main"


def test_new_sheet_is_added_and_named(sw, library):
    doc, session = _setup(sw, library)
    second = _sheet(session, new=True, size="A4")
    assert second["api"] == "NewSheet4"
    assert second["sheet"] == "Sheet2"
    assert second["scale"] == [1.0, 1.0]
    assert doc.GetSheetCount() == 2
    third = _sheet(session, new=True, name="Details")
    assert third["sheet"] == "Details"
    assert doc.current.name == "Details"
    assert _error(session, sheets.setup_sheet, new=True, name="Details").code == "SHEET_SETUP_FAILED"


def test_older_signatures_are_the_fallbacks(sw, library):
    doc, session = _setup(sw, library)
    doc.fail("SetupSheet6", missing=True)
    doc.fail("NewSheet4", missing=True)
    assert _sheet(session)["api"] == "SetupSheet5"
    assert _sheet(session, new=True)["api"] == "NewSheet3"
    doc.fail("SetupSheet5", missing=True)
    assert _sheet(session)["api"] == "SetupSheet4"


def test_sheet_errors(sw, library):
    doc, session = _setup(sw, library)
    assert _error(session, sheets.setup_sheet, size="A9").code == "INVALID_PARAMETER"
    assert _error(session, sheets.setup_sheet, projection="second").code == "INVALID_PARAMETER"
    assert _error(session, sheets.setup_sheet, scale=[1]).code == "INVALID_PARAMETER"
    assert _error(session, sheets.setup_sheet, scale=[0, 1]).code == "INVALID_PARAMETER"
    error = _error(session, sheets.setup_sheet, format="nope")
    assert error.code == "FORMAT_NOT_FOUND"
    assert "list_drawing_resources" in error.hint
    doc.fail("SetupSheet6", returns=False)
    doc.fail("SetupSheet5", missing=True)
    doc.fail("SetupSheet4", missing=True)
    doc.fail("SetupSheet3", missing=True)
    error = _error(session, sheets.setup_sheet)
    assert error.code == "SHEET_SETUP_FAILED"
    assert "SetupSheet6" in error.details["attempts"]


def test_sheet_and_table_ops_need_a_drawing(sw):
    session = sw(FakePart())
    with pytest.raises(SolidWorksError) as info:
        session.com.call(sheets.setup_sheet, session)
    assert info.value.code == "WRONG_DOCUMENT_TYPE"
    with pytest.raises(SolidWorksError) as info:
        session.com.call(tables.insert_table, session, "general", rows=1, columns=1)
    assert info.value.code == "WRONG_DOCUMENT_TYPE"


# ---------------------------------------------------------------------------
# list_resources
# ---------------------------------------------------------------------------


def test_paper_sizes_need_no_solidworks():
    result = sheets.list_resources(SimpleNamespace(app=None), "paper_sizes")
    by_name = {entry["name"]: entry for entry in result["paper_sizes"]}
    assert set(by_name) == set(sheets.PAPER_SIZES)
    assert by_name["A3"]["value"] == 8
    assert by_name["A3"]["width_mm"] == 420.0
    assert by_name["custom"]["width_mm"] is None
    assert "note" not in result


def test_resources_without_solidworks_are_empty_with_a_note():
    result = sheets.list_resources(SimpleNamespace(app=None))
    assert set(result) == {*sheets.RESOURCE_KINDS, "note"}
    assert result["sheet_formats"] == []
    assert result["drawing_templates"] == []
    assert result["table_templates"] == {}
    assert "not connected" in result["note"]
    assert sheets.list_resources(SimpleNamespace())["sheet_formats"] == []


def test_resources_list_the_configured_folders(sw, library):
    _doc, session = _setup(sw, library)
    result = session.com.call(sheets.list_resources, session)
    assert [e["name"] for e in result["sheet_formats"]][:2] == ["a3 - iso", "a3 - landscape"]
    assert all(set(e) == {"name", "path"} for e in result["sheet_formats"])
    names = [e["name"] for e in result["drawing_templates"]]
    assert names[0] == "Drawing"
    assert "Other" in names
    templates = result["table_templates"]
    assert [e["name"] for e in templates["bom"]] == ["bom-material", "bom-standard"]
    assert [e["name"] for e in templates["weld"]] == ["weldtable-standard"]
    assert [e["name"] for e in templates["weldment_cut_list"]] == ["cut list"]
    assert templates["general"] == []
    assert "note" not in result
    only = session.com.call(sheets.list_resources, session, "sheet_formats")
    assert set(only) == {"sheet_formats"}
    with pytest.raises(ToolError) as info:
        session.com.call(sheets.list_resources, session, "nonsense")
    assert info.value.code == "INVALID_PARAMETER"


# ---------------------------------------------------------------------------
# tables: general
# ---------------------------------------------------------------------------


def test_general_table_is_filled_and_titled(sw, library):
    doc, session = _setup(sw, library)
    data = [["ITEM", "NOTE"], ["1", "Deburr"], ["2", None]]
    result = _table(session, "general", data=data, title="Notes", at=[20, 280], unit="mm")
    table = doc.tables[0]
    assert result == {
        "table": table.name,
        "table_type": "general",
        "rows": 3,
        "columns": 2,
        "route": "InsertTableAnnotation2",
        "view": None,
    }
    assert table.texts == {
        (0, 0): "ITEM",
        (0, 1): "NOTE",
        (1, 0): "1",
        (1, 1): "Deburr",
        (2, 0): "2",
        (2, 1): "",
    }
    assert table.Title == "Notes"
    assert table.TitleVisible is True
    assert table.call == ("InsertTableAnnotation2", False, 0.02, 0.28, 1, "")  # top left at the point


def test_general_table_sizes_and_errors(sw):
    doc, session = _setup(sw)
    result = _table(session, "general", rows=4, columns=3)
    assert (result["rows"], result["columns"]) == (4, 3)
    assert doc.tables[0].call[1] is True  # no `at`: the sheet format's anchor first
    assert doc.tables[0].TitleVisible is False
    assert _error(session, tables.insert_table, "general").code == "MISSING_PARAMETER"
    error = _error(session, tables.insert_table, "general", rows=1, columns=1, data=[["a", "b"]])
    assert error.code == "INVALID_PARAMETER"


def test_anchor_corner_and_default_position(sw):
    doc, session = _setup(sw)
    _table(session, "general", rows=2, columns=2, at=[400, 20], anchor="bottom_right", unit="mm")
    assert doc.tables[0].call[1:5] == (False, 0.4, 0.02, 4)
    assert _error(session, tables.insert_table, "general", rows=1, columns=1, anchor="middle").code == (
        "INVALID_PARAMETER"
    )


# ---------------------------------------------------------------------------
# tables: BOM, revision
# ---------------------------------------------------------------------------


def _part_doc():
    return FakePart(bodies=[box_body(0.0, 0.0, 0.0, 0.08, 0.06, 0.008)])


def test_bom_kinds_follow_the_model_type(sw, library):
    doc, session = _setup(sw, library)
    part_view = doc.add_view(_part_doc())
    result = _table(session, "bom")
    assert result["route"] == "InsertBomTable4"
    assert result["view"] == part_view.Name
    assert doc.tables[0].call[5] == 1  # a part view: parts only
    assert doc.tables[0].call[6] == "Default"  # the view's configuration
    assert doc.tables[0].call[7] == ""  # no template named: the SolidWorks default
    error = _error(session, tables.insert_table, "bom", bom_kind="top_level")
    assert error.code == "TABLE_FAILED"
    assert "parts_only" in error.hint
    assert _error(session, tables.insert_table, "bom", bom_kind="flat").code == "INVALID_PARAMETER"

    assembly = FakeAssembly()
    doc.add_view(assembly, name="Assembly View")
    _table(session, "bom", view="Assembly View")
    assert doc.tables[-1].call[5] == 2  # an assembly view: top level
    _table(
        session,
        "bom",
        view="Assembly View",
        bom_kind="indented",
        configuration="Long",
        template="bom-material",
    )
    assert doc.tables[-1].call[5] == 3
    assert doc.tables[-1].call[6] == "Long"
    assert doc.tables[-1].call[7].endswith("bom-material.sldbomtbt")


def test_bom_older_signature_and_missing_template(sw, library):
    doc, session = _setup(sw, library)
    doc.add_view(FakeAssembly())
    doc.views[1].fail("InsertBomTable4", missing=True)
    assert _table(session, "bom")["route"] == "InsertBomTable3"
    assert _error(session, tables.insert_table, "bom", template="missing").code == "TEMPLATE_NOT_FOUND"


def test_view_errors(sw):
    doc, session = _setup(sw)
    assert _error(session, tables.insert_table, "bom").code == "NO_VIEW"
    doc.add_view(FakeAssembly(), name="Drawing View1")
    error = _error(session, tables.insert_table, "bom", view="Nope")
    assert error.code == "VIEW_NOT_FOUND"
    assert "Drawing View1" in error.hint
    assert _error(session, tables.insert_table, "pie").code == "INVALID_PARAMETER"


def test_revision_table_goes_on_the_sheet(sw, library):
    doc, session = _setup(sw, library)
    result = _table(session, "revision", at=[410, 287], anchor="top_right", unit="mm")
    assert result["route"] == "InsertRevisionTable2"
    assert result["view"] is None
    assert (result["rows"], result["columns"]) == (2, 5)
    call = doc.tables[0].call
    assert call[1:5] == pytest.approx((False, 0.41, 0.287, 2))
    assert call[5].endswith("standard revision block.sldrevtbt")  # the standard template file


# ---------------------------------------------------------------------------
# tables: hole
# ---------------------------------------------------------------------------


def _plate_with_holes():
    """An 80 x 60 x 8 mm plate; faces 6 and 7 are two cylindrical hole faces, edges 12, 13 their rims."""
    plate = box_body(0.0, 0.0, 0.0, 0.08, 0.06, 0.008)
    faces, edges = list(plate.faces), list(plate.edges)
    for centre, radius in (((0.02, 0.015, 0.008), 0.004), ((0.06, 0.045, 0.008), 0.005)):
        rim = FakeEdge(circle=(centre, (0.0, 0.0, 1.0), radius))
        wall = FakeFace(
            kind="cylinder", axis=(0.0, 0.0, 1.0), radius=radius, point=(centre[0], centre[1], 0.004)
        )
        wall.edges = [rim]
        faces.append(wall)
        edges.append(rim)
    body = FakeVertexBody(faces, edges)
    return FakePart(bodies=[body])


def _hole_doc(sw, library):
    doc, session = _setup(sw, library)
    view = doc.add_view(_plate_with_holes(), scale=2.0)  # origin at (0.02, 0.09), scale 2
    return doc, session, view


def _picks(table):
    return [(item.kind, round(item.x, 6), round(item.y, 6), mark) for item, mark in table.picks]


def test_hole_table_picks_datum_with_mark_1_and_hole_faces_with_mark_2(sw, library):
    doc, session, _view = _hole_doc(sw, library)
    result = _table(session, "hole", datum={"vertex": 0}, faces=[6, 7], at=[300, 200], unit="mm")
    assert result["route"] == "InsertHoleTable2"
    assert result["table_type"] == "hole"
    assert (result["rows"], result["columns"]) == (3, 4)  # header + two holes
    table = doc.tables[0]
    assert table.call[1:5] == (False, 0.3, 0.2, 1)
    assert table.call[5] == "A"  # tags from A (letters template)
    assert table.call[6].endswith("standard hole table--letters.sldholtbt")
    picks = _picks(table)
    # vertex 0 is the model corner (0, 0, 0): scale 2 * 0 + (0.02, 0.09)
    assert picks[0] == ("VERTEX", 0.02, 0.09, 1)
    # each hole face is picked on its rim circle: centre (20, 15) mm plus 4 mm along +Y, scale 2
    assert picks[1][0] == "EDGE"
    assert picks[1][1:3] == pytest.approx((0.02 + 2 * 0.02, 0.09 + 2 * (0.015 + 0.004)), abs=1e-6)
    assert [p[3] for p in picks] == [1, 2, 2]
    assert [p[0] for p in picks] == ["VERTEX", "EDGE", "EDGE"]


def test_hole_table_defaults_datum_and_face(sw, library):
    doc, session, _view = _hole_doc(sw, library)
    result = _table(session, "hole", at=[300, 200], unit="mm", template="standard hole table--numbers")
    assert result["rows"] == 2  # the face facing the viewer: one planar pick
    picks = _picks(doc.tables[0])
    assert picks[0][0] == "VERTEX"
    assert picks[0][3] == 1
    assert picks[1][0] == "FACE"
    assert picks[1][3] == 2
    assert doc.tables[0].call[5] == "1"  # a numbers template starts at 1
    # the +Z face (index 1) is nearest to the viewer; its centre lands on the view centre
    assert (picks[1][1], picks[1][2]) == (round(0.02 + 2 * 0.04, 6), round(0.09 + 2 * 0.03, 6))


def test_hole_table_datum_edges(sw, library):
    doc, session, _view = _hole_doc(sw, library)
    _table(session, "hole", datum={"edges": [6, 7]}, faces=[4], at=[300, 200], unit="mm")
    picks = _picks(doc.tables[0])
    assert [(p[0], p[3]) for p in picks] == [("EDGE", 1), ("EDGE", 1), ("FACE", 2)]


def test_hole_table_errors(sw, library):
    doc, session, view = _hole_doc(sw, library)
    assert _error(session, tables.insert_table, "hole", datum={"vertex": 99}).code == "INVALID_PARAMETER"
    assert _error(session, tables.insert_table, "hole", datum={"vertex": 0, "edges": [1, 2]}).code == (
        "INVALID_PARAMETER"
    )
    assert _error(session, tables.insert_table, "hole", datum={"edges": [1]}).code == "INVALID_PARAMETER"
    assert _error(session, tables.insert_table, "hole", faces=[99]).code in {
        "INVALID_PARAMETER",
        "FACE_NOT_FOUND",
    }
    # a pick that lands on nothing (a table over the view, say) fails clearly
    doc.unpickable.add(("VERTEX", 0.02, 0.09))
    error = _error(session, tables.insert_table, "hole", datum={"vertex": 0}, faces=[6])
    assert error.code == "TABLE_FAILED"
    assert "vertex 0" in error.message
    doc.unpickable.clear()
    view.null.add("hole")
    error = _error(session, tables.insert_table, "hole", datum={"vertex": 0}, faces=[6])
    assert error.code == "TABLE_FAILED"
    assert "InsertHoleTable2" in error.message


# ---------------------------------------------------------------------------
# tables: cut list, weld, bend, punch
# ---------------------------------------------------------------------------


def test_cut_list_tries_the_empty_configuration_first(sw, library):
    doc, session = _setup(sw, library)
    doc.add_view(_part_doc())
    result = _table(session, "weldment_cut_list")
    assert result["route"] == "InsertWeldmentTable"
    assert doc.tables[0].call[5] == ""  # "Default" returned null on 2023
    assert doc.tables[0].call[6].endswith("cut list.sldwldtbt")
    error = _error(session, tables.insert_table, "weldment_cut_list", configuration="Default")
    assert error.code == "TABLE_FAILED"
    assert "weldment" in error.hint


def test_weld_table_without_welds_is_removed(sw, library):
    doc, session = _setup(sw, library)
    view = doc.add_view(_part_doc())
    error = _error(session, tables.insert_table, "weld")
    assert error.code == "TABLE_FAILED"
    assert "no rows" in error.message
    assert doc.tables == []  # the header-only table was deleted
    view.rows["weld"] = 3
    result = _table(session, "weld")
    assert result["rows"] == 3
    assert result["route"] == "InsertWeldTable"
    assert doc.tables[0].call[5] == ""
    assert doc.tables[0].call[6].endswith("weldtable-standard.sldwldtbt")
    view.null.add("weld")
    assert _error(session, tables.insert_table, "weld").code == "TABLE_FAILED"


def test_bend_and_punch_tables(sw, library):
    doc, session = _setup(sw, library)
    view = doc.add_view(_part_doc(), name="Flat pattern")
    bend = _table(session, "bend", view="Flat pattern")
    assert bend["route"] == "InsertBendTable"
    assert bend["rows"] == 4
    assert doc.tables[0].call[6].endswith("bendtable-standard.sldbndtbt")  # "" returns null on 2023
    assert doc.tables[0].call[5] == "A"
    punch = _table(session, "punch")
    assert punch["route"] == "InsertPunchTable"
    assert punch["rows"] == 3
    view.null.add("punch")
    error = _error(session, tables.insert_table, "punch")
    assert error.code == "TABLE_FAILED"
    assert "punch" in error.hint


def test_bend_table_without_template_files_fails_clearly(sw):
    doc, session = _setup(sw)  # no template folders
    doc.add_view(_part_doc())
    assert _error(session, tables.insert_table, "bend").code == "TABLE_FAILED"


# ---------------------------------------------------------------------------
# tables: general tolerance
# ---------------------------------------------------------------------------


def test_general_tolerance_is_an_iso_2768_general_table(sw):
    doc, session = _setup(sw)
    result = _table(session, "general_tolerance", at=[10, 100], unit="mm")
    assert result["route"] == "general_table"
    assert result["table_type"] == "general_tolerance"
    assert (result["rows"], result["columns"]) == (9, 2)
    table = doc.tables[0]
    assert table.Title == "GENERAL TOLERANCES ISO 2768-m (medium)"
    assert table.texts[(1, 0)] == "0.5 up to 3"
    assert table.texts[(1, 1)] == "±0.1"
    assert table.texts[(8, 1)] == "±2"
    fine = _table(session, "general_tolerance", tolerance_class="F", title="TOLERANCES")
    assert doc.tables[1].texts[(8, 1)] == "-"
    assert doc.tables[1].Title == "TOLERANCES"
    assert fine["rows"] == 9
    error = _error(session, tables.insert_table, "general_tolerance", tolerance_class="x")
    assert error.code == "INVALID_PARAMETER"
    assert "f, m, c, v" in error.hint


def test_general_tolerance_template_uses_the_native_api(sw, tmp_path):
    doc, session = _setup(sw)
    template = tmp_path / "tolerances.xlsx"
    template.write_text("x")
    calls = []

    def native(path, x, y):
        calls.append((path, x, y))
        return FakeTable(doc, "general_tolerance", 5, 3)

    doc.Extension.handle("InsertGeneralToleranceTableAnnotation", native)
    result = _table(session, "general_tolerance", template=str(template), at=[10, 100], unit="mm")
    assert result["route"] == "InsertGeneralToleranceTableAnnotation"
    assert calls
    assert calls[0][0] == str(template)
    assert (result["rows"], result["columns"]) == (5, 3)
    # native returns null (no Excel): the general table is the fallback
    doc.Extension.handle("InsertGeneralToleranceTableAnnotation", lambda *a: None)
    assert _table(session, "general_tolerance", template=str(template))["route"] == "general_table"
    assert _error(session, tables.insert_table, "general_tolerance", template="nope.xlsx").code == (
        "TEMPLATE_NOT_FOUND"
    )


def test_unit_conversion_of_at(sw):
    doc, session = _setup(sw)
    session.com.call(tables.insert_table, session, "general", rows=1, columns=1, at=[0.2, 0.1], unit="m")
    assert doc.tables[0].call[2:4] == (0.2, 0.1)
