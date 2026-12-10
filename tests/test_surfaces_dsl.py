"""The surface ops (``surface``, ``surface_edit``, ``thicken``): compile shapes, RefName /
SelectorArg wiring, validation, the generated reference and a dry run of an
extrude -> trim -> knit -> thicken plan. ``ops/surfaces.py`` is never called for real here."""

# ruff: noqa: E501, PT018 -- one-line YAML plan fragments and compact assertions read best unwrapped

from __future__ import annotations

import json

import pytest

from solidworks_mcp import dsl
from solidworks_mcp.dsl import ops_surfaces
from solidworks_mcp.dsl.describe import EXAMPLES, GROUPS, describe
from solidworks_mcp.dsl.errors import DslError
from solidworks_mcp.dsl.steps import TARGETS, RefName, SelectorArg
from solidworks_mcp.execution import runner
from solidworks_mcp.execution.checkpoint import DONE, ExecutionRecord
from solidworks_mcp.ops import surfaces

HEAD = "version: 1\ndocument: {mode: active}\nunits: mm\nfeatures:\n"
BASE = (
    "  - {id: Skin_Sketch, op: sketch, plane: front, entities: [{type: circle, cx: 0, cy: 0, radius: 30}]}\n"
    "  - {id: Path_Sketch, op: sketch, plane: top, entities: [{type: line, x1: 0, y1: 0, x2: 50, y2: 0}, {type: line, x1: 50, y1: 0, x2: 50, y2: 40}]}\n"
    "  - {id: Rail_Curve, op: curve, type: composite, segments: [{of: Path_Sketch}]}\n"
    "  - {id: Block_Sketch, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}\n"
    "  - {id: Block, op: extrude, profile: Block_Sketch, depth: 20}\n"
    "  - {id: Sheet_A, op: surface, type: extrude, sketch: Skin_Sketch, depth: 10}\n"
)
CREATE, EDIT, THICKEN = "surfaces.create_surface", "surfaces.edit_surface", "surfaces.thicken"
SURFACE_KWARGS = (
    "surface_type",
    "sketch",
    "profiles",
    "path",
    "guides",
    "axis",
    "angle",
    "depth",
    "end",
    "both_directions",
    "reverse",
    "faces",
    "edges",
    "segments",
    "bodies",
    "distance",
    "plane",
    "ruled_kind",
    "curvature",
    "merge",
    "file_path",
    "unit",
)
EDIT_KWARGS = (
    "edit_type",
    "bodies",
    "faces",
    "edges",
    "tool",
    "tool_bodies",
    "keep_faces",
    "trim_kind",
    "distance",
    "extend_end",
    "extend_kind",
    "replacement_faces",
    "try_solid",
    "gap",
    "fill",
    "reverse",
    "unit",
)
THICKEN_KWARGS = ("bodies", "faces", "thickness", "side", "cut", "fill_volume", "merge", "unit")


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


def call_of(op: str, body: str, target: str):
    _, steps = prepared(BASE + f"  - {{id: X, op: {op}, {body}}}\n")
    (call,) = [c for c in steps["X"].calls if c.target == target]
    return call


def surface(body: str):
    return call_of("surface", body, CREATE)


def edit(body: str):
    return call_of("surface_edit", body, EDIT)


def thicken(body: str):
    return call_of("thicken", body, THICKEN)


def only(kwargs: dict, names: tuple[str, ...], **expected) -> None:
    """``kwargs`` is all None except what ``expected`` names (``unit`` is always ``m``)."""
    assert set(names) <= set(kwargs)
    expected.setdefault("unit", "m")
    for name in names:
        assert kwargs[name] == expected.get(name), name


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------


def test_the_targets_are_registered_in_both_tables():
    for name, func in (
        (CREATE, surfaces.create_surface),
        (EDIT, surfaces.edit_surface),
        (THICKEN, surfaces.thicken),
    ):
        assert name in TARGETS and name in runner.TARGETS
        assert runner.TARGETS[name] is func
    assert set(TARGETS) == set(runner.TARGETS)


def test_the_ops_have_examples_and_a_group():
    assert GROUPS["surfaces"] == ("surface", "surface_edit", "thicken")
    for op in GROUPS["surfaces"]:
        assert op in EXAMPLES


@pytest.mark.parametrize("op", ["surface", "surface_edit", "thicken"])
def test_each_example_is_valid_in_a_plan(op):
    plan = BASE + f"  - {EXAMPLES[op].replace('Skin_Profile', 'Skin_Sketch')}\n"
    ir, steps = dsl.prepare(HEAD + plan)
    assert ir.ordered_nodes()[-1].op == op
    assert steps[-1].result_key == "feature" and steps[-1].kind == "feature"


def test_every_surface_type_has_a_field_set_and_a_variant():
    assert set(ops_surfaces.SURFACE_FIELDS) == set(surfaces.SURFACE_TYPES)
    assert set(ops_surfaces.SURFACE_REQUIRED) == set(surfaces.SURFACE_TYPES)
    assert set(ops_surfaces.EDIT_FIELDS) == set(surfaces.EDIT_TYPES)
    assert set(ops_surfaces.EDIT_REQUIRED) == set(surfaces.EDIT_TYPES)
    spec = dsl.registry.REGISTRY
    assert set(spec["surface"].variants) == set(surfaces.SURFACE_TYPES)
    assert set(spec["surface_edit"].variants) == set(surfaces.EDIT_TYPES)
    for word in ops_surfaces.API_DEPENDENT:
        assert "UNSUPPORTED_CAPABILITY" in spec["surface"].variants[word]


# ---------------------------------------------------------------------------
# surface: compile shapes
# ---------------------------------------------------------------------------


def test_extrude_converts_to_metres_and_wires_the_sketch():
    kw = surface("type: extrude, sketch: Skin_Sketch, depth: '1in', end: mid_plane, reverse: true").kwargs
    only(
        kw,
        SURFACE_KWARGS,
        surface_type="extrude",
        sketch=RefName("Skin_Sketch"),
        depth=pytest.approx(0.0254),
        end="mid_plane",
        reverse=True,
    )


def test_extrude_both_directions():
    kw = surface("type: extrude, sketch: Skin_Sketch, depth: 12, both_directions: true").kwargs
    only(
        kw,
        SURFACE_KWARGS,
        surface_type="extrude",
        sketch=RefName("Skin_Sketch"),
        depth=pytest.approx(0.012),
        both_directions=True,
    )


def test_revolve_keeps_degrees_and_an_existing_axis_name():
    kw = surface("type: revolve, sketch: Skin_Sketch, axis: Axis1, angle: 270").kwargs
    only(
        kw,
        SURFACE_KWARGS,
        surface_type="revolve",
        sketch=RefName("Skin_Sketch"),
        axis=RefName("Axis1"),
        angle=270,
    )


def test_sweep_takes_a_curve_path_and_guides():
    nodes, steps = prepared(
        BASE
        + "  - {id: X, op: surface, type: sweep, profiles: [Skin_Sketch], path: Rail_Curve, guides: [Guide7]}\n"
    )
    (call,) = [c for c in steps["X"].calls if c.target == CREATE]
    only(
        call.kwargs,
        SURFACE_KWARGS,
        surface_type="sweep",
        profiles=[RefName("Skin_Sketch")],
        path=RefName("Rail_Curve"),
        guides=[RefName("Guide7")],
    )
    assert {"Skin_Sketch", "Rail_Curve"} <= set(nodes["X"].deps)  # plan ids order the surface
    assert "Guide7" not in nodes["X"].deps  # an existing name passes through


def test_loft_and_boundary_take_profile_lists():
    kw = surface(
        "type: loft, profiles: [Skin_Sketch, Block_Sketch, Path_Sketch], guides: [Rail_Curve]"
    ).kwargs
    only(
        kw,
        SURFACE_KWARGS,
        surface_type="loft",
        profiles=[RefName("Skin_Sketch"), RefName("Block_Sketch"), RefName("Path_Sketch")],
        guides=[RefName("Rail_Curve")],
    )
    kw = surface("type: boundary, profiles: [Rail_Curve, Skin_Sketch], guides: [Path_Sketch]").kwargs
    only(
        kw,
        SURFACE_KWARGS,
        surface_type="boundary",
        profiles=[RefName("Rail_Curve"), RefName("Skin_Sketch")],
        guides=[RefName("Path_Sketch")],
    )


def test_fill_wires_edge_selectors_and_segment_groups():
    kw = surface(
        "type: fill, edges: {of: Block, type: straight, count: 4}, "
        "segments: [{of: Path_Sketch}, {of: Skin_Sketch, count: 1, near: [0, 30, 0]}], curvature: tangent, merge: false"
    ).kwargs
    only(
        kw,
        SURFACE_KWARGS,
        surface_type="fill",
        edges=SelectorArg("edges", many=True),
        segments=[
            {"sketch": RefName("Path_Sketch"), "segments": SelectorArg("segments.0", many=True)},
            {"sketch": RefName("Skin_Sketch"), "segments": SelectorArg("segments.1", many=True)},
        ],
        curvature="tangent",
        merge=False,
    )


def test_fill_from_segments_only():
    kw = surface("type: fill, segments: [{of: Skin_Sketch}]").kwargs
    only(
        kw,
        SURFACE_KWARGS,
        surface_type="fill",
        segments=[{"sketch": RefName("Skin_Sketch"), "segments": SelectorArg("segments.0", many=True)}],
    )


def test_planar_from_a_sketch_or_edges():
    only(
        surface("type: planar, sketch: Skin_Sketch").kwargs,
        SURFACE_KWARGS,
        surface_type="planar",
        sketch=RefName("Skin_Sketch"),
    )
    only(
        surface("type: planar, edges: {of: Sheet_A, type: circular, count: all}").kwargs,
        SURFACE_KWARGS,
        surface_type="planar",
        edges=SelectorArg("edges", many=True),
    )


def test_offset_faces_use_the_any_faces_space_and_zero_distance_copies():
    nodes, steps = prepared(
        BASE + "  - {id: X, op: surface, type: offset, faces: {of: Sheet_A, count: all}, distance: 0}\n"
    )
    assert nodes["X"].selectors["faces"].kind == "any_faces"
    (call,) = [c for c in steps["X"].calls if c.target == CREATE]
    only(
        call.kwargs,
        SURFACE_KWARGS,
        surface_type="offset",
        faces=SelectorArg("faces", many=True),
        distance=0,
    )
    kw = surface("type: offset, faces: {of: Block, select: front}, distance: 2, reverse: true").kwargs
    assert kw["distance"] == pytest.approx(0.002) and kw["reverse"] is True


def test_edges_use_the_any_edges_space():
    nodes, _ = prepared(
        BASE + "  - {id: X, op: surface, type: ruled, edges: {of: Sheet_A, type: circular}, distance: 10}\n"
    )
    assert nodes["X"].selectors["edges"].kind == "any_edges"


def test_ruled_and_radiate():
    kw = surface(
        "type: ruled, edges: {of: Block, type: straight, count: all}, distance: 15, ruled_kind: normal, angle: 30, reverse: true"
    ).kwargs
    only(
        kw,
        SURFACE_KWARGS,
        surface_type="ruled",
        edges=SelectorArg("edges", many=True),
        distance=pytest.approx(0.015),
        ruled_kind="normal",
        angle=30,
        reverse=True,
    )
    kw = surface("type: radiate, edges: {of: Block, type: straight}, plane: Right Plane, distance: 8").kwargs
    only(
        kw,
        SURFACE_KWARGS,
        surface_type="radiate",
        edges=SelectorArg("edges", many=True),
        plane=RefName("Right Plane"),
        distance=pytest.approx(0.008),
    )


def test_mid_and_flatten():
    only(
        surface("type: mid, faces: {of: Block, select: front, count: 2}").kwargs,
        SURFACE_KWARGS,
        surface_type="mid",
        faces=SelectorArg("faces", many=True),
    )
    only(
        surface(
            "type: flatten, faces: {of: Sheet_A, count: all}, edges: {of: Sheet_A, type: circular}"
        ).kwargs,
        SURFACE_KWARGS,
        surface_type="flatten",
        faces=SelectorArg("faces", many=True),
        edges=SelectorArg("edges", many=True),
    )


def test_api_dependent_types_compile():
    only(
        surface("type: freeform, faces: {of: Sheet_A}, bodies: {type: sheet, count: all}").kwargs,
        SURFACE_KWARGS,
        surface_type="freeform",
        faces=SelectorArg("faces", many=True),
        bodies=SelectorArg("bodies", many=True),
    )
    only(
        surface("type: parting, plane: Front Plane").kwargs,
        SURFACE_KWARGS,
        surface_type="parting",
        plane=RefName("Front Plane"),
    )
    only(
        surface("type: from_mesh, file_path: 'C:/scans/part.stl'").kwargs,
        SURFACE_KWARGS,
        surface_type="from_mesh",
        file_path="C:/scans/part.stl",
    )


def test_a_surface_closes_an_open_sketch_first():
    plan = (
        "  - {id: S, op: sketch, plane: front, entities: [{type: circle, cx: 0, cy: 0, radius: 5}]}\n"
        "  - {id: Skin, op: surface, type: extrude, sketch: S, depth: 5}\n"
    )
    _, steps = dsl.prepare(HEAD + plan)
    skin = next(s for s in steps if s.node_id == "Skin")
    assert [c.target for c in skin.calls] == ["sketches.exit_sketch", CREATE]
    assert skin.result_call == 1 and skin.result_key == "feature"


def test_lengths_follow_plan_units_and_parameters():
    head = "version: 1\ndocument: {mode: active}\nunits: in\nparameters: {d: 0.5}\nfeatures:\n"
    _, steps = dsl.prepare(
        head + BASE + "  - {id: X, op: surface, type: extrude, sketch: Skin_Sketch, depth: $d}\n"
    )
    kw = next(s for s in steps if s.node_id == "X").calls[-1].kwargs
    assert kw["depth"] == pytest.approx(0.0127)


# ---------------------------------------------------------------------------
# surface_edit and thicken: compile shapes
# ---------------------------------------------------------------------------


def test_trim_standard_wires_the_tool_and_keep_faces():
    nodes, steps = prepared(
        BASE
        + "  - {id: X, op: surface_edit, type: trim, tool: Sheet_A, keep_faces: {of: Sheet_A, select: top, count: all}}\n"
    )
    (call,) = [c for c in steps["X"].calls if c.target == EDIT]
    only(
        call.kwargs,
        EDIT_KWARGS,
        edit_type="trim",
        tool=RefName("Sheet_A"),
        keep_faces=SelectorArg("keep_faces", many=True),
    )
    assert nodes["X"].selectors["keep_faces"].kind == "any_faces"
    assert "Sheet_A" in nodes["X"].deps


def test_trim_with_tool_bodies_and_mutual_trim():
    kw = edit(
        "type: trim, trim_kind: standard, tool_bodies: {type: sheet, select: smallest}, keep_faces: {of: Sheet_A}"
    ).kwargs
    only(
        kw,
        EDIT_KWARGS,
        edit_type="trim",
        trim_kind="standard",
        tool_bodies=SelectorArg("tool_bodies", many=True),
        keep_faces=SelectorArg("keep_faces", many=True),
    )
    kw = edit(
        "type: trim, trim_kind: mutual, bodies: {type: sheet, count: all}, keep_faces: {of: Sheet_A, count: all}"
    ).kwargs
    only(
        kw,
        EDIT_KWARGS,
        edit_type="trim",
        trim_kind="mutual",
        bodies=SelectorArg("bodies", many=True),
        keep_faces=SelectorArg("keep_faces", many=True),
    )


def test_untrim_and_extend():
    kw = edit("type: untrim, faces: {of: Sheet_A}, distance: 4").kwargs
    only(
        kw,
        EDIT_KWARGS,
        edit_type="untrim",
        faces=SelectorArg("faces", many=True),
        distance=pytest.approx(0.004),
    )
    kw = edit(
        "type: extend, edges: {of: Sheet_A, type: circular}, distance: 10, extend_end: distance, extend_kind: linear"
    ).kwargs
    only(
        kw,
        EDIT_KWARGS,
        edit_type="extend",
        edges=SelectorArg("edges", many=True),
        distance=pytest.approx(0.01),
        extend_end="distance",
        extend_kind="linear",
    )
    only(
        edit("type: untrim, edges: {of: Sheet_A, type: circular}").kwargs,
        EDIT_KWARGS,
        edit_type="untrim",
        edges=SelectorArg("edges", many=True),
    )


def test_knit_and_gap_units():
    kw = edit("type: knit, bodies: {type: sheet, count: all}, try_solid: true, gap: 0.1").kwargs
    only(
        kw,
        EDIT_KWARGS,
        edit_type="knit",
        bodies=SelectorArg("bodies", many=True),
        try_solid=True,
        gap=pytest.approx(0.0001),
    )


def test_face_and_hole_edits():
    only(
        edit("type: delete_face, faces: {of: Sheet_A, select: top}, fill: true").kwargs,
        EDIT_KWARGS,
        edit_type="delete_face",
        faces=SelectorArg("faces", many=True),
        fill=True,
    )
    only(
        edit("type: replace_face, faces: {of: Block, select: top}, replacement_faces: {of: Sheet_A}").kwargs,
        EDIT_KWARGS,
        edit_type="replace_face",
        faces=SelectorArg("faces", many=True),
        replacement_faces=SelectorArg("replacement_faces", many=True),
    )
    only(
        edit("type: delete_hole, edges: {of: Sheet_A, type: circular, count: all}").kwargs,
        EDIT_KWARGS,
        edit_type="delete_hole",
        edges=SelectorArg("edges", many=True),
    )


def test_cut_by_a_surface_name_or_bodies():
    only(
        edit("type: cut, tool: Sheet_A, reverse: true").kwargs,
        EDIT_KWARGS,
        edit_type="cut",
        tool=RefName("Sheet_A"),
        reverse=True,
    )
    only(
        edit("type: cut, tool_bodies: {type: sheet, count: all}").kwargs,
        EDIT_KWARGS,
        edit_type="cut",
        tool_bodies=SelectorArg("tool_bodies", many=True),
    )


def test_thicken_bodies_and_faces():
    kw = thicken("bodies: {type: sheet, count: all}, thickness: 2").kwargs
    only(
        kw,
        THICKEN_KWARGS,
        bodies=SelectorArg("bodies", many=True),
        thickness=pytest.approx(0.002),
        side="side1",
        cut=False,
    )
    kw = thicken(
        "faces: {of: Sheet_A, count: all}, thickness: 1.5, side: both, cut: true, merge: false"
    ).kwargs
    only(
        kw,
        THICKEN_KWARGS,
        faces=SelectorArg("faces", many=True),
        thickness=pytest.approx(0.0015),
        side="both",
        cut=True,
        merge=False,
    )
    kw = thicken("bodies: {type: sheet, select: largest}, thickness: 1, fill_volume: true").kwargs
    assert kw["fill_volume"] is True


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------

FACES = "{of: Sheet_A}"


@pytest.mark.parametrize(
    ("body", "needle"),
    [
        # unknown / wrong words
        ("type: loaf, sketch: Skin_Sketch", "type"),
        ("type: extrude, sketch: Skin_Sketch, depth: 5, end: sideways", "end"),
        ("type: extrude, sketch: Skin_Sketch, end: up_to_surface", "end"),
        ("type: ruled, edges: {of: Block}, distance: 2, ruled_kind: tapered_to_vector", "ruled_kind"),
        ("type: fill, edges: {of: Block}, curvature: smooth", "curvature"),
        # extrude / revolve
        ("type: extrude, depth: 5", "needs sketch"),
        ("type: extrude, sketch: Skin_Sketch", "needs depth"),
        ("type: extrude, sketch: Skin_Sketch, depth: 0", "above 0"),
        ("type: extrude, sketch: Skin_Sketch, depth: -4", "above 0"),
        ("type: extrude, sketch: Skin_Sketch, depth: 5, end: mid_plane, both_directions: true", "mid_plane"),
        ("type: extrude, sketch: Skin_Sketch, depth: 5, angle: 20", "angle does not apply to a extrude"),
        ("type: revolve, angle: 90", "needs sketch"),
        ("type: revolve, sketch: Skin_Sketch, angle: 0", "angle must be above 0"),
        ("type: revolve, sketch: Skin_Sketch, angle: 400", "angle must be above 0"),
        ("type: revolve, sketch: Skin_Sketch, angle: -10", "angle must be above 0"),
        ("type: revolve, sketch: Skin_Sketch, depth: 3", "depth does not apply"),
        # sweep / loft / boundary
        ("type: sweep, profiles: [Skin_Sketch]", "needs path"),
        ("type: sweep, path: Path_Sketch", "needs profiles"),
        ("type: sweep, profiles: [Skin_Sketch, Block_Sketch], path: Path_Sketch", "exactly 1 profile"),
        ("type: sweep, profiles: [], path: Path_Sketch", "profiles lists"),
        ("type: sweep, profiles: [Skin_Sketch, ''], path: Path_Sketch", "profiles lists"),
        ("type: loft, profiles: [Skin_Sketch]", "at least 2 profile"),
        ("type: loft, profiles: [Skin_Sketch, Block_Sketch], path: Path_Sketch", "path does not apply"),
        ("type: boundary, profiles: [Skin_Sketch]", "at least 2 profile"),
        ("type: boundary, guides: [Path_Sketch]", "needs profiles"),
        # fill / planar
        ("type: fill", "edges and/or segments"),
        ("type: fill, segments: []", "segments"),
        ("type: fill, edges: {of: Block}, depth: 3", "depth does not apply"),
        ("type: planar", "needs sketch or edges"),
        ("type: planar, sketch: Skin_Sketch, edges: {of: Block}", "not both"),
        # offset / ruled / radiate / mid / flatten
        ("type: offset, distance: 3", "needs faces"),
        ("type: offset, faces: {of: Block}, distance: -3", "0 or more"),
        ("type: offset, faces: {of: Block}, edges: {of: Block}", "edges does not apply"),
        ("type: ruled, distance: 5", "needs edges"),
        ("type: ruled, edges: {of: Block}", "needs distance"),
        ("type: ruled, edges: {of: Block}, distance: 0", "distance above 0"),
        ("type: ruled, edges: {of: Block}, distance: 5, angle: 190", "angle"),
        ("type: radiate, edges: {of: Block}, distance: 5", "needs plane"),
        ("type: radiate, plane: Right Plane, distance: 5", "needs edges"),
        ("type: radiate, edges: {of: Block}, plane: Right Plane", "needs distance"),
        ("type: radiate, edges: {of: Block}, plane: Right Plane, distance: 0", "distance above 0"),
        ("type: mid", "needs faces"),
        ("type: mid, faces: {of: Block}, distance: 2", "distance does not apply"),
        ("type: flatten, edges: {of: Block}", "needs faces"),
        # api-dependent
        ("type: freeform", "needs faces"),
        ("type: parting, faces: {of: Block}", "needs plane"),
        ("type: from_mesh", "needs file_path"),
        ("type: from_mesh, file_path: ''", "file_path"),
        ("type: from_mesh, file_path: scan.stl, faces: {of: Block}", "faces does not apply"),
    ],
)
def test_surface_rejects_bad_input(body, needle):
    error = error_of(BASE + f"  - {{id: X, op: surface, {body}}}\n")
    assert needle in problem_text(error)


@pytest.mark.parametrize(
    ("body", "needle"),
    [
        ("type: tear", "type"),
        ("type: trim, keep_faces: {of: Sheet_A}", "needs tool or tool_bodies"),
        ("type: trim, tool: Sheet_A", "needs keep_faces"),
        ("type: trim, tool: Sheet_A, tool_bodies: {type: sheet}, keep_faces: {of: Sheet_A}", "not both"),
        (
            "type: trim, tool: Sheet_A, bodies: {type: sheet, count: all}, keep_faces: {of: Sheet_A}",
            "bodies does not apply",
        ),
        ("type: trim, trim_kind: mutual, keep_faces: {of: Sheet_A}", "needs bodies"),
        (
            "type: trim, trim_kind: mutual, bodies: {type: sheet, count: 1}, keep_faces: {of: Sheet_A}",
            "at least 2",
        ),
        (
            "type: trim, trim_kind: mutual, bodies: {type: sheet, count: all}, tool: Sheet_A, keep_faces: {of: Sheet_A}",
            "tool does not apply",
        ),
        ("type: trim, trim_kind: sideways, tool: Sheet_A, keep_faces: {of: Sheet_A}", "trim_kind"),
        ("type: untrim", "needs faces or edges"),
        ("type: untrim, faces: {of: Sheet_A}, edges: {of: Sheet_A}", "not both"),
        ("type: untrim, faces: {of: Sheet_A}, distance: 0", "above 0"),
        ("type: extend, distance: 5", "needs edges or faces"),
        ("type: extend, edges: {of: Sheet_A}", "needs distance"),
        ("type: extend, edges: {of: Sheet_A}, distance: -2", "above 0"),
        ("type: extend, edges: {of: Sheet_A}, distance: 2, extend_end: up_to_point", "extend_end"),
        ("type: extend, edges: {of: Sheet_A}, distance: 2, extend_kind: curved", "extend_kind"),
        ("type: knit", "needs bodies"),
        ("type: knit, bodies: {type: sheet, count: 1}", "at least 2"),
        ("type: knit, bodies: {type: sheet, count: all}, gap: -1", "0 or more"),
        ("type: knit, bodies: {type: sheet, count: all}, fill: true", "fill does not apply"),
        ("type: delete_face", "needs faces"),
        ("type: delete_face, faces: {of: Sheet_A}, reverse: true", "reverse does not apply"),
        ("type: replace_face, faces: {of: Block}", "needs replacement_faces"),
        ("type: replace_face, replacement_faces: {of: Sheet_A}", "needs faces"),
        ("type: delete_hole", "needs edges"),
        ("type: delete_hole, edges: {of: Sheet_A}, faces: {of: Sheet_A}", "faces does not apply"),
        ("type: cut", "needs tool or tool_bodies"),
        ("type: cut, tool: Sheet_A, tool_bodies: {type: sheet}", "not both"),
        ("type: cut, tool: Sheet_A, keep_faces: {of: Sheet_A}", "keep_faces does not apply"),
    ],
)
def test_surface_edit_rejects_bad_input(body, needle):
    error = error_of(BASE + f"  - {{id: X, op: surface_edit, {body}}}\n")
    assert needle in problem_text(error)


@pytest.mark.parametrize(
    ("body", "needle"),
    [
        ("thickness: 2", "bodies or faces"),
        ("bodies: {type: sheet, count: all}, faces: {of: Sheet_A}, thickness: 2", "bodies or faces"),
        ("bodies: {type: sheet, count: all}", "thickness"),
        ("bodies: {type: sheet, count: all}, thickness: 0", "above 0"),
        ("bodies: {type: sheet, count: all}, thickness: -1", "above 0"),
        ("bodies: {type: sheet, count: all}, thickness: 2, side: left", "side"),
        ("bodies: {type: sheet, count: all}, thickness: 2, cut: 1", "cut"),
    ],
)
def test_thicken_rejects_bad_input(body, needle):
    error = error_of(BASE + f"  - {{id: X, op: thicken, {body}}}\n")
    assert needle in problem_text(error)


def test_segments_need_a_sketch_id():
    error = error_of(BASE + "  - {id: X, op: surface, type: fill, segments: [{type: straight}]}\n")
    assert "of: <sketch id>" in problem_text(error)


def test_segments_must_come_from_a_sketch():
    error = error_of(BASE + "  - {id: X, op: surface, type: fill, segments: [{of: Sheet_A}]}\n")
    assert "not a sketch" in problem_text(error)


def test_an_unknown_plan_selector_target_is_an_undefined_reference():
    error = error_of(BASE + "  - {id: X, op: thicken, bodies: {of: Nowhere, type: sheet}, thickness: 2}\n")
    assert "Nowhere" in problem_text(error)


def test_selectors_on_a_sketch_are_refused():
    error = error_of(BASE + "  - {id: X, op: surface, type: offset, faces: {of: Skin_Sketch}, distance: 1}\n")
    assert "sketch" in problem_text(error)


def test_surface_ops_apply_to_parts_only():
    head = "version: 1\ndocument: {type: assembly, mode: new}\nunits: mm\nfeatures:\n"
    for op in (
        "{id: X, op: thicken, bodies: {type: sheet}, thickness: 2}",
        "{id: X, op: surface, type: from_mesh, file_path: a.stl}",
    ):
        with pytest.raises(DslError) as error:
            dsl.prepare(head + f"  - {op}\n")
        assert "does not apply to a assembly" in problem_text(error.value)


# ---------------------------------------------------------------------------
# describe and generated reference
# ---------------------------------------------------------------------------


def test_describe_lists_the_surfaces_group_and_fields():
    summary = describe()
    assert set(summary["ops"]["surfaces"]) == {"surface", "surface_edit", "thicken"}
    out = describe(["surface", "surface_edit", "thicken"])["ops"]
    assert set(out) == {"surface", "surface_edit", "thicken"}
    surface_doc = out["surface"]
    assert surface_doc["documents"] == ["part"] and surface_doc["creates"] == "feature"
    assert surface_doc["fields"]["type"]["required"] is True
    assert surface_doc["fields"]["faces"]["type"] == "face (solid or surface) selector"
    assert surface_doc["fields"]["edges"]["type"] == "edge (solid or surface) selector"
    assert surface_doc["fields"]["bodies"]["type"] == "body selector"
    assert surface_doc["fields"]["depth"]["unit"] == "plan units"
    assert surface_doc["fields"]["angle"]["unit"] == "degrees"
    assert set(surface_doc["types"]) == set(surfaces.SURFACE_TYPES)
    for word in ops_surfaces.API_DEPENDENT:
        assert "only where SolidWorks exposes an API" in surface_doc["types"][word]
    assert set(out["surface_edit"]["types"]) == set(surfaces.EDIT_TYPES)
    assert out["thicken"]["fields"]["thickness"]["required"] is True
    assert out["thicken"]["fields"]["side"]["default"] == "side1"
    assert all(out[op]["example"] for op in out)


def test_the_tool_serves_the_surface_ops():
    from solidworks_mcp import server

    out = json.loads(server.describe_cad_ops(["surface", "surface_edit", "thicken"]))
    assert out["ok"], out
    assert "type" in out["data"]["ops"]["surface"]["fields"]


def test_the_reference_file_is_generated():
    from pathlib import Path

    text = (
        Path(__file__).resolve().parents[1]
        / "src/solidworks_mcp/skills/foundation/cad-plans/references/surface-ops.md"
    ).read_text(encoding="utf-8")
    for heading in ("## `surface`", "## `surface_edit`", "## `thicken`"):
        assert heading in text
    for word in (*surfaces.SURFACE_TYPES, *surfaces.EDIT_TYPES, *surfaces.THICKEN_SIDES):
        assert word in text


# ---------------------------------------------------------------------------
# inspect and dry run
# ---------------------------------------------------------------------------

PANEL = (
    "version: 1\ndocument: {type: part, mode: new, name: Panel}\nunits: mm\nfeatures:\n"
    "  - {id: Panel_Sketch, op: sketch, plane: front, entities: [{type: circle, cx: 0, cy: 0, radius: 30}]}\n"
    "  - {id: Panel_Skin, op: surface, type: extrude, sketch: Panel_Sketch, depth: 40}\n"
    "  - {id: Panel_Trim, op: surface_edit, type: trim, tool: Right Plane, keep_faces: {of: Panel_Skin, select: left, count: all}}\n"
    "  - {id: Panel_Sewn, op: surface_edit, type: knit, bodies: {type: sheet, count: all}, try_solid: false}\n"
    "  - {id: Panel_Solid, op: thicken, bodies: {of: Panel_Sewn, type: sheet}, thickness: 2, side: both}\n"
)


def test_inspect_cad_plan_accepts_the_surface_workflow():
    from solidworks_mcp import server

    out = json.loads(server.inspect_cad_plan(PANEL))
    assert out["ok"] and out["data"]["valid"], out
    order = [f["id"] for f in out["data"]["features"]]
    assert order == ["Panel_Sketch", "Panel_Skin", "Panel_Trim", "Panel_Sewn", "Panel_Solid"]
    by_id = {f["id"]: f for f in out["data"]["features"]}
    assert by_id["Panel_Skin"]["deps"] == ["Panel_Sketch"]
    assert by_id["Panel_Trim"]["deps"] == ["Panel_Skin"]
    assert by_id["Panel_Solid"]["deps"] == ["Panel_Sewn"]


def test_inspect_reports_every_surface_problem_at_once():
    from solidworks_mcp import server

    plan = (
        HEAD
        + BASE
        + "  - {id: A, op: surface, type: extrude, sketch: Skin_Sketch}\n"
        + "  - {id: B, op: surface_edit, type: knit}\n"
        + "  - {id: C, op: thicken, thickness: 2}\n"
    )
    out = json.loads(server.inspect_cad_plan(plan))
    problems = out["data"]["problems"] if out["ok"] else out["error"]["details"]["problems"]
    assert {p["path"].split(".")[0] for p in problems} == {"features[6]", "features[7]", "features[8]"}


def test_dry_run_compiles_extrude_trim_knit_thicken_without_solidworks():
    from solidworks_mcp import server

    out = json.loads(server.execute_cad_plan(PANEL, dry_run=True, verbose=True))
    assert out["ok"] and out["status"] == "dry_run", out
    targets = [c["call"] for step in out["compiled"] for c in step["calls"]]
    assert targets == [
        "sketches.create_sketch",
        "sketches.add_entities",
        "sketches.exit_sketch",
        "surfaces.create_surface",
        "surfaces.edit_surface",
        "surfaces.edit_surface",
        "surfaces.thicken",
    ]
    calls = {step["id"]: step["calls"][-1]["args"] for step in out["compiled"]}
    skin = calls["Panel_Skin"]
    assert skin["surface_type"] == "extrude" and skin["depth"] == pytest.approx(0.04)
    assert "Panel_Sketch" in skin["sketch"]
    trim = calls["Panel_Trim"]
    assert "Right Plane" in trim["tool"]
    assert trim["keep_faces"].startswith("<indices of selector 'keep_faces'")
    knit = calls["Panel_Sewn"]
    assert knit["bodies"].startswith("<indices of selector 'bodies'") and knit["try_solid"] is False
    solid = calls["Panel_Solid"]
    assert solid["thickness"] == pytest.approx(0.002) and solid["side"] == "both" and solid["cut"] is False
    assert solid["bodies"].startswith("<indices of selector 'bodies'")


# ---------------------------------------------------------------------------
# the runner resolves refs and selectors
# ---------------------------------------------------------------------------


def _record(ir, **names):
    record = ExecutionRecord.new(ir.plan_id, [(n.id, n.node_hash) for n in ir.ordered_nodes()])
    for node_id, name in names.items():
        record.nodes[node_id].status = DONE
        record.nodes[node_id].sw_name = name
    return record


def test_the_runner_resolves_surface_refs_and_any_space_selectors(monkeypatch):
    ir, steps = dsl.prepare(
        HEAD
        + BASE
        + "  - {id: X, op: surface, type: fill, edges: {of: Sheet_A, type: circular, count: all}, "
        "segments: [{of: Path_Sketch}]}\n"
    )
    record = _record(ir, Path_Sketch="Sketch2", Sheet_A="Surface-Extrude1")
    asked = []

    def fake_resolve(session, selector, features, *, label):
        asked.append((selector.kind, selector.of, label))
        return {"X.edges": [7, 8], "X.segments.0": [0, 1]}[label]

    monkeypatch.setattr(runner.resolve, "resolve", fake_resolve)
    step = next(s for s in steps if s.node_id == "X")
    kwargs = runner.Runner(None, None)._materialize(step.calls[-1], ir.node("X"), record)
    assert kwargs["edges"] == [7, 8]
    assert kwargs["segments"] == [{"sketch": "Sketch2", "segments": [0, 1]}]
    assert kwargs["surface_type"] == "fill" and kwargs["unit"] == "m"
    assert asked == [("any_edges", "Sheet_A", "X.edges"), ("segments", "Path_Sketch", "X.segments.0")]


def test_the_runner_resolves_tool_names_and_body_indices(monkeypatch):
    ir, steps = dsl.prepare(
        HEAD
        + BASE
        + "  - {id: X, op: surface_edit, type: cut, tool: Sheet_A, reverse: true}\n"
        + "  - {id: Y, op: thicken, bodies: {type: sheet, count: all}, thickness: 3}\n"
    )
    record = _record(ir, Sheet_A="Surface-Extrude1")
    monkeypatch.setattr(runner.resolve, "resolve", lambda *a, **k: [1, 2])
    cut = next(s for s in steps if s.node_id == "X")
    kwargs = runner.Runner(None, None)._materialize(cut.calls[-1], ir.node("X"), record)
    assert kwargs["tool"] == "Surface-Extrude1" and kwargs["edit_type"] == "cut"
    thick = next(s for s in steps if s.node_id == "Y")
    kwargs = runner.Runner(None, None)._materialize(thick.calls[-1], ir.node("Y"), record)
    assert kwargs["bodies"] == [1, 2] and kwargs["thickness"] == pytest.approx(0.003)
