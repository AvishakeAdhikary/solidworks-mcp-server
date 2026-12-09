"""
Entity selection and topology enumeration.

Selection is where CAD automation usually breaks. ``SelectByID2`` with
coordinates picks *the nearest* entity within a tolerance, which is fine for a
lone face on a cube and unusable for a concave inner corner, a small-radius
fillet edge, or a revolve end-cap where several faces meet near one point.

The fix is **stable index selection**: enumerate solid bodies in a deterministic
order, flatten their faces/edges, and select the i-th entity object directly via
``IEntity.Select4``. Because :func:`flatten_faces` and :func:`flatten_edges` are
the *same* enumeration the analysis tools report indices from, an index handed
back to a feature tool always resolves to the entity the caller meant.

Coordinate selection stays available as a fallback for interactive use.
"""

from __future__ import annotations

import logging
import math

from . import compat, enums
from .compat import nothing, pm

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pure geometry helpers (no COM; shared with the DSL selector matcher)
# ---------------------------------------------------------------------------


def matches_axis(record: dict, kind: str, axis_vector: list[float], tolerance: float = 0.02) -> bool:
    """Whether an entity's direction is roughly parallel to ``axis_vector`` (either sense).

    Args:
        record: A :func:`face_geometry` or :func:`edge_geometry` dict.
        kind: ``"faces"`` or ``"edges"``.
        axis_vector: Unit vector to compare with.
    """
    if kind == "faces":
        direction = record.get("normal") or record.get("axis")
    else:
        start, end = record.get("start"), record.get("end")
        if start and end:
            direction = [end[i] - start[i] for i in range(3)]
        else:
            direction = record.get("circle", {}).get("axis")

    if not direction:
        return False
    length = math.sqrt(sum(v**2 for v in direction))
    if length == 0:
        return False
    unit_direction = [v / length for v in direction]
    dot = abs(sum(unit_direction[i] * axis_vector[i] for i in range(3)))
    return dot >= 1.0 - tolerance


# ---------------------------------------------------------------------------
# Basic selection
# ---------------------------------------------------------------------------


def clear(doc) -> None:
    """Drop the current selection list."""
    try:
        doc.ClearSelection2(True)
    except Exception:
        try:
            doc.ClearSelection()
        except Exception:
            pass


def select_by_id(
    doc,
    name: str,
    kind: str,
    x: float = 0.0,
    y: float = 0.0,
    z: float = 0.0,
    append: bool = False,
    mark: int = 0,
) -> bool:
    """``SelectByID2`` with the callout argument marshalled correctly.

    Passing Python ``None`` for the ``Callout`` parameter raises ``com_error`` on
    some SolidWorks builds; a typed ``VT_DISPATCH`` null works on all of them.

    ``SelectByID2``'s own return value is not trustworthy -- verified live on a
    drawing view, it reported ``False`` for a coordinate pick that had actually
    selected an edge (confirmed by the selection count increasing and a
    dependent ``AddHoleCallout()`` succeeding right after). Same silently-wrong-
    boolean contract as ``ShowConfiguration2`` elsewhere in this codebase, so
    success is verified by the selection count changing, not by the call's own
    report of it.
    """
    extension = pm(doc, "Extension", default=None)
    if extension is None:
        return False
    manager = pm(doc, "SelectionManager", default=None)
    before = pm(manager, "GetSelectedObjectCount2", -1, default=0) if manager is not None else 0
    for callout in (nothing(), None):
        try:
            extension.SelectByID2(name, kind, x, y, z, append, mark, callout, 0)
            if manager is not None:
                after = pm(manager, "GetSelectedObjectCount2", -1, default=0)
                if after is not None and after > before:
                    return True
            else:
                # No SelectionManager to verify against -- fall back to trusting
                # the call not having raised.
                return True
        except Exception as exc:
            logger.debug("SelectByID2(%s, %s) failed with callout=%r: %s", name, kind, callout, exc)
    return False


def select_entity(entity, append: bool = False, mark: int = 0, doc=None) -> bool:
    """Select a COM entity object directly, bypassing coordinate picking.

    ``IEntity.Select4`` takes a ``SelectData`` carrying the mark. Some builds
    accept a null ``SelectData`` and a mark of 0; when a non-zero mark is needed
    (mates, pattern seeds, up-to-surface references) a real ``SelectData`` must
    be created from the selection manager, hence the optional ``doc``.
    """
    if entity is None:
        return False

    select_data = None
    if mark and doc is not None:
        try:
            manager = pm(doc, "SelectionManager", default=None)
            if manager is not None:
                select_data = manager.CreateSelectData()
                select_data.Mark = mark
        except Exception:
            select_data = None

    for candidate_data in (select_data, nothing(), None):
        try:
            selected = bool(entity.Select4(append, candidate_data))
        except Exception:
            continue
        if selected and mark and doc is not None:
            ensure_last_mark(doc, mark)
        return selected

    # Pre-2010 fallback: IEntity.Select with mark.
    try:
        return bool(entity.Select(append, mark))
    except Exception:
        return False


def ensure_last_mark(doc, mark: int) -> None:
    """Give the most recent selection ``mark`` if SolidWorks dropped it.

    Verified on 2023: ``Select4`` with a ``SelectData`` whose ``Mark`` is 1 selected
    the edge with mark 0, so ``InsertRefPlane`` saw no second reference.
    ``SetSelectedObjectMark`` corrects it. Best effort: a build without it keeps
    the old behaviour.
    """
    manager = pm(doc, "SelectionManager", default=None)
    if manager is None:
        return
    try:
        count = manager.GetSelectedObjectCount2(-1)
        if count and manager.GetSelectedObjectMark(count) != mark:
            manager.SetSelectedObjectMark(count, mark, 0)  # swSelectionMarkSet
    except Exception as exc:
        logger.debug("could not set selection mark %s: %s", mark, exc)


def select_feature(feature, append: bool = False, mark: int = 0) -> bool:
    """Select a feature object (works for any feature type, unlike ``BODYFEATURE``).

    ``SelectByID2(name, "BODYFEATURE", ...)`` silently fails for sketches and
    reference geometry; selecting the resolved ``IFeature`` handles every type.
    """
    if feature is None:
        return False
    try:
        return bool(feature.Select2(append, mark))
    except Exception:
        try:
            return bool(feature.Select(append))
        except Exception:
            return False


def select_feature_by_name(doc, name: str, append: bool = False, mark: int = 0) -> bool:
    """Select a named feature, trying the fast typed path then the tree walk."""
    if select_by_id(doc, name, enums.SEL_STRING_BODYFEATURE, append=append, mark=mark):
        return True
    if select_by_id(doc, name, enums.SEL_STRING_SKETCH, append=append, mark=mark):
        return True
    feature = compat.find_feature(doc, name)
    return select_feature(feature, append=append, mark=mark)


# ---------------------------------------------------------------------------
# Language-independent plane resolution
# ---------------------------------------------------------------------------


def select_plane(doc, plane_name: str, append: bool = False, mark: int = 0) -> bool:
    """Select a reference plane, tolerating localised default-plane names.

    A German SolidWorks calls the front plane "Vorne", so
    ``SelectByID2("Front Plane", "PLANE", ...)`` fails there. When the name lookup
    misses and the requested name is recognisably one of the three defaults, the
    plane is resolved by its **ordinal** among ``RefPlane`` features instead --
    the first three ``RefPlane`` entries are always Front, Top, Right regardless
    of locale.

    Args:
        plane_name: ``"Front Plane"``, ``"front"``, ``"XY"``, ``"Plane1"``, ...
    """
    canonical = enums.PLANE_ALIASES.get(plane_name.strip().lower(), plane_name)

    for candidate in (canonical, plane_name):
        if select_by_id(doc, candidate, enums.SEL_STRING_PLANE, append=append, mark=mark):
            return True

    lowered = plane_name.strip().lower()
    ordinal = None
    for token, index in enums.DEFAULT_PLANE_ORDINALS.items():
        if token in lowered:
            ordinal = index
            break
    if ordinal is None:
        return False

    seen = 0
    for feature in compat.iter_features(doc):
        if compat.feature_type(feature) != "RefPlane":
            continue
        if seen == ordinal:
            if not append:
                clear(doc)
            logger.debug(
                "Resolved plane %r by ordinal %d (%s)", plane_name, ordinal, compat.feature_name(feature)
            )
            return select_feature(feature, append=append, mark=mark)
        seen += 1
    return False


# ---------------------------------------------------------------------------
# Topology enumeration -- the source of stable indices
# ---------------------------------------------------------------------------


def solid_bodies(doc) -> list:
    """Every solid body of a part, in deterministic order.

    ``GetBodies2(swSolidBody, visibleOnly=True)`` is the enumeration all index
    reporting and index selection share. Do not reorder it -- the indices the
    analysis tools hand out are positions in this list.
    """
    bodies = pm(doc, "GetBodies2", enums.BODY_SOLID, True, default=None)
    if bodies is None:
        bodies = pm(doc, "GetBodies", enums.BODY_SOLID, default=None)
    return compat.as_list(bodies)


def flatten_faces(doc) -> list:
    """All faces of all solid bodies, flattened in body-then-face order.

    The returned list index *is* the ``face_index`` accepted by
    ``create_sketch``, ``extrude_feature(up_to_face_index=...)`` and
    ``sheet_metal_feature(fixed_face_index=...)``, and reported by
    ``analyze_model(analysis_type="faces")``.
    """
    faces = []
    for body in solid_bodies(doc):
        faces.extend(compat.as_list(pm(body, "GetFaces", default=None)))
    return faces


def flatten_edges(doc) -> list:
    """All edges of all solid bodies, flattened in body-then-edge order.

    The returned list index *is* the ``edge_index`` accepted by
    ``add_edge_feature`` and ``sheet_metal_feature``, and reported by
    ``analyze_model(analysis_type="edges")``.
    """
    edges = []
    for body in solid_bodies(doc):
        edges.extend(compat.as_list(pm(body, "GetEdges", default=None)))
    return edges


def select_faces_by_index(doc, indices, mark: int = 0, append: bool = False) -> tuple[bool, str]:
    """Select faces by their :func:`flatten_faces` positions.

    Returns:
        ``(ok, error_message)``. The message names the out-of-range index and the
        actual face count, so the caller can re-run ``analyze_model(faces)``.
    """
    faces = flatten_faces(doc)
    if not faces:
        return False, "The active part has no solid bodies, so it has no faces to select."
    for offset, index in enumerate(indices):
        if index < 0 or index >= len(faces):
            return False, (
                f"face_index {index} is out of range: the part has {len(faces)} faces "
                f"(0-{len(faces) - 1}). Call analyze_model(analysis_type='faces') for valid indices."
            )
        if not select_entity(faces[index], append=append or offset > 0, mark=mark, doc=doc):
            return False, f"Face index {index} exists but could not be selected."
    return True, ""


def select_edges_by_index(doc, indices, mark: int = 0, append: bool = False) -> tuple[bool, str]:
    """Select edges by their :func:`flatten_edges` positions."""
    edges = flatten_edges(doc)
    if not edges:
        return False, "The active part has no solid bodies, so it has no edges to select."
    for offset, index in enumerate(indices):
        if index < 0 or index >= len(edges):
            return False, (
                f"edge_index {index} is out of range: the part has {len(edges)} edges "
                f"(0-{len(edges) - 1}). Call analyze_model(analysis_type='edges') for valid indices."
            )
        if not select_entity(edges[index], append=append or offset > 0, mark=mark, doc=doc):
            return False, f"Edge index {index} exists but could not be selected."
    return True, ""


def edge_at_index(doc, index: int):
    """The edge object at ``index``, or ``None``. Used where the object itself is
    needed rather than a selection (``InsertSketchForEdgeFlange``)."""
    edges = flatten_edges(doc)
    if 0 <= index < len(edges):
        return edges[index]
    return None


def face_at_index(doc, index: int):
    """The face object at ``index``, or ``None``."""
    faces = flatten_faces(doc)
    if 0 <= index < len(faces):
        return faces[index]
    return None


def index_of_entity(candidates: list, entity) -> int:
    """Position of ``entity`` in ``candidates``, or ``-1``.

    COM identity comparison is unreliable across proxies, so this compares the
    underlying ``IUnknown`` pointer where available and falls back to ``==``.
    This is how ``get_selection`` maps a user's GUI click back to a stable index.
    """
    for index, candidate in enumerate(candidates):
        try:
            if candidate is entity or candidate == entity:
                return index
        except Exception:
            pass
        try:
            if int(candidate) == int(entity):  # IDispatch pointer identity
                return index
        except Exception:
            pass
    return -1


# ---------------------------------------------------------------------------
# Geometry readers
# ---------------------------------------------------------------------------


def _clean(values, precision: int) -> list[float]:
    """Round coordinates and normalise ``-0.0`` to ``0.0``."""
    return [round(v, precision) + 0.0 for v in values]


def face_geometry(face, precision: int = 6) -> dict:
    """Describe a face: planarity, area, its outward normal, and a point on it.

    The normal and representative point are what let a caller sketch on, or
    terminate an extrusion at, a face they located by analysis -- so both have to be
    the *face's* values, not the underlying surface's:

    * **Normal** comes from ``IFace2.Normal``. The surface's ``PlaneParams`` normal
      ignores face sense, so on a simple plate the top and bottom faces reported the
      *same* normal and "pick the upward face" was impossible.
    * **Point** is the face's own centre, via ``GetClosestPointOn`` on its bounding
      box centre. ``PlaneParams`` returns the infinite plane's root, which is not
      necessarily inside the face's bounded region at all.
    """
    info: dict = {"planar": False}

    area = pm(face, "GetArea", default=None)
    if area is not None:
        try:
            info["area"] = round(float(area), 9)
        except (TypeError, ValueError):
            pass

    # A point guaranteed to lie on the face itself.
    box = compat.as_floats(pm(face, "GetBox", default=None))
    if len(box) >= 6:
        centre = [(box[i] + box[i + 3]) / 2.0 for i in range(3)]
        on_face = compat.as_floats(pm(face, "GetClosestPointOn", *centre, default=None))
        if len(on_face) >= 3:
            info["point"] = _clean(on_face[0:3], precision)
        info["box"] = {
            "min": _clean(box[0:3], precision),
            "max": _clean(box[3:6], precision),
        }

    surface = pm(face, "GetSurface", default=None)
    if surface is None:
        return info

    try:
        if bool(pm(surface, "IsPlane", default=False)):
            info["planar"] = True
            # The face's true outward normal, independent of the underlying surface.
            # Only meaningful for a planar face -- a curved face has no single
            # normal, and IFace2.Normal degenerates to a zero vector there rather
            # than raising, which would otherwise look like a real (if odd) value.
            normal = compat.as_floats(pm(face, "Normal", default=None))
            if len(normal) >= 3:
                info["normal"] = _clean(normal[0:3], precision)
            else:
                params = compat.as_floats(pm(surface, "PlaneParams", default=None))
                if len(params) >= 3:
                    info["normal"] = _clean(params[0:3], precision)
            # PlaneParams' root point is a fallback only -- the face-level point
            # above (guaranteed to lie within the face's bounds) is preferred.
            params = compat.as_floats(pm(surface, "PlaneParams", default=None))
            if len(params) >= 6:
                info.setdefault("point", _clean(params[3:6], precision))
    except Exception:
        pass

    try:
        if bool(pm(surface, "IsCylinder", default=False)):
            info["cylindrical"] = True
            params = compat.as_floats(pm(surface, "CylinderParams", default=None))
            if len(params) >= 7:
                info["axis_point"] = [round(v, precision) for v in params[0:3]]
                info["axis"] = [round(v, precision) for v in params[3:6]]
                info["radius"] = round(params[6], precision)
    except Exception:
        pass

    return info


def curve_point(curve, parameter: float) -> list[float]:
    """``[x, y, z, ...]`` of ``curve`` at ``parameter``; empty when unavailable.

    ``ICurve.Evaluate2(Parameter, NumberOfDerivatives)`` (2007 SP5+) supersedes the
    obsolete ``Evaluate``, which stays as the fallback.
    """
    point = compat.as_floats(pm(curve, "Evaluate2", parameter, 0, default=None))
    if len(point) < 3:
        point = compat.as_floats(pm(curve, "Evaluate", parameter, default=None))
    return point


def edge_point(edge, curve, parameter: float) -> list[float]:
    """``[x, y, z, ...]`` of an edge at one of its ``GetCurveParams2`` parameters.

    ``IEdge.Evaluate2`` first. Verified on 2023: for an edge whose parameter range
    is negative (t in [-0.1, 0]), ``ICurve.Evaluate2`` at the mid parameter lands
    off the edge (x = 150 mm on a 100 mm plate), while the edge evaluates to the
    true midpoint. The curve stays as the fallback.
    """
    point = compat.as_floats(pm(edge, "Evaluate2", parameter, 0, default=None))
    if len(point) < 3:
        point = curve_point(curve, parameter)
    return point


def edge_geometry(edge, precision: int = 6) -> dict:
    """Describe an edge: endpoints, midpoint, length, and circle parameters.

    The midpoint is the coordinate a caller would pass to a coordinate-based
    pick; the index is the robust alternative. Closed (circular) edges have no
    distinct endpoints, so they report ``closed: True`` plus circle parameters.
    """
    info: dict = {}

    params = compat.as_floats(pm(edge, "GetCurveParams2", default=None))
    if len(params) < 8:
        params = compat.as_floats(pm(edge, "GetCurveParams", default=None))

    start_param = end_param = None
    if len(params) >= 8:
        info["start"] = [round(v, precision) for v in params[0:3]]
        info["end"] = [round(v, precision) for v in params[3:6]]
        start_param, end_param = params[6], params[7]

    curve = pm(edge, "GetCurve", default=None)
    if curve is not None:
        if start_param is not None and end_param is not None:
            midpoint = edge_point(edge, curve, (start_param + end_param) / 2.0)
            if len(midpoint) >= 3:
                info["mid"] = [round(v, precision) for v in midpoint[0:3]]
            length = pm(curve, "GetLength3", start_param, end_param, default=None)
            if length is not None:
                try:
                    info["length"] = round(float(length), precision)
                except (TypeError, ValueError):
                    pass
        try:
            if bool(pm(curve, "IsCircle", default=False)):
                circle = compat.as_floats(pm(curve, "CircleParams", default=None))
                if len(circle) >= 7:
                    info["circle"] = {
                        "center": [round(v, precision) for v in circle[0:3]],
                        "axis": [round(v, precision) for v in circle[3:6]],
                        "radius": round(circle[6], precision),
                    }
        except Exception:
            pass
        try:
            if bool(pm(curve, "IsLine", default=False)):
                info["line"] = True
        except Exception:
            pass

    if "start" not in info:
        # Closed edge: no start/end vertices exist.
        info["closed"] = True
        if "circle" in info:
            info["mid"] = info["circle"]["center"]

    return info


def vertex_point(vertex, precision: int = 6) -> list[float] | None:
    """The 3D coordinates of a vertex (``IVertex.GetPoint``; there is no ``Point`` member)."""
    point = compat.as_floats(pm(vertex, "GetPoint", default=None))
    if len(point) >= 3:
        return [round(v, precision) for v in point[0:3]]
    return None


def body_summary(doc) -> dict:
    """Topology + volume counts for the active part.

    Returned in-band by every geometry-changing tool so a caller can confirm a
    feature landed without a separate analysis round-trip.
    """
    bodies = solid_bodies(doc)
    faces = edges = vertices = 0
    volume = 0.0
    for body in bodies:
        faces += int(pm(body, "GetFaceCount", default=0) or 0)
        edges += int(pm(body, "GetEdgeCount", default=0) or 0)
        vertices += int(pm(body, "GetVertexCount", default=0) or 0)
        props = compat.as_floats(pm(body, "GetMassProperties", 1.0, default=None))
        if len(props) >= 4:
            volume += props[3]
    return {
        "bodies": len(bodies),
        "faces": faces,
        "edges": edges,
        "vertices": vertices,
        "volume": round(volume, 12),
    }


# ---------------------------------------------------------------------------
# The "any body" index space: solid bodies first, then sheet (surface) bodies
# ---------------------------------------------------------------------------
#
# Surface features, weldment trims and thicken work on sheet bodies too, which the
# solid-only enumeration above leaves out. Adding them there would shift nothing for
# solid faces (they come first) but would change what an un-scoped selector can
# match in existing plans, so the wider space is separate: the ``any_faces`` /
# ``any_edges`` / ``bodies`` selector kinds and the ops that take them use it. A
# solid face has the same index in both spaces.


def sheet_bodies(doc) -> list:
    """Every visible surface (sheet) body of a part."""
    bodies = pm(doc, "GetBodies2", enums.BODY_SHEET, True, default=None)
    return compat.as_list(bodies)


def all_bodies(doc) -> list:
    """Solid bodies (in :func:`solid_bodies` order), then sheet bodies."""
    return solid_bodies(doc) + sheet_bodies(doc)


def flatten_faces_all(doc) -> list:
    """Faces of :func:`all_bodies`; solid faces keep their :func:`flatten_faces` index."""
    faces = []
    for body in all_bodies(doc):
        faces.extend(compat.as_list(pm(body, "GetFaces", default=None)))
    return faces


def flatten_edges_all(doc) -> list:
    """Edges of :func:`all_bodies`; solid edges keep their :func:`flatten_edges` index."""
    edges = []
    for body in all_bodies(doc):
        edges.extend(compat.as_list(pm(body, "GetEdges", default=None)))
    return edges


def entities_at(candidates: list, indices, noun: str) -> list:
    """The entities at ``indices`` of ``candidates``; raises ``ValueError`` naming a bad index."""
    out = []
    for index in indices:
        if not isinstance(index, int) or index < 0 or index >= len(candidates):
            raise ValueError(
                f"{noun} index {index} is out of range: there are {len(candidates)} "
                f"(0-{len(candidates) - 1})."
            )
        out.append(candidates[index])
    return out


def select_entities(doc, entities: list, mark: int = 0, append: bool = False) -> bool:
    """Select entity objects (faces, edges, bodies, sketch segments) with one mark."""
    for offset, entity in enumerate(entities):
        if not select_entity(entity, append=append or offset > 0, mark=mark, doc=doc):
            return False
    return True


def body_geometry(body, precision: int = 6) -> dict:
    """Describe a body: type, bounding box centre, volume or area, face count."""
    info: dict = {}
    body_type = pm(body, "GetType", default=None)
    info["body_type"] = "sheet" if body_type == enums.BODY_SHEET else "solid"
    box = compat.as_floats(pm(body, "GetBodyBox", default=None))
    if len(box) >= 6:
        info["point"] = _clean([(box[i] + box[i + 3]) / 2.0 for i in range(3)], precision)
        info["box"] = {"min": _clean(box[0:3], precision), "max": _clean(box[3:6], precision)}
    props = compat.as_floats(pm(body, "GetMassProperties", 1.0, default=None))
    if info["body_type"] == "solid" and len(props) >= 4:
        info["volume"] = round(props[3], 12)
    elif len(props) >= 5:
        info["area"] = round(props[4], 12)
    name = pm(body, "Name", default=None)
    if isinstance(name, str):
        info["name"] = name
    info["faces"] = int(pm(body, "GetFaceCount", default=0) or 0)
    return info


def bodies_of_feature(doc, feature) -> list[int]:
    """Indices (in :func:`all_bodies`) of the bodies that own ``feature``'s faces."""
    everything = all_bodies(doc)
    found: list[int] = []
    for face in compat.as_list(pm(feature, "GetFaces", default=None)):
        body = pm(face, "GetBody", default=None)
        index = index_of_entity(everything, body) if body is not None else -1
        if index >= 0 and index not in found:
            found.append(index)
    return found


# ---------------------------------------------------------------------------
# Sketch segments (structural members, weld paths, composite curves)
# ---------------------------------------------------------------------------


def sketch_of(doc, name: str):
    """The ``ISketch`` of the sketch feature ``name`` (2D or 3D), or ``None``."""
    feature = compat.find_feature(doc, name)
    if feature is None:
        return None
    return pm(feature, "GetSpecificFeature2", default=None)


def sketch_segments(sketch) -> list:
    """Every segment of ``sketch`` in ``GetSketchSegments`` order (the segment index space)."""
    return compat.as_list(pm(sketch, "GetSketchSegments", default=None))


def segment_geometry(segment, precision: int = 6) -> dict:
    """Describe a sketch segment like an edge: start, end, mid, length, circle.

    Coordinates are the curve's, which for a 3D sketch are model coordinates.
    """
    info: dict = {}
    curve = pm(segment, "GetCurve", default=None)
    if curve is not None:
        params = compat.as_floats(pm(curve, "GetEndParams", default=None))
        if len(params) >= 2:
            start, end = params[0], params[1]
            for key, value in (("start", start), ("end", end), ("mid", (start + end) / 2.0)):
                point = curve_point(curve, value)
                if len(point) >= 3:
                    info[key] = _clean(point[0:3], precision)
            length = pm(curve, "GetLength3", start, end, default=None)
            try:
                info["length"] = round(float(length), precision) if length is not None else None
            except (TypeError, ValueError):
                pass
        try:
            if bool(pm(curve, "IsCircle", default=False)):
                circle = compat.as_floats(pm(curve, "CircleParams", default=None))
                if len(circle) >= 7:
                    info["circle"] = {
                        "center": _clean(circle[0:3], precision),
                        "axis": _clean(circle[3:6], precision),
                        "radius": round(circle[6], precision),
                    }
        except Exception:
            pass
    if info.get("length") is None:
        info.pop("length", None)
        length = pm(segment, "GetLength", default=None)
        if isinstance(length, (int, float)):
            info["length"] = round(float(length), precision)
    if bool(pm(segment, "ConstructionGeometry", default=False)):
        info["construction"] = True
    return info
