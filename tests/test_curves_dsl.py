"""The ``curve`` op (xyz_points, reference_points, helix, spiral, split_line, projected,
composite): compile shapes, RefName / SelectorArg wiring, validation, the generated
reference and a dry run of a helix-and-sweep plan. ``ops/curves.py`` is never called for
real here; the tests monkeypatch it."""

# ruff: noqa: E501, PT018 -- one-line YAML plan fragments and compact assertions read best unwrapped

from __future__ import annotations

import json

import pytest

from solidworks_mcp import dsl
from solidworks_mcp.dsl.describe import EXAMPLES, GROUPS, describe
from solidworks_mcp.dsl.errors import DslError
from solidworks_mcp.dsl.selectors import Selector
from solidworks_mcp.dsl.steps import TARGETS, RefName, SelectorArg
from solidworks_mcp.execution import runner
from solidworks_mcp.execution.checkpoint import DONE, ExecutionRecord
from solidworks_mcp.ops import curves

HEAD = "version: 1\ndocument: {mode: active}\nunits: mm\nfeatures:\n"
BASE = (
    "  - {id: Base_Sketch, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 20}]}\n"
    "  - {id: Path_Sketch, op: sketch, plane: front, entities: [{type: line, x1: 0, y1: 0, x2: 50, y2: 0}, {type: line, x1: 50, y1: 0, x2: 50, y2: 40}]}\n"
    "  - {id: Other_Sketch, op: sketch, plane: right, entities: [{type: line, x1: 0, y1: 0, x2: 0, y2: 30}]}\n"
    "  - {id: Block_Sketch, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}\n"
    "  - {id: Block, op: extrude, profile: Block_Sketch, depth: 20}\n"
    "  - {id: Ref_A, op: point, at: [0, 0, 0]}\n"
    "  - {id: Ref_B, op: point, at: [10, 0, 0]}\n"
)
CURVE_CALL = "curves.create_curve"
KWARGS = (
    "points",
    "closed",
    "reference_points",
    "sketch",
    "defined_by",
    "pitch",
    "height",
    "revolutions",
    "start_angle",
    "clockwise",
    "reverse",
    "taper_angle",
    "taper_outward",
    "split_kind",
    "faces",
    "second_sketch",
    "project_kind",
    "bodies",
    "segments",
    "edges",
    "single_direction",
)


def curve(body: str, node_id: str = "C") -> str:
    return BASE + f"  - {{id: {node_id}, op: curve, {body}}}\n"


def prepared(features: str):
    ir, steps = dsl.prepare(HEAD + features)
    return {n.id: n for n in ir.nodes}, {s.node_id: s for s in steps}


def error_of(features: str) -> DslError:
    with pytest.raises(DslError) as error:
        dsl.prepare(HEAD + features)
    return error.value


def problem_text(error: DslError) -> str:
    found = error.details.get("problems") if error.details else None
    return (
        " ".join(f"{p.get('path', '')} {p['message']}" for p in found)
        if found
        else f"{error.path} {error.message}"
    )


def call_of(body: str):
    _, steps = prepared(curve(body))
    (call,) = [c for c in steps["C"].calls if c.target == CURVE_CALL]
    return call


def only(kwargs: dict, **expected) -> None:
    """``kwargs`` is all None except what ``expected`` names."""
    assert set(KWARGS) <= set(kwargs)
    for name in KWARGS:
        assert kwargs[name] == expected.get(name), name


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------


def test_the_target_is_registered_in_both_tables():
    assert CURVE_CALL in TARGETS and CURVE_CALL in runner.TARGETS
    assert runner.TARGETS[CURVE_CALL] is curves.create_curve
    assert set(TARGETS) == set(runner.TARGETS)


def test_the_op_has_an_example_and_a_group():
    assert GROUPS["curves"] == ("curve",)
    assert "curve" in EXAMPLES


def test_the_example_is_valid_in_a_plan():
    plan = BASE + f"  - {EXAMPLES['curve'].replace('Spring_Base', 'Base_Sketch')}\n"
    ir, steps = dsl.prepare(HEAD + plan)
    assert ir.ordered_nodes()[-1].id == "Spring_Helix"
    assert steps[-1].result_key == "feature" and steps[-1].kind == "feature"


# ---------------------------------------------------------------------------
# compile shapes
# ---------------------------------------------------------------------------


def test_xyz_points_converts_to_metres():
    kw = call_of("type: xyz_points, points: [[0, 0, 0], [10, 5, 20], [30, '2in', 40]], closed: true").kwargs
    assert kw["curve_type"] == "xyz_points" and kw["unit"] == "m"
    assert kw["points"][0] == [0, 0, 0]
    assert kw["points"][1] == pytest.approx([0.01, 0.005, 0.02])
    assert kw["points"][2] == pytest.approx([0.03, 0.0508, 0.04])
    assert kw["closed"] is True
    assert all(kw[n] is None for n in KWARGS if n not in ("points", "closed"))


def test_reference_points_compile_to_a_refname_list():
    nodes, steps = prepared(curve("type: reference_points, through: [Ref_A, Ref_B, 'Point7']"))
    (call,) = [c for c in steps["C"].calls if c.target == CURVE_CALL]
    only(call.kwargs, reference_points=[RefName("Ref_A"), RefName("Ref_B"), RefName("Point7")])
    assert call.kwargs["curve_type"] == "reference_points"
    assert {"Ref_A", "Ref_B"} <= set(nodes["C"].deps)  # plan ids order the curve after the points
    assert "Point7" not in nodes["C"].deps  # an existing name passes through


def test_helix_pitch_and_revolutions_is_inferred_and_scaled():
    kw = call_of(
        "type: helix, sketch: Base_Sketch, pitch: 8, revolutions: 10, start_angle: 45, clockwise: false, reverse: true"
    ).kwargs
    only(
        kw,
        sketch=RefName("Base_Sketch"),
        defined_by="pitch_revolution",
        pitch=pytest.approx(0.008),
        revolutions=10,
        start_angle=45,
        clockwise=False,
        reverse=True,
    )
    assert kw["curve_type"] == "helix"


@pytest.mark.parametrize(
    ("body", "defined_by", "given"),
    [
        ("pitch: 5, revolutions: 4", "pitch_revolution", {"pitch": 0.005, "revolutions": 4}),
        ("height: 40, revolutions: 4", "height_revolution", {"height": 0.04, "revolutions": 4}),
        ("height: 40, pitch: 5", "height_pitch", {"height": 0.04, "pitch": 0.005}),
        ("defined_by: height_pitch, height: 40, pitch: 5", "height_pitch", {"height": 0.04, "pitch": 0.005}),
    ],
)
def test_helix_definitions(body, defined_by, given):
    kw = call_of(f"type: helix, sketch: Base_Sketch, {body}").kwargs
    assert kw["defined_by"] == defined_by
    for name in ("pitch", "height", "revolutions"):
        assert kw[name] == pytest.approx(given[name]) if name in given else kw[name] is None


def test_helix_taper_keeps_degrees():
    kw = call_of(
        "type: helix, sketch: Base_Sketch, pitch: 5, revolutions: 4, taper_angle: 7.5, taper_outward: true"
    ).kwargs
    assert kw["taper_angle"] == 7.5 and kw["taper_outward"] is True


def test_spiral_has_no_defined_by():
    kw = call_of("type: spiral, sketch: Base_Sketch, pitch: 3, revolutions: 5, clockwise: true").kwargs
    only(
        kw,
        sketch=RefName("Base_Sketch"),
        pitch=pytest.approx(0.003),
        revolutions=5,
        clockwise=True,
    )
    assert kw["curve_type"] == "spiral" and kw["defined_by"] is None


def test_split_line_projection_wires_sketch_and_faces():
    nodes, steps = prepared(
        curve(
            "type: split_line, kind: projection, sketch: Other_Sketch, faces: {of: Block, select: front, count: all}, single_direction: true, reverse: false"
        )
    )
    (call,) = [c for c in steps["C"].calls if c.target == CURVE_CALL]
    only(
        call.kwargs,
        split_kind="projection",
        sketch=RefName("Other_Sketch"),
        faces=SelectorArg("faces", many=True),
        single_direction=True,
        reverse=False,
    )
    assert nodes["C"].selectors["faces"].kind == "faces" and nodes["C"].selectors["faces"].of == "Block"
    assert {"Other_Sketch", "Block"} <= set(nodes["C"].deps)


def test_split_line_silhouette_puts_the_direction_plane_in_the_sketch_slot():
    kw = call_of(
        "type: split_line, kind: silhouette, direction: 'Top Plane', faces: {of: Block, type: planar, count: all}"
    ).kwargs
    only(kw, split_kind="silhouette", sketch=RefName("Top Plane"), faces=SelectorArg("faces", many=True))


def test_split_line_silhouette_direction_may_be_a_plane_op():
    nodes, _ = prepared(
        BASE
        + "  - {id: Pull_Plane, op: plane, base: top, offset: 5}\n"
        + "  - {id: C, op: curve, type: split_line, kind: silhouette, direction: Pull_Plane, faces: {of: Block, count: all, type: planar}}\n"
    )
    assert "Pull_Plane" in nodes["C"].deps


def test_split_line_intersection_takes_bodies_and_faces():
    nodes, steps = prepared(
        curve(
            "type: split_line, kind: intersection, bodies: {of: Block, count: all}, faces: {of: Block, select: top}"
        )
    )
    (call,) = [c for c in steps["C"].calls if c.target == CURVE_CALL]
    only(
        call.kwargs,
        split_kind="intersection",
        bodies=SelectorArg("bodies", many=True),
        faces=SelectorArg("faces", many=True),
    )
    assert nodes["C"].selectors["bodies"].kind == "bodies"


def test_projected_sketch_on_faces():
    kw = call_of(
        "type: projected, kind: sketch_on_faces, sketch: Other_Sketch, faces: {of: Block, select: front}, reverse: true"
    ).kwargs
    only(
        kw,
        project_kind="sketch_on_faces",
        sketch=RefName("Other_Sketch"),
        faces=SelectorArg("faces", many=True),
        reverse=True,
    )
    assert kw["split_kind"] is None


def test_projected_sketch_on_sketch():
    kw = call_of(
        "type: projected, kind: sketch_on_sketch, sketch: Other_Sketch, second_sketch: Path_Sketch"
    ).kwargs
    only(
        kw,
        project_kind="sketch_on_sketch",
        sketch=RefName("Other_Sketch"),
        second_sketch=RefName("Path_Sketch"),
    )


def test_composite_segment_groups_each_name_their_sketch():
    nodes, steps = prepared(
        curve(
            "type: composite, segments: [{of: Path_Sketch}, {of: Other_Sketch, count: 1, near: [0, 10, 0]}], edges: {of: Block, type: straight, count: all}"
        )
    )
    (call,) = [c for c in steps["C"].calls if c.target == CURVE_CALL]
    only(
        call.kwargs,
        segments=[
            {"sketch": RefName("Path_Sketch"), "segments": SelectorArg("segments.0", many=True)},
            {"sketch": RefName("Other_Sketch"), "segments": SelectorArg("segments.1", many=True)},
        ],
        edges=SelectorArg("edges", many=True),
    )
    node = nodes["C"]
    assert node.selectors["segments.0"] == Selector(kind="segments", of="Path_Sketch", count="all")
    second = node.selectors["segments.1"]
    assert (second.kind, second.of, second.count) == ("segments", "Other_Sketch", 1)
    assert {"Path_Sketch", "Other_Sketch", "Block"} <= set(node.deps)


def test_composite_from_edges_only():
    kw = call_of("type: composite, edges: {of: Block, type: straight, count: 3}").kwargs
    only(kw, edges=SelectorArg("edges", many=True))


def test_a_curve_closes_an_open_sketch_first_and_creates_a_feature():
    _, steps = dsl.prepare(
        HEAD + BASE + "  - {id: C, op: curve, type: spiral, sketch: Base_Sketch, pitch: 2, revolutions: 3}\n"
    )
    step = next(s for s in steps if s.node_id == "C")
    assert [c.target for c in step.calls] == [CURVE_CALL]  # the extrude and points closed the last sketch
    plan = (
        "  - {id: Spiral_Base, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 5}]}\n"
        "  - {id: Spiral, op: curve, type: spiral, sketch: Spiral_Base, pitch: 2, revolutions: 3}\n"
    )
    _, steps = dsl.prepare(HEAD + plan)
    spiral = next(s for s in steps if s.node_id == "Spiral")
    assert [c.target for c in spiral.calls] == ["sketches.exit_sketch", CURVE_CALL]
    assert spiral.result_call == 1 and spiral.result_key == "feature"


def test_lengths_follow_plan_units_and_parameters():
    head = "version: 1\ndocument: {mode: active}\nunits: in\nparameters: {p: 0.5}\nfeatures:\n"
    plan = (
        BASE
        + "  - {id: C, op: curve, type: helix, sketch: Base_Sketch, pitch: $p, height: 2, defined_by: height_pitch}\n"
    )
    _, steps = dsl.prepare(head + plan)
    kw = next(s for s in steps if s.node_id == "C").calls[-1].kwargs
    assert kw["pitch"] == pytest.approx(0.0127) and kw["height"] == pytest.approx(0.0508)


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------

HELIX = "type: helix, sketch: Base_Sketch"


@pytest.mark.parametrize(
    ("body", "needle"),
    [
        # xyz_points / reference_points
        ("type: xyz_points", "needs points"),
        ("type: xyz_points, points: [[0, 0, 0]]", "at least two"),
        ("type: xyz_points, points: [[0, 0, 0], [1, 2]]", "[x, y, z]"),
        ("type: xyz_points, points: [[0, 0, 0], [1, 2, 3]], closed: true", "at least three"),
        ("type: xyz_points, points: [[0, 0, 0], [1, 2, 3]], through: [A, B]", "through does not apply"),
        ("type: reference_points", "needs through"),
        ("type: reference_points, through: [Ref_A]", "at least two"),
        ("type: reference_points, through: [Ref_A, '']", "empty"),
        (
            "type: reference_points, through: [Ref_A, Ref_B], points: [[0, 0, 0], [1, 1, 1]]",
            "points does not apply",
        ),
        # helix
        ("type: helix, pitch: 5, revolutions: 3", "needs sketch"),
        (HELIX, "defined by two of"),
        (f"{HELIX}, pitch: 5", "defined by two of"),
        (f"{HELIX}, pitch: 5, height: 40, revolutions: 4", "over-define"),
        (
            f"{HELIX}, defined_by: pitch_revolution, pitch: 5",
            "needs pitch + revolutions (missing revolutions)",
        ),
        (f"{HELIX}, defined_by: height_revolution, height: 40", "missing revolutions"),
        (f"{HELIX}, defined_by: height_pitch, pitch: 5", "missing height"),
        (
            f"{HELIX}, defined_by: pitch_revolution, pitch: 5, revolutions: 3, height: 40",
            "does not take height",
        ),
        (f"{HELIX}, defined_by: spring, pitch: 5, revolutions: 3", "defined_by"),
        (f"{HELIX}, pitch: 5, revolutions: 3, taper_outward: true", "taper_outward needs taper_angle"),
        (f"{HELIX}, pitch: 0, revolutions: 3", "above 0"),
        (f"{HELIX}, pitch: 5, revolutions: -1", "above 0"),
        (f"{HELIX}, pitch: 5, revolutions: 3, taper_angle: -5", "above 0"),
        (f"{HELIX}, pitch: 5, revolutions: 3, closed: true", "closed does not apply to a helix"),
        (f"{HELIX}, pitch: 5, revolutions: 3, clockwise: 1", "clockwise"),
        # spiral
        ("type: spiral, sketch: Base_Sketch, revolutions: 3", "needs pitch"),
        ("type: spiral, sketch: Base_Sketch, pitch: 3", "needs revolutions"),
        ("type: spiral, pitch: 3, revolutions: 3", "needs sketch"),
        (
            "type: spiral, sketch: Base_Sketch, pitch: 3, revolutions: 3, height: 20",
            "height does not apply to a spiral",
        ),
        (
            "type: spiral, sketch: Base_Sketch, pitch: 3, revolutions: 3, taper_angle: 5, defined_by: height_pitch",
            "do not apply to a spiral",
        ),
        # split_line
        ("type: split_line, sketch: Other_Sketch, faces: {of: Block}", "needs kind"),
        ("type: split_line, kind: sketch_on_faces, sketch: Other_Sketch", "not a split_line kind"),
        ("type: split_line, kind: bevel", "kind"),
        ("type: split_line, kind: projection, faces: {of: Block}", "needs sketch"),
        ("type: split_line, kind: projection, sketch: Other_Sketch", "needs faces"),
        (
            "type: split_line, kind: projection, sketch: Other_Sketch, faces: {of: Block}, direction: Front",
            "direction does not apply to split_line kind projection",
        ),
        ("type: split_line, kind: silhouette, faces: {of: Block}", "needs direction"),
        (
            "type: split_line, kind: silhouette, direction: Front, faces: {of: Block}, single_direction: true",
            "single_direction does not apply",
        ),
        (
            "type: split_line, kind: silhouette, direction: Front, faces: {of: Block}, sketch: Other_Sketch",
            "sketch does not apply",
        ),
        ("type: split_line, kind: intersection", "faces and/or bodies"),
        ("type: split_line, kind: intersection, faces: {of: Block}, reverse: true", "reverse does not apply"),
        (
            "type: split_line, kind: projection, sketch: Other_Sketch, faces: {of: Block}, second_sketch: Path_Sketch",
            "second_sketch",
        ),
        # projected
        ("type: projected, sketch: Other_Sketch, faces: {of: Block}", "needs kind"),
        (
            "type: projected, kind: projection, sketch: Other_Sketch, faces: {of: Block}",
            "not a projected kind",
        ),
        ("type: projected, kind: sketch_on_faces, sketch: Other_Sketch", "needs faces"),
        ("type: projected, kind: sketch_on_faces, faces: {of: Block}", "needs sketch"),
        (
            "type: projected, kind: sketch_on_faces, sketch: Other_Sketch, faces: {of: Block}, second_sketch: Path_Sketch",
            "second_sketch does not apply",
        ),
        ("type: projected, kind: sketch_on_sketch, sketch: Other_Sketch", "needs second_sketch"),
        (
            "type: projected, kind: sketch_on_sketch, sketch: Other_Sketch, second_sketch: Path_Sketch, faces: {of: Block}",
            "faces does not apply",
        ),
        (
            "type: projected, kind: sketch_on_sketch, sketch: Other_Sketch, second_sketch: Path_Sketch, reverse: true",
            "reverse does not apply",
        ),
        # composite
        ("type: composite", "segments"),
        ("type: composite, segments: []", "at least one"),
        ("type: composite, segments: [{select: top}]", "needs of"),
        ("type: composite, segments: [{of: Path_Sketch, direction: up}]", "Unknown direction"),
        ("type: composite, segments: [7]", "valid dictionary"),
        ("type: composite, segments: [{of: Path_Sketch}], pitch: 4", "pitch does not apply to a composite"),
        # the type itself
        ("type: bezier", "type"),
        ("sketch: Base_Sketch", "type"),
        (f"{HELIX}, pitch: 5, revolutions: 3, colour: red", "Unknown field"),
    ],
)
def test_curve_rejects_bad_input(body, needle):
    problems = problem_text(error_of(curve(body)))
    assert needle in problems, problems


def test_a_helix_sketch_must_be_a_sketch():
    error = error_of(curve("type: helix, sketch: Block, pitch: 5, revolutions: 3"))
    assert error.code == "DSL_REFERENCE_KIND" and "needs 'Block' to be a sketch" in error.message


def test_a_second_sketch_must_be_a_sketch():
    error = error_of(
        curve("type: projected, kind: sketch_on_sketch, sketch: Other_Sketch, second_sketch: Ref_A")
    )
    assert error.code == "DSL_REFERENCE_KIND" and "'Ref_A' to be a sketch" in error.message


def test_an_unknown_sketch_is_an_undefined_reference():
    error = error_of(curve("type: helix, sketch: Nowhere, pitch: 5, revolutions: 3"))
    assert error.code == "DSL_UNDEFINED_REFERENCE"


def test_composite_segments_must_come_from_a_sketch():
    error = error_of(curve("type: composite, segments: [{of: Block}]"))
    assert error.code == "DSL_REFERENCE_KIND" and "not a sketch" in error.message


def test_geometry_selectors_must_come_from_a_solid_feature():
    error = error_of(
        curve(
            "type: split_line, kind: projection, sketch: Other_Sketch, faces: {of: Path_Sketch, select: top}"
        )
    )
    assert error.code == "DSL_REFERENCE_KIND" and "no faces" in error.message


def test_curve_applies_to_parts_only():
    head = "version: 1\ndocument: {type: assembly, mode: active}\nunits: mm\nfeatures:\n"
    with pytest.raises(DslError) as error:
        dsl.prepare(head + "  - {id: C, op: curve, type: xyz_points, points: [[0, 0, 0], [1, 1, 1]]}\n")
    assert error.value.code == "DSL_UNSUPPORTED_OP"


# ---------------------------------------------------------------------------
# describe and the generated reference
# ---------------------------------------------------------------------------


def test_describe_lists_the_curves_group_and_fields():
    assert set(describe()["ops"]["curves"]) == {"curve"}
    info = describe(["curve"])["ops"]["curve"]
    fields = info["fields"]
    assert info["documents"] == ["part"] and info["creates"] == "feature"
    assert fields["type"]["required"] and fields["type"]["type"] == "|".join(curves.CURVE_TYPES)
    assert fields["defined_by"]["type"] == "|".join(curves.HELIX_DEFINED_BY)
    assert fields["kind"]["type"] == "|".join(curves.SPLIT_KINDS + curves.PROJECT_KINDS)
    assert fields["pitch"]["unit"] == "plan units" and fields["start_angle"]["unit"] == "degrees"
    assert fields["faces"]["type"] == "face selector" and fields["bodies"]["type"] == "body selector"
    assert fields["edges"]["type"] == "edge selector"
    assert set(info["types"]) == set(curves.CURVE_TYPES)
    assert info["example"] == EXAMPLES["curve"]


def test_the_tool_serves_the_curve_op():
    from solidworks_mcp import server

    out = json.loads(server.describe_cad_ops(ops=["curve"]))
    assert "curve" in json.dumps(out) and "helix" in json.dumps(out)


def test_the_reference_file_is_generated():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import gen_skill_refs

    text = gen_skill_refs.render_all()["curve-ops.md"]
    assert "## `curve`" in text
    for word in (*curves.CURVE_TYPES, *curves.HELIX_DEFINED_BY, *curves.SPLIT_KINDS, *curves.PROJECT_KINDS):
        assert word in text


# ---------------------------------------------------------------------------
# the runner resolves refs and selectors
# ---------------------------------------------------------------------------


def _record(ir, **names):
    record = ExecutionRecord.new(ir.plan_id, [(n.id, n.node_hash) for n in ir.ordered_nodes()])
    for node_id, name in names.items():
        record.nodes[node_id].status = DONE
        record.nodes[node_id].sw_name = name
    return record


def test_the_runner_resolves_composite_segment_groups(monkeypatch):
    ir, steps = dsl.prepare(
        HEAD
        + curve(
            "type: composite, segments: [{of: Path_Sketch}, {of: Other_Sketch, count: 1, near: [0, 10, 0]}], edges: {of: Block, type: straight, count: all}"
        )
    )
    node = ir.node("C")
    step = next(s for s in steps if s.node_id == "C")
    record = _record(ir, Path_Sketch="Sketch2", Block="Boss-Extrude1")
    asked = []

    def fake_resolve(session, selector, features, *, label):
        asked.append((selector.kind, selector.of, label))
        return {"C.segments.0": [0, 1], "C.segments.1": [5], "C.edges": [2, 3, 4]}[label]

    monkeypatch.setattr(runner.resolve, "resolve", fake_resolve)
    kwargs = runner.Runner(None, None)._materialize(step.calls[-1], node, record)

    assert kwargs["segments"] == [
        {"sketch": "Sketch2", "segments": [0, 1]},  # a plan id resolves to the tree name
        {"sketch": "Other_Sketch", "segments": [5]},  # anything else passes through
    ]
    assert kwargs["edges"] == [2, 3, 4]
    assert kwargs["curve_type"] == "composite" and kwargs["unit"] == "m"
    assert kwargs["faces"] is None and kwargs["sketch"] is None
    assert asked == [
        ("segments", "Path_Sketch", "C.segments.0"),
        ("segments", "Other_Sketch", "C.segments.1"),
        ("edges", "Block", "C.edges"),
    ]


def test_the_runner_resolves_sketch_names_and_face_indices(monkeypatch):
    ir, steps = dsl.prepare(
        HEAD
        + curve(
            "type: projected, kind: sketch_on_faces, sketch: Other_Sketch, faces: {of: Block, select: front, count: all}"
        )
    )
    record = _record(ir, Other_Sketch="Sketch3", Block="Boss-Extrude1")
    monkeypatch.setattr(runner.resolve, "resolve", lambda *a, **k: [4, 7])
    step = next(s for s in steps if s.node_id == "C")
    kwargs = runner.Runner(None, None)._materialize(step.calls[-1], ir.node("C"), record)
    assert kwargs["sketch"] == "Sketch3" and kwargs["faces"] == [4, 7]
    assert kwargs["project_kind"] == "sketch_on_faces" and kwargs["split_kind"] is None


def test_the_runner_resolves_reference_point_names(monkeypatch):
    ir, steps = dsl.prepare(HEAD + curve("type: reference_points, through: [Ref_A, Ref_B, Point9]"))
    record = _record(ir, Ref_A="Point1", Ref_B="Point2")
    step = next(s for s in steps if s.node_id == "C")
    kwargs = runner.Runner(None, None)._materialize(step.calls[-1], ir.node("C"), record)
    assert kwargs["reference_points"] == ["Point1", "Point2", "Point9"]


def test_a_helix_runs_end_to_end_against_a_stubbed_op(monkeypatch):
    """Runner.run with the curve op stubbed and COM faked: the stub sees tree names and metres."""
    from solidworks_mcp.execution.checkpoint import CheckpointStore

    plan = (
        "  - {id: Coil_Base, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 20}]}\n"
        "  - {id: Coil_Helix, op: curve, type: helix, sketch: Coil_Base, pitch: 8, revolutions: 10}\n"
    )
    ir, steps = dsl.prepare(HEAD + plan)
    seen = []

    def stub(session, curve_type, **kw):
        seen.append((curve_type, kw))
        return {"feature": "Helix/Spiral1", "curve_type": curve_type, "api": "InsertHelix"}

    monkeypatch.setitem(runner.TARGETS, CURVE_CALL, stub)
    monkeypatch.setitem(runner.TARGETS, "sketches.create_sketch", lambda session, **kw: {"sketch": "Sketch1"})
    monkeypatch.setitem(runner.TARGETS, "sketches.add_entities", lambda session, **kw: {})
    monkeypatch.setitem(runner.TARGETS, "sketches.exit_sketch", lambda session, **kw: {})

    class Doc:
        def GetTitle(self):
            return "Part1"

        def GetPathName(self):
            return ""

    class Com:
        def call(self, func, *args, **kwargs):
            return func(*args)

    class Session:
        com = Com()

        def active_doc(self):
            return Doc()

        def require_doc(self, kind):
            return Doc()

    monkeypatch.setattr(runner.compat, "last_feature_name", lambda doc: None)
    monkeypatch.setattr(runner.compat, "feature_names", lambda doc: [])
    monkeypatch.setattr(runner.compat, "find_feature", lambda doc, name: None)
    monkeypatch.setattr(runner.Runner, "_rename_closed_sketches", lambda self, ir, record, doc: None)
    monkeypatch.setattr(runner.Runner, "_finish_sketches", lambda self, ir, record: None)

    class Store(CheckpointStore):
        def save(self, record):
            pass

    out = runner.Runner(Session(), Store()).run(ir, steps, verify=False)
    assert out["status"] == "done", out
    ((curve_type, kw),) = seen
    assert curve_type == "helix" and kw["sketch"] == "Sketch1"
    assert kw["pitch"] == pytest.approx(0.008) and kw["revolutions"] == 10
    assert kw["defined_by"] == "pitch_revolution" and kw["unit"] == "m"


# ---------------------------------------------------------------------------
# inspect and dry run
# ---------------------------------------------------------------------------

SPRING = (
    "version: 1\ndocument: {type: part, mode: new, name: Spring}\nunits: mm\nfeatures:\n"
    "  - {id: Coil_Base, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 20}]}\n"
    "  - {id: Coil_Helix, op: curve, type: helix, sketch: Coil_Base, defined_by: height_pitch, height: 60, pitch: 8}\n"
    "  - {id: Wire_Sketch, op: sketch, plane: front, entities: [{type: circle, cx: 20, cy: 0, radius: 1.5}]}\n"
    "  - {id: Coil, op: sweep, profile: Wire_Sketch, path: Coil_Helix}\n"
)


def test_inspect_cad_plan_accepts_a_helix_and_sweep():
    from solidworks_mcp import server

    out = json.loads(server.inspect_cad_plan(SPRING))
    assert out["ok"] and out["data"]["valid"], out
    order = [f["id"] for f in out["data"]["features"]]
    assert order == ["Coil_Base", "Coil_Helix", "Wire_Sketch", "Coil"]
    helix = next(f for f in out["data"]["features"] if f["id"] == "Coil_Helix")
    assert helix["deps"] == ["Coil_Base"]


def test_inspect_reports_every_curve_problem_at_once():
    from solidworks_mcp import server

    plan = (
        HEAD
        + BASE
        + "  - {id: A, op: curve, type: helix, sketch: Base_Sketch, pitch: 5}\n"
        + "  - {id: B, op: curve, type: split_line, kind: silhouette, faces: {of: Block}}\n"
    )
    out = json.loads(server.inspect_cad_plan(plan))
    problems = out["data"]["problems"] if out["ok"] else out["error"]["details"]["problems"]
    assert {p["path"].split(".")[0] for p in problems} == {"features[7]", "features[8]"}


def test_dry_run_compiles_the_helix_and_sweep_without_solidworks():
    from solidworks_mcp import server

    out = json.loads(server.execute_cad_plan(SPRING, dry_run=True, verbose=True))
    assert out["ok"] and out["status"] == "dry_run", out
    targets = [c["call"] for step in out["compiled"] for c in step["calls"]]
    assert targets == [
        "sketches.create_sketch",
        "sketches.add_entities",
        "sketches.exit_sketch",
        "curves.create_curve",
        "sketches.create_sketch",
        "sketches.add_entities",
        "features.extrude_feature",
    ]
    helix_call = out["compiled"][1]["calls"][1]["args"]
    assert helix_call["curve_type"] == "helix" and helix_call["defined_by"] == "height_pitch"
    assert "Coil_Base" in helix_call["sketch"]
    assert helix_call["height"] == pytest.approx(0.06) and helix_call["pitch"] == pytest.approx(0.008)
    sweep_call = out["compiled"][3]["calls"][0]["args"]
    assert "Coil_Helix" in sweep_call["path_sketch"]


def test_dry_run_of_a_composite_shows_nested_placeholders():
    from solidworks_mcp import server

    plan = (
        HEAD.replace("mode: active", "mode: new")
        + BASE
        + "  - {id: Joined, op: curve, type: composite, segments: [{of: Path_Sketch}], edges: {of: Block, type: straight, count: all}}\n"
    )
    out = json.loads(server.execute_cad_plan(plan, dry_run=True, verbose=True))
    assert out["ok"] and out["status"] == "dry_run", out
    args = out["compiled"][-1]["calls"][-1]["args"]
    (group,) = args["segments"]
    assert group["segments"].startswith("<indices of selector 'segments.0'")
    assert "Path_Sketch" in group["sketch"]
    assert args["edges"].startswith("<indices of selector 'edges'")
