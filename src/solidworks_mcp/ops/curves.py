"""Curves: curve through XYZ points, curve through reference points, helix and spiral,
split line, projected curve and composite curve.

The DSL op ``curve`` (``dsl/ops_geometry.py``) calls :func:`create_curve` and reads the
documented return keys.

Conventions (as in :mod:`.refgeom` / :mod:`.weldments`):

* Lengths arrive in ``unit`` (the DSL passes metres, ``unit="m"``) and convert with
  ``converter``; angles arrive in **degrees**.
* Face and edge indices are the ``analyze_model`` numbering
  (:func:`..com.selection.flatten_faces` / ``flatten_edges``).
* Sketch references are sketch feature names; segment references are
  ``{"sketch": name, "segments": [i, ...]}`` as in :mod:`.weldments`.
* Reference points are feature names of reference points (``point`` op results).

Verified on SolidWorks 2023 SP5 (31.5.0), live, per type:

* **xyz_points**: ``InsertCurveFileBegin`` / ``InsertCurveFilePoint`` (metres) /
  ``InsertCurveFileEnd`` makes a ``CurveInFile`` feature; no selection is needed. ``Begin`` returns
  nothing and ``End`` returns its bool on attribute access (win32com invokes zero-argument members
  on lookup), so both go through :func:`..com.compat.pm`. A closed curve repeats the first point.
* **reference_points**: the type library has no creation call for "Curve Through Reference
  Points" (``IReferencePointCurveFeatureData`` can only be read; ``CreateDefinition`` has no id for
  it). The coordinates of the named reference points are read and handed to the XYZ route, so the
  curve passes through the points but is a ``CurveInFile`` feature, not linked to the points.
* **helix / spiral**: ``InsertHelix(Reversed, Clockwise, Tapered, Outward, HelixDef, Height, Pitch,
  Revolution, TaperAngle, StartAngle)`` with only the base circle sketch selected. It returns
  nothing; the new ``Helix`` feature is found by comparing the last tree feature. Angles are
  radians. ``HelixDef`` 3 is the spiral (``Height`` is ignored). A *reversed* (inward) spiral whose
  total radius change exceeds the circle radius creates nothing.
* **split_line** (intersection kind: implemented to the documented API only; every selection and
  option combination tried for ``InsertSplitLineIntersect`` created nothing, so it raises
  ``CURVE_FAILED``): ``InsertSplitLineProject(SingleDirection, FlipDir)`` needs the projection sketch
  with mark **4** and the faces to split with mark **1** (any other marks create nothing).
  ``InsertSplitLineSil`` needs the faces with mark **1** and the direction plane with mark **2**.
  The direction of a projection depends on where the sketch lies, so the opposite ``reverse`` is
  tried when the first attempt creates nothing.
* **projected**: ``InsertProjectedSketch2(Reverse)`` (returns the feature) makes a ``RefCurve``
  ("Curve1"); the marks do not matter. A sketch lying above a face projects with ``Reverse=1``
  only, so the opposite direction is tried when the first creates nothing. A sketch on a sketch
  selects both sketches.
* **composite**: ``InsertCompositeCurve`` (returns a bool) needs every sketch segment or edge
  selected with mark **1** (mark 0 returns False).

Every created feature is checked with ``IFeature.GetErrorCode2``. A feature that exists but is in
error (SolidWorks then shows "Some items are no longer in the model") is deleted and reported as
``CURVE_FAILED``, never as a success.

Extra optional return keys: ``api`` (the call that worked), ``attempts`` and ``warnings`` where
useful.
"""

from __future__ import annotations

import logging
import math

from ..com import compat, selection
from ..com.compat import pm
from ..com.connection import SolidWorksSession
from ..util import units
from ..util.result import ToolError, one_of
from . import refgeom

logger = logging.getLogger(__name__)

CURVE_TYPES = (
    "xyz_points",
    "reference_points",
    "helix",
    "spiral",
    "split_line",
    "projected",
    "composite",
)

#: Helix definitions (swHelixDefinedBy_e words).
HELIX_DEFINED_BY = ("pitch_revolution", "height_revolution", "height_pitch")

#: Split-line kinds.
SPLIT_KINDS = ("projection", "silhouette", "intersection")

#: Projected-curve kinds.
PROJECT_KINDS = ("sketch_on_faces", "sketch_on_sketch")

#: swHelixDefinedBy_e values.
_HELIX_DEF = {"pitch_revolution": 0, "height_revolution": 1, "height_pitch": 2}
_SPIRAL_DEF = 3
#: What each helix definition needs.
_HELIX_NEEDS = {
    "pitch_revolution": ("pitch", "revolutions"),
    "height_revolution": ("height", "revolutions"),
    "height_pitch": ("height", "pitch"),
    "spiral": ("pitch", "revolutions"),
}
#: Selection marks (see the module docstring).
_MARK_SPLIT_SKETCH, _MARK_SPLIT_FACES, _MARK_SIL_PLANE = 4, 1, 2
_MARK_COMPOSITE = 1


def _fail(message: str, hint: str | None = None, details: dict | None = None) -> ToolError:
    return ToolError("CURVE_FAILED", message, hint=hint or "", details=details)


def _invalid(message: str, hint: str | None = None) -> ToolError:
    return ToolError("INVALID_PARAMETER", message, hint=hint or "")


def _missing(message: str, hint: str | None = None) -> ToolError:
    return ToolError("MISSING_PARAMETER", message, hint=hint or "")


# ---------------------------------------------------------------------------
# Shared machinery
# ---------------------------------------------------------------------------


def _new_feature(doc, before: str | None):
    after = compat.last_feature_name(doc)
    return compat.find_feature(doc, after) if after and after != before else None


def _discard(doc, feature) -> None:
    """Delete a feature that came out wrong (best effort)."""
    try:
        selection.clear(doc)
        if selection.select_feature(feature):
            compat.invoke_any(doc, [("EditDelete", ())])
    except Exception as exc:
        logger.warning("Could not delete the failed curve feature: %s", exc)
    finally:
        selection.clear(doc)


def _in_error(feature) -> bool:
    code, warning = compat.feature_error(feature)
    return bool(code) and not warning


def _pick(doc, entity, mark: int) -> bool:
    """Add an entity object to the selection with ``mark``."""
    if not selection.select_entity(entity, append=True, mark=mark, doc=doc):
        return False
    selection.ensure_last_mark(doc, mark)
    return True


def _pick_all(doc, entities: list, mark: int, what: str) -> None:
    for entity in entities:
        if not _pick(doc, entity, mark):
            raise _fail(f"Could not select a {what}.", hint="Rebuild the model and check the indices.")


def _pick_named(doc, name: str, mark: int, converter) -> None:
    refgeom.select_reference(doc, name, mark, converter)


def _entities(candidates: list, indices, noun: str) -> list:
    try:
        return selection.entities_at(candidates, list(indices), noun)
    except ValueError as exc:
        raise _invalid(str(exc)) from None


def _attempts(doc, select, calls: list[tuple[str, object]]):
    """Run ``select()`` then each ``(label, call)`` until one makes a feature without errors.

    Returns ``(feature | None, label | None, tried)``. A feature that exists but is in error is
    deleted and the next call is tried.
    """
    tried: list[str] = []
    for label, call in calls:
        selection.clear(doc)
        select()
        before = compat.last_feature_name(doc)
        try:
            call()
        except Exception as exc:  # com_error on a build that lacks the call
            tried.append(f"{label}: raised {type(exc).__name__}")
            continue
        feature = _new_feature(doc, before)
        if feature is None:
            tried.append(f"{label}: created nothing")
            continue
        if _in_error(feature):
            tried.append(f"{label}: feature in error")
            _discard(doc, feature)
            continue
        return feature, label, tried
    return None, None, tried


def _flips(single: bool, reverse: bool):
    return [reverse, not reverse]


def _length(feature, converter, unit) -> float | None:
    """Total length of a curve feature's segments, in ``unit``."""
    specific = pm(feature, "GetSpecificFeature2", default=None)
    if specific is None:
        return None
    total, found = 0.0, False
    for edge in compat.as_list(pm(specific, "GetSegments", default=None)):
        value = selection.edge_geometry(edge).get("length")
        if value is not None:
            total += float(value)
            found = True
    return round(converter.from_meters(total, unit), 9) if found else None


def _meters(converter, value, unit, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise _invalid(f"{name} must be a number, got {value!r}.") from None
    return converter.to_meters(number, unit)


# ---------------------------------------------------------------------------
# xyz_points and reference_points
# ---------------------------------------------------------------------------


def _through_points(doc, points: list[list[float]], closed: bool):
    """The Curve Through XYZ Points route; returns the new feature."""
    chain = list(points)
    if closed and chain[0] != chain[-1]:
        chain.append(chain[0])
    before = compat.last_feature_name(doc)
    pm(doc, "InsertCurveFileBegin", default=None)
    failed = False
    try:
        for x, y, z in chain:
            if not bool(pm(doc, "InsertCurveFilePoint", x, y, z, default=False)):
                failed = True
                break
    finally:
        pm(doc, "InsertCurveFileEnd", default=None)
    feature = _new_feature(doc, before)
    if failed or feature is None:
        if feature is not None:
            _discard(doc, feature)
        raise _fail(
            "SolidWorks did not create the curve through the points.",
            hint="Give at least two distinct points (coordinates in the plan's units).",
        )
    return feature


def _xyz_points(doc, opts: dict) -> tuple[object, str, dict]:
    raw = opts["points"]
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        raise _missing("A curve through XYZ points needs points: [[x, y, z], ...] (at least 2).")
    points = []
    for index, point in enumerate(raw):
        if not isinstance(point, (list, tuple)) or len(point) != 3:
            raise _invalid(f"points[{index}] must be [x, y, z], got {point!r}.")
        points.append([_meters(opts["converter"], v, opts["unit"], f"points[{index}]") for v in point])
    feature = _through_points(doc, points, bool(opts["closed"]))
    return feature, "InsertCurveFileBegin/Point/End", {"point_count": len(points)}


def _reference_point_xyz(doc, name: str) -> list[float]:
    feature = compat.find_feature(doc, name)
    if feature is None or compat.feature_type(feature) != "RefPoint":
        raise ToolError(
            "ENTITY_NOT_FOUND",
            f"No reference point named '{name}'.",
            hint="Use the tree name of a point op result (type RefPoint).",
        )
    specific = pm(feature, "GetSpecificFeature2", default=None)
    point = pm(specific, "GetRefPoint", default=None) if specific is not None else None
    coords = compat.as_floats(pm(point, "ArrayData", default=None)) if point is not None else []
    if len(coords) < 3:
        raise _fail(f"Could not read the coordinates of reference point '{name}'.")
    return coords[:3]


def _reference_points(doc, opts: dict) -> tuple[object, str, dict]:
    names = opts["reference_points"]
    if not isinstance(names, (list, tuple)) or len(names) < 2:
        raise _missing("A curve through reference points needs reference_points (at least 2 names).")
    points = [_reference_point_xyz(doc, str(name)) for name in names]
    feature = _through_points(doc, points, bool(opts["closed"]))
    detail = {"point_count": len(points), "reference_points": [str(n) for n in names]}
    return feature, "InsertCurveFileBegin/Point/End (reference point coordinates)", detail


# ---------------------------------------------------------------------------
# helix and spiral
# ---------------------------------------------------------------------------


def _helix_values(opts: dict, kind: str) -> tuple[str, int]:
    if kind == "spiral":
        return "spiral", _SPIRAL_DEF
    given = opts["defined_by"]
    if given is None:
        have = {k for k in ("pitch", "height", "revolutions") if opts[k] is not None}
        given = next(
            (word for word in _HELIX_DEF if set(_HELIX_NEEDS[word]) <= have),
            None,
        )
        if given is None:
            raise _missing(
                "A helix needs defined_by, or two of pitch / height / revolutions.",
                hint=f"defined_by is one of: {', '.join(HELIX_DEFINED_BY)}.",
            )
    word = one_of(given, "defined_by", set(HELIX_DEFINED_BY))
    return word, _HELIX_DEF[word]


def _helix(doc, opts: dict, kind: str) -> tuple[object, str, dict]:
    sketch = opts["sketch"]
    if not sketch:
        raise _missing(f"A {kind} needs sketch: the sketch holding its base circle.")
    word, definition = _helix_values(opts, kind)
    for name in _HELIX_NEEDS[word]:
        if opts[name] is None or float(opts[name]) <= 0:
            raise _missing(f"A {kind} defined by {word.replace('_', ' + ')} needs a positive {name}.")
    converter, unit = opts["converter"], opts["unit"]
    pitch = _meters(converter, opts["pitch"] or 0.0, unit, "pitch")
    height = _meters(converter, opts["height"] or 0.0, unit, "height")
    revolutions = float(opts["revolutions"] or 0.0)
    taper = float(opts["taper_angle"] or 0.0) if kind == "helix" else 0.0
    start = math.radians(float(opts["start_angle"] or 0.0))
    clockwise = True if opts["clockwise"] is None else bool(opts["clockwise"])
    args = (
        bool(opts["reverse"]),
        clockwise,
        bool(taper),
        bool(opts["taper_outward"]) and bool(taper),
        definition,
        height,
        pitch,
        revolutions,
        math.radians(taper),
        start,
    )
    feature, label, tried = _attempts(
        doc,
        lambda: _pick_named(doc, sketch, 0, converter),
        [("InsertHelix", lambda: doc.InsertHelix(*args))],
    )
    if feature is None:
        raise _fail(
            f"SolidWorks did not create the {kind} from sketch '{sketch}'.",
            hint="The sketch must hold exactly one circle (and no other open contour); a reversed "
            "spiral must not shrink below zero radius (pitch x revolutions < circle radius).",
            details={"attempts": tried},
        )
    detail = {"defined_by": word, "revolutions": revolutions, "sketch": sketch}
    return feature, label, detail


# ---------------------------------------------------------------------------
# split line
# ---------------------------------------------------------------------------


def _face_entities(doc, opts: dict, what: str) -> list:
    faces = opts["faces"]
    if not faces and opts["bodies"]:
        bodies = _entities(selection.solid_bodies(doc), opts["bodies"], "body")
        return [f for body in bodies for f in compat.as_list(pm(body, "GetFaces", default=None))]
    if not faces:
        raise _missing(f"{what} needs faces: the face indices to split (analyze_model numbering).")
    return _entities(selection.flatten_faces(doc), faces, "face")


def _split_projection(doc, opts: dict) -> tuple[object, str, dict]:
    if not opts["sketch"]:
        raise _missing("A projection split line needs sketch: the sketch to project.")
    faces = _face_entities(doc, opts, "A projection split line")
    single = bool(opts["single_direction"])

    def select():
        _pick_named(doc, opts["sketch"], _MARK_SPLIT_SKETCH, opts["converter"])
        _pick_all(doc, faces, _MARK_SPLIT_FACES, "face to split")

    calls = [
        (
            f"InsertSplitLineProject({single}, {flip})",
            lambda flip=flip: doc.InsertSplitLineProject(single, flip),
        )
        for flip in _flips(single, bool(opts["reverse"]))
    ]
    feature, label, tried = _attempts(doc, select, calls)
    return feature, label, {"attempts": tried}


def _split_silhouette(doc, opts: dict) -> tuple[object, str, dict]:
    if not opts["sketch"]:
        raise _missing("A silhouette split line needs sketch: the name of the direction plane.")
    faces = _face_entities(doc, opts, "A silhouette split line")

    def select():
        _pick_all(doc, faces, _MARK_SPLIT_FACES, "face to split")
        _pick_named(doc, opts["sketch"], _MARK_SIL_PLANE, opts["converter"])

    feature, label, tried = _attempts(doc, select, [("InsertSplitLineSil", lambda: doc.InsertSplitLineSil())])
    return feature, label, {"attempts": tried}


def _split_intersection(doc, opts: dict) -> tuple[object, str, dict]:
    """Implemented to the documented API only: ``InsertSplitLineIntersect(CompleteOption)`` with
    the splitting entities (a plane, surface or face named by ``sketch``, and/or ``bodies``) marked
    1 and the faces to split marked 2. Not live-verified: every selection/option combination tried
    on 2023 SP5 created nothing."""
    tools = [opts["sketch"]] if opts["sketch"] else []
    bodies = _entities(selection.solid_bodies(doc), opts["bodies"] or [], "body")
    if not tools and not bodies:
        raise _missing(
            "An intersection split line needs splitting entities.",
            hint="sketch: the name of a plane/surface, and/or bodies: [indices]; faces: the faces to split.",
        )
    faces = _entities(selection.flatten_faces(doc), opts["faces"] or [], "face")
    manager = pm(doc, "FeatureManager", default=None)

    def select():
        for name in tools:
            _pick_named(doc, name, 1, opts["converter"])
        _pick_all(doc, bodies, 1, "splitting body")
        _pick_all(doc, faces, 2, "face to split")

    calls = [
        (
            f"InsertSplitLineIntersect({option})",
            lambda option=option: manager.InsertSplitLineIntersect(option),
        )
        for option in (0, 1, 2)
    ]
    feature, label, tried = _attempts(doc, select, calls)
    return feature, label, {"attempts": tried}


_SPLITS = {
    "projection": _split_projection,
    "silhouette": _split_silhouette,
    "intersection": _split_intersection,
}


def _split_line(doc, opts: dict) -> tuple[object, str, dict]:
    kind = one_of(opts["split_kind"] or "projection", "split_kind", set(SPLIT_KINDS))
    feature, label, detail = _SPLITS[kind](doc, opts)
    if feature is None:
        raise _fail(
            f"SolidWorks did not create the {kind} split line.",
            hint="Projection: a sketch plus the faces it projects onto (the sketch must lie over the "
            "faces). Silhouette: faces plus a direction plane. Check that the faces exist.",
            details=detail,
        )
    return feature, label, {"split_kind": kind}


# ---------------------------------------------------------------------------
# projected curve
# ---------------------------------------------------------------------------


def _projected(doc, opts: dict) -> tuple[object, str, dict]:
    kind = one_of(opts["project_kind"] or "sketch_on_faces", "project_kind", set(PROJECT_KINDS))
    if not opts["sketch"]:
        raise _missing("A projected curve needs sketch.")
    if kind == "sketch_on_sketch":
        if not opts["second_sketch"]:
            raise _missing("A sketch-on-sketch projected curve needs second_sketch.")
        targets: list = []
    else:
        targets = _face_entities(doc, opts, "A sketch-on-faces projected curve")

    def select():
        _pick_named(doc, opts["sketch"], 0, opts["converter"])
        if kind == "sketch_on_sketch":
            _pick_named(doc, opts["second_sketch"], 0, opts["converter"])
        _pick_all(doc, targets, 0, "face to project onto")

    flips = [1 if flip else 0 for flip in _flips(False, bool(opts["reverse"]))]
    calls = [
        (f"InsertProjectedSketch2({flip})", lambda flip=flip: doc.InsertProjectedSketch2(flip))
        for flip in flips
    ]
    feature, label, tried = _attempts(doc, select, calls)
    if feature is None:
        raise _fail(
            f"SolidWorks did not create the {kind.replace('_', ' ')} projected curve.",
            hint="Sketch on faces: the sketch must project onto the faces. Sketch on sketch: the two "
            "sketches must lie on non-parallel planes.",
            details={"attempts": tried},
        )
    return feature, label, {"project_kind": kind}


# ---------------------------------------------------------------------------
# composite curve
# ---------------------------------------------------------------------------


def _composite_entities(doc, opts: dict) -> list:
    entities: list = []
    for group in opts["segments"] or []:
        indices = list(group.get("segments") or [])
        if not indices:
            continue
        name = str(group.get("sketch") or "")
        sketch = selection.sketch_of(doc, name)
        if sketch is None:
            raise ToolError("SKETCH_NOT_FOUND", f"No sketch named '{name}'.")
        entities += _entities(selection.sketch_segments(sketch), indices, "sketch segment")
    if opts["edges"]:
        entities += _entities(selection.flatten_edges(doc), opts["edges"], "edge")
    if not entities:
        raise _missing(
            "A composite curve needs segments and/or edges.",
            hint="segments: [{sketch: name, segments: [0, 1]}] and/or edges: [indices] (connected).",
        )
    return entities


def _composite(doc, opts: dict) -> tuple[object, str, dict]:
    entities = _composite_entities(doc, opts)
    feature, label, tried = _attempts(
        doc,
        lambda: _pick_all(doc, entities, _MARK_COMPOSITE, "segment or edge"),
        [("InsertCompositeCurve", lambda: pm(doc, "InsertCompositeCurve", default=None))],
    )
    if feature is None:
        raise _fail(
            "SolidWorks did not create the composite curve.",
            hint="The segments and edges must be connected end to end.",
            details={"attempts": tried},
        )
    return feature, label, {"entity_count": len(entities)}


_BUILDERS = {
    "xyz_points": _xyz_points,
    "reference_points": _reference_points,
    "helix": lambda doc, opts: _helix(doc, opts, "helix"),
    "spiral": lambda doc, opts: _helix(doc, opts, "spiral"),
    "split_line": _split_line,
    "projected": _projected,
    "composite": _composite,
}


def _exit_open_sketch(doc) -> None:
    manager = pm(doc, "SketchManager", default=None)
    if manager is not None and pm(manager, "ActiveSketch", default=None) is not None:
        compat.invoke_any(manager, [("InsertSketch", (True,))])


def create_curve(
    session: SolidWorksSession,
    curve_type: str,
    *,
    points: list[list[float]] | None = None,
    closed: bool | None = None,
    reference_points: list[str] | None = None,
    sketch: str | None = None,
    defined_by: str | None = None,
    pitch: float | None = None,
    height: float | None = None,
    revolutions: float | None = None,
    start_angle: float | None = None,
    clockwise: bool | None = None,
    reverse: bool | None = None,
    taper_angle: float | None = None,
    taper_outward: bool | None = None,
    split_kind: str | None = None,
    faces: list[int] | None = None,
    second_sketch: str | None = None,
    project_kind: str | None = None,
    bodies: list[int] | None = None,
    segments: list[dict] | None = None,
    edges: list[int] | None = None,
    single_direction: bool | None = None,
    unit: str | None = None,
    converter=None,
) -> dict:
    """Create one curve feature.

    Per ``curve_type``:

    * ``xyz_points``: ``points`` ([[x, y, z], ...] in ``unit``, at least 2), ``closed``.
    * ``reference_points``: ``reference_points`` (point feature names, at least 2), ``closed``.
    * ``helix`` / ``spiral``: ``sketch`` (a sketch holding one circle: the base),
      ``defined_by`` (helix only; :data:`HELIX_DEFINED_BY`), ``pitch``, ``height``,
      ``revolutions``, ``start_angle``, ``clockwise``, ``reverse``, ``taper_angle`` /
      ``taper_outward`` (helix only). A helix needs two of pitch / height / revolutions as
      ``defined_by`` says; a spiral needs ``pitch`` and ``revolutions``.
    * ``split_line``: ``split_kind``; projection = ``sketch`` + ``faces`` (+
      ``single_direction``, ``reverse``); silhouette = ``faces`` (the faces to split) and a
      direction plane via ``sketch`` = plane name; intersection = ``bodies`` and/or
      ``faces`` (splitting and split entities, order as given).
    * ``projected``: ``project_kind``; sketch_on_faces = ``sketch`` + ``faces`` (+
      ``reverse``); sketch_on_sketch = ``sketch`` + ``second_sketch``.
    * ``composite``: ``segments`` (sketch segment refs) and/or ``edges`` (connected, in order).

    Returns ``{feature, curve_type, api}`` plus ``length`` (in ``unit``) where SolidWorks
    reports one. A feature SolidWorks created in an error state is deleted and reported as
    ``CURVE_FAILED``.
    """
    curve_type = one_of(curve_type, "curve_type", set(CURVE_TYPES))
    doc = session.require_doc("PART")
    converter = converter or units.UnitConverter(session.config.default_unit)
    opts = {
        "points": points,
        "closed": closed,
        "reference_points": reference_points,
        "sketch": sketch,
        "defined_by": defined_by,
        "pitch": pitch,
        "height": height,
        "revolutions": revolutions,
        "start_angle": start_angle,
        "clockwise": clockwise,
        "reverse": reverse,
        "taper_angle": taper_angle,
        "taper_outward": taper_outward,
        "split_kind": split_kind,
        "faces": faces,
        "second_sketch": second_sketch,
        "project_kind": project_kind,
        "bodies": bodies,
        "segments": segments,
        "edges": edges,
        "single_direction": single_direction,
        "unit": unit,
        "converter": converter,
    }
    _exit_open_sketch(doc)
    selection.clear(doc)
    try:
        feature, api, detail = _BUILDERS[curve_type](doc, opts)
    finally:
        selection.clear(doc)
    if _in_error(feature):
        _discard(doc, feature)
        raise _fail(f"SolidWorks created the {curve_type} curve in an error state and it was deleted.")
    result = {"feature": compat.feature_name(feature), "curve_type": curve_type, "api": api, **detail}
    length = _length(feature, converter, unit)
    if length is not None:
        result["length"] = length
    return result


__all__ = ["CURVE_TYPES", "HELIX_DEFINED_BY", "PROJECT_KINDS", "SPLIT_KINDS", "create_curve"]
