"""3D sketches: lines, centerlines, points, three-point arcs, splines, polylines
and corner fillets at model coordinates.

Verified on SolidWorks 2023: ``ISketchManager.Insert3DSketch(True)`` opens and
closes the sketch; ``CreateLine``, ``Create3PointArc`` and ``CreatePoint`` take
``x, y, z``; ``CreateCenterLine`` returns nothing in a 3D sketch, so a centerline
is a line set to construction geometry; ``CreateFillet(radius, 1)`` rounds the
selected corner point. ``AddToDB`` is on while entities are created so that
SolidWorks does not snap or infer relations between them.
"""

from __future__ import annotations

import logging

from ..com import compat, selection
from ..com.compat import double_array, pm
from ..com.connection import SolidWorksSession
from ..util import units
from ..util.result import ToolError

logger = logging.getLogger(__name__)

#: Fields per 3D entity. ``xyz`` is one ``[x, y, z]`` point, ``xyz[]`` a list of
#: them; ``?`` marks optional fields. The DSL validates against this table too.
ENTITY_FIELDS: dict[str, dict[str, str]] = {
    "line": {"start": "xyz", "end": "xyz"},
    "centerline": {"start": "xyz", "end": "xyz"},
    "point": {"at": "xyz"},
    "arc": {"start": "xyz", "mid": "xyz", "end": "xyz"},
    "spline": {"points": "xyz[]"},
    "polyline": {"points": "xyz[]", "closed?": "bool", "fillet?": "length"},
    "fillet": {"at": "xyz", "radius": "length"},
}


def _xyz(converter, unit, value, label: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ToolError("INVALID_PARAMETER", f"{label} must be [x, y, z].")
    return list(converter.points_to_meters([float(v) for v in value], unit))


def _points(converter, unit, value, label: str, minimum: int) -> list[list[float]]:
    if not isinstance(value, (list, tuple)) or len(value) < minimum:
        raise ToolError("INVALID_PARAMETER", f"{label} needs at least {minimum} [x, y, z] points.")
    return [_xyz(converter, unit, p, f"{label}[{i}]") for i, p in enumerate(value)]


def _line(manager, start, end, construction: bool):
    segment = manager.CreateLine(*start, *end)
    if segment is None:
        raise ToolError("SKETCH_ENTITY_FAILED", f"Could not create a 3D line {start} -> {end}.")
    if construction:
        try:
            segment.ConstructionGeometry = True
        except Exception as exc:
            logger.debug("construction flag failed: %s", exc)
    return segment


def _spline(manager, points: list[list[float]]):
    flat = double_array([v for p in points for v in p])
    report = compat.invoke_first(
        manager,
        [
            ("CreateSpline3", (flat, compat.nothing(), compat.nothing(), True, compat.byref_variant())),
            ("CreateSpline2", (flat, True)),
            ("CreateSpline", (flat,)),
        ],
    )
    if not report.ok:
        raise ToolError("SKETCH_ENTITY_FAILED", "Could not create the 3D spline.")
    return report.value


def _fillet(doc, manager, at: list[float], radius: float) -> None:
    selection.clear(doc)
    if not selection.select_by_id(doc, "", "SKETCHPOINT", *at):
        raise ToolError(
            "SKETCH_ENTITY_FAILED",
            f"No sketch corner at {at} to fillet.",
            hint="A fillet's 'at' must be a point where two segments of this 3D sketch meet.",
        )
    result = manager.CreateFillet(radius, 1)
    selection.clear(doc)
    if result is None:
        raise ToolError("SKETCH_ENTITY_FAILED", f"Could not fillet the corner at {at}.")


def _create(doc, manager, record: dict, converter, unit, fillets: list) -> int:
    kind = record.get("entity_type") or record.get("type")
    construction = bool(record.get("construction"))
    if kind in ("line", "centerline"):
        start = _xyz(converter, unit, record.get("start"), f"{kind}.start")
        end = _xyz(converter, unit, record.get("end"), f"{kind}.end")
        _line(manager, start, end, construction or kind == "centerline")
        return 1
    if kind == "point":
        if manager.CreatePoint(*_xyz(converter, unit, record.get("at"), "point.at")) is None:
            raise ToolError("SKETCH_ENTITY_FAILED", "Could not create the 3D point.")
        return 0
    if kind == "arc":
        start, mid, end = (_xyz(converter, unit, record.get(k), f"arc.{k}") for k in ("start", "mid", "end"))
        # Create3PointArc takes start, end, then the point on the arc.
        if manager.Create3PointArc(*start, *end, *mid) is None:
            raise ToolError("SKETCH_ENTITY_FAILED", "Could not create the 3D arc.")
        return 1
    if kind == "spline":
        _spline(manager, _points(converter, unit, record.get("points"), "spline.points", 2))
        return 1
    if kind == "polyline":
        points = _points(converter, unit, record.get("points"), "polyline.points", 2)
        closed = bool(record.get("closed"))
        chain = points + [points[0]] if closed and len(points) > 2 else points
        for start, end in zip(chain, chain[1:]):
            _line(manager, start, end, construction)
        if record.get("fillet"):
            radius = converter.to_meters(record["fillet"], unit)
            corners = points if closed and len(points) > 2 else points[1:-1]
            fillets.extend((corner, radius) for corner in corners)
        return len(chain) - 1
    if kind == "fillet":
        fillets.append(
            (
                _xyz(converter, unit, record.get("at"), "fillet.at"),
                converter.to_meters(record["radius"], unit),
            )
        )
        return 0
    raise ToolError(
        "INVALID_PARAMETER",
        f"Unknown 3D sketch entity {kind!r}.",
        hint=f"Use one of: {', '.join(sorted(ENTITY_FIELDS))}.",
    )


def _discard(doc, sketch) -> None:
    try:
        selection.clear(doc)
        if selection.select_feature(sketch):
            doc.EditDelete()
    except Exception as exc:
        logger.debug("could not delete the partial 3D sketch: %s", exc)


def create_sketch3d(
    session: SolidWorksSession,
    entities: list,
    *,
    unit: str | None = None,
    converter: units.UnitConverter | None = None,
) -> dict:
    """Create a closed 3D sketch holding ``entities`` (see :data:`ENTITY_FIELDS`).

    Each record has ``type`` (or ``entity_type``), its point fields in ``unit``,
    and optional ``construction: true``. The sketch is closed on return; a
    failure deletes the partial sketch.
    """
    doc = session.require_doc("PART", "ASSEMBLY")
    converter = converter or units.UnitConverter(session.config.default_unit)
    if not entities:
        raise ToolError("MISSING_PARAMETER", "A 3D sketch needs at least one entity.")
    manager = pm(doc, "SketchManager", default=None)
    if manager is None:
        raise ToolError("UNSUPPORTED_CAPABILITY", "This document has no sketch manager.")
    if pm(manager, "ActiveSketch", default=None) is not None:
        from .sketches import exit_sketch

        exit_sketch(session)
    selection.clear(doc)
    manager.Insert3DSketch(True)
    sketch = pm(manager, "ActiveSketch", default=None)
    if sketch is None:
        raise ToolError("SKETCH_FAILED", "Could not open a 3D sketch.")
    previous = pm(manager, "AddToDB", default=False)
    segments = 0
    fillets: list = []
    try:
        manager.AddToDB = True
        for record in entities:
            segments += _create(doc, manager, dict(record), converter, unit, fillets)
        for at, radius in fillets:
            _fillet(doc, manager, at, radius)
    except Exception:
        manager.AddToDB = previous
        manager.Insert3DSketch(True)
        _discard(doc, sketch)
        raise
    manager.AddToDB = previous
    manager.Insert3DSketch(True)
    name = compat.feature_name(sketch, default=None) or compat.last_feature_name(doc)
    return {"sketch": name, "entities": len(entities), "segments": segments, "fillets": len(fillets)}


__all__ = ["ENTITY_FIELDS", "create_sketch3d"]
