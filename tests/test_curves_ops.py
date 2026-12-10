"""Curve ops (XYZ and reference-point curves, helix, spiral, split line, projected and composite
curves) run against the fakes: the real ops, compat and selection; only SolidWorks is faked."""

from __future__ import annotations

import math

import pytest
from fakes import FakeCurves, FakePart, add_ref_point, add_sketch, box_body

from solidworks_mcp.ops import curves
from solidworks_mcp.util import units
from solidworks_mcp.util.result import ToolError


def _setup(sw, **kwargs):
    doc = FakePart(bodies=[box_body()])
    fake = FakeCurves(doc, **kwargs)
    return doc, fake, sw(doc)


def _curve(session, curve_type, **kwargs):
    kwargs.setdefault("converter", units.UnitConverter("m"))
    return session.com.call(curves.create_curve, session, curve_type, **kwargs)


def _error(session, curve_type, **kwargs) -> ToolError:
    with pytest.raises(ToolError) as info:
        _curve(session, curve_type, **kwargs)
    return info.value


def _blank():
    return dict.fromkeys(("sketch", "faces"))


# ---------------------------------------------------------------------------
# xyz_points / reference_points
# ---------------------------------------------------------------------------


def test_xyz_points_convert_to_metres_and_create_the_curve(sw):
    doc, fake, session = _setup(sw)
    result = _curve(session, "xyz_points", points=[[0, 0, 0], [50, 20, 10], [100, 0, 30]], unit="mm")
    assert result["curve_type"] == "xyz_points"
    assert result["feature"] == "Curve1"
    assert result["api"].startswith("InsertCurveFileBegin")
    assert fake.points == [(0.0, 0.0, 0.0), (0.05, 0.02, 0.01), (0.1, 0.0, 0.03)]
    assert doc.find("Curve1").type_name == "CurveInFile"


def test_xyz_points_closed_repeats_the_first_point(sw):
    _doc, fake, session = _setup(sw)
    _curve(session, "xyz_points", points=[[0, 0, 0], [1, 0, 0], [1, 1, 0]], closed=True, unit="m")
    assert fake.points[-1] == fake.points[0]
    assert len(fake.points) == 4


@pytest.mark.parametrize(
    ("points", "code"),
    [
        (None, "MISSING_PARAMETER"),
        ([[0, 0, 0]], "MISSING_PARAMETER"),
        ([[0, 0, 0], [1, 2]], "INVALID_PARAMETER"),
    ],
)
def test_xyz_points_validate_the_points(sw, points, code):
    _doc, _fake, session = _setup(sw)
    assert _error(session, "xyz_points", points=points).code == code


def test_xyz_points_failure_leaves_no_feature(sw):
    doc, _fake, session = _setup(sw, refuse={"xyz"})
    count = len(doc.features)
    assert _error(session, "xyz_points", points=[[0, 0, 0], [1, 0, 0]]).code == "CURVE_FAILED"
    assert len(doc.features) == count


def test_reference_points_read_the_point_coordinates(sw):
    doc, fake, session = _setup(sw)
    for name, point in (
        ("Point1", (0.0, 0.0, 0.0)),
        ("Point2", (0.02, 0.03, 0.0)),
        ("Point3", (0.05, 0.0, 0.01)),
    ):
        add_ref_point(doc, name, point)
    result = _curve(session, "reference_points", reference_points=["Point1", "Point2", "Point3"])
    assert result["curve_type"] == "reference_points"
    assert result["point_count"] == 3
    assert fake.points == [(0.0, 0.0, 0.0), (0.02, 0.03, 0.0), (0.05, 0.0, 0.01)]


def test_reference_points_name_must_be_a_reference_point(sw):
    doc, _fake, session = _setup(sw)
    add_ref_point(doc, "Point1", (0, 0, 0))
    error = _error(session, "reference_points", reference_points=["Point1", "Front Plane"])
    assert error.code == "ENTITY_NOT_FOUND"
    assert _error(session, "reference_points", reference_points=["Point1"]).code == "MISSING_PARAMETER"


# ---------------------------------------------------------------------------
# helix / spiral
# ---------------------------------------------------------------------------


def _helix_args(fake):
    return fake.calls[-1][1]


def test_helix_pitch_and_revolutions(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Base")
    result = _curve(
        session, "helix", sketch="Base", defined_by="pitch_revolution", pitch=10, revolutions=5, unit="mm"
    )
    assert result["feature"] == "Helix/Spiral1"
    assert result["api"] == "InsertHelix"
    reverse, clockwise, tapered, outward, definition, height, pitch, revs, taper, start = _helix_args(fake)
    assert (reverse, clockwise, tapered, outward, definition) == (False, True, False, False, 0)
    assert pitch == pytest.approx(0.01)
    assert revs == 5
    assert (taper, start) == (0.0, 0.0)


def test_helix_taper_and_start_angle_are_radians(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Base")
    _curve(
        session,
        "helix",
        sketch="Base",
        defined_by="height_pitch",
        height=50,
        pitch=10,
        taper_angle=10,
        taper_outward=True,
        start_angle=90,
        clockwise=False,
        reverse=True,
        unit="mm",
    )
    reverse, clockwise, tapered, outward, definition, height, pitch, _revs, taper, start = _helix_args(fake)
    assert (reverse, clockwise, tapered, outward, definition) == (True, False, True, True, 2)
    assert height == pytest.approx(0.05)
    assert taper == pytest.approx(math.radians(10))
    assert start == pytest.approx(math.pi / 2)


def test_helix_defined_by_is_inferred_from_the_given_values(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Base")
    _curve(session, "helix", sketch="Base", height=0.04, revolutions=4, unit="m")
    assert _helix_args(fake)[4] == 1


def test_spiral_needs_pitch_and_revolutions_and_ignores_height(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Base")
    _curve(session, "spiral", sketch="Base", pitch=5, revolutions=5, taper_angle=30, unit="mm")
    args = _helix_args(fake)
    assert args[4] == 3
    assert args[2] is False  # taper is a helix-only option
    assert _error(session, "spiral", sketch="Base", pitch=5).code == "MISSING_PARAMETER"


@pytest.mark.parametrize(
    ("kind", "kwargs", "code"),
    [
        ("helix", {"defined_by": "pitch_revolution", "pitch": 5}, "MISSING_PARAMETER"),
        ("helix", {"defined_by": "nope", "pitch": 5, "revolutions": 2}, "INVALID_PARAMETER"),
        ("helix", {"pitch": 5}, "MISSING_PARAMETER"),
        ("helix", {"sketch": None, "pitch": 5, "revolutions": 2}, "MISSING_PARAMETER"),
    ],
)
def test_helix_validation(sw, kind, kwargs, code):
    doc, _fake, session = _setup(sw)
    add_sketch(doc, "Base")
    kwargs = {"sketch": "Base", **kwargs}
    assert _error(session, kind, **kwargs).code == code


def test_helix_failure_is_curve_failed_with_the_hint(sw):
    doc, _fake, session = _setup(sw, refuse={"helix"})
    add_sketch(doc, "Base")
    error = _error(session, "helix", sketch="Base", pitch=5, revolutions=2, unit="mm")
    assert error.code == "CURVE_FAILED"
    assert "circle" in error.hint


def test_helix_unknown_sketch_is_reported(sw):
    _doc, _fake, session = _setup(sw)
    assert _error(session, "helix", sketch="Nope", pitch=5, revolutions=2).code == "ENTITY_NOT_FOUND"


# ---------------------------------------------------------------------------
# split line
# ---------------------------------------------------------------------------


def test_split_projection_selects_sketch_mark_4_and_faces_mark_1(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Split_Sketch")
    result = _curve(session, "split_line", split_kind="projection", sketch="Split_Sketch", faces=[1, 3])
    assert result["split_kind"] == "projection"
    assert result["feature"] == "Split Line1"
    assert fake.calls == [("InsertSplitLineProject", (False, False))]


def test_split_projection_flips_when_the_first_direction_creates_nothing(sw):
    doc, fake, session = _setup(sw, needs_flip=True)
    add_sketch(doc, "Split_Sketch")
    result = _curve(session, "split_line", split_kind="projection", sketch="Split_Sketch", faces=[1])
    assert [args for _name, args in fake.calls] == [(False, False), (False, True)]
    assert result["api"] == "InsertSplitLineProject(False, True)"


def test_split_projection_passes_single_direction_and_reverse(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Split_Sketch")
    _curve(
        session,
        "split_line",
        split_kind="projection",
        sketch="Split_Sketch",
        faces=[1],
        single_direction=True,
        reverse=True,
    )
    assert fake.calls[0][1] == (True, True)


def test_split_silhouette_uses_the_direction_plane(sw):
    _doc, fake, session = _setup(sw)
    result = _curve(session, "split_line", split_kind="silhouette", sketch="Front Plane", faces=[0])
    assert result["split_kind"] == "silhouette"
    assert fake.calls == [("InsertSplitLineSil", ())]


def test_split_silhouette_accepts_bodies_for_the_faces(sw):
    _doc, fake, session = _setup(sw)
    _curve(session, "split_line", split_kind="silhouette", sketch="Front Plane", bodies=[0])
    assert fake.calls == [("InsertSplitLineSil", ())]


@pytest.mark.parametrize(
    ("kind", "kwargs", "code"),
    [
        ("projection", {"faces": [1]}, "MISSING_PARAMETER"),
        ("projection", {"sketch": "S"}, "MISSING_PARAMETER"),
        ("projection", {"sketch": "S", "faces": [99]}, "INVALID_PARAMETER"),
        ("silhouette", {"faces": [1]}, "MISSING_PARAMETER"),
        ("intersection", {"faces": [1]}, "MISSING_PARAMETER"),
        ("nope", {"faces": [1]}, "INVALID_PARAMETER"),
    ],
)
def test_split_line_validation(sw, kind, kwargs, code):
    doc, _fake, session = _setup(sw)
    add_sketch(doc, "S")
    assert _error(session, "split_line", split_kind=kind, **kwargs).code == code


def test_split_line_creating_nothing_is_curve_failed(sw):
    doc, _fake, session = _setup(sw, refuse={"split"})
    add_sketch(doc, "S")
    error = _error(session, "split_line", split_kind="projection", sketch="S", faces=[1])
    assert error.code == "CURVE_FAILED"
    assert error.details["attempts"]


def test_a_feature_in_error_is_deleted_and_reported_as_curve_failed(sw):
    """SolidWorks shows "Some items are no longer in the model" for such a feature."""
    doc, _fake, session = _setup(sw, error_code=37)
    add_sketch(doc, "S")
    names = [f.Name for f in doc.features]
    error = _error(session, "split_line", split_kind="projection", sketch="S", faces=[1])
    assert error.code == "CURVE_FAILED"
    assert [f.Name for f in doc.features] == names
    assert "feature in error" in str(error.details["attempts"])


def test_a_helix_in_error_is_deleted(sw):
    doc, _fake, session = _setup(sw, error_code=2)
    add_sketch(doc, "Base")
    names = [f.Name for f in doc.features]
    assert _error(session, "helix", sketch="Base", pitch=5, revolutions=2, unit="mm").code == "CURVE_FAILED"
    assert [f.Name for f in doc.features] == names


def test_split_intersection_calls_the_documented_api(sw):
    doc, fake, session = _setup(sw)
    manager = doc.FeatureManager
    manager.handle("InsertSplitLineIntersect", lambda option: None)
    error = _error(session, "split_line", split_kind="intersection", sketch="Front Plane", faces=[1])
    assert error.code == "CURVE_FAILED"
    assert [c[0] for c in manager.calls] == ["InsertSplitLineIntersect"] * 3
    assert fake.calls == []


# ---------------------------------------------------------------------------
# projected curve
# ---------------------------------------------------------------------------


def test_projected_sketch_on_faces(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Sketch1")
    result = _curve(session, "projected", project_kind="sketch_on_faces", sketch="Sketch1", faces=[1])
    assert result["feature"] == "Curve1"
    assert result["project_kind"] == "sketch_on_faces"
    assert fake.calls == [("InsertProjectedSketch2", (0,))]


def test_projected_retries_with_the_opposite_direction(sw):
    doc, fake, session = _setup(sw, needs_reverse=True)
    add_sketch(doc, "Sketch1")
    result = _curve(session, "projected", project_kind="sketch_on_faces", sketch="Sketch1", faces=[1])
    assert [args for _name, args in fake.calls] == [(0,), (1,)]
    assert result["api"] == "InsertProjectedSketch2(1)"


def test_projected_reverse_flag_is_honoured_first(sw):
    doc, fake, session = _setup(sw, needs_reverse=True)
    add_sketch(doc, "Sketch1")
    _curve(session, "projected", project_kind="sketch_on_faces", sketch="Sketch1", faces=[1], reverse=True)
    assert [args for _name, args in fake.calls] == [(1,)]


def test_projected_sketch_on_sketch_selects_both(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "A")
    add_sketch(doc, "B")
    result = _curve(session, "projected", project_kind="sketch_on_sketch", sketch="A", second_sketch="B")
    assert result["project_kind"] == "sketch_on_sketch"
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    ("kind", "kwargs", "code"),
    [
        ("sketch_on_sketch", {"sketch": "A"}, "MISSING_PARAMETER"),
        ("sketch_on_faces", {"sketch": "A"}, "MISSING_PARAMETER"),
        ("sketch_on_faces", {"faces": [1]}, "MISSING_PARAMETER"),
        ("nope", {"sketch": "A", "faces": [1]}, "INVALID_PARAMETER"),
    ],
)
def test_projected_validation(sw, kind, kwargs, code):
    doc, _fake, session = _setup(sw)
    add_sketch(doc, "A")
    assert _error(session, "projected", project_kind=kind, **kwargs).code == code


def test_projected_failure_is_curve_failed(sw):
    doc, _fake, session = _setup(sw, refuse={"projected"})
    add_sketch(doc, "A")
    error = _error(session, "projected", project_kind="sketch_on_faces", sketch="A", faces=[1])
    assert error.code == "CURVE_FAILED"
    assert len(error.details["attempts"]) == 2


# ---------------------------------------------------------------------------
# composite curve
# ---------------------------------------------------------------------------


def test_composite_from_segments_then_edges(sw):
    doc, fake, session = _setup(sw)
    add_sketch(doc, "Path", segments=3)
    result = _curve(
        session,
        "composite",
        segments=[{"sketch": "Path", "segments": [0, 1]}, {"sketch": "Path", "segments": []}],
        edges=[0, 1],
    )
    assert result["feature"] == "CompCurve1"
    assert result["entity_count"] == 4
    assert fake.calls == [("InsertCompositeCurve", ())]


def test_composite_from_edges_only(sw):
    _doc, _fake, session = _setup(sw)
    assert _curve(session, "composite", edges=[0, 1, 2])["entity_count"] == 3


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({}, "MISSING_PARAMETER"),
        ({"segments": [{"sketch": "Path", "segments": []}]}, "MISSING_PARAMETER"),
        ({"segments": [{"sketch": "Nope", "segments": [0]}]}, "SKETCH_NOT_FOUND"),
        ({"segments": [{"sketch": "Path", "segments": [9]}]}, "INVALID_PARAMETER"),
        ({"edges": [99]}, "INVALID_PARAMETER"),
    ],
)
def test_composite_validation(sw, kwargs, code):
    doc, _fake, session = _setup(sw)
    add_sketch(doc, "Path")
    assert _error(session, "composite", **kwargs).code == code


def test_composite_failure_is_curve_failed(sw):
    _doc, _fake, session = _setup(sw, refuse={"composite"})
    assert _error(session, "composite", edges=[0]).code == "CURVE_FAILED"


def test_unknown_curve_type(sw):
    _doc, _fake, session = _setup(sw)
    assert _error(session, "nope").code == "INVALID_PARAMETER"
    assert set(curves.CURVE_TYPES) >= {"xyz_points", "helix", "composite"}


def test_an_open_sketch_is_exited_first(sw):
    doc, _fake, session = _setup(sw)
    add_sketch(doc, "Base")
    doc.SketchManager.InsertSketch(True)  # leaves a sketch open on the fake
    _curve(session, "helix", sketch="Base", pitch=5, revolutions=2, unit="mm")
    assert doc.SketchManager.ActiveSketch is None
