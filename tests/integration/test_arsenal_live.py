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
