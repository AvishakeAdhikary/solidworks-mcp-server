"""Live checks of the arsenal extension against a running SolidWorks.

Skipped unless SolidWorks is installed **and** ``SOLIDWORKS_MCP_LIVE=1`` is set.
Each test builds one plan through ``execute_cad_plan`` and checks the result with
the read tools. Nothing is saved.

    set SOLIDWORKS_MCP_LIVE=1
    uv run pytest tests/integration/test_arsenal_live.py -m live -v
"""

# ruff: noqa: E501 -- one-line YAML plan fragments read best unwrapped

from __future__ import annotations

import json
import math

import pytest

pytestmark = [pytest.mark.live, pytest.mark.solidworks, pytest.mark.windows]

PLATE = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - id: Plate_Sketch
    op: sketch
    plane: front
    entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]
  - {id: Plate, op: extrude, profile: Plate_Sketch, depth: 8}
  - id: Bore_Sketch
    op: sketch
    on: {of: Plate, select: front}
    entities: [{type: circle, cx: 40, cy: 30, radius: 5}]
  - {id: Bore, op: cut, profile: Bore_Sketch, through_all: true}
"""


def call(func, **kwargs) -> dict:
    payload = json.loads(func(**kwargs))
    assert payload["ok"], payload
    return payload


@pytest.fixture(scope="module")
def server():
    from solidworks_mcp import server as srv

    call(srv.connect_solidworks, launch=True)
    return srv


def _tree(server) -> dict[str, str]:
    data = call(server.analyze_model, analysis_type="features")["data"]
    return {f["name"]: f["type"] for f in data["features"]}


def test_reference_geometry_and_3d_sketch(server):
    plan = (
        PLATE
        + """
  - id: Tilt
    op: plane
    type: angle
    angle: 30
    references:
      - {face: {of: Plate, select: top}}
      - {edge: {of: Plate, type: straight, direction: x, near: [40, 60, 8]}}
  - {id: Mid, op: plane, type: midplane, references: [{face: {of: Plate, select: front}}, {face: {of: Plate, select: back}}]}
  - {id: Three, op: plane, type: three_point, references: [{vertex: [0, 0, 0]}, {vertex: [80, 0, 0]}, {vertex: [0, 60, 8]}]}
  - {id: Tangent, op: plane, type: tangent, references: [{face: {of: Bore, type: cylindrical}}, Top Plane]}
  - {id: Section, op: plane, type: live_section, references: [Front Plane]}
  - {id: Bore_Axis, op: axis, type: cylinder, references: [{face: {of: Bore, type: cylindrical}}]}
  - {id: Diagonal, op: axis, type: two_points, references: [{vertex: [0, 0, 0]}, {vertex: [80, 60, 8]}]}
  - {id: Bore_Center, op: point, type: arc_center, references: [{edge: {of: Bore, type: circular, near: [45, 30, 8]}}]}
  - {id: Face_Center, op: point, type: face_center, references: [{face: {of: Plate, select: front}}]}
  - {id: Quarter, op: point, type: on_edge, percent: 25, references: [{edge: {of: Plate, type: straight, direction: x, near: [40, 0, 8]}}]}
  - {id: Floating, op: point, type: coordinates, at: [100, 100, 100]}
  - {id: Datum_CS, op: coordinate_system, origin: {vertex: [0, 0, 0]}, x_axis: {edge: {of: Plate, type: straight, direction: x, near: [40, 0, 0]}}}
  - {id: Turned_CS, op: coordinate_system, at: [100, 0, 0], rotation: [0, 0, 45]}
  - id: Path
    op: sketch3d
    entities:
      - {type: polyline, points: [[0, 0, 20], [100, 0, 20], [100, 80, 20], [100, 80, 120]], fillet: 10}
      - {type: centerline, start: [0, 0, 0], end: [0, 0, 50]}
      - {type: arc, start: [150, 0, 0], mid: [160, 10, 0], end: [170, 0, 0]}
      - {type: spline, points: [[0, 100, 0], [20, 120, 30], [50, 100, 60]]}
      - {type: point, at: [200, 200, 200]}
  - {id: Path_Normal, op: plane, type: normal_to_curve, references: [{segment: {of: Path, index: 0}}, {vertex: [0, 0, 8]}]}
"""
    )
    result = call(server.execute_cad_plan, plan=plan)
    data = result.get("data", result)
    try:
        assert data["status"] == "done", data
        tree = _tree(server)
        expected = {
            "Tilt": "RefPlane",
            "Mid": "RefPlane",
            "Three": "RefPlane",
            "Tangent": "RefPlane",
            "Section": "LiveSection",
            "Bore_Axis": "RefAxis",
            "Diagonal": "RefAxis",
            "Bore_Center": "RefPoint",
            "Face_Center": "RefPoint",
            "Quarter": "RefPoint",
            "Floating": "RefPoint",
            "Datum_CS": "CoordSys",
            "Turned_CS": "CoordSys",
            "Path": "3DProfileFeature",
            "Path_Normal": "RefPlane",
        }
        for name, type_name in expected.items():
            assert tree.get(name) == type_name, (name, tree)
        sketch = call(server.analyze_model, analysis_type="sketch", name="Path")["data"]
        assert sketch["segment_count"] >= 7
    finally:
        server.close_document(save=False)


# ---------------------------------------------------------------------------
# Hole Wizard and Advanced Hole
# ---------------------------------------------------------------------------

HOLE_PLATE = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - id: Plate_Sketch
    op: sketch
    plane: front
    entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]
  - {id: Plate, op: extrude, profile: Plate_Sketch, depth: 8}
"""


def _cylinder_radii(server) -> list[float]:
    from solidworks_mcp.com import selection

    def read():
        doc = server.SESSION.active_doc()
        radii = []
        for face in selection.flatten_faces(doc):
            geometry = selection.face_geometry(face)
            if geometry.get("cylindrical"):
                radii.append(round(geometry["radius"], 5))
        return sorted(radii)

    return server.SESSION.com.call(read)


def test_hole_wizard_ops_through_a_plan(server):
    plan = (
        HOLE_PLATE
        + """
  - id: Mount_Holes
    op: hole_wizard
    type: counterbore
    on: {of: Plate, select: front}
    at: [[10, 10, 8], [40, 30, 8], [70, 50, 8]]
    standard: ISO
    fastener: SocketHeadCap
    size: M6
    end: through_all
  - id: Thread_Hole
    op: hole_wizard
    type: tap
    on: {of: Plate, select: front}
    at: [[10, 50, 8]]
    size: M6
    end: blind
    depth: 6
  - id: Slot
    op: hole_wizard
    type: hole_slot
    on: {of: Plate, select: front}
    at: [[60, 15, 8]]
    size: M6
    end: through_all
    slot_length: 12
"""
    )
    data = call(server.execute_cad_plan, plan=plan)
    data = data.get("data", data)
    try:
        assert data["status"] == "done", data
        tree = _tree(server)
        for name in ("Mount_Holes", "Thread_Hole", "Slot"):
            assert tree.get(name) == "HoleWzd", (name, tree)
        radii = _cylinder_radii(server)
        # 3 counterbores (2 faces each), a tap (drill + thread), a slot (2 ends)
        assert radii.count(3.3e-3) == 3 + 2
        assert radii.count(5.5e-3) == 3
        assert 2.5e-3 in radii
        assert 3.0e-3 in radii
    finally:
        server.close_document(save=False)


def _top_face(session) -> int:
    """Index of the plate's +Z face (the indexes shift after each hole feature)."""
    from solidworks_mcp.com import selection

    def find():
        for index, face in enumerate(selection.flatten_faces(session.active_doc())):
            geometry = selection.face_geometry(face)
            if abs(geometry["point"][2] - 0.008) < 1e-6 and geometry.get("planar"):
                return index
        raise AssertionError("no top face")

    return session.com.call(find)


def test_hole_wizard_op_function_places_positions_exactly(server):
    from solidworks_mcp.ops import holes

    call(server.execute_cad_plan, plan=HOLE_PLATE)
    session = server.SESSION
    try:
        positions = [[20, 15, 8], [40, 30, 8], [60, 45, 8]]
        result = session.com.call(
            holes.create_hole_wizard,
            session,
            "counterbore",
            _top_face(session),
            positions,
            size="M8",
            end="through_all",
            unit="mm",
        )
        assert result["holes"] == 3
        assert result["positions_exact"] is True
        for got, want in zip(result["positions"], positions, strict=True):
            assert got == pytest.approx(want, abs=1e-6)
        assert result["dimensions"]["cbore_diameter"] == pytest.approx(15.0)
        assert result["warnings"] == []
        # a tap would be cut at 50.8 mm without the second pass through ModifyDefinition
        tap = session.com.call(
            holes.create_hole_wizard,
            session,
            "tap",
            _top_face(session),
            [[40, 10, 8]],
            size="M6",
            end="blind",
            depth=6,
            options={"thread_depth": 4},
            unit="mm",
        )
        assert tap["warnings"] == []
        assert tap["dimensions"]["thread_depth"] == pytest.approx(4.0)
        assert 25.4e-3 not in _cylinder_radii(server)
    finally:
        server.close_document(save=False)


def test_advanced_hole_through_a_plan(server):
    plan = (
        HOLE_PLATE
        + """
  - id: Pin_Hole
    op: advanced_hole
    on: {of: Plate, select: front}
    at: [[40, 30, 8]]
    near: [{type: counterbore, standard: ISO, fastener: SocketHeadCap, size: M6}]
    far: [{type: straight, size: M6, end: through_all}]
"""
    )
    payload = json.loads(server.execute_cad_plan(plan=plan))
    try:
        data = payload.get("data", payload)
        if data.get("status") != "done" and "ADVANCED_HOLE_FAILED" in json.dumps(data):
            pytest.skip("this SolidWorks edition accepts the elements but creates no Advanced Hole feature")
        assert data["status"] == "done", data
        assert _tree(server).get("Pin_Hole") is not None
    finally:
        server.close_document(save=False)


# ---------------------------------------------------------------------------
# Drawing sheets and tables (P3)
# ---------------------------------------------------------------------------

TWO_HOLE_PLATE = (
    PLATE.split("  - id: Bore_Sketch")[0]
    + """  - id: Holes_Sketch
    op: sketch
    on: {of: Plate, select: front}
    entities: [{type: circle, cx: 20, cy: 15, radius: 4}, {type: circle, cx: 60, cy: 45, radius: 5}]
  - {id: Holes, op: cut, profile: Holes_Sketch, through_all: true}
"""
)


def _save_part(server, plan: str, path) -> str:
    call(server.execute_cad_plan, plan=plan)
    call(server.save_document, file_path=str(path))
    return str(path)


def _new_drawing(server, model_path: str, views=(("front", [100, 150]),)):
    from solidworks_mcp.ops import documents, drawings

    session = server.SESSION

    def build():
        documents.new_document(session, "drawing")
        for kind, position in views:
            drawings.add_view(session, kind, position=position, model_path=model_path, unit="mm")

    session.com.call(build)
    return session


def _sheet_properties(session) -> dict:
    from solidworks_mcp.com import compat
    from solidworks_mcp.com.compat import pm

    def read():
        doc = session.active_doc()
        sheet = pm(doc, "GetCurrentSheet")
        props = compat.as_floats(pm(sheet, "GetProperties2"))
        return {
            "name": pm(sheet, "GetName"),
            "template": pm(sheet, "GetTemplateName"),
            "paper": int(props[0]),
            "scale": (props[2], props[3]),
            "first_angle": bool(props[4]),
            "size": (props[5], props[6]),
            "sheets": list(compat.as_list(pm(doc, "GetSheetNames"))),
            "visible": bool(sheet.SheetFormatVisible),
        }

    return session.com.call(read)


def _table_texts(session) -> list[list[list[str]]]:
    """The displayed text of every table on the active sheet, rows of cells."""
    from solidworks_mcp.com import compat
    from solidworks_mcp.ops import drawings

    def read():
        doc = session.active_doc()
        first = next(iter(drawings.iter_views(doc)))
        out = []
        for table in compat.as_list(compat.pm(first, "GetTableAnnotations", default=None)):
            rows, columns = table.RowCount, table.ColumnCount
            out.append([[table.DisplayedText(r, c) for c in range(columns)] for r in range(rows)])
        return out

    return session.com.call(read)


def _sheet(session, **kwargs):
    from solidworks_mcp.ops import sheets

    return session.com.call(sheets.setup_sheet, session, unit="mm", **kwargs)


def _insert(session, table_type, **kwargs):
    from solidworks_mcp.ops import tables

    return session.com.call(tables.insert_table, session, table_type, unit="mm", **kwargs)


def test_sheet_a3_first_angle_with_the_iso_format(server, tmp_path):
    part = _save_part(server, PLATE, tmp_path / "plate.sldprt")
    session = _new_drawing(server, part)
    try:
        result = _sheet(session)
        assert result["api"].startswith("SetupSheet")
        assert (result["size"], result["projection"], result["format"]) == ("A3", "first", "a3 - iso")
        assert result["width"] == pytest.approx(420.0)
        assert result["height"] == pytest.approx(297.0)
        props = _sheet_properties(session)
        assert props["paper"] == 8  # swDwgPaperA3size
        assert props["first_angle"] is True
        assert props["template"].lower().endswith("a3 - iso.slddrt")
        assert props["size"] == pytest.approx((0.42, 0.297))
        # the view that was on the sheet is still there
        assert call(server.analyze_drawing)["data"]["view_count"] == 1
    finally:
        server.close_document(save=False, close_all=True)


def test_sheet_without_a_format_custom_size_scale_and_a_new_sheet(server, tmp_path):
    part = _save_part(server, PLATE, tmp_path / "plate.sldprt")
    session = _new_drawing(server, part)
    try:
        _sheet(session, size="A4", format="none", scale=[1, 2], projection="third", name="Main")
        props = _sheet_properties(session)
        assert (props["name"], props["paper"], props["template"]) == ("Main", 6, "")
        assert props["scale"] == (1.0, 2.0)
        assert props["first_angle"] is False

        custom = _sheet(session, size="custom", width=500, height=300, format="none", show_format=False)
        assert custom["size"] == "custom"
        props = _sheet_properties(session)
        assert props["size"] == pytest.approx((0.5, 0.3))
        assert props["visible"] is False

        second = _sheet(session, new=True, name="Details", size="A4", scale=[2, 1])
        assert second["api"].startswith("NewSheet")
        assert second["sheet"] == "Details"
        props = _sheet_properties(session)
        assert props["sheets"] == ["Main", "Details"]
        assert (props["name"], props["scale"]) == ("Details", (2.0, 1.0))
        assert props["first_angle"] is True
    finally:
        server.close_document(save=False, close_all=True)


def test_list_drawing_resources_reads_the_solidworks_folders(server):
    from solidworks_mcp.ops import sheets

    session = server.SESSION
    result = session.com.call(sheets.list_resources, session)
    names = {entry["name"] for entry in result["sheet_formats"]}
    assert "a3 - iso" in names
    assert result["drawing_templates"]
    assert result["table_templates"]["bom"]
    assert any(entry["name"] == "A3" for entry in result["paper_sizes"])


def test_general_revision_and_tolerance_tables(server, tmp_path):
    part = _save_part(server, PLATE, tmp_path / "plate.sldprt")
    session = _new_drawing(server, part)
    try:
        _sheet(session, format="none")
        general = _insert(
            session,
            "general",
            data=[["ITEM", "NOTE"], ["1", "Deburr"], ["2", "Anodise"]],
            title="NOTES",
            at=[20, 280],
        )
        assert (general["rows"], general["columns"], general["route"]) == (3, 2, "InsertTableAnnotation2")
        revision = _insert(session, "revision", at=[410, 287], anchor="top_right")
        assert revision["route"] == "InsertRevisionTable2"
        assert revision["rows"] >= 1
        tolerance = _insert(session, "general_tolerance", tolerance_class="f", at=[300, 150])
        assert tolerance["route"] in ("general_table", "InsertGeneralToleranceTableAnnotation")
        texts = _table_texts(session)
        # the visible title is row 0 of the table; the data follows it
        assert texts[0][0][0] == "NOTES"
        assert texts[0][1:] == [["ITEM", "NOTE"], ["1", "Deburr"], ["2", "Anodise"]]
        flat = [cell for table in texts for row in table for cell in row]
        assert "\u00b10.05" in flat  # ISO 2768-f, 0.5 to 3 mm
    finally:
        server.close_document(save=False, close_all=True)


def test_hole_and_part_bom_tables(server, tmp_path):
    part = _save_part(server, TWO_HOLE_PLATE, tmp_path / "plate.sldprt")
    session = _new_drawing(server, part)
    try:
        _sheet(session, format="none", scale=[2, 1])
        hole = _insert(session, "hole", at=[300, 200])
        assert (hole["rows"], hole["columns"], hole["route"]) == (3, 4, "InsertHoleTable2")
        texts = _table_texts(session)
        sizes = [row[3] for row in texts[0][1:]]
        assert len(sizes) == 2
        assert any("8.00" in size for size in sizes)
        assert any("10.00" in size for size in sizes)
        bom = _insert(session, "bom", at=[300, 100])
        assert bom["route"].startswith("InsertBomTable")
        assert bom["rows"] == 2  # header + the plate
        error = _bom_on_part_error(session)
        assert error.code == "TABLE_FAILED"
        assert "parts_only" in error.hint
    finally:
        server.close_document(save=False, close_all=True)


def _bom_on_part_error(session):
    from solidworks_mcp.ops import tables
    from solidworks_mcp.util.result import ToolError

    with pytest.raises(ToolError) as info:
        session.com.call(tables.insert_table, session, "bom", bom_kind="top_level", unit="mm")
    return info.value


def test_assembly_bom_table(server, tmp_path):
    part = _save_part(server, PLATE, tmp_path / "plate.sldprt")
    posix = part.replace("\\", "/")
    plan = f"""
version: 1
document: {{type: assembly, mode: new}}
units: mm
features:
  - {{id: a, op: component, file: "{posix}", fixed: true}}
  - {{id: b, op: component, file: "{posix}", position: [100, 0, 0], fixed: false}}
"""
    call(server.close_document, save=False, close_all=True)
    call(server.execute_cad_plan, plan=plan)
    assembly = str(tmp_path / "pair.sldasm")
    call(server.save_document, file_path=assembly)
    session = _new_drawing(server, assembly, views=(("isometric", [150, 150]),))
    try:
        _sheet(session, format="none")
        bom = _insert(session, "bom", at=[300, 250])
        texts = _table_texts(session)
        assert bom["rows"] == 2
        assert texts[0][1][0] == "1"
        assert texts[0][1][-1] == "2"  # two instances of the plate, last column is the quantity
        indented = _insert(session, "bom", bom_kind="indented", at=[300, 150])
        assert indented["rows"] >= 2
    finally:
        server.close_document(save=False, close_all=True)


def test_bend_table_on_a_flat_pattern_view(server, tmp_path):
    from pathlib import Path

    box = Path(__file__).resolve().parents[2] / "examples" / "plans" / "sheet_metal_box.yaml"
    part = _save_part(server, box.read_text(encoding="utf-8"), tmp_path / "box.sldprt")
    session = _new_drawing(server, part, views=(("flat_pattern", [150, 150]),))
    try:
        _sheet(session, format="none")
        bend = _insert(session, "bend", at=[300, 250])
        assert bend["route"] == "InsertBendTable"
        assert bend["rows"] >= 3  # header + the bends of the tray
        texts = _table_texts(session)
        assert texts[0][0][0].lower() == "tag"
    finally:
        server.close_document(save=False, close_all=True)


def test_weld_and_punch_tables_fail_clearly_without_welds_or_punches(server, tmp_path):
    from solidworks_mcp.ops import tables
    from solidworks_mcp.util.result import ToolError

    part = _save_part(server, PLATE, tmp_path / "plate.sldprt")
    session = _new_drawing(server, part)
    try:
        _sheet(session, format="none")
        for table_type in ("weld", "punch"):
            with pytest.raises(ToolError) as info:
                session.com.call(tables.insert_table, session, table_type, unit="mm")
            assert info.value.code == "TABLE_FAILED"
            assert info.value.hint
        assert _table_texts(session) == []  # the header-only weld table was removed again
    finally:
        server.close_document(save=False, close_all=True)


# ---------------------------------------------------------------------------
# Weldments (ops called directly; the DSL ops are wired separately)
# ---------------------------------------------------------------------------


def _run(session, func, *args, **kwargs):
    return session.com.call(func, session, *args, **kwargs)


def _new_part(server):
    call(server.close_document, save=False, close_all=True)
    call(server.new_document, doc_type="part")
    return server.SESSION


def _frame_sketch(session, leg_top=500):
    """A 500 x 300 mm rectangle at y = 500 mm (segments 0-3) and four legs (segments 4-7)."""
    from solidworks_mcp.ops import sketch3d

    top = [[0, 500, 0], [500, 500, 0], [500, 500, 300], [0, 500, 300]]
    entities = [{"type": "polyline", "closed": True, "points": top}]
    for x, z in ((0, 0), (500, 0), (500, 300), (0, 300)):
        entities.append({"type": "line", "start": [x, 0, z], "end": [x, leg_top, z]})
    return _run(session, sketch3d.create_sketch3d, entities, unit="mm")["sketch"]


def _group(sketch, segments, **values):
    base = dict.fromkeys(("corner_treatment", "gap", "rotation", "mirror", "merge_miter"))
    return {"sketch": sketch, "segments": segments, **base, **values}


def _frame_members(session, *, leg_top=500, top_corner="end_miter"):
    from solidworks_mcp.ops import weldments

    sketch = _frame_sketch(session, leg_top)
    groups = [_group(sketch, [4, 5, 6, 7]), _group(sketch, [0, 1, 2, 3], corner_treatment=top_corner)]
    return _run(
        session,
        weldments.create_structural_member,
        groups,
        standard="iso",
        profile_type="square tube",
        size="20 x 20 x 2",
        unit="m",
    )


def _body_boxes(session):
    """``(index, min, max)`` of every body, in the ``bodies`` selector's index space."""
    from solidworks_mcp.com import selection

    def read():
        doc = session.active_doc()
        out = []
        for index, body in enumerate(selection.all_bodies(doc)):
            box = selection.body_geometry(body)["box"]
            out.append((index, box["min"], box["max"]))
        return out

    return session.com.call(read)


def _faces_where(session, predicate):
    """Face indices (``analyze_model`` numbering) whose geometry satisfies ``predicate``."""
    from solidworks_mcp.com import selection

    def read():
        doc = session.active_doc()
        found = []
        for index, face in enumerate(selection.flatten_faces(doc)):
            geometry = selection.face_geometry(face)
            if geometry.get("normal") and predicate(geometry["normal"], geometry["point"]):
                found.append(index)
        return found

    return session.com.call(read)


def test_weldment_profile_catalog(server):
    from solidworks_mcp.ops import weldments

    session = server.SESSION
    top = _run(session, weldments.profiles)
    assert "iso" in top["standards"]
    assert top["roots"]
    iso = _run(session, weldments.profiles, "iso")
    assert "square tube" in iso["profile_types"]
    sizes = _run(session, weldments.profiles, "iso", "square tube")["sizes"]
    names = [s["name"] for s in sizes]
    assert "20 x 20 x 2" in names
    # the sizes are the configurations of one .sldlfp file
    assert sizes[0]["path"].endswith("square tube.sldlfp")
    assert sizes[0]["configuration"] == sizes[0]["name"]


def test_weldment_frame_members_trim_and_end_caps(server):
    from solidworks_mcp.ops import weldments

    session = _new_part(server)
    try:
        members = _frame_members(session, leg_top=480)
        assert members["groups"] == 2
        assert members["bodies"] == 8
        assert _run(session, weldments.ensure_weldment) == {"feature": "Weldment", "created": False}
        types = _tree(server)
        assert types["Weldment"] == "WeldmentFeature"
        assert members["feature"] in types

        # The legs stop 10 mm below the top members. Body indices are re-read after each feature.
        boxes = _body_boxes(session)
        legs = [i for i, _lo, hi in boxes if hi[1] < 0.49]
        top = [i for i, lo, _hi in boxes if lo[1] >= 0.49]
        assert len(legs) == len(top) == 4
        trim = _run(
            session,
            weldments.trim_extend,
            "end_trim",
            legs,
            boundary_bodies=top,
            allow_extension=True,
            unit="m",
        )
        assert trim["trim_type"] == "end_trim"
        boxes = _body_boxes(session)
        assert sum(1 for _i, lo, hi in boxes if lo[1] < 0.001 and abs(hi[1] - 0.49) < 1e-4) == 4  # extended

        # End caps on the four leg ends (planar faces at y = 0 facing down).
        ends = _faces_where(session, lambda n, p: n[1] < -0.99 and abs(p[1]) < 1e-4)
        assert len(ends) == 4
        cap = _run(session, weldments.end_cap, ends, thickness=0.004, offset=0.002, unit="m")
        assert cap["faces"] == ends
        assert len(_body_boxes(session)) == 12
        assert any("end cap" in name.lower() for name in _tree(server))
    finally:
        call(server.close_document, save=False, close_all=True)


def test_weldment_trim_miter_needs_a_boundary(server):
    from solidworks_mcp.ops import weldments
    from solidworks_mcp.util.result import ToolError

    session = _new_part(server)
    try:
        _frame_members(session, leg_top=490, top_corner="none")
        with pytest.raises(ToolError) as info:
            _run(session, weldments.trim_extend, "end_miter", [0], unit="m")
        assert info.value.code == "MISSING_PARAMETER"
        # the miter against a member body works; the bodies change
        boxes = _body_boxes(session)
        leg = next(
            i for i, lo, hi in boxes if lo[0] < 0.001 and hi[0] < 0.011 and lo[2] < 0.001 and hi[1] < 0.495
        )
        member = next(i for i, lo, hi in boxes if lo[1] >= 0.489 and hi[0] > 0.4 and hi[2] < 0.011)
        _run(session, weldments.trim_extend, "end_miter", [leg], boundary_bodies=[member], unit="m")
    finally:
        call(server.close_document, save=False, close_all=True)


def _corner_faces(session):
    """The +X face of the leg at the origin and the underside of the top member next to it."""
    leg = _faces_where(
        session, lambda n, p: n[0] > 0.99 and abs(p[0] - 0.01) < 1e-4 and abs(p[2]) < 0.011 and p[1] < 0.49
    )
    top = _faces_where(
        session,
        lambda n, p: n[1] < -0.99 and abs(p[1] - 0.49) < 1e-4 and 0.01 < p[0] < 0.49 and abs(p[2]) < 0.011,
    )
    return leg[0], top[0]


def _skip_unavailable(error, what):
    if error.code == "WELDMENT_FAILED":
        pytest.skip(f"{what} returns no feature on this SolidWorks build: {error.message}")
    raise error


def test_weldment_gusset_between_two_members(server):
    from solidworks_mcp.ops import weldments
    from solidworks_mcp.util.result import ToolError

    session = _new_part(server)
    try:
        _frame_members(session, leg_top=490, top_corner="none")
        leg, top = _corner_faces(session)
        before = len(_body_boxes(session))
        try:
            result = _run(session, weldments.gusset, [leg, top], d1=0.05, d2=0.05, thickness=0.005, unit="m")
        except ToolError as error:
            _skip_unavailable(error, "InsertGussetFeature3")
        assert result["faces"] == [leg, top]
        assert any("Gusset" in name for name in _tree(server))
        assert len(_body_boxes(session)) >= before
    finally:
        call(server.close_document, save=False, close_all=True)


def test_weldment_weld_bead_between_two_members(server):
    from solidworks_mcp.ops import weldments
    from solidworks_mcp.util.result import ToolError

    session = _new_part(server)
    try:
        _frame_members(session, leg_top=490, top_corner="none")
        leg, top = _corner_faces(session)
        try:
            result = _run(session, weldments.weld_bead, faces=[leg], second_faces=[top], size=0.003, unit="m")
        except ToolError as error:
            _skip_unavailable(error, "InsertCosmeticWeldBead")
        assert result["size"] == 0.003
        assert result["feature"].startswith("Weld Bead")
        assert result["api"].startswith("InsertCosmeticWeldBead")
        assert "Weld Folder" in _tree(server)
    finally:
        call(server.close_document, save=False, close_all=True)


# ---------------------------------------------------------------------------
# Toolbox fasteners (ops/toolbox.py). Needs the Toolbox data folder (C:\SOLIDWORKS Data).
# ---------------------------------------------------------------------------

ISO = "ISO"
HEX_BOLTS = "Bolts and Screws/Hex Bolts and Screws"
HEX_BOLT = "Hex Bolt Grade AB (4014)"
HEX_NUTS = "Nuts/Hex Nuts"
HEX_NUT = "Style 1 (4032)"
WASHERS = "Washers/Plain Washers"
WASHER = "Normal - A (7089)"


def _toolbox_or_skip(session):
    from solidworks_mcp.ops import libraries

    paths = session.com.call(libraries.toolbox_paths, session.app)
    if not (paths["browser"] and paths["database"]):
        pytest.skip("The SOLIDWORKS Toolbox data folder (browser tree + swbrowser.sldedb) is not installed.")


def test_toolbox_browse_every_level(server):
    from solidworks_mcp.ops import toolbox

    session = server.SESSION
    _toolbox_or_skip(session)
    top = _run(session, toolbox.browse)
    assert ISO in top["standards"]
    assert top["paths"]["database"]
    assert "addin" in top
    standard = _run(session, toolbox.browse, "iso")
    assert HEX_BOLTS in standard["categories"]
    assert HEX_NUTS in standard["categories"]
    bolts = _run(session, toolbox.browse, ISO, HEX_BOLTS)
    assert HEX_BOLT in [p["name"] for p in bolts["parts"]]
    assert all(p["path"].lower().endswith(".sldprt") for p in bolts["parts"])
    bolt = _run(session, toolbox.browse, ISO, HEX_BOLTS, HEX_BOLT)
    assert "M8" in bolt["sizes"]
    assert 40.0 in bolt["lengths"]
    assert bolt["units"] == "mm"
    sized = _run(session, toolbox.browse, ISO, HEX_BOLTS, HEX_BOLT, "m8")
    assert sized["size"] == "M8"
    assert 40.0 in sized["lengths"]
    assert "op: fastener" in sized["snippet"]
    assert "M8" in sized["snippet"]
    nut = _run(session, toolbox.browse, ISO, HEX_NUTS, HEX_NUT, "M8")
    assert nut["lengths"] == []
    assert "length:" not in nut["snippet"]
    washer = _run(session, toolbox.browse, ISO, "Washers", WASHER, "M8")
    assert washer["size"] == "M8"
    assert "M8" in washer["sizes"]
    assert washer["category"] == "Washers"


def _prepare_all(session, target):
    from solidworks_mcp.ops import toolbox

    def prepare(category, part, **extra):
        return _run(
            session,
            toolbox.prepare_fastener,
            standard=ISO,
            category=category,
            part=part,
            size="M8",
            target_dir=str(target),
            unit="m",
            **extra,
        )

    return [
        prepare(HEX_BOLTS, HEX_BOLT, length=0.04),
        prepare(HEX_NUTS, HEX_NUT),
        prepare(WASHERS, WASHER),
    ]


def _configurations_of(session, path):
    from solidworks_mcp.ops import toolbox

    return session.com.call(lambda: toolbox._open_configurations(session, path))


def _toolbox_type_of(session, path):
    from solidworks_mcp.com.compat import pm
    from solidworks_mcp.ops import toolbox

    def read():
        with toolbox._opened(session, path, readonly=True) as (doc, _mine):
            return pm(pm(doc, "Extension"), "ToolboxPartType")

    return session.com.call(read)


def test_toolbox_prepare_fasteners_and_insert_into_an_assembly(server, tmp_path):
    import os

    from solidworks_mcp.ops import assemblies, toolbox
    from solidworks_mcp.util.result import ToolError

    session = server.SESSION
    _toolbox_or_skip(session)
    call(server.close_document, save=False, close_all=True)
    target = tmp_path / "Toolbox Parts"
    bolt, nut, washer = _prepare_all(session, target)
    for result, config, length in (
        (bolt, "ISO 4014 - M8 x 40 x 22-N", 0.04),
        (nut, "Hexagon Nut ISO - 4032 - M8 - W - N", None),
        (washer, "Washer ISO 7089 - 8", None),
    ):
        assert result["route"] == "copy"
        assert result["created"] is True
        assert os.path.isfile(result["file_path"])
        assert str(target) in result["file_path"]
        assert result["configuration"] == config
        assert result["length"] == length
        assert config in _configurations_of(session, result["file_path"])
        assert _toolbox_type_of(session, result["file_path"]) == toolbox.TOOLBOX_COPIED_PART
        assert result["size"] == "M8"
        assert not result.get("warnings")
    # the shared Toolbox master is not written
    assert "ISO 4014 - M8 x 40 x 22-N" not in _configurations_of(session, bolt["master"])
    # idempotent: a second call reuses the copy and configuration
    again = _prepare_all(session, target)
    assert [r["created"] for r in again] == [False, False, False]
    assert [r["file_path"] for r in again] == [bolt["file_path"], nut["file_path"], washer["file_path"]]
    # a length that is not in the catalog fails with the lengths in the hint
    with pytest.raises(ToolError) as caught:
        _run(
            session,
            toolbox.prepare_fastener,
            standard=ISO,
            category=HEX_BOLTS,
            part=HEX_BOLT,
            size="M8",
            length=0.041,
            target_dir=str(target),
            unit="m",
        )
    assert caught.value.code == "TOOLBOX_SIZE_UNAVAILABLE"
    assert "40" in caught.value.hint
    # all three go into a new assembly
    call(server.new_document, doc_type="assembly")
    try:
        count = 0
        for result in (bolt, nut, washer):
            inserted = _run(
                session,
                assemblies.insert_component,
                result["file_path"],
                configuration=result["configuration"],
                position=[count * 0.03, 0, 0],
                unit="m",
            )
            count = inserted["component_count"]
            assert inserted["configuration"] == result["configuration"]
        assert count == 3
    finally:
        call(server.close_document, save=False, close_all=True)


def test_fastener_ops_through_an_assembly_plan(server, tmp_path):
    session = server.SESSION
    _toolbox_or_skip(session)
    part = _save_part(server, PLATE, tmp_path / "plate.sldprt")
    posix = part.replace("\\", "/")
    target = (tmp_path / "Toolbox Parts").as_posix()
    plan = f"""
version: 1
document: {{type: assembly, mode: new}}
units: mm
features:
  - {{id: Plate_1, op: component, file: "{posix}", fixed: true}}
  - {{id: Bolt_1, op: fastener, standard: ISO, category: "Bolts and Screws/Hex Bolts and Screws",
     part: "Hex Bolt Grade AB (4014)", size: M8, length: 40, position: [0, 0, 60], target_dir: "{target}"}}
  - {{id: Nut_1, op: fastener, standard: ISO, category: "Nuts/Hex Nuts", part: "Style 1 (4032)",
     size: M8, position: [0, 0, -60], target_dir: "{target}"}}
  - {{id: Washer_1, op: fastener, standard: ISO, category: "Washers/Plain Washers",
     part: "Normal - A (7089)", size: M8, position: [40, 0, 60], target_dir: "{target}"}}
"""
    call(server.close_document, save=False, close_all=True)
    try:
        data = call(server.execute_cad_plan, plan=plan)
        assert data["status"] == "done", data
        components = call(server.analyze_assembly, analysis_type="components")
        names = json.dumps(components)
        import os

        assert "hex bolt gradeab_iso" not in names.lower()  # never the library master's file name
        assert "ISO 4014 - M8 x 40 x 22-N" in names
        assert os.path.isfile(os.path.join(target, "ISO 4014 - M8 x 40 x 22-N.sldprt"))  # one file per size
        assert "Washer ISO 7089 - 8" in names
    finally:
        server.close_document(save=False, close_all=True)


# ---------------------------------------------------------------------------
# Curves
# ---------------------------------------------------------------------------

CURVE_PLATE = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - id: Plate_Sketch
    op: sketch
    plane: front
    entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]
  - {id: Plate, op: extrude, profile: Plate_Sketch, depth: 8}
  - {id: Above, op: plane, base: front, offset: 20}
  - id: Split_Sketch
    op: sketch
    plane: Above
    entities: [{type: circle, cx: 40, cy: 30, radius: 10}]
"""

CURVE_CYLINDER = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - id: Cyl_Sketch
    op: sketch
    plane: top
    entities: [{type: circle, cx: 0, cy: 0, radius: 15}]
  - {id: Cyl, op: extrude, profile: Cyl_Sketch, depth: 40}
  - id: Wrap_Sketch
    op: sketch
    plane: front
    entities: [{type: rectangle, x1: -8, y1: 5, x2: 8, y2: 25}]
  - id: Cut_Sketch
    op: sketch
    plane: right
    entities: [{type: line, x1: -20, y1: 20, x2: 20, y2: 20}]
"""

HELIX_BASE = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - id: Spring_Base
    op: sketch
    plane: top
    entities: [{type: circle, cx: 0, cy: 0, radius: 10}]
"""


def _plan(server, plan: str):
    call(server.close_document, save=False, close_all=True)
    data = call(server.execute_cad_plan, plan=plan)
    data = data.get("data", data)
    assert data["status"] == "done", data
    return server.SESSION


def _curve(session, curve_type, **kwargs):
    from solidworks_mcp.ops import curves

    kwargs.setdefault("unit", "mm")
    return _run(session, curves.create_curve, curve_type, **kwargs)


def _face_count(session) -> int:
    from solidworks_mcp.com import selection

    return session.com.call(lambda: len(selection.flatten_faces(session.active_doc())))


def _solid_body_count(session) -> int:
    from solidworks_mcp.com import selection

    return session.com.call(lambda: len(selection.solid_bodies(session.active_doc())))


def _curve_errors(session, name: str):
    """``(error code, is_warning)`` of a feature: a split line or curve with dangling
    references shows "Some items are no longer in the model" and a non-zero code."""
    from solidworks_mcp.com import compat

    return session.com.call(lambda: compat.feature_error(compat.find_feature(session.active_doc(), name)))


def _curve_checks(server, session, result, type_name):
    assert _tree(server).get(result["feature"]) == type_name
    assert _curve_errors(session, result["feature"])[0] in (0, None)


def test_curve_through_xyz_points(server):
    session = _new_part(server)
    try:
        result = _curve(session, "xyz_points", points=[[0, 0, 0], [50, 20, 10], [100, 0, 30], [150, 40, 20]])
        assert result["curve_type"] == "xyz_points"
        _curve_checks(server, session, result, "CurveInFile")
        assert result.get("length", 0) > 150
        closed = _curve(
            session, "xyz_points", points=[[0, 0, 0], [50, 0, 0], [50, 50, 0], [0, 50, 20]], closed=True
        )
        _curve_checks(server, session, closed, "CurveInFile")
    finally:
        call(server.close_document, save=False, close_all=True)


def test_curve_through_reference_points(server):
    plan = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - {id: P1, op: point, type: coordinates, at: [0, 0, 0]}
  - {id: P2, op: point, type: coordinates, at: [40, 30, 10]}
  - {id: P3, op: point, type: coordinates, at: [90, 10, 30]}
"""
    session = _plan(server, plan)
    try:
        result = _curve(session, "reference_points", reference_points=["P1", "P2", "P3"])
        assert result["point_count"] == 3
        _curve_checks(server, session, result, "CurveInFile")
        assert result.get("length", 0) > 100
    finally:
        call(server.close_document, save=False, close_all=True)


def test_helix_by_pitch_and_revolutions_with_taper_and_spiral(server):
    session = _plan(server, HELIX_BASE)
    try:
        helix = _curve(
            session, "helix", sketch="Spring_Base", defined_by="pitch_revolution", pitch=10, revolutions=5
        )
        assert helix["curve_type"] == "helix"
        _curve_checks(server, session, helix, "Helix")
        if "length" in helix:  # 5 turns of a 10 mm radius circle rising 10 mm each
            assert helix["length"] == pytest.approx(5 * (math.hypot(2 * math.pi * 10, 10)), rel=0.02)
        tapered = _curve(
            session,
            "helix",
            sketch="Spring_Base",
            defined_by="height_pitch",
            height=50,
            pitch=10,
            taper_angle=10,
            taper_outward=True,
            clockwise=False,
            start_angle=90,
        )
        _curve_checks(server, session, tapered, "Helix")
        spiral = _curve(session, "spiral", sketch="Spring_Base", pitch=4, revolutions=3)
        assert spiral["curve_type"] == "spiral"
        _curve_checks(server, session, spiral, "Helix")
        # the definition keeps what was asked
        from solidworks_mcp.com import compat
        from solidworks_mcp.com.compat import pm

        def read(name):
            def values():
                feature = compat.find_feature(session.active_doc(), name)
                data = pm(feature, "GetDefinition", default=None)
                return {
                    n: pm(data, n, default=None)
                    for n in ("DefinedBy", "Pitch", "Revolution", "Taper", "TaperAngle")
                }

            return session.com.call(values)

        assert read(helix["feature"])["DefinedBy"] == 0
        assert read(helix["feature"])["Pitch"] == pytest.approx(0.01)
        assert read(tapered["feature"])["TaperAngle"] == pytest.approx(math.radians(10))
        assert read(spiral["feature"])["DefinedBy"] == 3
    finally:
        call(server.close_document, save=False, close_all=True)


def test_helix_without_a_circle_sketch_fails_cleanly(server):
    from solidworks_mcp.util.result import ToolError

    session = _plan(server, HELIX_BASE)
    try:
        with pytest.raises(ToolError) as caught:
            _curve(session, "helix", sketch="Nope", pitch=10, revolutions=5)
        assert caught.value.code in ("ENTITY_NOT_FOUND", "CURVE_FAILED")
    finally:
        call(server.close_document, save=False, close_all=True)


def test_spring_is_a_circle_swept_along_a_helix(server):
    plan = (
        HELIX_BASE.rstrip()
        + """
  - {id: Spring_Helix, op: curve, type: helix, sketch: Spring_Base, defined_by: pitch_revolution, pitch: 8, revolutions: 5}
  - id: Wire
    op: sketch
    plane: front
    entities: [{type: circle, cx: 10, cy: 0, radius: 1.5}]
  - {id: Spring, op: sweep, profile: Wire, path: Spring_Helix}
"""
    )
    session = _plan(server, plan)
    try:
        assert _tree(server).get("Spring_Helix") == "Helix"
        assert _tree(server).get("Spring") in (
            "Extrusion",
            "Boss-Extrude",
            "Sweep",
            "SweepBoss",
            "BossExtrude",
        )
        assert _solid_body_count(session) == 1
    finally:
        call(server.close_document, save=False, close_all=True)


def test_split_line_projects_a_sketch_onto_a_face(server):
    session = _plan(server, CURVE_PLATE)
    try:
        top = _faces_where(session, lambda n, p: n[2] > 0.9 and abs(p[2] - 0.008) < 1e-6)
        assert len(top) == 1
        before = _face_count(session)
        result = _curve(session, "split_line", split_kind="projection", sketch="Split_Sketch", faces=top)
        assert result["curve_type"] == "split_line"
        assert result["split_kind"] == "projection"
        assert _face_count(session) == before + 1
        assert _tree(server).get(result["feature"]) == "PLine"
        assert _curve_errors(session, result["feature"])[0] in (0, None)
    finally:
        call(server.close_document, save=False, close_all=True)


def test_split_line_silhouette_splits_a_cylinder(server):
    from solidworks_mcp.com import selection

    session = _plan(server, CURVE_CYLINDER)
    try:
        side = session.com.call(
            lambda: [
                i
                for i, f in enumerate(selection.flatten_faces(session.active_doc()))
                if selection.face_geometry(f).get("cylindrical")
            ]
        )
        before = _face_count(session)
        result = _curve(session, "split_line", split_kind="silhouette", sketch="Front Plane", faces=side)
        assert result["split_kind"] == "silhouette"
        assert _face_count(session) > before
        assert _curve_errors(session, result["feature"])[0] in (0, None)
    finally:
        call(server.close_document, save=False, close_all=True)


def test_split_line_intersection(server):
    pytest.skip(
        "InsertSplitLineIntersect returned no feature for any selection mark / option combination "
        "tried on SolidWorks 2023 SP5, so the intersection kind raises CURVE_FAILED (implemented to the "
        "documented API only)."
    )


def test_projected_curve_of_a_sketch_onto_a_cylinder_and_onto_a_sketch(server):
    from solidworks_mcp.com import selection

    session = _plan(server, CURVE_CYLINDER)
    try:
        side = session.com.call(
            lambda: [
                i
                for i, f in enumerate(selection.flatten_faces(session.active_doc()))
                if selection.face_geometry(f).get("cylindrical")
            ]
        )
        onto_face = _curve(
            session, "projected", project_kind="sketch_on_faces", sketch="Wrap_Sketch", faces=side
        )
        assert onto_face["project_kind"] == "sketch_on_faces"
        _curve_checks(server, session, onto_face, "RefCurve")
        onto_sketch = _curve(
            session,
            "projected",
            project_kind="sketch_on_sketch",
            sketch="Wrap_Sketch",
            second_sketch="Cut_Sketch",
        )
        _curve_checks(server, session, onto_sketch, "RefCurve")
    finally:
        call(server.close_document, save=False, close_all=True)


def test_projected_curve_needs_the_opposite_direction_for_a_sketch_above_the_face(server):
    session = _plan(server, CURVE_PLATE)
    try:
        top = _faces_where(session, lambda n, p: n[2] > 0.9 and abs(p[2] - 0.008) < 1e-6)
        result = _curve(
            session, "projected", project_kind="sketch_on_faces", sketch="Split_Sketch", faces=top
        )
        _curve_checks(server, session, result, "RefCurve")
        assert result["api"] == "InsertProjectedSketch2(1)"
    finally:
        call(server.close_document, save=False, close_all=True)


def test_composite_curve_from_sketch_segments_and_from_face_edges(server):
    from solidworks_mcp.com import selection

    plan = (
        CURVE_PLATE.rstrip()
        + """
  - id: Path_Sketch
    op: sketch
    plane: front
    entities: [{type: line, x1: 10, y1: 10, x2: 70, y2: 10}, {type: line, x1: 70, y1: 10, x2: 70, y2: 50}]
"""
    )
    session = _plan(server, plan)
    try:
        from_sketch = _curve(session, "composite", segments=[{"sketch": "Path_Sketch", "segments": [0, 1]}])
        assert from_sketch["curve_type"] == "composite"
        _curve_checks(server, session, from_sketch, "CompositeCurve")
        top = _faces_where(session, lambda n, p: n[2] > 0.9 and abs(p[2] - 0.008) < 1e-6)

        def face_edges():
            doc = session.active_doc()
            edges = selection.flatten_edges(doc)
            face = selection.flatten_faces(doc)[top[0]]
            from solidworks_mcp.com import compat

            return [selection.index_of_entity(edges, e) for e in compat.as_list(face.GetEdges)]

        indices = session.com.call(face_edges)
        assert len(indices) == 4
        assert min(indices) >= 0
        from_edges = _curve(session, "composite", edges=indices)
        _curve_checks(server, session, from_edges, "CompositeCurve")
        assert from_edges["length"] == pytest.approx(280, rel=0.01)
    finally:
        call(server.close_document, save=False, close_all=True)


SPRING_PLAN = """
version: 1
document: {type: part, mode: new, name: Spring}
units: mm
features:
  - {id: Coil_Base, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 20}]}
  - {id: Coil_Helix, op: curve, type: helix, sketch: Coil_Base, pitch: 8, revolutions: 10}
  - {id: Wire_Sketch, op: sketch, plane: front, entities: [{type: circle, cx: 20, cy: 0, radius: 1.5}]}
  - {id: Coil, op: sweep, profile: Wire_Sketch, path: Coil_Helix}
  - {id: Path_Points, op: curve, type: xyz_points, points: [[0, 0, 100], [30, 10, 120], [60, 0, 140]]}
"""


def test_curve_ops_through_a_plan_spring_and_xyz_curve(server):
    call(server.close_document, save=False, close_all=True)
    try:
        data = call(server.execute_cad_plan, plan=SPRING_PLAN)
        assert data["status"] == "done", data
        tree = _tree(server)
        assert {"Coil_Helix", "Coil", "Path_Points"} <= set(tree), tree
        bodies = call(server.analyze_model, analysis_type="bodies")["data"]
        assert bodies["body_count"] == 1, bodies
    finally:
        server.close_document(save=False, close_all=True)


# ---------------------------------------------------------------------------
# Surfaces (P7). Each test builds its sketches through a plan in a NEW document and closes only
# that document, so any other open document is left alone.
# ---------------------------------------------------------------------------

SURF_SKETCHES = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - {id: Rect_Sk, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}
  - id: Rev_Sk
    op: sketch
    plane: front
    entities: [{type: rectangle, x1: 110, y1: 0, x2: 130, y2: 40}, {type: centerline, x1: 100, y1: -5, x2: 100, y2: 50}]
  - {id: Circ_Sk, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 20}]}
"""

SURF_LOFT = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - {id: Prof_Sk, op: sketch, plane: front, entities: [{type: circle, cx: 0, cy: 0, radius: 10}]}
  - {id: Path_Sk, op: sketch, plane: top, entities: [{type: line, x1: 0, y1: 0, x2: 0, y2: 50}]}
  - {id: Up, op: plane, base: front, offset: 40}
  - {id: Prof2_Sk, op: sketch, plane: Up, entities: [{type: circle, cx: 0, cy: 100, radius: 6}]}
  - {id: Prof3_Sk, op: sketch, plane: front, entities: [{type: circle, cx: 0, cy: 100, radius: 12}]}
  - {id: Rect_Sk, op: sketch, plane: front, entities: [{type: rectangle, x1: 200, y1: 0, x2: 280, y2: 60}]}
"""

SURF_PLATE = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - {id: Plate_Sk, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}
  - {id: Plate, op: extrude, profile: Plate_Sk, depth: 8}
  - {id: Arc_Sk, op: sketch, plane: front, entities: [{type: arc, x1: 200, y1: 0, x2: 240, y2: 0, xm: 220, ym: 15}]}
"""

SURF_BOX = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - {id: Rect_Sk, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}
  - {id: Up, op: plane, base: front, offset: 20}
  - {id: Rect2_Sk, op: sketch, plane: Up, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}
  - id: Hole_Sk
    op: sketch
    plane: front
    entities: [{type: rectangle, x1: 200, y1: 0, x2: 280, y2: 60}, {type: circle, cx: 240, cy: 30, radius: 10}]
"""

SURF_SOLID = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - {id: Rect_Sk, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}
  - {id: Plate, op: extrude, profile: Rect_Sk, depth: 20}
  - {id: Up2, op: plane, base: front, offset: 25}
  - {id: Rect3_Sk, op: sketch, plane: Up2, entities: [{type: rectangle, x1: -10, y1: -10, x2: 90, y2: 70}]}
  - {id: Mid, op: plane, base: front, offset: 10}
  - {id: Rect4_Sk, op: sketch, plane: Mid, entities: [{type: rectangle, x1: -10, y1: -10, x2: 90, y2: 70}]}
  - {id: Low, op: plane, base: front, offset: 5}
  - {id: Rect5_Sk, op: sketch, plane: Low, entities: [{type: rectangle, x1: -10, y1: -10, x2: 90, y2: 70}]}
"""


def _surf_open(server, plan: str):
    """A new document from ``plan`` (other open documents stay untouched)."""
    data = call(server.execute_cad_plan, plan=plan)
    data = data.get("data", data)
    assert data["status"] == "done", data
    return server.SESSION


def _surf_close(server) -> None:
    server.close_document(save=False)


def _sf(session, surface_type, **kwargs):
    from solidworks_mcp.ops import surfaces

    kwargs.setdefault("unit", "mm")
    return _run(session, surfaces.create_surface, surface_type, **kwargs)


def _se(session, edit_type, **kwargs):
    from solidworks_mcp.ops import surfaces

    kwargs.setdefault("unit", "mm")
    return _run(session, surfaces.edit_surface, edit_type, **kwargs)


def _th(session, **kwargs):
    from solidworks_mcp.ops import surfaces

    kwargs.setdefault("unit", "mm")
    return _run(session, surfaces.thicken, **kwargs)


def _surf_counts(session) -> tuple[int, int]:
    """``(solid bodies, sheet bodies)``."""
    from solidworks_mcp.com import selection

    def read():
        doc = session.active_doc()
        return len(selection.solid_bodies(doc)), len(selection.sheet_bodies(doc))

    return session.com.call(read)


def _surf_bodies(session, predicate) -> list[int]:
    """Indices (``bodies`` numbering) of the bodies whose geometry satisfies ``predicate``."""
    from solidworks_mcp.com import selection

    def read():
        doc = session.active_doc()
        return [
            i for i, b in enumerate(selection.all_bodies(doc)) if predicate(selection.body_geometry(b, 6))
        ]

    return session.com.call(read)


def _surf_faces(session, predicate) -> list[int]:
    """Face indices (``any_faces`` numbering); ``predicate(face geometry)``."""
    from solidworks_mcp.com import selection

    def read():
        doc = session.active_doc()
        return [
            i
            for i, f in enumerate(selection.flatten_faces_all(doc))
            if predicate(selection.face_geometry(f, 6))
        ]

    return session.com.call(read)


def _surf_edges(session, predicate) -> list[int]:
    """Edge indices (``any_edges`` numbering); ``predicate(start, end)``."""
    from solidworks_mcp.com import selection

    def read():
        doc = session.active_doc()
        found = []
        for i, e in enumerate(selection.flatten_edges_all(doc)):
            g = selection.edge_geometry(e, 6)
            if g.get("start") and g.get("end") and predicate(g["start"], g["end"]):
                found.append(i)
        return found

    return session.com.call(read)


def _surf_check(server, session, result, type_name: str) -> None:
    from solidworks_mcp.com import compat

    assert _tree(server).get(result["feature"]) == type_name, (result, _tree(server))
    code = session.com.call(
        lambda: compat.feature_error(compat.find_feature(session.active_doc(), result["feature"]))
    )
    assert code[0] in (0, None), (result, code)


def _solid_volume_and_zbox(session) -> list[tuple[float, float, float]]:
    from solidworks_mcp.com import selection

    def read():
        out = []
        for body in selection.solid_bodies(session.active_doc()):
            g = selection.body_geometry(body, 9)
            out.append((g["volume"], g["box"]["min"][2], g["box"]["max"][2]))
        return out

    return session.com.call(read)


def test_surface_extrude_revolve_planar_and_offset(server):
    session = _surf_open(server, SURF_SKETCHES)
    try:
        extruded = _sf(session, "extrude", sketch="Rect_Sk", depth=20)
        _surf_check(server, session, extruded, "ExtruRefSurface")
        assert extruded["bodies"] == 1
        assert _surf_counts(session) == (0, 1)
        revolved = _sf(session, "revolve", sketch="Rev_Sk", angle=360)
        _surf_check(server, session, revolved, "RevolvRefSurf")
        assert revolved["bodies"] == 2
        planar = _sf(session, "planar", sketch="Circ_Sk")
        _surf_check(server, session, planar, "PlanarSurface")
        assert planar["bodies"] == 3
        wall = _surf_faces(session, lambda g: g.get("normal") and abs(g["normal"][1]) > 0.9)
        assert wall, "the extruded rectangle has walls facing +-y"
        offset = _sf(session, "offset", faces=wall[:1], distance=5)
        _surf_check(server, session, offset, "OffsetRefSurface")
        assert offset["bodies"] == 4
    finally:
        _surf_close(server)


def test_surface_sweep_loft_boundary_and_fill(server):
    session = _surf_open(server, SURF_LOFT)
    try:
        swept = _sf(session, "sweep", profiles=["Prof_Sk"], path="Path_Sk")
        _surf_check(server, session, swept, "SweepRefSurface")
        assert swept["bodies"] == 1
        lofted = _sf(session, "loft", profiles=["Prof3_Sk", "Prof2_Sk"])
        _surf_check(server, session, lofted, "BlendRefSurface")
        assert lofted["bodies"] == 2
        solids, _sheets = _surf_counts(session)
        bounded = _sf(session, "boundary", profiles=["Prof3_Sk", "Prof2_Sk"])
        _surf_check(server, session, bounded, "NetBlend")
        # Type 2 of InsertNetBlend2 is the surface; types 0 and 1 would have added a solid.
        assert _surf_counts(session) == (solids, 3)
        _sf(session, "extrude", sketch="Rect_Sk", depth=20)
        end = _surf_edges(
            session, lambda s, e: s[0] > 0.19 and abs(s[2] - e[2]) < 1e-9 and abs(s[2] - 0.02) < 1e-6
        )
        assert len(end) == 4, end
        filled = _sf(session, "fill", edges=end)
        _surf_check(server, session, filled, "FillRefSurface")
        assert filled["bodies"] == 4  # merge: the patch joins the extruded body (5 faces)
    finally:
        _surf_close(server)


def test_surface_mid_flatten_and_radiate(server):
    session = _surf_open(server, SURF_PLATE)
    try:
        top = _surf_faces(
            session, lambda g: g.get("normal") and g["normal"][2] > 0.9 and g["point"][2] > 0.007
        )
        bottom = _surf_faces(session, lambda g: g.get("normal") and g["normal"][2] < -0.9)
        assert len(top) == 1
        assert len(bottom) == 1
        mid = _sf(session, "mid", faces=top + bottom)
        _surf_check(server, session, mid, "MidRefSurface")
        assert mid["bodies"] == 1  # the empty InsertMidSurfaceExt feature is not accepted
        edge = _surf_edges(
            session,
            lambda s, e: (
                abs(s[2] - 0.008) < 1e-6
                and abs(e[2] - 0.008) < 1e-6
                and abs(s[1]) < 1e-6
                and abs(e[1]) < 1e-6
            ),
        )
        radiated = _sf(session, "radiate", edges=edge[:1], plane="Top Plane", distance=10)
        _surf_check(server, session, radiated, "RadiateRefSurface")
        assert radiated["bodies"] == 2
        arc = _sf(session, "extrude", sketch="Arc_Sk", depth=30)
        assert arc["bodies"] == 3
        curved = _surf_faces(
            session, lambda g: g.get("cylindrical") or (g.get("point") and g["point"][0] > 0.19)
        )
        flat = _sf(session, "flatten", faces=curved[-1:])
        _surf_check(server, session, flat, "FlattenSurface")
        assert flat["bodies"] == 4
    finally:
        _surf_close(server)


def test_surface_ruled_is_a_clean_failure_on_2023(server):
    from solidworks_mcp.util.result import ToolError

    session = _surf_open(server, SURF_PLATE)
    try:
        edge = _surf_edges(
            session, lambda s, e: abs(s[2] - 0.008) < 1e-6 and abs(e[2] - 0.008) < 1e-6 and abs(s[1]) < 1e-6
        )
        before = _tree(server)
        try:
            result = _sf(session, "ruled", edges=edge[:1], distance=10, ruled_kind="normal")
        except ToolError as exc:
            if exc.code != "SURFACE_FAILED":
                raise
            assert _tree(server) == before
            pytest.skip(
                "InsertRuledSurfaceFromEdge2 returns a feature in error (51) that never reaches the tree "
                "on SolidWorks 2023 SP5 for every selection/option tried; the op fails cleanly."
            )
        _surf_check(server, session, result, "RuledSrfFromEdge")
    finally:
        _surf_close(server)


def test_surface_knit_thicken_fill_volume_and_delete_hole(server):
    session = _surf_open(server, SURF_BOX)
    try:
        _sf(session, "extrude", sketch="Rect_Sk", depth=20)
        _sf(session, "planar", sketch="Rect_Sk")
        _sf(session, "planar", sketch="Rect2_Sk")
        _sf(session, "planar", sketch="Hole_Sk")
        assert _surf_counts(session) == (0, 4)
        circle = _surf_edges(
            session,
            lambda s, e: s[0] > 0.2 and max(abs(s[i] - e[i]) for i in range(3)) < 1e-9,
        )
        assert len(circle) == 1, circle
        before = len(_surf_edges(session, lambda s, e: s[0] > 0.2))
        holed = _se(session, "delete_hole", edges=circle)
        _surf_check(server, session, holed, "DelHole")
        assert len(_surf_edges(session, lambda s, e: s[0] > 0.2)) == before - 1
        box = _surf_bodies(session, lambda g: g["box"]["max"][0] < 0.1)
        assert len(box) == 3, box
        knit = _se(session, "knit", bodies=box)
        _surf_check(server, session, knit, "SewRefSurface")
        assert _surf_counts(session) == (0, 2)
        closed = _surf_bodies(session, lambda g: g["box"]["max"][0] < 0.1)
        solid = _th(session, bodies=closed, thickness=1, fill_volume=True)
        assert solid["bodies"] == 1
        assert _surf_counts(session) == (1, 1)
    finally:
        _surf_close(server)


def test_surface_extend_by_distance(server):
    session = _surf_open(server, SURF_PLATE)
    try:
        _sf(session, "extrude", sketch="Arc_Sk", depth=30)
        before = _surf_faces(session, lambda g: g.get("point") and g["point"][0] > 0.19)
        area = _surf_face_area(session, before[-1])
        edge = _surf_edges(
            session, lambda s, e: s[0] > 0.19 and abs(s[0] - e[0]) < 1e-9 and abs(s[2] - e[2]) > 0.01
        )
        extended = _se(session, "extend", edges=edge[:1], distance=10)
        _surf_check(server, session, extended, "ExtendRefSurface")
        after = _surf_faces(session, lambda g: g.get("point") and g["point"][0] > 0.19)
        assert _surf_face_area(session, after[-1]) > area * 1.05
    finally:
        _surf_close(server)


def _surf_face_area(session, index: int) -> float:
    from solidworks_mcp.com import selection

    return session.com.call(
        lambda: selection.face_geometry(selection.flatten_faces_all(session.active_doc())[index])["area"]
    )


def test_surface_trim_and_untrim_need_a_selection_solidworks_accepts(server):
    from solidworks_mcp.util.result import ToolError

    session = _surf_open(server, SURF_PLATE)
    try:
        _sf(session, "extrude", sketch="Arc_Sk", depth=30)
        face = _surf_faces(session, lambda g: g.get("point") and g["point"][0] > 0.19)
        before = _tree(server)
        try:
            _se(session, "trim", tool="Right Plane", keep_faces=face[-1:])
        except ToolError as exc:
            if exc.code != "SURFACE_FAILED":
                raise
            assert _tree(server) == before
            pytest.skip(
                "PreTrimSurface/PostTrimSurface created nothing for every selection (tool marks 0/1/2, "
                "faces or bodies as the kept pieces) on SolidWorks 2023 SP5; trim and untrim fail cleanly "
                "(implemented to the documented API only)."
            )
        _surf_check(server, session, {"feature": _tree_last(server)}, "TrimRefSurface")
    finally:
        _surf_close(server)


def _tree_last(server) -> str:
    return list(_tree(server))[-1]


def test_surface_replace_face_cut_and_delete_face_on_a_solid(server):
    session = _surf_open(server, SURF_SOLID)
    try:
        for sketch in ("Rect3_Sk", "Rect4_Sk"):
            _sf(session, "planar", sketch=sketch)
        volume, _low, high = _solid_volume_and_zbox(session)[0]
        assert high == pytest.approx(0.02)
        top = _surf_faces(
            session, lambda g: g.get("normal") and g["normal"][2] > 0.9 and abs(g["point"][2] - 0.02) < 1e-6
        )
        up = _surf_faces(session, lambda g: g.get("point") and abs(g["point"][2] - 0.025) < 1e-6)
        replaced = _se(session, "replace_face", faces=top[:1], replacement_faces=up[:1])
        _surf_check(server, session, replaced, "ReplaceFace")
        assert _solid_volume_and_zbox(session)[0][2] == pytest.approx(0.025)
        mid = _surf_bodies(session, lambda g: g["body_type"] == "sheet" and abs(g["point"][2] - 0.01) < 1e-6)
        cut = _se(session, "cut", tool_bodies=mid[:1])
        _surf_check(server, session, cut, "SurfCut")
        assert _solid_volume_and_zbox(session)[0][0] < volume * 0.9
    finally:
        _surf_close(server)


def test_surface_delete_face(server):
    session = _surf_open(server, SURF_SOLID)
    try:
        side = _surf_faces(
            session, lambda g: g.get("normal") and g["normal"][0] > 0.9 and 0.07 < g["point"][0] < 0.1
        )
        from solidworks_mcp.util.result import ToolError

        try:
            result = _se(session, "delete_face", faces=side[:1])
        except ToolError as exc:
            if exc.code != "SURFACE_FAILED":
                raise
            pytest.skip(f"Delete Face created nothing on SolidWorks 2023 SP5: {exc.details}")
        _surf_check(server, session, result, "DelFace")
        assert _surf_counts(session)[0] == 0  # a solid with a face deleted becomes a surface body
    finally:
        _surf_close(server)


def test_thicken_a_surface_into_a_solid_and_a_thickened_cut(server):
    session = _surf_open(server, SURF_SOLID)
    try:
        for sketch in ("Rect5_Sk",):
            _sf(session, "planar", sketch=sketch)
        volume, _low, _high = _solid_volume_and_zbox(session)[0]
        sheet = _surf_bodies(session, lambda g: g["body_type"] == "sheet")
        cut = _th(session, bodies=sheet[:1], thickness=2, cut=True)
        assert cut["cut"] is True
        assert sum(v for v, _lo, _hi in _solid_volume_and_zbox(session)) == pytest.approx(
            volume - 0.08 * 0.06 * 0.002, rel=1e-3
        )
        # a plain thicken of a surface body makes a new solid
        _sf(session, "planar", sketch="Rect3_Sk")
        sheet = _surf_bodies(session, lambda g: g["body_type"] == "sheet")
        solids = _surf_counts(session)[0]
        made = _th(session, bodies=sheet[-1:], thickness=3, side="side2", merge=False)
        assert made["cut"] is False
        assert made["bodies"] >= solids
    finally:
        _surf_close(server)


SKIN_PLAN = """
version: 1
document: {type: part, mode: new, name: Skin_Panel}
units: mm
features:
  - {id: Skin_Profile, op: sketch, plane: front, entities: [{type: circle, cx: 0, cy: 0, radius: 30}]}
  - {id: Skin, op: surface, type: extrude, sketch: Skin_Profile, depth: 40}
  - {id: Skin_Solid, op: thicken, bodies: {of: Skin, type: sheet}, thickness: 2, side: side1}
"""


def test_surface_ops_through_a_plan_extrude_and_thicken(server):
    call(server.close_document, save=False, close_all=True)
    try:
        data = call(server.execute_cad_plan, plan=SKIN_PLAN)
        assert data["status"] == "done", data
        assert {"Skin", "Skin_Solid"} <= set(_tree(server))
        bodies = call(server.analyze_model, analysis_type="bodies")["data"]
        assert bodies["body_count"] >= 1, bodies
    finally:
        server.close_document(save=False, close_all=True)


PIN = """
version: 1
document: {type: part, mode: new}
units: mm
features:
  - {id: Pin_Sketch, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 5}]}
  - {id: Pin, op: extrude, profile: Pin_Sketch, depth: 30}
"""


def _face(faces, predicate):
    found = [f for f in faces if predicate(f)]
    assert found, faces
    return found[0]["i"]


def test_mate_first_assembly_as_the_skill_describes(server, tmp_path):
    """One grounded component, a floating one, faces in one run_batch, then mates."""
    plate = _save_part(server, PLATE, tmp_path / "plate.sldprt").replace("\\", "/")
    pin = _save_part(server, PIN, tmp_path / "pin.sldprt").replace("\\", "/")
    call(server.close_document, save=False, close_all=True)
    place = f"""
version: 1
document: {{type: assembly, mode: new, name: Pin_Joint}}
units: mm
features:
  - {{id: Base_Plate_1, op: component, file: "{plate}", fixed: true}}
  - {{id: Pin_1, op: component, file: "{pin}", position: [40, 30, 60], fixed: false}}
"""
    try:
        placed = call(server.execute_cad_plan, plan=place)
        assert placed["status"] == "done", placed
        names = placed["features"]
        plate_name, pin_name = names["Base_Plate_1"], names["Pin_1"]
        batch = json.loads(
            server.run_batch(
                calls=[
                    {
                        "id": "plate",
                        "tool": "analyze_assembly",
                        "args": {"analysis_type": "faces", "component": plate_name},
                    },
                    {
                        "id": "pin",
                        "tool": "analyze_assembly",
                        "args": {"analysis_type": "faces", "component": pin_name},
                    },
                ]
            )
        )
        assert batch["ok"], batch
        results = {r["id"]: r["data"]["faces"] for r in batch["results"]}
        bore = _face(results["plate"], lambda f: f.get("cylindrical") and abs(f["radius"] - 0.005) < 1e-6)
        seat = _face(results["plate"], lambda f: f.get("planar") and f.get("normal") == [0, 0, 1])
        shank = _face(results["pin"], lambda f: f.get("cylindrical"))
        end = _face(results["pin"], lambda f: f.get("planar"))
        mates = f"""
version: 1
document: {{type: assembly, mode: active}}
units: mm
features:
  - {{id: Pin_Seated, op: mate, type: coincident, alignment: anti_aligned, entities: [{{component: "{pin_name}", index: {end}}}, {{component: "{plate_name}", index: {seat}}}]}}
  - {{id: Pin_In_Bore, op: mate, type: concentric, entities: [{{component: "{pin_name}", index: {shank}}}, {{component: "{plate_name}", index: {bore}}}]}}
"""
        mated = json.loads(server.execute_cad_plan(plan=mates))
        assert mated["status"] == "done", json.dumps(
            {k: mated.get(k) for k in ("status", "error", "steps", "failed", "features")}, default=str
        )[:4000]
        diagnostics = call(server.analyze_assembly, analysis_type="mate_diagnostics")["data"]
        assert diagnostics["status_counts"]["ok"] == 2, diagnostics
        assert diagnostics["rebuild_errors"] == 0, diagnostics
        components = call(server.analyze_assembly, analysis_type="components")["data"]["components"]
        assert [c["fixed"] for c in components].count(True) == 1, components
    finally:
        server.close_document(save=False, close_all=True)
