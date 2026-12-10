"""Surface ops (create, edit, thicken) run against the fakes: the real ops, compat and selection;
only SolidWorks is faked. The fake carries the live quirks (see ``fakes/surfaces.py``)."""

from __future__ import annotations

import math

import pytest
from fakes import FakePart, FakeSurfaces, add_sheet, add_sketch, box_body

from solidworks_mcp.ops import surfaces
from solidworks_mcp.util import units
from solidworks_mcp.util.result import ToolError

# Index spaces: the box's 6 faces / 12 edges come first, then each sheet's face / 4 edges.
FIRST_SHEET_FACE = 6
FIRST_SHEET_EDGE = 12
FIRST_SHEET_BODY = 1


def _setup(sw, *, sheets: int = 0, **kwargs):
    doc = FakePart(bodies=[box_body()])
    for index in range(sheets):
        add_sheet(doc, z0=0.01 * index, name=f"Sheet{index}")
    fake = FakeSurfaces(doc, **kwargs)
    return doc, fake, sw(doc)


def _surface(session, kind, **kwargs):
    kwargs.setdefault("converter", units.UnitConverter("m"))
    return session.com.call(surfaces.create_surface, session, kind, **kwargs)


def _edit(session, kind, **kwargs):
    kwargs.setdefault("converter", units.UnitConverter("m"))
    return session.com.call(surfaces.edit_surface, session, kind, **kwargs)


def _thicken(session, **kwargs):
    kwargs.setdefault("converter", units.UnitConverter("m"))
    return session.com.call(surfaces.thicken, session, **kwargs)


def _error(func, session, kind, **kwargs) -> ToolError:
    with pytest.raises(ToolError) as info:
        func(session, kind, **kwargs)
    return info.value


def _marks(fake) -> list[int]:
    return fake._marks()


def _tree(doc) -> list[str]:
    return [feature.Name for feature in doc.features]


# ---------------------------------------------------------------------------
# extrude / revolve
# ---------------------------------------------------------------------------


def test_extrude_converts_the_depth_and_counts_the_sheet_bodies(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Profile")
    result = _surface(session, "extrude", sketch="Profile", depth=20, unit="mm")
    assert result["feature"] == "Surface-Extrude1"
    assert result["surface_type"] == "extrude"
    assert result["api"] == "FeatureExtruRefSurface3"
    assert result["bodies"] == 1
    sd, direction, start, offset, t1, t2, d1, d2, *_rest = fake.calls[-1][1]
    assert (sd, direction, start, offset, t1, t2) == (True, False, 0, 0.0, 0, 0)
    assert d1 == pytest.approx(0.02)
    assert d2 == 0.0


def test_extrude_both_directions_mid_plane_and_reverse(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Profile")
    _surface(session, "extrude", sketch="Profile", depth=10, both_directions=True, reverse=True, unit="mm")
    sd, direction, _start, _offset, t1, t2, d1, d2, *_ = fake.calls[-1][1]
    assert (sd, direction, t1, t2) == (False, True, 0, 0)
    assert d1 == pytest.approx(0.01)
    assert d2 == pytest.approx(0.01)
    _surface(session, "extrude", sketch="Profile", depth=10, end="mid_plane", unit="mm")
    assert fake.calls[-1][1][4] == 6  # swEndCondMidPlane


def test_extrude_falls_back_to_the_older_signature(sw):
    doc, fake, session = _setup(sw, refuse={"FeatureExtruRefSurface3"})
    add_sketch(doc, "Profile")
    result = _surface(session, "extrude", sketch="Profile", depth=5, unit="mm")
    assert result["api"] == "FeatureExtruRefSurface2"
    assert len(fake.calls[-1][1]) == 21


def test_extrude_up_to_surface_selects_the_face_with_mark_1(sw):
    doc, fake, session = _setup(sw, sheets=1)
    add_sketch(doc, "Profile")
    result = _surface(session, "extrude", sketch="Profile", end="up_to_surface", faces=[FIRST_SHEET_FACE])
    assert result["feature"].startswith("Surface-Extrude")
    assert fake.calls[-1][1][4] == 4


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({}, "MISSING_PARAMETER"),
        ({"sketch": "Profile"}, "MISSING_PARAMETER"),
        ({"sketch": "Profile", "depth": -1}, "INVALID_PARAMETER"),
        ({"sketch": "Profile", "depth": 5, "end": "nope"}, "INVALID_PARAMETER"),
        ({"sketch": "Profile", "end": "up_to_surface"}, "MISSING_PARAMETER"),
        ({"sketch": "Profile", "end": "up_to_surface", "faces": [99]}, "INVALID_PARAMETER"),
        ({"sketch": "Missing", "depth": 5}, "ENTITY_NOT_FOUND"),
    ],
)
def test_extrude_validation(sw, kwargs, code):
    doc, _fake, session = _setup(sw)
    add_sketch(doc, "Profile")
    assert _error(_surface, session, "extrude", **kwargs).code == code


def test_a_refused_call_is_surface_failed_with_the_attempts_and_leaves_no_feature(sw):
    doc, _fake, session = _setup(sw, refuse={"FeatureExtruRefSurface3", "FeatureExtruRefSurface2"})
    add_sketch(doc, "Profile")
    count = len(doc.features)
    error = _error(_surface, session, "extrude", sketch="Profile", depth=5, unit="mm")
    assert error.code == "SURFACE_FAILED"
    assert any("FeatureExtruRefSurface3" in line for line in error.details["attempts"])
    assert len(doc.features) == count


def test_a_feature_in_error_is_deleted_and_reported(sw):
    doc, _fake, session = _setup(sw, error_code=3)
    add_sketch(doc, "Profile")
    count = len(doc.features)
    error = _error(_surface, session, "extrude", sketch="Profile", depth=5, unit="mm")
    assert error.code == "SURFACE_FAILED"
    assert any("in error" in line for line in error.details["attempts"])
    assert len(doc.features) == count


def test_revolve_makes_a_surface_not_a_solid_and_converts_the_angle(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Profile")
    result = _surface(session, "revolve", sketch="Profile", angle=90, reverse=True)
    assert result["feature"] == "Surface-Revolve1"
    args = fake.calls[-1][1]
    assert args[1] is False  # IsSolid
    assert args[4] is True  # ReverseDir
    assert args[8] == pytest.approx(math.pi / 2)


def test_revolve_defaults_to_a_full_turn_and_marks_the_axis_with_4(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Profile")
    add_sketch(doc, "Axis")
    _surface(session, "revolve", sketch="Profile", axis="Axis")
    assert fake.calls[-1][1][8] == pytest.approx(2 * math.pi)


# ---------------------------------------------------------------------------
# sweep / loft / boundary / fill
# ---------------------------------------------------------------------------


def test_sweep_profile_is_mark_1_and_the_path_mark_4(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Profile")
    add_sketch(doc, "Path")
    result = _surface(session, "sweep", profiles=["Profile"], path="Path")
    assert result["api"] == "InsertSweepSurface3"
    assert result["bodies"] == 1
    assert fake.calls[-1][0] == "InsertSweepSurface3"


def test_sweep_guides_carry_mark_2(sw):
    doc, fake, session = _setup(sw)
    for name in ("Profile", "Path", "Guide"):
        add_sketch(doc, name)
    _surface(session, "sweep", profiles=["Profile"], path="Path", guides=["Guide"])
    assert fake.calls


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"path": "Path"}, "MISSING_PARAMETER"),
        ({"profiles": ["Profile"]}, "MISSING_PARAMETER"),
        ({"profiles": ["Profile"], "path": "Nope"}, "SURFACE_FAILED"),
    ],
)
def test_sweep_validation(sw, kwargs, code):
    doc, _fake, session = _setup(sw)
    add_sketch(doc, "Profile")
    add_sketch(doc, "Path")
    assert _error(_surface, session, "sweep", **kwargs).code == code


def test_loft_needs_two_profiles(sw):
    doc, fake, session = _setup(sw)
    for name in ("A", "B"):
        add_sketch(doc, name)
    result = _surface(session, "loft", profiles=["A", "B"])
    assert result["api"] == "InsertLoftRefSurface2"
    assert result["feature"] == "Surface-Loft1"
    assert fake.calls[-1][0] == "InsertLoftRefSurface2"
    assert _error(_surface, session, "loft", profiles=["A"]).code == "INVALID_PARAMETER"
    assert _error(_surface, session, "loft").code == "MISSING_PARAMETER"


def test_boundary_uses_the_surface_type_of_net_blend(sw):
    doc, fake, session = _setup(sw)
    for name in ("A", "B", "C", "D"):
        add_sketch(doc, name)
    result = _surface(session, "boundary", profiles=["A", "B"], guides=["C", "D"])
    assert result["api"] == "InsertNetBlend2(type=2)"
    kind, first, second = fake.calls[-1][1][:3]
    assert (kind, first, second) == (2, 2, 2)
    assert result["bodies"] == 1
    assert len(doc.bodies) == 1  # a solid would have been added by type 0 / 1


def test_fill_selects_the_boundary_edges_with_mark_1(sw):
    doc, fake, session = _setup(sw, sheets=1)
    edges = list(range(FIRST_SHEET_EDGE, FIRST_SHEET_EDGE + 4))
    result = _surface(session, "fill", edges=edges, curvature="tangent")
    assert result["api"] == "InsertFillSurface2(selection, mark 1)"
    assert result["bodies"] == 2
    assert _error(_surface, session, "fill").code == "MISSING_PARAMETER"
    assert _error(_surface, session, "fill", edges=edges, curvature="bumpy").code == "INVALID_PARAMETER"


def test_fill_takes_sketch_segments_too(sw):
    doc, _fake, session = _setup(sw)
    add_sketch(doc, "Loop", segments=4)
    result = _surface(session, "fill", segments=[{"sketch": "Loop", "segments": [0, 1, 2, 3]}])
    assert result["surface_type"] == "fill"
    error = _error(_surface, session, "fill", segments=[{"sketch": "Nope", "segments": [0]}])
    assert error.code == "SKETCH_NOT_FOUND"


# ---------------------------------------------------------------------------
# planar / offset / ruled / radiate / mid / flatten
# ---------------------------------------------------------------------------


def test_planar_from_a_sketch_or_edges(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Loop", segments=4)
    assert _surface(session, "planar", sketch="Loop")["feature"] == "Surface-Plane1"
    assert _surface(session, "planar", edges=[0, 1, 2, 3])["bodies"] == 2
    assert _error(_surface, session, "planar").code == "MISSING_PARAMETER"


def test_offset_converts_the_distance(sw):
    _doc, fake, session = _setup(sw, sheets=1)
    result = _surface(session, "offset", faces=[FIRST_SHEET_FACE], distance=5, reverse=True, unit="mm")
    assert result["feature"] == "Surface-Offset1"
    distance, reverse = fake.calls[-1][1]
    assert distance == pytest.approx(0.005)
    assert reverse is True
    _surface(session, "offset", faces=[FIRST_SHEET_FACE])
    assert fake.calls[-1][1][0] == 0.0  # a distance of 0 copies the face
    assert _error(_surface, session, "offset").code == "MISSING_PARAMETER"


def test_ruled_surface_is_surface_failed_while_solidworks_builds_it_in_error(sw):
    doc, fake, session = _setup(sw)
    count = len(doc.features)
    error = _error(_surface, session, "ruled", edges=[0], distance=10, ruled_kind="normal", unit="mm")
    assert error.code == "SURFACE_FAILED"
    assert len(error.details["attempts"]) == 2  # both flip directions were tried
    assert len(doc.features) == count


def test_ruled_surface_passes_the_kind_length_and_angle(sw):
    _doc, fake, session = _setup(sw, ruled_works=True)
    result = _surface(
        session, "ruled", edges=[0], distance=10, ruled_kind="normal", angle=15, reverse=True, unit="mm"
    )
    assert result["feature"] == "Ruled Surface1"
    kind, length, flip_pull, _flip, _sew, angle, coord, *_ = fake.calls[-1][1]
    assert kind == 2
    assert length == pytest.approx(0.01)
    assert flip_pull is True
    assert angle == pytest.approx(math.radians(15))
    assert coord is False


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"distance": 5}, "MISSING_PARAMETER"),
        ({"edges": [0]}, "MISSING_PARAMETER"),
        ({"edges": [0], "distance": 5, "ruled_kind": "wavy"}, "INVALID_PARAMETER"),
        ({"edges": [0], "distance": 5, "ruled_kind": "tapered_to_vector"}, "MISSING_PARAMETER"),
    ],
)
def test_ruled_validation(sw, kwargs, code):
    _doc, _fake, session = _setup(sw, ruled_works=True)
    assert _error(_surface, session, "ruled", **kwargs).code == code


def test_radiate_takes_the_edges_with_mark_2_and_the_plane_with_mark_1(sw):
    doc, fake, session = _setup(sw)
    result = _surface(session, "radiate", edges=[0], plane="Top Plane", distance=10, unit="mm")
    assert result["api"] == "InsertRadiateSurface(marks 2/1)"
    assert fake.calls[-1][1][0] == pytest.approx(0.01)
    assert _error(_surface, session, "radiate", edges=[0], distance=5).code == "MISSING_PARAMETER"
    assert _error(_surface, session, "radiate", edges=[0], plane="Top Plane").code == "MISSING_PARAMETER"


def test_mid_surface_uses_the_call_that_makes_the_body(sw):
    doc, fake, session = _setup(sw)
    result = _surface(session, "mid", faces=[0, 1])
    assert result["api"] == "FeatureManager.InsertMidSurface"
    assert result["bodies"] == 1
    assert _error(_surface, session, "mid", faces=[0]).code == "INVALID_PARAMETER"
    assert _error(_surface, session, "mid").code == "MISSING_PARAMETER"


def test_mid_surface_rejects_the_call_that_makes_an_empty_feature(sw):
    doc, fake, session = _setup(sw, refuse={"InsertMidSurface"})
    count = len(doc.features)
    error = _error(_surface, session, "mid", faces=[0, 1])
    assert error.code == "SURFACE_FAILED"
    assert any("no body" in line for line in error.details["attempts"])
    assert len(doc.features) == count  # the empty MidSurface feature was deleted


def test_flatten_fixes_the_start_vertex_of_the_given_edge(sw):
    _doc, fake, session = _setup(sw, sheets=1)
    result = _surface(session, "flatten", faces=[FIRST_SHEET_FACE], edges=[FIRST_SHEET_EDGE + 1])
    assert result["feature"] == "Surface-Flatten1"
    assert fake.calls[-1] == ("InsertFlattenSurface2", (1, False))
    # without edges the face's first edge supplies the vertex
    assert _surface(session, "flatten", faces=[FIRST_SHEET_FACE])["surface_type"] == "flatten"


# ---------------------------------------------------------------------------
# freeform / parting / from_mesh
# ---------------------------------------------------------------------------


def test_surface_types_without_an_api_are_unsupported(sw):
    _doc, _fake, session = _setup(sw, sheets=1)
    error = _error(_surface, session, "from_mesh", file_path="a.stl")
    assert error.code == "UNSUPPORTED_CAPABILITY"
    assert error.hint
    assert _error(_surface, session, "freeform", faces=[FIRST_SHEET_FACE]).code == "UNSUPPORTED_CAPABILITY"
    assert _error(_surface, session, "parting", edges=[FIRST_SHEET_EDGE]).code == "UNSUPPORTED_CAPABILITY"


def test_freeform_and_parting_call_the_documented_api_when_it_exists(sw):
    doc, fake, session = _setup(sw, sheets=1)
    manager = doc.FeatureManager
    manager.handle("InsertFreeform2", lambda *args: fake._make("Freeform", "Freeform"))
    manager.handle("InsertMoldPartingSurface", lambda *args: fake._make("Parting", "PartingSurface"))
    assert _surface(session, "freeform", faces=[FIRST_SHEET_FACE])["feature"] == "Freeform1"
    result = _surface(session, "parting", edges=[FIRST_SHEET_EDGE], plane="Top Plane", distance=2, unit="mm")
    assert result["feature"] == "Parting1"


def test_unknown_surface_type_is_invalid(sw):
    _doc, _fake, session = _setup(sw)
    assert _error(_surface, session, "wavy").code == "INVALID_PARAMETER"


# ---------------------------------------------------------------------------
# edits
# ---------------------------------------------------------------------------


def test_knit_selects_the_bodies_with_mark_1_and_merges_them(sw):
    doc, fake, session = _setup(sw, sheets=3)
    result = _edit(session, "knit", bodies=[1, 2, 3], gap=0.5, try_solid=True, unit="mm")
    assert result["feature"] == "Surface-Knit1"
    assert result["api"] == "InsertSewRefSurface(mark 1)"
    use_gap, solid, merge, tolerance, max_gap = fake.calls[-1][1]
    assert (use_gap, solid, merge) == (True, True, True)
    assert tolerance == pytest.approx(0.0005)
    assert max_gap == pytest.approx(0.0005)
    assert result["bodies"] == 2  # the box and the knitted body
    assert _error(_edit, session, "knit", bodies=[1]).code == "MISSING_PARAMETER"


def test_extend_by_distance_and_kind(sw):
    _doc, fake, session = _setup(sw, sheets=1)
    result = _edit(
        session,
        "extend",
        edges=[FIRST_SHEET_EDGE],
        distance=10,
        extend_end="distance",
        extend_kind="linear",
        unit="mm",
    )
    assert result["feature"] == "Surface-Extend1"
    linear, end, distance = fake.calls[-1][1]
    assert (linear, end) == (True, 0)
    assert distance == pytest.approx(0.01)
    _edit(session, "extend", faces=[FIRST_SHEET_FACE], distance=1, unit="mm")
    assert fake.calls[-1][1][:2] == (False, 0)


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({}, "MISSING_PARAMETER"),
        ({"edges": [FIRST_SHEET_EDGE]}, "MISSING_PARAMETER"),
        ({"edges": [FIRST_SHEET_EDGE], "extend_end": "up_to_surface"}, "MISSING_PARAMETER"),
        ({"edges": [FIRST_SHEET_EDGE], "distance": 1, "extend_kind": "round"}, "INVALID_PARAMETER"),
    ],
)
def test_extend_validation(sw, kwargs, code):
    _doc, _fake, session = _setup(sw, sheets=1)
    assert _error(_edit, session, "extend", **kwargs).code == code


def test_delete_face_option_patch_when_fill(sw):
    _doc, fake, session = _setup(sw)
    assert _edit(session, "delete_face", faces=[0])["feature"] == "Delete Face1"
    assert fake.calls[-1][1] == (0,)
    _edit(session, "delete_face", faces=[1], fill=True)
    assert fake.calls[-1][1] == (1,)
    assert _error(_edit, session, "delete_face").code == "MISSING_PARAMETER"


def test_replace_face_marks_the_target_1_and_the_replacement_2(sw):
    _doc, _fake, session = _setup(sw, sheets=1)
    result = _edit(session, "replace_face", faces=[1], replacement_faces=[FIRST_SHEET_FACE])
    assert result["api"] == "InsertFeatureReplaceFace(marks 1/2)"
    assert _error(_edit, session, "replace_face", faces=[1]).code == "MISSING_PARAMETER"


def test_delete_hole(sw):
    _doc, _fake, session = _setup(sw, sheets=1)
    result = _edit(session, "delete_hole", edges=[FIRST_SHEET_EDGE])
    assert result["feature"] == "DeleteHole1"
    assert _error(_edit, session, "delete_hole").code == "MISSING_PARAMETER"


def test_cut_with_a_surface_body_or_a_named_surface(sw):
    doc, fake, session = _setup(sw, sheets=1)
    assert _edit(session, "cut", tool_bodies=[FIRST_SHEET_BODY], reverse=True)["feature"] == "Surface-Cut1"
    assert fake.calls[-1][1][0] is True  # Flip
    add_sketch(doc, "Tool")
    assert _edit(session, "cut", tool="Tool")["edit_type"] == "cut"
    assert _error(_edit, session, "cut").code == "MISSING_PARAMETER"


def test_trim_is_surface_failed_where_solidworks_creates_nothing(sw):
    doc, fake, session = _setup(sw, sheets=1)
    count = len(doc.features)
    error = _error(_edit, session, "trim", tool="Top Plane", keep_faces=[FIRST_SHEET_FACE])
    assert error.code == "SURFACE_FAILED"
    assert len(doc.features) == count
    assert [name for name, _ in fake.calls[-2:]] == ["PreTrimSurface", "PostTrimSurface"]


def test_trim_standard_and_mutual_when_the_pair_of_calls_works(sw):
    doc, fake, session = _setup(sw, sheets=2, trim_works=True)
    result = _edit(session, "trim", tool="Top Plane", keep_faces=[FIRST_SHEET_FACE])
    assert result["feature"] == "Surface-Trim1"
    assert fake.calls[-2] == ("PreTrimSurface", (False, False, False, False))
    result = _edit(session, "trim", trim_kind="mutual", bodies=[1, 2], keep_faces=[FIRST_SHEET_FACE])
    assert fake.calls[-2] == ("PreTrimSurface", (True, False, False, False))
    assert result["edit_type"] == "trim"
    assert _error(_edit, session, "trim", keep_faces=[FIRST_SHEET_FACE]).code == "MISSING_PARAMETER"
    assert _error(_edit, session, "trim", tool="Top Plane").code == "MISSING_PARAMETER"
    assert _error(_edit, session, "trim", tool="Top Plane", keep_faces=[1], trim_kind="x").code == (
        "INVALID_PARAMETER"
    )


def test_untrim_faces_or_edges(sw):
    _doc, fake, session = _setup(sw, sheets=1)
    assert _edit(session, "untrim", faces=[FIRST_SHEET_FACE])["feature"] == "Surface-Untrim1"
    face_type, edge_type, distance, merge = fake.calls[-1][1]
    assert (face_type, edge_type, merge) == (0, 2, True)
    assert distance == 0.0
    _edit(session, "untrim", edges=[FIRST_SHEET_EDGE], distance=2, unit="mm")
    assert fake.calls[-1][1][2] == pytest.approx(0.002)
    assert _error(_edit, session, "untrim").code == "MISSING_PARAMETER"


def test_unknown_edit_type_and_stale_indices(sw):
    _doc, _fake, session = _setup(sw)
    assert _error(_edit, session, "polish").code == "INVALID_PARAMETER"
    error = _error(_edit, session, "delete_face", faces=[999])
    assert error.code == "INVALID_PARAMETER"
    assert "out of range" in error.message


# ---------------------------------------------------------------------------
# thicken
# ---------------------------------------------------------------------------


def test_thicken_a_surface_body_into_a_solid(sw):
    doc, fake, session = _setup(sw, sheets=1)
    result = _thicken(session, bodies=[FIRST_SHEET_BODY], thickness=2, side="both", unit="mm")
    assert result["feature"] == "Thicken1"
    assert result["cut"] is False
    assert result["api"] == "FeatureBossThicken(mark 0)"
    assert result["bodies"] == 2
    thickness, direction, face_index, fill, merge, scope, auto = fake.calls[-1][1]
    assert thickness == pytest.approx(0.002)
    assert (direction, face_index, fill, merge, scope, auto) == (2, 0, False, True, True, True)


def test_thicken_by_faces_side_and_fill_volume(sw):
    _doc, fake, session = _setup(sw, sheets=1)
    _thicken(session, faces=[FIRST_SHEET_FACE], thickness=1, side="side2", fill_volume=True, merge=False)
    thickness, direction, _face, fill, merge, *_ = fake.calls[-1][1]
    assert (direction, fill, merge) == (1, True, False)
    assert thickness == pytest.approx(1.0)  # unit defaults to the converter's metres here


def test_thickened_cut(sw):
    _doc, fake, session = _setup(sw, sheets=1)
    result = _thicken(session, bodies=[FIRST_SHEET_BODY], thickness=1, cut=True, unit="mm")
    assert result["cut"] is True
    assert result["feature"] == "Cut-Thicken1"
    assert result["bodies"] == 1  # a cut adds no body
    assert len(fake.calls[-1][1]) == 6


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"thickness": 1}, "MISSING_PARAMETER"),
        ({"bodies": [1], "thickness": 0}, "INVALID_PARAMETER"),
        ({"bodies": [1], "thickness": 1, "side": "up"}, "INVALID_PARAMETER"),
        ({"bodies": [9], "thickness": 1}, "INVALID_PARAMETER"),
    ],
)
def test_thicken_validation(sw, kwargs, code):
    _doc, _fake, session = _setup(sw, sheets=1)
    with pytest.raises(ToolError) as info:
        _thicken(session, **kwargs)
    assert info.value.code == code


def test_thicken_failure_is_surface_failed(sw):
    doc, _fake, session = _setup(sw, sheets=1, refuse={"FeatureBossThicken"})
    count = len(doc.features)
    with pytest.raises(ToolError) as info:
        _thicken(session, bodies=[FIRST_SHEET_BODY], thickness=1)
    assert info.value.code == "SURFACE_FAILED"
    assert len(doc.features) == count
