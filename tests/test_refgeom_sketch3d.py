"""Reference geometry from references, coordinate systems and 3D sketches:
DSL compile shapes and validation, and the ops against the fakes."""

# ruff: noqa: E501 -- one-line YAML plan fragments read best unwrapped

from __future__ import annotations

import math

import pytest

from solidworks_mcp import dsl
from solidworks_mcp.com import selection
from solidworks_mcp.dsl.errors import DslError
from solidworks_mcp.dsl.steps import RefName, SelectorArg
from solidworks_mcp.util.result import ToolError

HEAD = "version: 1\ndocument: {mode: active}\nunits: mm\nfeatures:\n"
BASE = (
    "  - {id: Base_Sketch, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}\n"
    "  - {id: Base_Plate, op: extrude, profile: Base_Sketch, depth: 10}\n"
)


def prepared(features: str):
    ir, steps = dsl.prepare(HEAD + BASE + features)
    return {n.id: n for n in ir.nodes}, {s.node_id: s for s in steps}


def error_of(features: str) -> DslError:
    with pytest.raises(DslError) as error:
        dsl.prepare(HEAD + BASE + features)
    return error.value


# ---------------------------------------------------------------------------
# DSL
# ---------------------------------------------------------------------------


def test_angle_plane_compiles_references_to_selectors():
    nodes, steps = prepared(
        "  - {id: Tilt, op: plane, type: angle, angle: 30, references: [{face: {of: Base_Plate, select: top}}, "
        "{edge: {of: Base_Plate, type: straight, direction: x, near: [40, 60, 10]}}]}\n"
    )
    (call,) = steps["Tilt"].calls
    assert call.target == "refgeom.create"
    assert call.kwargs["kind"] == "plane"
    assert call.kwargs["reference_type"] == "angle"
    assert call.kwargs["angle"] == 30
    assert call.kwargs["references"] == [
        {"face": SelectorArg("references.0")},
        {"edge": SelectorArg("references.1")},
    ]
    assert set(nodes["Tilt"].selectors) == {"references.0", "references.1"}
    assert "Base_Plate" in nodes["Tilt"].deps


def test_legacy_reference_ops_keep_their_call():
    _nodes, steps = prepared(
        "  - {id: P, op: plane, base: top, offset: -5}\n"
        "  - {id: A, op: axis, between: [front, right]}\n"
        "  - {id: Q, op: point, at: [0, 0, 0]}\n"
    )
    for node_id in ("P", "A", "Q"):
        assert [c.target for c in steps[node_id].calls] == ["features.add_reference_geometry"]
    assert steps["P"].calls[0].kwargs["offset"] == pytest.approx(-0.005)


def test_named_references_and_vertices():
    nodes, steps = prepared(
        "  - {id: Ax, op: axis, type: two_points, references: [{vertex: [0, 0, 0]}, {vertex: [80, 60, 10]}]}\n"
        "  - {id: Par, op: plane, type: parallel, references: [Front Plane, {vertex: [80, 60, 10]}]}\n"
        "  - {id: Mid, op: point, type: on_edge, percent: 25, references: [{edge: {of: Base_Plate, type: straight, direction: x, near: [40, 0, 0]}}]}\n"
    )
    axis = steps["Ax"].calls[0].kwargs
    assert axis["reference_type"] == "two_points"
    assert axis["references"][1] == {
        "vertex": [pytest.approx(0.08), pytest.approx(0.06), pytest.approx(0.01)]
    }
    assert steps["Par"].calls[0].kwargs["references"][0] == RefName("Front Plane")
    point = steps["Mid"].calls[0].kwargs
    assert (point["reference_type"], point["percent"]) == ("on_edge", 25)


def test_reference_to_a_plan_plane_is_a_dependency():
    nodes, _steps = prepared(
        "  - {id: Datum, op: plane, base: front, offset: 20}\n"
        "  - {id: Par, op: plane, type: parallel, references: [Datum, {vertex: [0, 0, 0]}]}\n"
    )
    assert "Datum" in nodes["Par"].deps


def test_coordinate_system_roles_and_numeric():
    _nodes, steps = prepared(
        "  - {id: CS, op: coordinate_system, origin: {vertex: [0, 0, 0]}, x_axis: {edge: {of: Base_Plate, type: straight, direction: x, near: [40, 0, 0]}}, flip: [false, true, false]}\n"
        "  - {id: CS2, op: coordinate_system, at: [50, 0, 0], rotation: [0, 0, 90]}\n"
    )
    refs = steps["CS"].calls[0].kwargs["references"]
    assert refs == [
        {"vertex": [0.0, 0.0, 0.0], "role": "origin"},
        {"edge": SelectorArg("x_axis"), "role": "x"},
    ]
    assert steps["CS"].calls[0].kwargs["axis_flip"] == [False, True, False]
    numeric = steps["CS2"].calls[0].kwargs
    assert numeric["point"] == [pytest.approx(0.05), 0.0, 0.0]
    assert numeric["rotation"] == [0, 0, 90]


def test_sketch3d_converts_and_feeds_segment_references():
    nodes, steps = prepared(
        "  - {id: Path, op: sketch3d, entities: [{type: polyline, points: [[0, 0, 0], [100, 0, 0], [100, 50, 20]], fillet: 5}, {type: centerline, start: [0, 0, 0], end: [0, 0, 10]}]}\n"
        "  - {id: Normal, op: plane, type: normal_to_curve, references: [{segment: {of: Path, index: 0}}, {vertex: [0, 0, 0]}]}\n"
    )
    (call,) = steps["Path"].calls
    assert call.target == "sketch3d.create_sketch3d"
    assert steps["Path"].kind == "sketch"
    assert steps["Path"].result_key == "sketch"
    polyline = call.kwargs["entities"][0]
    assert polyline["points"][2] == [pytest.approx(0.1), pytest.approx(0.05), pytest.approx(0.02)]
    assert polyline["fillet"] == pytest.approx(0.005)
    refs = steps["Normal"].calls[0].kwargs["references"]
    assert refs[0] == {"segment": SelectorArg("references.0"), "sketch": RefName("Path")}
    assert "Path" in nodes["Normal"].deps


@pytest.mark.parametrize(
    ("feature", "fragment"),
    [
        ("{id: X, op: plane, type: angle, references: [front, {vertex: [0, 0, 0]}]}", "angle"),
        ("{id: X, op: plane, type: midplane}", "references"),
        ("{id: X, op: point, references: [front]}", "type"),
        ("{id: X, op: axis, between: [front, right], references: [front]}", "exactly one"),
        ("{id: X, op: coordinate_system, origin: front, at: [0, 0, 0]}", "not both"),
        ("{id: X, op: sketch3d, entities: [{type: circle, at: [0, 0, 0]}]}", "Unknown 3D entity"),
        ("{id: X, op: sketch3d, entities: [{type: line, start: [0, 0], end: [1, 1, 1]}]}", "[x, y, z]"),
        (
            "{id: X, op: plane, type: parallel, references: [{face: {select: top}, edge: {select: top}}]}",
            "reference",
        ),
    ],
)
def test_invalid_reference_plans(feature, fragment):
    error = error_of(f"  - {feature}\n")
    text = error.message + str(error.details)
    assert fragment in text


# ---------------------------------------------------------------------------
# ops against the fakes
# ---------------------------------------------------------------------------


def _part():
    from fakes import FakePart, box_body

    return FakePart(bodies=[box_body()])  # 80 x 60 x 10 mm


def _recording(doc, method: str, base: str, type_name: str, *, many: int = 0):
    seen = []

    def create(*args):
        seen.append((args, [(entity, mark) for entity, mark in doc.SelectionManager.items]))
        if many:
            return tuple(doc.new_feature(base, type_name) for _ in range(many))
        return doc.new_feature(base, type_name)

    doc.FeatureManager.handle(method, create)
    return seen


def test_angle_plane_selects_references_with_marks(sw):
    from solidworks_mcp.ops import refgeom

    doc = _part()
    seen = _recording(doc, "InsertRefPlane", "Plane", "RefPlane")
    session = sw(doc)
    top = 3  # box_body face order: -Z, +Z, -Y, +Y, -X, +X
    data = session.com.call(
        refgeom.create,
        session,
        "plane",
        reference_type="angle",
        references=[{"face": top}, {"edge": 0}],
        angle=30,
    )
    assert data["feature"] == "Plane4"
    assert data["constraints"] == ["angle", "coincident"]
    ((args, selected),) = seen
    assert args[:4] == (16, pytest.approx(math.radians(30)), 4, 0.0)
    assert args[4:] == (0, 0)
    assert [mark for _entity, mark in selected] == [0, 1]


def test_offset_plane_by_name_flips_negative_distance(sw):
    from solidworks_mcp.ops import features

    doc = _part()
    seen = _recording(doc, "InsertRefPlane", "Plane", "RefPlane")
    session = sw(doc)
    data = session.com.call(
        features.add_reference_geometry,
        session,
        "plane",
        base_plane="Top Plane",
        offset=-5,
        unit="mm",
        reference_type="offset",
    )
    assert data["reference_type"] == "offset"
    ((args, _selected),) = seen
    assert args[0] == 8 | 256
    assert args[1] == pytest.approx(0.005)


def test_unknown_reference_name_is_an_error(sw):
    from solidworks_mcp.ops import refgeom

    session = sw(_part())
    with pytest.raises(ToolError) as info:
        session.com.call(refgeom.create, session, "axis", reference_type="edge", references=["Nope"])
    assert info.value.code == "ENTITY_NOT_FOUND"


def test_on_edge_points_evenly_spaced(sw):
    from solidworks_mcp.ops import refgeom

    doc = _part()
    seen = _recording(doc, "InsertReferencePoint", "Point", "RefPoint", many=3)
    session = sw(doc)
    data = session.com.call(
        refgeom.create, session, "point", reference_type="on_edge", references=[{"edge": 0}], count=3
    )
    ((args, _selected),) = seen
    assert args == (2, 2, 0.0, 3)
    assert data["points"] == ["Point1", "Point2", "Point3"]


def test_coordinate_system_marks_and_numeric(sw):
    from solidworks_mcp.ops import refgeom

    doc = _part()
    seen = _recording(doc, "InsertCoordinateSystem", "Coordinate System", "CoordSys")
    numeric = _recording(doc, "CreateCoordinateSystemUsingNumericalValues", "Coordinate System", "CoordSys")
    session = sw(doc)
    session.com.call(
        refgeom.create,
        session,
        "coordinate_system",
        references=[{"edge": 0, "role": "x"}, {"face": 1, "role": "z"}],
        axis_flip=[True, False, False],
    )
    ((args, selected),) = seen
    assert args == (True, False, False)
    assert [mark for _entity, mark in selected] == [2, 8]
    session.com.call(
        refgeom.create, session, "coordinate_system", point=[50, 0, 0], rotation=[0, 0, 90], unit="mm"
    )
    ((args, _selected),) = numeric
    assert args[:5] == (True, pytest.approx(0.05), 0.0, 0.0, True)
    assert args[7] == pytest.approx(math.pi / 2)
    with pytest.raises(ToolError) as info:
        session.com.call(refgeom.create, session, "coordinate_system", references=[{"edge": 0}])
    assert info.value.code == "INVALID_PARAMETER"


def test_select_entity_repairs_a_dropped_mark(sw):
    doc = _part()
    session = sw(doc)
    face = doc.bodies[0].faces[0]

    def select_without_mark(append, data):
        doc._select(face, append, 0)
        return True

    face.Select4 = select_without_mark
    assert session.com.call(selection.select_entity, face, True, 4, doc)
    assert doc.SelectionManager.items[-1][1] == 4


def test_sketch3d_builds_polyline_fillets_and_closes(sw):
    from solidworks_mcp.ops import sketch3d

    doc = _part()
    picked = []

    def select(name, kind, x, y, z, append, mark, callout, option):
        picked.append((kind, (x, y, z)))
        doc._select(object(), append, mark)
        return True

    doc.Extension.handle("SelectByID2", select)
    session = sw(doc)
    data = session.com.call(
        sketch3d.create_sketch3d,
        session,
        [
            {"type": "polyline", "points": [[0, 0, 0], [100, 0, 0], [100, 50, 0]], "fillet": 10},
            {"type": "centerline", "start": [0, 0, 0], "end": [0, 0, 50]},
            {"type": "arc", "start": [0, 0, 0], "mid": [5, 5, 0], "end": [10, 0, 0]},
            {"type": "spline", "points": [[0, 0, 0], [10, 10, 10], [20, 0, 20]]},
            {"type": "point", "at": [1, 2, 3]},
        ],
        unit="mm",
    )
    assert data == {"sketch": "3DSketch1", "entities": 5, "segments": 5, "fillets": 1}
    assert picked == [("SKETCHPOINT", (pytest.approx(0.1), 0.0, 0.0))]
    manager = doc.SketchManager
    assert manager.ActiveSketch is None
    assert manager.AddToDB is False
    assert manager.called("CreateFillet") == [(pytest.approx(0.01), 1)]
    sketch = doc.find("3DSketch1")
    centerline = [s for s in sketch.segments if s.kind == "line"][2]
    assert centerline.ConstructionGeometry is True
    # Create3PointArc takes start, end, then the point on the arc.
    assert manager.called("Create3PointArc")[0][3:6] == (pytest.approx(0.01), 0.0, 0.0)


def test_sketch3d_failure_removes_the_partial_sketch(sw):
    from solidworks_mcp.ops import sketch3d

    doc = _part()
    doc.SketchManager.fail("CreateLine", returns=None)
    session = sw(doc)
    with pytest.raises(ToolError) as info:
        session.com.call(
            sketch3d.create_sketch3d,
            session,
            [{"type": "line", "start": [0, 0, 0], "end": [1, 1, 1]}],
            unit="mm",
        )
    assert info.value.code == "SKETCH_ENTITY_FAILED"
    assert doc.find("3DSketch1") is None
    assert doc.SketchManager.ActiveSketch is None
