"""Reference geometry beyond the offset plane: constrained planes, axes from any
references, the full set of reference point types, coordinate systems and live
section planes.

:func:`solidworks_mcp.ops.features.add_reference_geometry` keeps its original
paths (offset plane, plane/edge axis, vertex point) and hands off to
:func:`create` when a caller passes ``reference_type`` or ``references``, or asks
for a coordinate system.

A *reference* names one entity, in any of these forms:

* ``"Front Plane"`` or ``{"name": "Axis1"}``: a plane, axis, point, sketch or
  any other feature by tree name (``front``/``top``/``right`` work too);
* ``{"face": i}``, ``{"edge": i}``: a stable index from ``analyze_model``;
* ``{"any_face": i}``, ``{"any_edge": i}``: the same over solid *and* surface
  bodies;
* ``{"segment": i, "sketch": "Path"}``: a segment of a sketch;
* ``{"vertex": [x, y, z]}``: the vertex at those coordinates.

Verified on SolidWorks 2023 (selection marks matter: the first plane reference
has mark 0, the second 1, the third 2; a coordinate system uses 1/2/4/8 for
origin and X/Y/Z):

* ``InsertRefPlane`` makes angle (plane or face + edge or axis), parallel through
  a point, normal to a curve, mid, three-point and tangent planes;
* ``InsertAxis2`` makes an axis from a cylindrical face, an edge, two vertices
  or a vertex and a face;
* ``InsertReferencePoint`` makes arc-centre, face-centre, along-edge (distance,
  percent or evenly spaced), projection (onto a *face*; a plane reference
  created nothing), intersection and sketch-point points;
* ``InsertCoordinateSystem`` and ``CreateCoordinateSystemUsingNumericalValues``;
* ``InsertLiveSectionPlane`` on a selected plane or planar face.
"""

from __future__ import annotations

import logging
import math

from ..com import compat, selection
from ..com.compat import pm
from ..com.connection import SolidWorksError, SolidWorksSession
from ..util import units
from ..util.result import ToolError, one_of

logger = logging.getLogger(__name__)

# swRefPlaneReferenceConstraints_e (read from the 2023 type library).
CONSTRAINTS = {
    "parallel": 1,
    "perpendicular": 2,
    "coincident": 4,
    "distance": 8,
    "angle": 16,
    "tangent": 32,
    "project": 64,
    "midplane": 128,
}
OPTION_FLIP = 256

#: Plane type -> the default constraint for each reference, in order.
PLANE_TYPES: dict[str, tuple[str, ...]] = {
    "offset": ("distance",),
    "angle": ("angle", "coincident"),
    "parallel": ("parallel", "coincident"),
    "perpendicular": ("perpendicular", "coincident"),
    "normal_to_curve": ("perpendicular", "coincident"),
    "midplane": ("midplane", "midplane"),
    "three_point": ("coincident", "coincident", "coincident"),
    "tangent": ("tangent", "parallel"),
    "coincident": ("coincident",),
    "live_section": (),
}
AXIS_TYPES = {"two_planes", "edge", "cylinder", "two_points", "point_face"}
# swRefPointType_e
POINT_TYPES = {
    "arc_center": 3,
    "face_center": 4,
    "on_edge": 2,
    "projection": 5,
    "intersection": 6,
    "coordinates": 7,
}
# swRefPointAlongCurveType_e
_ALONG_DISTANCE, _ALONG_PERCENT, _ALONG_EVEN = 0, 1, 2
#: Coordinate-system selection marks.
CSYS_MARKS = {"origin": 1, "x": 2, "y": 4, "z": 8}
KINDS = {"plane", "axis", "point", "coordinate_system"}

_INDEX_KEYS = {
    "face": selection.flatten_faces,
    "any_face": selection.flatten_faces_all,
    "edge": selection.flatten_edges,
    "any_edge": selection.flatten_edges_all,
}


# ---------------------------------------------------------------------------
# references
# ---------------------------------------------------------------------------


def _vertex_at(doc, point, tolerance: float = 1e-6):
    for edge in selection.flatten_edges_all(doc):
        for getter in ("GetStartVertex", "GetEndVertex"):
            vertex = pm(edge, getter, default=None)
            location = selection.vertex_point(vertex, precision=9) if vertex is not None else None
            if location and all(abs(location[k] - point[k]) <= tolerance for k in range(3)):
                return vertex
    return None


def _describe(ref) -> str:
    return ref if isinstance(ref, str) else str({k: v for k, v in ref.items() if k != "role"})


def _select_named(doc, name: str, mark: int) -> bool:
    if selection.select_plane(doc, name, append=True, mark=mark):
        return True
    feature = compat.find_feature(doc, name)
    if feature is None or not selection.select_feature(feature, append=True, mark=mark):
        return False
    selection.ensure_last_mark(doc, mark)
    return True


def _entity(doc, ref: dict, converter, unit):
    for key, candidates in _INDEX_KEYS.items():
        if key in ref:
            return selection.entities_at(candidates(doc), [ref[key]], key.replace("any_", ""))[0]
    if "segment" in ref:
        sketch = selection.sketch_of(doc, str(ref.get("sketch") or ""))
        if sketch is None:
            raise ToolError("SKETCH_NOT_FOUND", f"No sketch named '{ref.get('sketch')}'.")
        return selection.entities_at(selection.sketch_segments(sketch), [ref["segment"]], "sketch segment")[0]
    if "vertex" in ref:
        point = converter.points_to_meters(list(ref["vertex"])[:3], unit)
        vertex = _vertex_at(doc, point)
        if vertex is None:
            raise ToolError(
                "VERTEX_NOT_FOUND",
                f"No vertex at {list(ref['vertex'])}.",
                hint="analyze_model(analysis_type='edges') reports edge endpoints.",
            )
        return vertex
    raise ToolError(
        "INVALID_PARAMETER",
        f"Unrecognised reference {ref!r}.",
        hint="Use a name, or {face|edge|any_face|any_edge: index}, {segment: i, sketch: name}, "
        "{vertex: [x, y, z]}.",
    )


def select_reference(doc, ref, mark: int, converter, unit=None) -> None:
    """Select one reference (any of the module docstring's forms) with ``mark``."""
    if isinstance(ref, dict) and set(ref) <= {"name", "role"} and ref.get("name"):
        ref = ref["name"]
    if isinstance(ref, str):
        if not _select_named(doc, ref, mark):
            raise ToolError(
                "ENTITY_NOT_FOUND",
                f"No plane, axis, point, sketch or feature named '{ref}'.",
                hint="Use a tree name or a plan id of an earlier reference op.",
            )
        return
    if not isinstance(ref, dict):
        raise ToolError("INVALID_PARAMETER", f"A reference is a name or a mapping, got {ref!r}.")
    try:
        entity = _entity(doc, ref, converter, unit)
    except ValueError as exc:
        raise ToolError("INVALID_PARAMETER", str(exc)) from None
    if not selection.select_entity(entity, append=True, mark=mark, doc=doc):
        raise ToolError("ENTITY_NOT_FOUND", f"Could not select reference {_describe(ref)}.")


# ---------------------------------------------------------------------------
# builders
# ---------------------------------------------------------------------------


def _new_feature(doc, before: str | None):
    after = compat.last_feature_name(doc)
    return compat.find_feature(doc, after) if after and after != before else None


def _plane(doc, manager, opts: dict) -> tuple[object, dict]:
    kind = opts["reference_type"]
    refs = opts["references"]
    if kind == "live_section":
        if len(refs) != 1:
            raise ToolError("INVALID_PARAMETER", "A live section plane needs one plane or planar face.")
        select_reference(doc, refs[0], 0, opts["converter"], opts["unit"])
        report = compat.invoke_first(manager, [("InsertLiveSectionPlane", (0,))])
        return report.value, {"references": [_describe(r) for r in refs]}
    words = list(opts.get("constraints") or PLANE_TYPES[kind])
    if not 1 <= len(refs) <= 3 or len(words) < len(refs):
        raise ToolError(
            "INVALID_PARAMETER",
            f"A {kind} plane takes {len(PLANE_TYPES[kind])} reference(s), got {len(refs)}.",
            hint="Pass constraints=[...] (one word per reference) to override the defaults.",
        )
    values: list[float] = []
    flags: list[int] = []
    for index, word in enumerate(words[: len(refs)]):
        code = CONSTRAINTS.get(str(word).lower())
        if code is None:
            raise ToolError(
                "INVALID_PARAMETER", f"Unknown constraint {word!r}.", hint=f"Use: {sorted(CONSTRAINTS)}"
            )
        value = 0.0
        if code == CONSTRAINTS["distance"]:
            value = opts["distance"]
        elif code == CONSTRAINTS["angle"]:
            value = math.radians(opts["angle"])
        if value < 0 or (index == 0 and opts["flip"]):
            code |= OPTION_FLIP
        flags.append(code)
        values.append(abs(value))
        select_reference(doc, refs[index], index, opts["converter"], opts["unit"])
    args: list = []
    for index in range(3):
        args += [flags[index], values[index]] if index < len(flags) else [0, 0]
    report = compat.invoke_first(manager, [("InsertRefPlane", tuple(args))])
    return report.value, {"constraints": [str(w).lower() for w in words[: len(refs)]]}


def _axis(doc, manager, opts: dict) -> tuple[object, dict]:
    refs = opts["references"]
    if not 1 <= len(refs) <= 2:
        raise ToolError("INVALID_PARAMETER", "An axis takes one or two references.")
    for ref in refs:
        select_reference(doc, ref, 0, opts["converter"], opts["unit"])
    before = compat.last_feature_name(doc)
    report = compat.invoke_bool(doc, [("InsertAxis2", (True,)), ("InsertAxis", ())])
    return (_new_feature(doc, before) if report.ok else None), {}


def _sketch_point(doc, converter, unit, point) -> str:
    """A 3D sketch holding one point (for a reference point at coordinates)."""
    x, y, z = converter.points_to_meters(list(point)[:3], unit)
    manager = pm(doc, "SketchManager", default=None)
    manager.Insert3DSketch(True)
    try:
        if manager.CreatePoint(x, y, z) is None:
            raise ToolError("REFERENCE_GEOMETRY_FAILED", "Could not create the 3D sketch point.")
    finally:
        manager.Insert3DSketch(True)
    name = compat.last_feature_name(doc) or ""
    selection.clear(doc)
    if not selection.select_by_id(doc, "", "EXTSKETCHPOINT", x, y, z):
        raise ToolError("ENTITY_NOT_FOUND", "Could not select the new sketch point.")
    return name


def _point(doc, manager, opts: dict) -> tuple[object, dict]:
    kind = opts["reference_type"]
    detail: dict = {}
    along, amount, count = 0, 0.0, 1
    if kind == "coordinates":
        if not opts["point"] or len(opts["point"]) < 3:
            raise ToolError("INVALID_PARAMETER", "A coordinates point needs point=[x, y, z].")
        detail["sketch"] = _sketch_point(doc, opts["converter"], opts["unit"], opts["point"])
    else:
        refs = opts["references"]
        if not refs:
            raise ToolError("INVALID_PARAMETER", f"A {kind} point needs references.")
        for ref in refs:
            select_reference(doc, ref, 0, opts["converter"], opts["unit"])
    if kind == "on_edge":
        count = max(1, int(opts.get("count") or 1))
        if opts.get("percent") is not None:
            along, amount = _ALONG_PERCENT, float(opts["percent"]) / 100.0
        elif opts.get("distance") or count == 1:
            along, amount = _ALONG_DISTANCE, float(opts.get("distance") or 0.0)
        else:
            along = _ALONG_EVEN
    report = compat.invoke_first(
        manager,
        [("InsertReferencePoint", (POINT_TYPES[kind], along, amount, count))],
        accept=lambda result: bool(compat.as_list(result)),
    )
    points = compat.as_list(report.value) if report.ok else []
    if len(points) > 1:
        detail["points"] = [compat.feature_name(p) for p in points]
    return (points[-1] if points else None), detail


def _coordinate_system(doc, manager, opts: dict) -> tuple[object, dict]:
    refs = opts["references"]
    if not refs and opts["point"] is not None:
        x, y, z = opts["converter"].points_to_meters(list(opts["point"])[:3], opts["unit"])
        ax, ay, az = (
            math.radians(float(v)) for v in (list(opts.get("rotation") or [0, 0, 0]) + [0, 0, 0])[:3]
        )
        report = compat.invoke_first(
            manager,
            [("CreateCoordinateSystemUsingNumericalValues", (True, x, y, z, True, ax, ay, az))],
        )
        if report.ok:
            return report.value, {"numeric": True}
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "Numeric coordinate systems need SolidWorks 2021 or later.",
            hint="Give references with roles origin/x/y/z instead.",
        )
    for ref in refs:
        role = str(ref.get("role", "")).lower() if isinstance(ref, dict) else ""
        if role not in CSYS_MARKS:
            raise ToolError(
                "INVALID_PARAMETER",
                "Each coordinate-system reference needs role: origin, x, y or z.",
            )
        select_reference(doc, ref, CSYS_MARKS[role], opts["converter"], opts["unit"])
    flips = tuple(bool(v) for v in (list(opts.get("axis_flip") or []) + [False] * 3)[:3])
    report = compat.invoke_first(manager, [("InsertCoordinateSystem", flips)])
    return report.value, {}


_BUILDERS = {"plane": _plane, "axis": _axis, "point": _point, "coordinate_system": _coordinate_system}


def _validate(kind: str, opts: dict) -> str:
    reference_type = opts.get("reference_type")
    if kind == "plane":
        return one_of(reference_type or "offset", "reference_type", set(PLANE_TYPES))
    if kind == "axis":
        return one_of(reference_type or "two_planes", "reference_type", AXIS_TYPES)
    if kind == "point":
        if not reference_type:
            raise ToolError(
                "MISSING_PARAMETER",
                "A point with references needs reference_type.",
                hint=f"One of: {', '.join(sorted(POINT_TYPES))}.",
            )
        return one_of(reference_type, "reference_type", set(POINT_TYPES))
    return reference_type or "coordinate_system"


def create(
    session: SolidWorksSession,
    kind: str,
    *,
    reference_type: str | None = None,
    references: list | None = None,
    constraints: list | None = None,
    distance: float | None = None,
    angle: float | None = None,
    percent: float | None = None,
    count: int | None = None,
    flip: bool = False,
    axis_flip: list | None = None,
    point: list | None = None,
    rotation: list | None = None,
    hide: bool = True,
    unit: str | None = None,
    converter: units.UnitConverter | None = None,
) -> dict:
    """Create a plane, axis, point or coordinate system from references.

    See the module docstring for the reference forms and the verified APIs.
    ``distance`` and ``point`` are in ``unit``; ``angle`` and ``rotation`` in
    degrees; ``percent`` 0-100.
    """
    doc = session.require_doc("PART", "ASSEMBLY")
    converter = converter or units.UnitConverter(session.config.default_unit)
    kind = one_of(kind, "geometry_type", KINDS)
    opts = {
        "references": list(references or []),
        "constraints": constraints,
        "distance": converter.to_meters(distance, unit) if distance else 0.0,
        "angle": float(angle or 0.0),
        "percent": percent,
        "count": count,
        "flip": bool(flip),
        "axis_flip": axis_flip,
        "point": point,
        "rotation": rotation,
        "unit": unit,
        "converter": converter,
    }
    opts["reference_type"] = _validate(kind, {"reference_type": reference_type})
    manager = pm(doc, "FeatureManager", default=None)

    from .features import _exit_sketch_capturing_profile  # local: features imports this module

    _exit_sketch_capturing_profile(doc)
    selection.clear(doc)
    before = compat.last_feature_name(doc)
    try:
        feature, detail = _BUILDERS[kind](doc, manager, opts)
    finally:
        selection.clear(doc)
    if feature is None:
        feature = _new_feature(doc, before) if kind != "point" else None
    if feature is None:
        raise SolidWorksError(
            "REFERENCE_GEOMETRY_FAILED",
            f"Could not create the {opts['reference_type']} {kind.replace('_', ' ')}. Check that the "
            "references suit that type (see the reference-ops guide) and that no sketch is open.",
            {"references": [_describe(r) for r in opts["references"]]},
        )
    name = compat.feature_name(feature)
    hidden = bool(hide) and kind in {"plane", "axis"} and opts["reference_type"] != "live_section"
    if hidden:
        try:
            if selection.select_feature(feature):
                compat.invoke_any(doc, [("BlankRefGeom", ())])
        except Exception as exc:  # cosmetic
            logger.debug("hide %s failed: %s", name, exc)
        finally:
            selection.clear(doc)
    return {
        "feature": name,
        "geometry_type": kind,
        "reference_type": opts["reference_type"],
        "hidden": hidden,
        **detail,
    }


__all__ = ["AXIS_TYPES", "CONSTRAINTS", "PLANE_TYPES", "POINT_TYPES", "create", "select_reference"]
