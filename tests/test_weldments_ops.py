"""Weldment ops (profiles, structural members, trim/extend, end caps, gussets, weld beads), run
against the fakes: the real ops, compat and selection; only SolidWorks is faked."""

from __future__ import annotations

import math

import pytest
from fakes import FakeApp, FakePart, FakeWeldments, install_profile_library

from solidworks_mcp.ops import sketch3d, weldments
from solidworks_mcp.util import units
from solidworks_mcp.util.result import ToolError

SIZES = ["20 x 20 x 2", "30 x 30 x 2.6", "40 x 40 x 4"]


@pytest.fixture
def library(tmp_path):
    """A profile folder like the 2023 install: ``iso/square tube.sldlfp`` (sizes are
    configurations) and ``custom/flat bar/<size>.sldlfp`` (one file per size)."""
    root = tmp_path / "weldment profiles"
    (root / "iso").mkdir(parents=True)
    for name in ("square tube", "pipe"):
        (root / "iso" / f"{name}.sldlfp").write_bytes(b"x")
    (root / "custom" / "flat bar").mkdir(parents=True)
    for size in ("20x3", "30x5"):
        (root / "custom" / "flat bar" / f"{size}.sldlfp").write_bytes(b"x")
    return root


def _setup(sw, library, **kwargs):
    doc = FakePart()
    app = FakeApp(doc)
    install_profile_library(app, library, {"square tube": SIZES, "pipe": ["25 x 2"]})
    weld = FakeWeldments(doc, **kwargs)
    return doc, weld, sw(doc, app)


def _frame(session, leg_top=0.5):
    """A 500 x 300 mm rectangle at y = 500 mm (segments 0-3) and four legs (4-7)."""
    top = [[0, 500, 0], [500, 500, 0], [500, 500, 300], [0, 500, 300]]
    entities = [{"type": "polyline", "closed": True, "points": top}]
    for x, z in ((0, 0), (500, 0), (500, 300), (0, 300)):
        entities.append({"type": "line", "start": [x, 0, z], "end": [x, leg_top * 1000, z]})
    return session.com.call(sketch3d.create_sketch3d, session, entities, unit="mm")["sketch"]


def _group(sketch, segments, **kwargs):
    base = dict.fromkeys(("corner_treatment", "gap", "rotation", "mirror", "merge_miter"))
    return {"sketch": sketch, "segments": segments, **base, **kwargs}


def _member(session, groups, **kwargs):
    defaults = {"standard": "iso", "profile_type": "square tube", "size": "20 x 20 x 2", "unit": "m"}
    defaults.update(kwargs)
    return session.com.call(weldments.create_structural_member, session, groups, **defaults)


def _error(session, func, *args, **kwargs) -> ToolError:
    with pytest.raises(ToolError) as info:
        session.com.call(func, session, *args, **kwargs)
    return info.value


def _frame_with_members(sw, library):
    doc, weld, session = _setup(sw, library)
    sketch = _frame(session)
    result = _member(
        session, [_group(sketch, [4, 5, 6, 7]), _group(sketch, [0, 1, 2, 3], corner_treatment="end_miter")]
    )
    return doc, weld, session, sketch, result


# ---------------------------------------------------------------------------
# profiles
# ---------------------------------------------------------------------------


def test_profiles_walk_standard_type_and_size(sw, library):
    _doc, _weld, session = _setup(sw, library)
    top = session.com.call(weldments.profiles, session)
    assert top["roots"] == [str(library)]
    assert top["standards"] == ["custom", "iso"]
    assert "note" not in top

    iso = session.com.call(weldments.profiles, session, "ISO")
    assert iso["profile_types"] == ["pipe", "square tube"]

    sizes = session.com.call(weldments.profiles, session, "iso", "Square Tube")["sizes"]
    assert [s["name"] for s in sizes] == SIZES
    assert {s["path"] for s in sizes} == {str(library / "iso" / "square tube.sldlfp")}
    assert [s["configuration"] for s in sizes] == SIZES


def test_profiles_read_a_folder_of_one_file_per_size(sw, library):
    _doc, _weld, session = _setup(sw, library)
    sizes = session.com.call(weldments.profiles, session, "custom", "flat bar")["sizes"]
    assert [s["name"] for s in sizes] == ["20x3", "30x5"]
    assert sizes[0]["path"].endswith("20x3.sldlfp")
    assert sizes[0]["configuration"] is None


def test_profiles_read_the_file_once_and_restore_the_document(sw, library):
    doc, _weld, session = _setup(sw, library)
    app = session.app
    for _ in range(2):
        session.com.call(weldments.profiles, session, "iso", "pipe")
    assert len(app.opened) == 1
    assert app.closed == ["pipe.sldlfp"]
    assert app.called("ActivateDoc3")[0][0] == doc.title


@pytest.mark.parametrize(
    ("args", "fragment"),
    [(("nope",), "standard"), (("iso", "nope"), "type")],
)
def test_profiles_unknown_names_list_the_choices(sw, library, args, fragment):
    _doc, _weld, session = _setup(sw, library)
    error = _error(session, weldments.profiles, *args)
    assert error.code == "PROFILE_NOT_FOUND"
    assert fragment in error.message
    assert "iso" in error.hint or "square tube" in error.hint


def test_profiles_work_without_solidworks(sw, tmp_path, monkeypatch):
    session = sw()
    session._app = None
    monkeypatch.setattr(weldments, "_DEFAULT_PROFILE_ROOTS", (str(tmp_path / "missing"),))
    result = weldments.profiles(session)
    assert result["roots"] == []
    assert result["standards"] == []
    assert "not connected" in result["note"]


def test_profiles_offline_use_the_installation_folder(sw, library, monkeypatch):
    session = sw()
    session._app = None
    monkeypatch.setattr(weldments, "_DEFAULT_PROFILE_ROOTS", (str(library),))
    top = weldments.profiles(session)
    assert top["standards"] == ["custom", "iso"]
    assert "note" in top
    # one-file-per-size folders need no SolidWorks; configurations do
    assert [s["name"] for s in weldments.profiles(session, "custom", "flat bar")["sizes"]] == ["20x3", "30x5"]
    assert weldments.profiles(session, "iso", "pipe")["sizes"] == []


# ---------------------------------------------------------------------------
# ensure_weldment
# ---------------------------------------------------------------------------


def test_ensure_weldment_inserts_once(sw, library):
    doc, weld, session = _setup(sw, library)
    first = session.com.call(weldments.ensure_weldment, session)
    second = session.com.call(weldments.ensure_weldment, session)
    assert first == {"feature": "Weldment", "created": True}
    assert second == {"feature": "Weldment", "created": False}
    assert weld.weldment_calls == 1


def test_ensure_weldment_reports_a_refusal(sw, library):
    doc, weld, session = _setup(sw, library)
    doc.FeatureManager.fail("InsertWeldmentFeature")
    error = _error(session, weldments.ensure_weldment)
    assert error.code == "WELDMENT_FAILED"


# ---------------------------------------------------------------------------
# structural members
# ---------------------------------------------------------------------------


def test_structural_member_builds_the_frame(sw, library):
    doc, weld, _session, _sketch, result = _frame_with_members(sw, library)
    assert result["feature"] == "square tube 20 x 20 x 2(1)"
    assert result["groups"] == 2
    assert result["bodies"] == 8
    assert result["configuration"] == "20 x 20 x 2"
    assert result["api"] == "InsertStructuralWeldment5/5"
    assert weld.weldment_calls == 1  # inserted on the way
    path, option, protrusion, groups, configuration = weld.member_calls[0]
    assert path.endswith(("iso/square tube.sldlfp", "iso\\square tube.sldlfp"))
    assert (option, protrusion, configuration) == (1, False, "20 x 20 x 2")  # 1 = simple cut
    legs, top = groups
    assert len(legs.Segments.value) == 4
    assert (legs.ApplyCornerTreatment, top.ApplyCornerTreatment, top.CornerTreatmentType) == (False, True, 1)


def test_group_values_override_the_call_level_ones(sw, library):
    doc, weld, session = _setup(sw, library)
    sketch = _frame(session)
    _member(
        session,
        [
            _group(
                sketch,
                [4, 5],
                rotation=30,
                mirror="vertical",
                gap=0.002,
                merge_miter=True,
                corner_treatment="end_butt1",
            ),
            _group(sketch, [6, 7]),
        ],
        rotation=90,
        mirror="horizontal",
    )
    first, second = weld.groups
    assert first.Angle == pytest.approx(math.radians(30))
    assert (first.MirrorProfile, first.MirrorProfileAxis) == (True, 2)
    assert first.GapWithinGroup == pytest.approx(0.002)
    assert first.GapForOtherGroups == pytest.approx(0.002)
    assert (first.MiterMergeCondition, first.CornerTreatmentType) == (True, 2)
    assert second.Angle == pytest.approx(math.radians(90))
    assert (second.MirrorProfile, second.MirrorProfileAxis) == (True, 1)


def test_group_gap_converts_from_the_call_unit(sw, library):
    _doc, weld, session = _setup(sw, library)
    sketch = _frame(session)
    _member(
        session,
        [_group(sketch, [4], corner_treatment="end_miter", gap=2)],
        unit="mm",
        converter=units.UnitConverter("mm"),
    )
    assert weld.groups[0].GapWithinGroup == pytest.approx(0.002)


def test_member_falls_back_to_insert_structural_weldment4(sw, library):
    _doc, weld, session = _setup(sw, library)
    sketch = _frame(session)
    weld.refuse.add("InsertStructuralWeldment5")
    result = _member(session, [_group(sketch, [4, 5])])
    assert result["api"] == "InsertStructuralWeldment4/4"


def test_member_accepts_a_profile_file_and_size(sw, library):
    _doc, weld, session = _setup(sw, library)
    sketch = _frame(session)
    path = str(library / "iso" / "pipe.sldlfp")
    result = _member(
        session, [_group(sketch, [4])], standard=None, profile_type=None, size=None, profile_file=path
    )
    assert result["configuration"] == "25 x 2"  # the only size of the file
    assert weld.member_calls[0][0] == path


def test_member_size_matches_loosely(sw, library):
    _doc, weld, session = _setup(sw, library)
    sketch = _frame(session)
    result = _member(session, [_group(sketch, [4])], size="30x30x2.6")
    assert result["configuration"] == "30 x 30 x 2.6"


def test_member_transfer_material_is_applied_through_the_definition(sw, library):
    _doc, weld, session = _setup(sw, library)
    sketch = _frame(session)
    result = _member(session, [_group(sketch, [4])], transfer_material=True)
    assert weld.features[-1].definition.TransferMaterial is True
    assert "warnings" not in result


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"size": "99 x 99"}, "PROFILE_NOT_FOUND"),
        ({"profile_type": "nope"}, "PROFILE_NOT_FOUND"),
        ({"size": None}, "MISSING_PARAMETER"),
        ({"standard": None, "profile_type": None}, "MISSING_PARAMETER"),
        ({"profile_file": "missing.sldlfp"}, "PROFILE_NOT_FOUND"),
    ],
)
def test_member_profile_errors(sw, library, kwargs, code):
    _doc, _weld, session = _setup(sw, library)
    sketch = _frame(session)
    error = _error(
        session,
        weldments.create_structural_member,
        [_group(sketch, [4])],
        **{"standard": "iso", "profile_type": "square tube", "size": "20 x 20 x 2", "unit": "m", **kwargs},
    )
    assert error.code == code
    assert error.hint


@pytest.mark.parametrize(
    ("group", "code"),
    [
        ({"segments": [99]}, "INVALID_PARAMETER"),
        ({"segments": []}, "INVALID_PARAMETER"),
        ({"sketch": "Missing"}, "SKETCH_NOT_FOUND"),
        ({"corner_treatment": "bevel"}, "INVALID_PARAMETER"),
        ({"mirror": "diagonal"}, "INVALID_PARAMETER"),
    ],
)
def test_member_group_errors(sw, library, group, code):
    _doc, _weld, session = _setup(sw, library)
    sketch = _frame(session)
    error = _error(
        session,
        weldments.create_structural_member,
        [{**_group(sketch, [4]), **group}],
        standard="iso",
        profile_type="square tube",
        size="20 x 20 x 2",
        unit="m",
    )
    assert error.code == code


def test_member_without_groups_is_rejected(sw, library):
    _doc, _weld, session = _setup(sw, library)
    assert _error(session, weldments.create_structural_member, [], standard="iso").code == "MISSING_PARAMETER"


def test_member_refused_by_solidworks_names_the_attempts(sw, library):
    _doc, weld, session = _setup(sw, library)
    sketch = _frame(session)
    weld.refuse.update({"InsertStructuralWeldment5", "InsertStructuralWeldment4"})
    error = _error(
        session,
        weldments.create_structural_member,
        [_group(sketch, [4])],
        standard="iso",
        profile_type="square tube",
        size="20 x 20 x 2",
        unit="m",
    )
    assert error.code == "STRUCTURAL_MEMBER_FAILED"
    assert "InsertStructuralWeldment5" in str(error.details)


# ---------------------------------------------------------------------------
# trim / extend
# ---------------------------------------------------------------------------

LEGS = [0, 1, 2, 3]  # body indices after the frame: legs first, then the four top members
TOP = [4, 5, 6, 7]
BOTTOM = 2  # box_body face order: -Z, +Z, -Y, +Y, -X, +X; -Y is the end of a leg that starts at y = 0


def _trim(session, trim_type="end_trim", bodies=(0,), **kwargs):
    kwargs.setdefault("boundary_bodies", [4])
    return session.com.call(weldments.trim_extend, session, trim_type, list(bodies), unit="m", **kwargs)


def test_trim_passes_bodies_boundary_and_options(sw, library):
    doc, weld, session, _sketch, _result = _frame_with_members(sw, library)
    result = _trim(session, bodies=[0, 1], boundary_bodies=[4, 5])
    assert result["feature"] == "Trim/Extend1"
    assert result["trim_type"] == "end_trim"
    cond, options, gap, trimmed, boundary = weld.trim_calls[0]
    assert (cond, options, gap) == (4, 1, 0.0)  # 4 = trim; option bit 1 = allow extension
    assert trimmed == [doc.bodies[0], doc.bodies[1]]
    assert boundary == [doc.bodies[4], doc.bodies[5]]


@pytest.mark.parametrize(
    ("trim_type", "value"), [("end_trim", 4), ("end_miter", 1), ("end_butt1", 2), ("end_butt2", 3)]
)
def test_trim_kinds(sw, library, trim_type, value):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    _trim(session, trim_type)
    assert weld.trim_calls[0][0] == value


def test_trim_extension_flag_and_gap(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    _trim(session, allow_extension=False)
    _trim(session, allow_extension=True, gap=0.002)
    assert weld.trim_calls[0][1:3] == (0, 0.0)
    assert weld.trim_calls[1][1] == 1 | 8  # extension and weld gap
    assert weld.trim_calls[1][2] == pytest.approx(0.002)


def test_trim_against_planar_faces(sw, library):
    doc, weld, session, *_ = _frame_with_members(sw, library)
    _trim(session, boundary_bodies=None, boundary_faces=[BOTTOM])
    boundary = weld.trim_calls[0][4]
    assert boundary == [doc.bodies[0].faces[BOTTOM]]


def test_trim_converts_the_gap(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    session.com.call(
        weldments.trim_extend,
        session,
        "end_trim",
        [0],
        boundary_bodies=[4],
        gap=3,
        unit="mm",
        converter=units.UnitConverter("mm"),
    )
    assert weld.trim_calls[0][2] == pytest.approx(0.003)


def test_trim_needs_a_boundary(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    error = _error(session, weldments.trim_extend, "end_miter", [0], unit="m")
    assert error.code == "MISSING_PARAMETER"
    assert weld.trim_calls == []


def test_trim_error_feature_is_removed(sw, library):
    doc, weld, session, *_ = _frame_with_members(sw, library)
    # a boundary that selects nothing: SolidWorks answers with a feature in error (51)
    doc.FeatureManager.handle(
        "InsertWeldmentTrimFeature2", lambda *a: weld._feature("Trim/Extend", "X", error=51)
    )
    error = _error(session, weldments.trim_extend, "end_trim", [0], boundary_bodies=[4], unit="m")
    assert error.code == "WELDMENT_FAILED"
    assert "51" in error.message
    assert all(f.type_name != "X" for f in doc.features)


@pytest.mark.parametrize(
    ("args", "kwargs", "code"),
    [
        (("end_cut", [0]), {"boundary_bodies": [4]}, "INVALID_PARAMETER"),
        (("end_trim", []), {"boundary_bodies": [4]}, "MISSING_PARAMETER"),
        (("end_trim", [99]), {"boundary_bodies": [4]}, "INVALID_PARAMETER"),
        (("end_trim", [0]), {"boundary_faces": [999]}, "INVALID_PARAMETER"),
    ],
)
def test_trim_validation(sw, library, args, kwargs, code):
    _doc, _weld, session, *_ = _frame_with_members(sw, library)
    assert _error(session, weldments.trim_extend, *args, unit="m", **kwargs).code == code


def test_trim_refused_by_solidworks(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    weld.refuse.add("InsertWeldmentTrimFeature2")
    assert (
        _error(session, weldments.trim_extend, "end_trim", [0], boundary_bodies=[4]).code == "WELDMENT_FAILED"
    )


# ---------------------------------------------------------------------------
# end caps
# ---------------------------------------------------------------------------


def _cap(session, faces=(BOTTOM,), **kwargs):
    kwargs.setdefault("thickness", 0.005)
    kwargs.setdefault("unit", "m")
    return session.com.call(weldments.end_cap, session, list(faces), **kwargs)


def test_end_cap_selects_the_faces_and_adds_one_cap_each(sw, library):
    doc, weld, session, *_ = _frame_with_members(sw, library)
    before = len(doc.bodies)
    faces = [BOTTOM, 6 + BOTTOM]
    result = _cap(session, faces, offset=0.002)
    assert result["feature"] == "End Cap1"
    assert result["faces"] == faces
    assert result["bodies_added"] == 2
    assert len(doc.bodies) == before + 2
    args, selected = weld.end_cap_calls[0]
    assert selected == [doc.bodies[0].faces[BOTTOM], doc.bodies[1].faces[BOTTOM]]
    # Depth, GivenOffset, Chamfer, Offset, Ratio, ChamferValue, CornerTreatment, DepthOffset, Reverse, Inward
    assert args == (0.005, True, False, 0.002, 0.5, 0.0, False, 0.0, False, 1)


def test_end_cap_inward_ratio_and_chamfer(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    _cap(session, direction="inward", inset_ratio=0.25, corner="chamfer", corner_size=0.001)
    args, _ = weld.end_cap_calls[0]
    assert args == (0.005, False, True, 0.0, 0.25, 0.001, True, 0.0, False, 2)


def test_end_cap_fillet_corner(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    _cap(session, corner="fillet", corner_size=0.001)
    args, _ = weld.end_cap_calls[0]
    assert (args[2], args[6]) == (False, True)  # not a chamfer, but a corner treatment


def test_end_cap_converts_lengths(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    session.com.call(
        weldments.end_cap,
        session,
        [BOTTOM],
        thickness=5,
        offset=2,
        unit="mm",
        converter=units.UnitConverter("mm"),
    )
    args, _ = weld.end_cap_calls[0]
    assert (args[0], args[3]) == (pytest.approx(0.005), pytest.approx(0.002))


@pytest.mark.parametrize(
    ("faces", "kwargs", "code"),
    [
        ([], {}, "MISSING_PARAMETER"),
        ([999], {}, "INVALID_PARAMETER"),
        ([BOTTOM], {"direction": "up"}, "INVALID_PARAMETER"),
        ([BOTTOM], {"corner": "round"}, "INVALID_PARAMETER"),
        ([BOTTOM], {"thickness": 0}, "INVALID_PARAMETER"),
    ],
)
def test_end_cap_validation(sw, library, faces, kwargs, code):
    _doc, _weld, session, *_ = _frame_with_members(sw, library)
    kwargs = {"thickness": 0.005, "unit": "m", **kwargs}
    assert _error(session, weldments.end_cap, faces, **kwargs).code == code


def test_end_cap_refused_by_solidworks(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    weld.refuse.add("InsertEndCapFeature3")
    error = _error(session, weldments.end_cap, [BOTTOM], thickness=0.005, unit="m")
    assert error.code == "WELDMENT_FAILED"
    assert "InsertEndCapFeature3" in str(error.details)


# ---------------------------------------------------------------------------
# gussets
# ---------------------------------------------------------------------------

LEG_FACE = 5  # +X face of the first leg body
TOP_FACE = 6 * 4 + 2  # -Y face of the first top member


def _gusset(session, faces=(LEG_FACE, TOP_FACE), **kwargs):
    defaults = {"d1": 0.05, "d2": 0.04, "thickness": 0.005, "unit": "m"}
    defaults.update(kwargs)
    return session.com.call(weldments.gusset, session, list(faces), **defaults)


def test_gusset_selects_both_faces_and_passes_the_profile(sw, library):
    doc, weld, session, *_ = _frame_with_members(sw, library)
    result = _gusset(session)
    assert result["feature"] == "Gusset1"
    assert result["faces"] == [LEG_FACE, TOP_FACE]
    assert result["bodies_added"] == 1
    args, selected = weld.gusset_calls[0]
    assert selected == [doc.bodies[0].faces[LEG_FACE], doc.bodies[4].faces[2]]
    # Depth, DirType, LocType, IsTriangle, D1, D2, D3, Angle, D4, Offset, OffsetValue, Curve, ...
    assert args[:4] == (0.005, 1, 1, True)
    assert (args[4], args[5], args[6], args[7]) == (0.05, 0.04, 0.0, 0.0)
    assert (args[9], args[10]) == (False, 0.0)
    assert args[19] is False  # no chamfer


def test_gusset_polygon_side_location_offset_and_chamfer(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    _gusset(
        session,
        profile="polygonal",
        d3=0.01,
        side="left",
        location="end",
        offset=0.002,
        chamfer=0.003,
    )
    _gusset(session, profile="polygonal", angle=30, side="right", location="start")
    first, _ = weld.gusset_calls[0]
    second, _ = weld.gusset_calls[1]
    assert first[:4] == (0.005, 0, 2, False)  # left = inner = 0; end = 2; polygon
    assert first[6] == 0.01
    assert (first[9], first[10]) == (True, 0.002)
    assert first[14] is True  # the length d3 is the driving value
    assert (first[15], first[16], first[19]) == (0.003, 0.003, True)
    assert second[:4] == (0.005, 2, 0, False)
    assert second[7] == pytest.approx(math.radians(30))
    assert second[14] is False  # the angle drives


def test_gusset_converts_lengths(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    session.com.call(
        weldments.gusset,
        session,
        [LEG_FACE, TOP_FACE],
        d1=50,
        d2=40,
        thickness=5,
        unit="mm",
        converter=units.UnitConverter("mm"),
    )
    args, _ = weld.gusset_calls[0]
    assert (args[0], args[4], args[5]) == (pytest.approx(0.005), pytest.approx(0.05), pytest.approx(0.04))


@pytest.mark.parametrize(
    ("faces", "kwargs", "code"),
    [
        ([LEG_FACE], {}, "INVALID_PARAMETER"),
        ([LEG_FACE, TOP_FACE, 0], {}, "INVALID_PARAMETER"),
        ([LEG_FACE, 9999], {}, "INVALID_PARAMETER"),
        ([LEG_FACE, TOP_FACE], {"profile": "round"}, "INVALID_PARAMETER"),
        ([LEG_FACE, TOP_FACE], {"side": "top"}, "INVALID_PARAMETER"),
        ([LEG_FACE, TOP_FACE], {"location": "middle"}, "INVALID_PARAMETER"),
        ([LEG_FACE, TOP_FACE], {"profile": "polygonal"}, "MISSING_PARAMETER"),
        ([LEG_FACE, TOP_FACE], {"thickness": 0}, "INVALID_PARAMETER"),
    ],
)
def test_gusset_validation(sw, library, faces, kwargs, code):
    _doc, _weld, session, *_ = _frame_with_members(sw, library)
    assert (
        _error(
            session,
            weldments.gusset,
            faces,
            **{"d1": 0.05, "d2": 0.04, "thickness": 0.005, "unit": "m", **kwargs},
        ).code
        == code
    )


def test_gusset_refused_by_solidworks_says_so(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    weld.refuse.add("InsertGussetFeature3")
    error = _error(
        session, weldments.gusset, [LEG_FACE, TOP_FACE], d1=0.05, d2=0.04, thickness=0.005, unit="m"
    )
    assert error.code == "WELDMENT_FAILED"
    assert "InsertGussetFeature3" in str(error.details)
    assert "2023" in error.hint


# ---------------------------------------------------------------------------
# weld beads
# ---------------------------------------------------------------------------


def _bead(session, **kwargs):
    kwargs.setdefault("size", 0.003)
    kwargs.setdefault("unit", "m")
    return session.com.call(weldments.weld_bead, session, **kwargs)


def test_weld_bead_between_face_sets(sw, library):
    doc, weld, session, *_ = _frame_with_members(sw, library)
    result = _bead(session, faces=[LEG_FACE], second_faces=[TOP_FACE])
    assert result == {
        "feature": "Fillet Weld1",
        "size": 0.003,
        "sides": "selected",
        "api": "InsertCosmeticWeldBead2/4",
    }
    mode, first, second, size = weld.bead_calls[0]
    assert (mode, size) == (0, 0.003)  # weld geometry
    assert first == [doc.bodies[0].faces[LEG_FACE]]
    assert second == [doc.bodies[4].faces[2]]


def test_weld_bead_along_edges_uses_the_path_mode(sw, library):
    doc, weld, session, *_ = _frame_with_members(sw, library)
    _bead(session, edges=[0, 1])
    mode, first, second, _size = weld.bead_calls[0]
    assert mode == 1
    assert first == [doc.bodies[0].edges[0], doc.bodies[0].edges[1]]
    assert second is None  # a null dispatch


def test_weld_bead_both_sides_and_intermittent_go_through_the_definition(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    result = _bead(
        session,
        faces=[LEG_FACE],
        second_faces=[TOP_FACE],
        sides="both",
        intermittent={"length": 0.01, "pitch": 0.03},
    )
    assert "warnings" not in result
    data = weld.features[-1].definition
    assert (data.Side, data.IntermittentWeld, data.GapOrPitch) == (2, True, True)
    assert (data.IntermittentWeldLength, data.Pitch, data.BeadSize) == (0.01, 0.03, 0.003)
    assert data.released is True


def test_weld_bead_options_solidworks_refuses_come_back_as_a_warning(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    weld_feature_hook = weld._feature

    def refusing(*args, **kwargs):
        feature = weld_feature_hook(*args, **kwargs)
        feature.handle("ModifyDefinition", lambda definition, top_doc, component: False)
        return feature

    weld._feature = refusing
    result = _bead(session, faces=[LEG_FACE], second_faces=[TOP_FACE], sides="both")
    assert result["feature"] == "Fillet Weld1"
    assert "not applied" in result["warnings"][0]


def test_weld_bead_falls_back_to_the_selection_based_call(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    weld.refuse.add("InsertCosmeticWeldBead2")
    result = _bead(session, faces=[LEG_FACE], second_faces=[TOP_FACE])
    assert result["api"] == "InsertCosmeticWeldBead/1"
    assert result["feature"].startswith("Weld Bead")
    assert weld.bead_calls[-1][:2] == ("selected", 2)


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({}, "INVALID_PARAMETER"),
        ({"faces": [LEG_FACE]}, "INVALID_PARAMETER"),
        ({"faces": [LEG_FACE], "second_faces": [TOP_FACE], "edges": [0]}, "INVALID_PARAMETER"),
        ({"faces": [LEG_FACE], "second_faces": [TOP_FACE], "sides": "left"}, "INVALID_PARAMETER"),
        ({"faces": [LEG_FACE], "second_faces": [TOP_FACE], "size": 0}, "INVALID_PARAMETER"),
        (
            {"faces": [LEG_FACE], "second_faces": [TOP_FACE], "intermittent": {"length": 0.01}},
            "INVALID_PARAMETER",
        ),
        ({"faces": [LEG_FACE], "second_faces": [9999]}, "INVALID_PARAMETER"),
        ({"edges": [9999]}, "INVALID_PARAMETER"),
    ],
)
def test_weld_bead_validation(sw, library, kwargs, code):
    _doc, _weld, session, *_ = _frame_with_members(sw, library)
    kwargs = {"size": 0.003, "unit": "m", **kwargs}
    assert _error(session, weldments.weld_bead, **kwargs).code == code


def test_weld_bead_refused_by_solidworks_says_so(sw, library):
    _doc, weld, session, *_ = _frame_with_members(sw, library)
    weld.refuse.update({"InsertCosmeticWeldBead2", "InsertCosmeticWeldBead"})
    error = _error(
        session, weldments.weld_bead, faces=[LEG_FACE], second_faces=[TOP_FACE], size=0.003, unit="m"
    )
    assert error.code == "WELDMENT_FAILED"
    assert "InsertCosmeticWeldBead2" in str(error.details)
