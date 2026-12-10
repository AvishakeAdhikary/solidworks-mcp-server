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
        assert "hex bolt gradeab_iso" in names.lower()
        assert "ISO 4014 - M8 x 40 x 22-N" in names
        assert "Washer ISO 7089 - 8" in names
    finally:
        server.close_document(save=False, close_all=True)
