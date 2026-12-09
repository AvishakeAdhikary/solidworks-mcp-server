"""Weldment ops (``structural_member``, ``weldment_trim``, ``end_cap``, ``gusset``,
``weld_bead``): compile shapes, nested selector and reference resolution, validation, the
generated reference, ``browse_weldment_profiles`` and a dry run of a frame plan.
``ops/weldments.py`` is never called for real here; the tests monkeypatch it."""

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
from solidworks_mcp.ops import weldments

HEAD = "version: 1\ndocument: {mode: active}\nunits: mm\nfeatures:\n"
PATHS = (
    "  - {id: Top_Path, op: sketch3d, entities: [{type: polyline, closed: true, points: [[0, 700, 0], [800, 700, 0], [800, 700, 600], [0, 700, 600]]}]}\n"
    "  - {id: Leg_Path, op: sketch3d, entities: [{type: line, start: [0, 0, 0], end: [0, 700, 0]}, {type: line, start: [800, 0, 0], end: [800, 700, 0]}]}\n"
)
PROFILE = "standard: iso, profile_type: 'square tube', size: '40 x 40 x 4'"
MEMBERS = f"  - {{id: Frame, op: structural_member, {PROFILE}, groups: [{{segments: {{of: Top_Path}}, corner_treatment: end_miter}}]}}\n"
FRAME = PATHS + MEMBERS


def prepared(features: str):
    ir, steps = dsl.prepare(HEAD + features)
    return {n.id: n for n in ir.nodes}, {s.node_id: s for s in steps}


def error_of(features: str) -> DslError:
    with pytest.raises(DslError) as error:
        dsl.prepare(HEAD + features)
    return error.value


def problem_text(error: DslError) -> str:
    """Every problem's path and message: pydantic's literal errors name the field only in the path."""
    found = error.details.get("problems") if error.details else None
    return (
        " ".join(f"{p.get('path', '')} {p['message']}" for p in found)
        if found
        else f"{error.path} {error.message}"
    )


def call_of(features: str, node_id: str):
    _, steps = prepared(features)
    (call,) = [c for c in steps[node_id].calls if c.target.startswith("weldments.")]
    return call


def member(extra: str = "", profile: str = PROFILE, groups: str | None = None) -> str:
    groups = groups if groups is not None else "[{segments: {of: Top_Path}}]"
    body = ", ".join(part for part in (profile, f"groups: {groups}", extra) if part)
    return PATHS + f"  - {{id: Frame, op: structural_member, {body}}}\n"


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------

NEW_OPS = ("structural_member", "weldment_trim", "end_cap", "gusset", "weld_bead")
NEW_TARGETS = (
    "weldments.create_structural_member",
    "weldments.trim_extend",
    "weldments.end_cap",
    "weldments.gusset",
    "weldments.weld_bead",
)


def test_targets_are_registered_and_in_parity():
    for name in NEW_TARGETS:
        assert name in TARGETS and name in runner.TARGETS
        assert runner.TARGETS[name] is getattr(weldments, name.split(".")[1])
    assert set(TARGETS) == set(runner.TARGETS)


def test_every_op_has_an_example_and_a_group():
    assert GROUPS["weldment"] == NEW_OPS
    assert set(NEW_OPS) <= set(EXAMPLES)


def test_the_examples_chain_into_a_valid_frame_plan():
    plan = PATHS + "".join(f"  - {EXAMPLES[op]}\n" for op in NEW_OPS)
    ir, steps = dsl.prepare(HEAD + plan.replace("Frame_Path", "Top_Path"))
    assert [n.id for n in ir.ordered_nodes()][-5:] == [
        "Frame_Members",
        "Trim_Posts",
        "Post_Caps",
        "Corner_Gusset",
        "Corner_Weld",
    ]
    assert len(steps) == len(ir.nodes)


# ---------------------------------------------------------------------------
# structural_member
# ---------------------------------------------------------------------------


def test_structural_member_compiles_groups_with_nested_refs_and_selectors():
    nodes, steps = prepared(
        member(
            "transfer_material: true, rotation: 45, mirror: vertical",
            groups="[{segments: {of: Top_Path}, corner_treatment: end_miter, gap: 2, rotation: 90, mirror: horizontal, merge_miter: true},"
            " {segments: {of: Leg_Path, direction: y, count: 2}}]",
        )
    )
    (call,) = steps["Frame"].calls
    assert call.target == "weldments.create_structural_member"
    kw = call.kwargs
    assert (kw["standard"], kw["profile_type"], kw["size"]) == ("iso", "square tube", "40 x 40 x 4")
    assert kw["profile_file"] is None and kw["transfer_material"] is True
    assert kw["rotation"] == 45 and kw["mirror"] == "vertical" and kw["unit"] == "m"
    first, second = kw["groups"]
    assert first["sketch"] == RefName("Top_Path")
    assert first["segments"] == SelectorArg("groups.0.segments", many=True)
    assert first["corner_treatment"] == "end_miter"
    assert first["gap"] == pytest.approx(0.002)  # metres
    assert first["rotation"] == 90 and first["mirror"] == "horizontal" and first["merge_miter"] is True
    assert second["sketch"] == RefName("Leg_Path")
    assert second["segments"] == SelectorArg("groups.1.segments", many=True)
    assert all(second[k] is None for k in ("corner_treatment", "gap", "rotation", "mirror", "merge_miter"))
    node = nodes["Frame"]
    assert set(node.selectors) == {"groups.0.segments", "groups.1.segments"}
    assert node.selectors["groups.0.segments"] == Selector(kind="segments", of="Top_Path", count="all")
    leg = node.selectors["groups.1.segments"]
    assert (leg.of, leg.axis, leg.count) == ("Leg_Path", (0.0, 1.0, 0.0), 2)
    assert {"Top_Path", "Leg_Path"} <= set(node.deps)


def test_a_group_takes_every_segment_unless_count_says_otherwise():
    nodes, _ = prepared(
        member(groups="[{segments: {of: Top_Path}}, {segments: {of: Leg_Path, count: one, near: [0, 0, 0]}}]")
    )
    assert nodes["Frame"].selectors["groups.0.segments"].count == "all"
    assert nodes["Frame"].selectors["groups.1.segments"].count == "one"


def test_structural_member_from_a_profile_file():
    kw = call_of(member(profile="profile_file: 'C:/profiles/tube.sldlfp'"), "Frame").kwargs
    assert kw["profile_file"] == "C:/profiles/tube.sldlfp"
    assert kw["standard"] is None and kw["profile_type"] is None and kw["size"] is None
    assert kw["transfer_material"] is None and kw["rotation"] is None and kw["mirror"] is None


def test_the_sketch_orders_before_the_member_and_closes_nothing_extra():
    ir, steps = dsl.prepare(HEAD + FRAME)
    assert [n.id for n in ir.ordered_nodes()] == ["Top_Path", "Leg_Path", "Frame"]
    assert [c.target for c in steps[2].calls] == ["weldments.create_structural_member"]
    assert steps[2].result_key == "feature" and steps[2].kind == "feature"


def test_a_member_can_point_at_a_2d_sketch():
    plan = (
        "  - {id: Path_Sketch, op: sketch, plane: top, entities: [{type: line, x1: 0, y1: 0, x2: 500, y2: 0}]}\n"
        f"  - {{id: Rail, op: structural_member, {PROFILE}, groups: [{{segments: {{of: Path_Sketch}}}}]}}\n"
    )
    ir, steps = dsl.prepare(HEAD + plan)
    rail = next(s for s in steps if s.node_id == "Rail")
    assert [c.target for c in rail.calls] == ["sketches.exit_sketch", "weldments.create_structural_member"]


@pytest.mark.parametrize(
    ("features", "needle"),
    [
        (member(profile=""), "name the profile"),
        (member(profile="standard: iso, profile_type: pipe"), "missing size"),
        (member(profile=f"{PROFILE}, profile_file: 'a.sldlfp'"), "not both"),
        (member(groups="[]"), "groups"),
        (member(groups="[{corner_treatment: end_miter}]"), "needs segments"),
        (member(groups="[{segments: {select: top}}]"), "needs of"),
        (member(groups="[{segments: {of: Top_Path}, colour: red}]"), "Unknown group field"),
        (member(groups="[{segments: {of: Top_Path}, corner_treatment: bevel}]"), "corner_treatment 'bevel'"),
        (member(groups="[{segments: {of: Top_Path}, gap: 2}]"), "gap needs a corner_treatment"),
        (
            member(groups="[{segments: {of: Top_Path}, corner_treatment: none, gap: 2}]"),
            "gap needs a corner_treatment",
        ),
        (
            member(groups="[{segments: {of: Top_Path}, corner_treatment: end_butt1, merge_miter: true}]"),
            "merge_miter",
        ),
        (member(groups="[{segments: {of: Top_Path}, mirror: diagonal}]"), "mirror 'diagonal'"),
        (member(groups="[{segments: {of: Top_Path}, gap: -1, corner_treatment: end_miter}]"), "0 or more"),
        (member(groups="[{segments: {of: Top_Path, direction: up}}]"), "Unknown direction"),
        (member("mirror: diagonal"), "mirror"),
        (member("size: 5"), "size"),
        (member(groups="[7]"), "valid dictionary"),
    ],
)
def test_structural_member_rejects_bad_input(features, needle):
    error = error_of(features)
    problems = problem_text(error)
    assert needle in problems


def test_a_group_must_select_segments_of_a_sketch():
    error = error_of(
        "  - {id: Base_Sketch, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}\n"
        "  - {id: Base, op: extrude, profile: Base_Sketch, depth: 5}\n"
        f"  - {{id: Frame, op: structural_member, {PROFILE}, groups: [{{segments: {{of: Base}}}}]}}\n"
    )
    assert error.code == "DSL_REFERENCE_KIND" and "not a sketch" in error.message


def test_a_group_naming_an_unknown_sketch_fails():
    error = error_of(
        f"  - {{id: Frame, op: structural_member, {PROFILE}, groups: [{{segments: {{of: Nowhere}}}}]}}\n"
    )
    assert error.code == "DSL_UNDEFINED_REFERENCE"


def test_structural_member_applies_to_parts_only():
    head = "version: 1\ndocument: {type: assembly, mode: active}\nunits: mm\nfeatures:\n"
    with pytest.raises(DslError) as error:
        dsl.prepare(head + MEMBERS)
    assert error.value.code == "DSL_UNSUPPORTED_OP"


def test_group_lengths_follow_the_plan_units_and_parameters():
    head = "version: 1\ndocument: {mode: active}\nunits: in\nparameters: {gap: 0.5}\nfeatures:\n"
    plan = member(groups="[{segments: {of: Top_Path}, corner_treatment: end_butt2, gap: $gap, rotation: 30}]")
    _, steps = dsl.prepare(head + plan)
    group = next(s for s in steps if s.node_id == "Frame").calls[0].kwargs["groups"][0]
    assert group["gap"] == pytest.approx(0.0127)
    assert group["rotation"] == 30


# ---------------------------------------------------------------------------
# weldment_trim
# ---------------------------------------------------------------------------


def trim(body: str) -> str:
    return FRAME + f"  - {{id: Trim, op: weldment_trim, {body}}}\n"


def test_weldment_trim_with_a_body_boundary():
    nodes, steps = prepared(
        trim(
            "type: end_trim, bodies: {of: Frame, count: all}, boundary: {bodies: {of: Frame, select: largest}}, gap: 1.5"
        )
    )
    (call,) = steps["Trim"].calls
    assert call.target == "weldments.trim_extend"
    kw = call.kwargs
    assert kw["trim_type"] == "end_trim" and kw["unit"] == "m"
    assert kw["bodies"] == SelectorArg("bodies", many=True)
    assert kw["boundary_bodies"] == SelectorArg("boundary", many=True)
    assert kw["boundary_faces"] is None
    assert kw["allow_extension"] is True and kw["gap"] == pytest.approx(0.0015)
    selectors = nodes["Trim"].selectors
    assert (selectors["bodies"].kind, selectors["boundary"].kind) == ("bodies", "bodies")
    assert selectors["bodies"].count == "all" and selectors["boundary"].pick == "largest"


def test_weldment_trim_with_a_face_boundary():
    nodes, steps = prepared(
        trim(
            "type: end_trim, bodies: {of: Frame, count: all}, boundary: {faces: {of: Frame, select: top}}, allow_extension: false"
        )
    )
    kw = steps["Trim"].calls[0].kwargs
    assert kw["boundary_bodies"] is None and kw["boundary_faces"] == SelectorArg("boundary", many=True)
    assert kw["allow_extension"] is False
    assert nodes["Trim"].selectors["boundary"].kind == "faces"


@pytest.mark.parametrize("kind", weldments.TRIM_TYPES)
def test_every_trim_type_compiles(kind):
    boundary = ", boundary: {bodies: {of: Frame, count: all}}"
    assert (
        call_of(trim(f"type: {kind}, bodies: {{of: Frame, count: all}}{boundary}"), "Trim").kwargs[
            "trim_type"
        ]
        == kind
    )


@pytest.mark.parametrize(
    ("body", "needle"),
    [
        ("type: end_trim, bodies: {of: Frame, count: all}", "needs boundary"),
        ("type: end_miter, bodies: {of: Frame, count: all}", "needs boundary"),
        ("type: weld, bodies: {of: Frame}", "type"),
        ("type: end_miter", "bodies"),
        ("type: end_miter, bodies: {of: Frame}, boundary: {edges: {of: Frame}}", "boundary is {bodies"),
        (
            "type: end_miter, bodies: {of: Frame}, boundary: {bodies: {of: Frame}, faces: {of: Frame}}",
            "boundary is {bodies",
        ),
        ("type: end_miter, bodies: {of: Frame}, boundary: Frame", "valid dictionary"),
        (
            "type: end_miter, bodies: {of: Frame, normal: x}, boundary: {bodies: {of: Frame, count: all}}",
            "normal/direction do not apply to bodies",
        ),
    ],
)
def test_weldment_trim_rejects_bad_input(body, needle):
    error = error_of(trim(body))
    problems = problem_text(error)
    assert needle in problems


def test_trim_bodies_must_come_from_a_feature_not_a_sketch():
    error = error_of(
        trim(
            "type: end_miter, bodies: {of: Top_Path, count: all}, boundary: {bodies: {of: Frame, count: all}}"
        )
    )
    assert error.code == "DSL_REFERENCE_KIND"


# ---------------------------------------------------------------------------
# end_cap
# ---------------------------------------------------------------------------


def cap(body: str) -> str:
    return FRAME + f"  - {{id: Cap, op: end_cap, faces: {{of: Frame, select: top, count: all}}, {body}}}\n"


def test_end_cap_compiles_lengths_in_metres():
    nodes, steps = prepared(
        cap("thickness: 3, direction: inward, offset: 2, corner: chamfer, corner_size: 1")
    )
    (call,) = steps["Cap"].calls
    assert call.target == "weldments.end_cap"
    kw = call.kwargs
    assert kw["faces"] == SelectorArg("faces", many=True)
    assert kw["thickness"] == pytest.approx(0.003) and kw["offset"] == pytest.approx(0.002)
    assert (
        kw["direction"] == "inward"
        and kw["corner"] == "chamfer"
        and kw["corner_size"] == pytest.approx(0.001)
    )
    assert kw["inset_ratio"] is None and kw["unit"] == "m"
    assert nodes["Cap"].selectors["faces"].kind == "faces"


def test_end_cap_defaults_and_inset_ratio():
    kw = call_of(cap("thickness: 3, inset_ratio: 0.5"), "Cap").kwargs
    assert kw["direction"] == "outward" and kw["offset"] is None and kw["inset_ratio"] == 0.5
    assert kw["corner"] is None and kw["corner_size"] is None


@pytest.mark.parametrize(
    ("body", "needle"),
    [
        ("direction: outward", "thickness"),
        ("thickness: 0", "above 0"),
        ("thickness: -3", "above 0"),
        ("thickness: 3, direction: up", "direction"),
        ("thickness: 3, offset: 1, inset_ratio: 0.5", "not both"),
        ("thickness: 3, inset_ratio: 0", "above 0"),
        ("thickness: 3, corner: round, corner_size: 1", "corner"),
        ("thickness: 3, corner: fillet", "needs corner_size"),
        ("thickness: 3, corner_size: 1", "needs corner"),
    ],
)
def test_end_cap_rejects_bad_input(body, needle):
    error = error_of(cap(body))
    problems = problem_text(error)
    assert needle in problems


# ---------------------------------------------------------------------------
# gusset
# ---------------------------------------------------------------------------

TWO = "[{of: Frame, normal: x, near: [0, 400, 20]}, {of: Frame, select: bottom, near: [20, 700, 0]}]"


def gusset(body: str, faces: str = TWO) -> str:
    return FRAME + f"  - {{id: G, op: gusset, faces: {faces}, {body}}}\n"


def test_gusset_from_a_list_of_two_selectors():
    nodes, steps = prepared(
        gusset("d1: 60, d2: 50, thickness: 5, side: left, location: start, offset: 3, chamfer: 8")
    )
    (call,) = steps["G"].calls
    assert call.target == "weldments.gusset"
    kw = call.kwargs
    assert kw["faces"] == [SelectorArg("faces.0"), SelectorArg("faces.1")]
    assert (kw["profile"], kw["side"], kw["location"]) == ("triangular", "left", "start")
    assert kw["d1"] == pytest.approx(0.06) and kw["d2"] == pytest.approx(0.05)
    assert kw["thickness"] == pytest.approx(0.005) and kw["offset"] == pytest.approx(0.003)
    assert kw["chamfer"] == pytest.approx(0.008)
    assert kw["d3"] is None and kw["angle"] is None and kw["unit"] == "m"
    assert set(nodes["G"].selectors) == {"faces.0", "faces.1"}
    assert nodes["G"].selectors["faces.0"].axis == (1.0, 0.0, 0.0)


def test_gusset_from_one_selector_with_count_two():
    nodes, steps = prepared(
        gusset("d1: 60, d2: 60, thickness: 5", faces="{of: Frame, type: planar, normal: x, count: 2}")
    )
    kw = steps["G"].calls[0].kwargs
    assert kw["faces"] == SelectorArg("faces", many=True)
    assert set(nodes["G"].selectors) == {"faces"}
    assert kw["side"] == "both" and kw["location"] == "mid_point"


def test_gusset_count_all_is_checked_at_run_time():
    assert call_of(gusset("d1: 6, d2: 6, thickness: 5", faces="{of: Frame, count: all}"), "G").kwargs[
        "faces"
    ] == SelectorArg("faces", many=True)


def test_polygonal_gusset_takes_d3_or_angle():
    by_d3 = call_of(gusset("profile: polygonal, d1: 60, d2: 60, d3: 15, thickness: 5"), "G").kwargs
    assert by_d3["profile"] == "polygonal" and by_d3["d3"] == pytest.approx(0.015) and by_d3["angle"] is None
    by_angle = call_of(gusset("profile: polygonal, d1: 60, d2: 60, angle: 30, thickness: 5"), "G").kwargs
    assert by_angle["angle"] == 30 and by_angle["d3"] is None


@pytest.mark.parametrize(
    ("body", "faces", "needle"),
    [
        ("d1: 6, d2: 6, thickness: 5", "{of: Frame, select: top}", "exactly two faces"),
        ("d1: 6, d2: 6, thickness: 5", "{of: Frame, select: top, count: 3}", "exactly two faces"),
        ("d1: 6, d2: 6, thickness: 5", "{index: 3}", "exactly two faces"),
        ("d1: 6, d2: 6, thickness: 5", "[{of: Frame, select: top}]", "exactly two"),
        (
            "d1: 6, d2: 6, thickness: 5",
            "[{of: Frame, select: top, count: all}, {of: Frame, select: front}]",
            "picks one face",
        ),
        ("d1: 6, d2: 6, thickness: 5", "5", "faces"),
        ("d1: 6, d2: 6, thickness: 5, d3: 2", TWO, "polygonal only"),
        ("d1: 6, d2: 6, thickness: 5, angle: 30", TWO, "polygonal only"),
        ("profile: polygonal, d1: 6, d2: 6, thickness: 5", TWO, "exactly one of d3 or angle"),
        (
            "profile: polygonal, d1: 6, d2: 6, d3: 1, angle: 30, thickness: 5",
            TWO,
            "exactly one of d3 or angle",
        ),
        ("profile: round, d1: 6, d2: 6, thickness: 5", TWO, "profile"),
        ("d1: 6, d2: 6, thickness: 5, side: top", TWO, "side"),
        ("d1: 6, d2: 6, thickness: 5, location: middle", TWO, "location"),
        ("d1: 0, d2: 6, thickness: 5", TWO, "above 0"),
        ("d1: 6, d2: 6", TWO, "thickness"),
        ("d1: 6, thickness: 5", TWO, "d2"),
    ],
)
def test_gusset_rejects_bad_input(body, faces, needle):
    error = error_of(gusset(body, faces))
    problems = problem_text(error)
    assert needle in problems


# ---------------------------------------------------------------------------
# weld_bead
# ---------------------------------------------------------------------------


def weld(body: str) -> str:
    return FRAME + f"  - {{id: Weld, op: weld_bead, {body}}}\n"


def test_weld_bead_between_two_face_sets():
    nodes, steps = prepared(
        weld(
            "faces: {of: Frame, select: top}, second_faces: {of: Frame, select: front, count: all}, size: 4, sides: both"
        )
    )
    (call,) = steps["Weld"].calls
    assert call.target == "weldments.weld_bead"
    kw = call.kwargs
    assert kw["faces"] == SelectorArg("faces", many=True)
    assert kw["second_faces"] == SelectorArg("second_faces", many=True)
    assert kw["edges"] is None and kw["intermittent"] is None
    assert kw["size"] == pytest.approx(0.004) and kw["sides"] == "both" and kw["unit"] == "m"
    assert {k: v.kind for k, v in nodes["Weld"].selectors.items()} == {
        "faces": "faces",
        "second_faces": "faces",
    }


def test_weld_bead_along_edges_with_an_intermittent_pattern():
    nodes, steps = prepared(
        weld("edges: {of: Frame, type: straight, count: all}, size: 3, intermittent: {length: 20, pitch: 60}")
    )
    kw = steps["Weld"].calls[0].kwargs
    assert kw["edges"] == SelectorArg("edges", many=True)
    assert kw["faces"] is None and kw["second_faces"] is None and kw["sides"] == "selected"
    assert kw["intermittent"] == {"length": pytest.approx(0.02), "pitch": pytest.approx(0.06)}
    assert nodes["Weld"].selectors["edges"].kind == "edges"


@pytest.mark.parametrize(
    ("body", "needle"),
    [
        ("size: 4", "needs faces + second_faces, or edges"),
        ("faces: {of: Frame, select: top}, size: 4", "go together"),
        ("second_faces: {of: Frame, select: top}, size: 4", "go together"),
        (
            "faces: {of: Frame, select: top}, second_faces: {of: Frame, select: front}, edges: {of: Frame}, size: 4",
            "not both",
        ),
        ("edges: {of: Frame, count: all}", "size"),
        ("edges: {of: Frame}, size: 0", "above 0"),
        ("edges: {of: Frame}, size: 4, sides: left", "sides"),
        ("edges: {of: Frame}, size: 4, intermittent: {length: 20}", "intermittent is {length"),
        (
            "edges: {of: Frame}, size: 4, intermittent: {length: 20, pitch: 60, gap: 1}",
            "intermittent is {length",
        ),
        ("edges: {of: Frame}, size: 4, intermittent: {length: 60, pitch: 60}", "pitch must be longer"),
        ("edges: {of: Frame}, size: 4, intermittent: {length: 0, pitch: 60}", "above 0"),
        ("edges: {of: Frame}, size: 4, intermittent: 20", "valid dictionary"),
    ],
)
def test_weld_bead_rejects_bad_input(body, needle):
    error = error_of(weld(body))
    problems = problem_text(error)
    assert needle in problems


# ---------------------------------------------------------------------------
# describe and the generated reference
# ---------------------------------------------------------------------------


def test_describe_lists_the_weldment_group():
    overview = describe()["ops"]["weldment"]
    assert set(overview) == set(NEW_OPS)
    full = describe(list(NEW_OPS))["ops"]
    member_fields = full["structural_member"]["fields"]
    assert member_fields["groups"]["required"] and member_fields["rotation"]["unit"] == "degrees"
    assert full["structural_member"]["documents"] == ["part"]
    assert full["weldment_trim"]["fields"]["bodies"]["type"] == "body selector"
    assert set(full["weldment_trim"]["types"]) == set(weldments.TRIM_TYPES)
    assert full["end_cap"]["fields"]["faces"]["type"] == "face selector"
    assert full["end_cap"]["fields"]["thickness"]["unit"] == "plan units"
    assert full["end_cap"]["fields"]["direction"]["default"] == "outward"
    assert (
        full["gusset"]["fields"]["d1"]["required"]
        and full["gusset"]["fields"]["profile"]["default"] == "triangular"
    )
    assert full["weld_bead"]["fields"]["edges"]["type"] == "edge selector"
    assert full["weld_bead"]["fields"]["sides"]["default"] == "selected"
    for op in NEW_OPS:
        assert full[op]["example"] == EXAMPLES[op]


def test_the_literal_words_come_from_the_ops_module():
    fields = describe(["weldment_trim", "gusset", "end_cap", "weld_bead"])["ops"]
    assert fields["weldment_trim"]["fields"]["type"]["type"] == "|".join(weldments.TRIM_TYPES)
    assert fields["gusset"]["fields"]["side"]["type"] == "|".join(weldments.GUSSET_SIDES)
    assert fields["gusset"]["fields"]["location"]["type"] == "|".join(weldments.GUSSET_LOCATIONS)
    assert fields["end_cap"]["fields"]["direction"]["type"] == "|".join(weldments.END_CAP_DIRECTIONS)
    assert fields["weld_bead"]["fields"]["sides"]["type"] == "|".join(weldments.WELD_SIDES)


def test_the_reference_file_is_generated():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import gen_skill_refs

    text = gen_skill_refs.render_all()["weldment-ops.md"]
    for op in NEW_OPS:
        assert f"## `{op}`" in text
    for word in weldments.CORNER_TREATMENTS:
        assert f"`{word}`" in text


# ---------------------------------------------------------------------------
# the runner resolves nested refs and selectors
# ---------------------------------------------------------------------------


def test_the_runner_resolves_selectors_and_refs_nested_in_groups(monkeypatch):
    ir, steps = dsl.prepare(
        HEAD
        + member(
            groups="[{segments: {of: Top_Path}, corner_treatment: end_miter}, {segments: {of: Leg_Path, direction: y, count: all}, rotation: 15}]"
        )
    )
    node = ir.node("Frame")
    step = next(s for s in steps if s.node_id == "Frame")
    record = ExecutionRecord.new(ir.plan_id, [(n.id, n.node_hash) for n in ir.ordered_nodes()])
    record.nodes["Top_Path"].status = DONE
    record.nodes["Top_Path"].sw_name = "3DSketch1"
    asked = []

    def fake_resolve(session, selector, features, *, label):
        asked.append((selector.kind, selector.of, label, dict(features)))
        return [0, 1, 2, 3] if selector.of == "Top_Path" else [4, 5]

    monkeypatch.setattr(runner.resolve, "resolve", fake_resolve)
    kwargs = runner.Runner(None, None)._materialize(step.calls[0], node, record)

    first, second = kwargs["groups"]
    assert first["sketch"] == "3DSketch1"  # a plan id resolves to the tree name
    assert second["sketch"] == "Leg_Path"  # anything else passes through
    assert first["segments"] == [0, 1, 2, 3] and second["segments"] == [4, 5]
    assert first["corner_treatment"] == "end_miter" and second["rotation"] == 15
    assert [a[:3] for a in asked] == [
        ("segments", "Top_Path", "Frame.groups.0.segments"),
        ("segments", "Leg_Path", "Frame.groups.1.segments"),
    ]
    assert asked[0][3] == {"Top_Path": "3DSketch1"}


def test_the_runner_resolves_a_gusset_face_list_and_a_trim_boundary(monkeypatch):
    plan = (
        FRAME
        + "  - {id: Trim, op: weldment_trim, type: end_trim, bodies: {of: Frame, count: all}, boundary: {faces: {of: Frame, select: top}}}\n"
        + f"  - {{id: G, op: gusset, faces: {TWO}, d1: 60, d2: 60, thickness: 5}}\n"
    )
    ir, steps = dsl.prepare(HEAD + plan)
    record = ExecutionRecord.new(ir.plan_id, [(n.id, n.node_hash) for n in ir.ordered_nodes()])

    def fake_resolve(session, selector, features, *, label):
        if label == "Trim.bodies":
            return [0, 1, 2]
        if label == "Trim.boundary":
            return [9]
        return [{"G.faces.0": 11, "G.faces.1": 12}[label]]

    monkeypatch.setattr(runner.resolve, "resolve", fake_resolve)
    run = runner.Runner(None, None)
    trim_step = next(s for s in steps if s.node_id == "Trim")
    kw = run._materialize(trim_step.calls[0], ir.node("Trim"), record)
    assert kw["bodies"] == [0, 1, 2] and kw["boundary_faces"] == [9] and kw["boundary_bodies"] is None
    gusset_step = next(s for s in steps if s.node_id == "G")
    kw = run._materialize(gusset_step.calls[0], ir.node("G"), record)
    assert kw["faces"] == [11, 12]


def test_a_frame_runs_end_to_end_against_stubbed_ops(monkeypatch):
    """A whole frame through Runner.run with the weldment ops stubbed and COM faked."""
    from solidworks_mcp.execution.checkpoint import CheckpointStore

    plan = PATHS + MEMBERS
    ir, steps = dsl.prepare(HEAD + plan)
    calls = []

    def stub(session, groups, **kw):
        calls.append(groups)
        return {"feature": "Structural Member1", "groups": len(groups), "bodies": 4}

    monkeypatch.setitem(runner.TARGETS, "weldments.create_structural_member", stub)
    monkeypatch.setattr(runner.resolve, "resolve", lambda *a, **k: [0, 1, 2, 3])
    for name in ("sketch3d.create_sketch3d",):
        monkeypatch.setitem(runner.TARGETS, name, lambda session, **kw: {"sketch": "3DSketch1"})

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
    assert calls and calls[0][0]["sketch"] == "3DSketch1" and calls[0][0]["segments"] == [0, 1, 2, 3]
    assert calls[0][0]["corner_treatment"] == "end_miter"


# ---------------------------------------------------------------------------
# inspect and dry run
# ---------------------------------------------------------------------------

FRAME_PLAN = (
    HEAD.replace("mode: active", "mode: new")
    + FRAME
    + "  - {id: Legs_Trim, op: weldment_trim, type: end_trim, bodies: {of: Frame, count: all}, boundary: {bodies: {of: Frame, select: largest}}}\n"
    + "  - {id: Feet, op: end_cap, faces: {of: Frame, select: bottom, count: all}, thickness: 3}\n"
    + f"  - {{id: Corner, op: gusset, faces: {TWO}, d1: 60, d2: 60, thickness: 5}}\n"
    + "  - {id: Joint_Weld, op: weld_bead, edges: {of: Corner, type: straight, count: all}, size: 4}\n"
)


def test_inspect_cad_plan_accepts_a_frame():
    from solidworks_mcp import server

    out = json.loads(server.inspect_cad_plan(FRAME_PLAN))
    assert out["ok"] and out["data"]["valid"], out
    assert not out["data"].get("problems")


def test_inspect_reports_every_weldment_problem_at_once():
    from solidworks_mcp import server

    plan = (
        HEAD
        + PATHS
        + "  - {id: A, op: structural_member, groups: [{segments: {of: Top_Path}}]}\n"
        + "  - {id: B, op: end_cap, faces: {of: A, select: top}, thickness: 3, corner: fillet}\n"
        + "  - {id: C, op: weld_bead, size: 4}\n"
    )
    out = json.loads(server.inspect_cad_plan(plan))
    problems = out["data"]["problems"] if out["ok"] else out["error"]["details"]["problems"]
    assert {p["path"].split(".")[0] for p in problems} == {"features[2]", "features[3]", "features[4]"}


def test_dry_run_compiles_every_weldment_call_without_solidworks():
    from solidworks_mcp import server

    out = json.loads(server.execute_cad_plan(FRAME_PLAN, dry_run=True, verbose=True))
    assert out["ok"] and out["status"] == "dry_run", out
    targets = [c["call"] for step in out["compiled"] for c in step["calls"]]
    assert targets == [
        "sketch3d.create_sketch3d",
        "sketch3d.create_sketch3d",
        "weldments.create_structural_member",
        "weldments.trim_extend",
        "weldments.end_cap",
        "weldments.gusset",
        "weldments.weld_bead",
    ]
    member_call = out["compiled"][2]["calls"][0]["args"]
    group = member_call["groups"][0]
    assert group["segments"].startswith("<indices of selector 'groups.0.segments'")
    assert "Top_Path" in group["sketch"]
    gusset_call = out["compiled"][5]["calls"][0]["args"]
    assert [f.startswith("<index of selector 'faces.") for f in gusset_call["faces"]] == [True, True]


def test_a_frame_project_with_a_cut_list_validates():
    plan = f"""\
version: 1
project: {{name: Table Frame, code: TBL}}
units: mm
documents:
  - id: frame
    name: Table Frame
    kind: weldment
    plan:
      features:
{chr(10).join("        " + line.strip() for line in FRAME.splitlines())}
  - id: frame_drawing
    drawing_of: frame
    sheet: {{size: A3, scale: [1, 10]}}
    plan:
      features:
        - {{id: Iso_View, op: view, view: isometric, position: [200, 150], scale: 0.1}}
        - {{id: Cut_List, op: table, type: weldment_cut_list, view: Iso_View, anchor: top_right}}
"""
    report = dsl.inspect(plan)
    assert report["valid"], report
    assert [d["id"] for d in report["documents"]] == ["frame", "frame_drawing"]
    assert report["documents"][0]["part_no"].startswith("TBL-W")


# ---------------------------------------------------------------------------
# browse_weldment_profiles
# ---------------------------------------------------------------------------

CATALOG = {
    "roots": ["C:/ProgramData/SolidWorks/weldment profiles"],
    "standards": ["ansi inch", "iso"],
}


def fake_profiles(seen):
    def profiles(session, standard=None, profile_type=None):
        seen.append((standard, profile_type))
        if standard is None:
            return dict(CATALOG, note="SolidWorks is not running; showing the default folders.")
        if profile_type is None:
            return dict(CATALOG, profile_types=["pipe", "square tube"])
        return dict(
            CATALOG,
            profile_types=["pipe", "square tube"],
            sizes=[{"name": "40 x 40 x 4", "path": "C:/p/40x40x4.sldlfp"}],
        )

    return profiles


def test_browse_weldment_profiles_tool_without_solidworks(monkeypatch):
    from solidworks_mcp import server

    seen = []
    monkeypatch.setattr(weldments, "profiles", fake_profiles(seen))
    monkeypatch.setattr(server.SESSION, "_app", None)

    top = json.loads(server.browse_weldment_profiles())
    assert top["ok"] and top["op"] == "browse_weldment_profiles"
    assert top["data"]["standards"] == ["ansi inch", "iso"] and "note" in top["data"]
    assert "2 weldment profile standard" in top["message"]

    types = json.loads(server.browse_weldment_profiles(standard="iso"))
    assert types["data"]["profile_types"] == ["pipe", "square tube"]
    assert "2 profile type" in types["message"]

    sizes = json.loads(server.browse_weldment_profiles(standard="iso", profile_type="square tube"))
    assert sizes["data"]["sizes"][0]["name"] == "40 x 40 x 4"
    assert "1 size" in sizes["message"]
    assert seen == [(None, None), ("iso", None), ("iso", "square tube")]


def test_browse_weldment_profiles_needs_a_standard_for_a_profile_type(monkeypatch):
    from solidworks_mcp import server

    monkeypatch.setattr(weldments, "profiles", lambda *a, **k: pytest.fail("must not be called"))
    bad = json.loads(server.browse_weldment_profiles(profile_type="pipe"))
    assert not bad["ok"] and bad["error"]["code"] == "INVALID_PARAMETER"
    assert "standard" in bad["error"]["hint"]


def test_browse_weldment_profiles_reports_ops_errors(monkeypatch):
    from solidworks_mcp import server
    from solidworks_mcp.util.result import ToolError

    def profiles(session, standard=None, profile_type=None):
        raise ToolError(
            "WELDMENT_PROFILE_NOT_FOUND", "No standard 'din'.", hint="Call browse_weldment_profiles()."
        )

    monkeypatch.setattr(weldments, "profiles", profiles)
    monkeypatch.setattr(server.SESSION, "_app", None)
    bad = json.loads(server.browse_weldment_profiles(standard="din"))
    assert not bad["ok"] and bad["error"]["code"] == "WELDMENT_PROFILE_NOT_FOUND"


def test_browse_weldment_profiles_works_inside_run_batch(monkeypatch):
    from solidworks_mcp import server

    monkeypatch.setattr(weldments, "profiles", fake_profiles([]))
    monkeypatch.setattr(server.SESSION, "_app", None)
    batch = json.loads(
        server.run_batch(
            [
                {"id": "std", "tool": "browse_weldment_profiles", "args": {}},
                {
                    "id": "sizes",
                    "tool": "browse_weldment_profiles",
                    "args": {"standard": "iso", "profile_type": "square tube"},
                },
            ]
        )
    )
    assert batch["ok"]
    assert batch["results"][0]["data"]["standards"] == ["ansi inch", "iso"]
    assert batch["results"][1]["data"]["sizes"][0]["path"].endswith(".sldlfp")


def test_browse_weldment_profiles_runs_on_the_sta_thread_when_connected(monkeypatch):
    from solidworks_mcp import server

    on_thread = []

    class Com:
        def call(self, func, *args, **kwargs):
            on_thread.append((func, kwargs.get("timeout")))
            return func(*args)

    monkeypatch.setattr(weldments, "profiles", fake_profiles([]))
    monkeypatch.setattr(server.SESSION, "_app", object())
    monkeypatch.setattr(server.SESSION, "com", Com(), raising=False)
    out = json.loads(server.browse_weldment_profiles(standard="iso"))
    assert out["ok"] and len(on_thread) == 1 and on_thread[0][1] == 30.0
