"""Surfaces: creating surface bodies, editing them, and thickening them into solids.

The DSL ops ``surface``, ``surface_edit`` and ``thicken`` (``dsl/ops_surfaces.py``) call
the functions below and read the documented return keys.

Conventions (as in :mod:`.curves` / :mod:`.weldments`):

* Lengths arrive in ``unit`` (the DSL passes metres, ``unit="m"``); angles in **degrees**.
* Faces, edges and bodies are index lists in the ``any_faces`` / ``any_edges`` /
  ``bodies`` numbering (solid first, then sheet bodies; :func:`..com.selection.all_bodies`),
  because surface work picks faces and edges of sheet bodies.
* Sketches, curves, planes and surface features arrive as tree names (resolved by the DSL);
  segment references are ``{"sketch": name, "segments": [i, ...]}``.
* A type SolidWorks 2023 cannot build through its API raises ``UNSUPPORTED_CAPABILITY``
  with a hint; a call that creates nothing or a feature in error raises ``SURFACE_FAILED``
  (the feature is deleted, as :mod:`.curves` does).

Every call runs as a list of *variants* (a selection recipe plus a call); the first that
creates a feature without an error wins and its label is reported as ``api``. A feature that
exists but is in error is deleted, and a variant that raises but made a feature counts.

Verified on SolidWorks 2023 SP5 (31.5.0), live, per type:

* **extrude** ``IFeatureManager.FeatureExtruRefSurface3`` (22 arguments; ``Sd`` False = both
  directions); **revolve** ``FeatureRevolve2`` with ``IsSolid=False`` (the sketch's centerline is the
  axis; ``axis`` adds a mark-4 selection); **planar** ``InsertPlanarRefSurface`` (sketch or edges, mark 0);
  **offset** ``InsertOffsetSurface`` (faces, mark 0).
* **sweep** ``InsertSweepSurface3``: profile mark 1, path mark 4 (sketch or curve), guides mark 2.
  **loft** ``InsertLoftRefSurface2``: profiles mark 1, guides mark 2.
* **boundary**: the type library has no boundary-surface call and no ``CreateDefinition`` id for it;
  ``InsertNetBlend2`` is the Boundary feature (type name ``NetBlend``). ``Type`` 0 and 1 build a *solid*,
  **2 builds the surface**. Direction-1 curves mark 1, direction-2 curves mark 2.
* **fill** ``InsertFillSurface2(0, options, Nothing, ...)`` with the boundary edges (or sketch
  segments) selected with mark 1. Edges of a surface body or solid; the loop must be closed.
* **mid**: ``InsertMidSurfaceExt`` makes an empty ``MidSurface`` feature (no body, error code 0) so it is not
  used; ``IFeatureManager.InsertMidSurface(body, doc, 0.5, True)`` makes the sheet body (the body of the
  first face; the whole body is mid-surfaced, not only the selected pairs). The op checks the sheet count.
* **radiate** ``InsertRadiateSurface``: edges mark **2**, direction plane mark **1**.
* **flatten** ``InsertFlattenSurface2(1, False)``: the face plus a fixed **vertex** (mark 0); an edge as
  the fixed entity creates nothing, so the start vertex of ``edges[0]`` (default: the face's first edge)
  is used.
* **ruled** ``InsertRuledSurfaceFromEdge2``: for every selection tried (solid or sheet edge, marks 0/1,
  kinds 1/2/5, flips) it returns a ``RuledSrfFromEdge`` feature in error (51) that never enters the tree,
  so it raises ``SURFACE_FAILED``. Not verified live; the vector kinds read the normal of ``plane``.
* **freeform** (``InsertFreeform2``) and **parting** (``InsertMoldPartingSurface``) are implemented to the
  documented API and not tried live; ``from_mesh`` has no API (``UNSUPPORTED_CAPABILITY``).
* **knit** ``InsertSewRefSurface``: the surface bodies must carry mark **1** (mark 0 selects them and
  knits nothing). **thicken** ``FeatureBossThicken`` / ``FeatureCutThicken``: the body with mark **1**
  (mark 0 creates nothing); side1 grows towards the face normal. ``fill_volume`` turns a closed knit
  body into a solid. **extend** ``InsertExtendSurface`` (edges, mark 0, distance).
  **delete_face** ``InsertDeleteFace2(0)`` (mark 0); the patch option failed on a box side face.
  **replace_face** ``InsertFeatureReplaceFace``: faces to replace mark 1, replacement faces mark 2.
  **delete_hole** ``InsertDeleteHoleForSurface`` (a zero-argument member: called through ``pm``).
  **cut** ``InsertCutSurface(flip, 0, True, True, Nothing, ByRef error)`` with the surface body (mark 0).
* **trim / untrim**: ``PreTrimSurface`` returns True but ``PostTrimSurface`` creates nothing for every
  selection tried (tool as plane, surface feature or body; kept pieces as faces at a pick point or
  bodies; marks 0/1/2/4), and ``InsertUntrimSurface`` created nothing; both raise ``SURFACE_FAILED``.

Body indices change when a body is created or replaced (the sheet order is not the creation order):
read them after the last feature.
"""

from __future__ import annotations

import logging
import math

from ..com import compat, selection
from ..com.compat import pm
from ..util import units
from ..util.result import ToolError, one_of
from . import features, refgeom

logger = logging.getLogger(__name__)

SURFACE_TYPES = (
    "extrude",
    "revolve",
    "sweep",
    "loft",
    "boundary",
    "fill",
    "planar",
    "offset",
    "ruled",
    "radiate",
    "mid",
    "flatten",
    "freeform",
    "parting",
    "from_mesh",
)

EDIT_TYPES = (
    "trim",
    "untrim",
    "extend",
    "knit",
    "delete_face",
    "replace_face",
    "delete_hole",
    "cut",
)

#: Extrude end conditions (as the solid ``extrude`` op words them).
END_CONDITIONS = ("blind", "mid_plane", "up_to_surface", "up_to_vertex")

#: Ruled-surface kinds.
RULED_KINDS = ("tangent", "normal", "tapered_to_vector", "perpendicular_to_vector", "sweep")

#: Extend-surface end conditions and kinds.
EXTEND_ENDS = ("distance", "up_to_point", "up_to_surface")
EXTEND_KINDS = ("same_surface", "linear")

#: Trim kinds.
TRIM_KINDS = ("standard", "mutual")

#: Thicken sides.
THICKEN_SIDES = ("side1", "side2", "both")

#: Fill-surface curvature control words (``swFillSurfaceCurvatureControl``: contact, tangent, curvature).
CURVATURE_KINDS = ("contact", "tangent", "curvature")

#: FeatureExtruRefSurface3 arguments after D2: Dchk1, Dchk2, Ddir1, Ddir2, Dang1, Dang2, OffsetReverse1/2,
#: TranslateSurface1/2, CapEnd1/2, DeleteOriginalFace, KnitResult.
_EXTRUDE_TAIL = (False, False, False, False, 0.0, 0.0, False, False, False, False, False, False, False, False)
#: swEndConditions_e values for the surface extrude.
_END_VALUES = {"blind": 0, "mid_plane": 6, "up_to_surface": 4, "up_to_vertex": 3}
#: swRuledSurfaceType_e values.
_RULED_VALUES = {"tangent": 1, "normal": 2, "tapered_to_vector": 3, "perpendicular_to_vector": 4, "sweep": 5}
_RULED_NEEDS_VECTOR = {"tapered_to_vector", "perpendicular_to_vector"}
#: swSurfaceExtendEndCond_e values.
_EXTEND_END_VALUES = {"distance": 0, "up_to_point": 1, "up_to_surface": 2}
#: swThickenDirection_e values.
_THICKEN_SIDE_VALUES = {"side1": 0, "side2": 1, "both": 2}
#: swFaceDeleteOption_e: delete, delete and patch, delete and fill.
_DELETE_PLAIN, _DELETE_PATCH = 0, 1
#: swFeatureFillSurfaceOptions_e bits.
_FILL_MERGE = 4
_FILL_CURVATURE = {"contact": 0, "tangent": 1, "curvature": 2}
#: InsertNetBlend2 ``Type``: 0 and 1 build a solid boundary boss, 2 a boundary surface (verified on 2023).
_NETBLEND_SURFACE = 2
#: swFaceUntrimType_e / swEdgeUntrimType_e values.
_UNTRIM_ALL_EDGES, _UNTRIM_EXTEND_EDGES = 0, 2


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


def _fail(message: str, hint: str | None = None, details: dict | None = None) -> ToolError:
    return ToolError("SURFACE_FAILED", message, hint=hint or "", details=details)


def _invalid(message: str, hint: str | None = None) -> ToolError:
    return ToolError("INVALID_PARAMETER", message, hint=hint or "")


def _missing(message: str, hint: str | None = None) -> ToolError:
    return ToolError("MISSING_PARAMETER", message, hint=hint or "")


def _unsupported(message: str, hint: str | None = None) -> ToolError:
    return ToolError("UNSUPPORTED_CAPABILITY", message, hint=hint or "")


# ---------------------------------------------------------------------------
# Shared machinery
# ---------------------------------------------------------------------------


def _new_feature(doc, before: str | None):
    after = compat.last_feature_name(doc)
    return compat.find_feature(doc, after) if after and after != before else None


def _in_error(feature) -> bool:
    code, warning = compat.feature_error(feature)
    return bool(code) and not warning


def _discard(doc, feature) -> None:
    """Delete a feature that came out wrong (best effort)."""
    try:
        selection.clear(doc)
        if selection.select_feature(feature):
            compat.invoke_any(doc, [("EditDelete", ())])
    except Exception as exc:
        logger.warning("Could not delete the failed surface feature: %s", exc)
    finally:
        selection.clear(doc)


def _pick(doc, entity, mark: int, what: str = "entity") -> None:
    """Append an entity object to the selection with ``mark``."""
    if not selection.select_entity(entity, append=True, mark=mark, doc=doc):
        raise _fail(f"Could not select a {what}.", hint="Rebuild the model and check the indices.")
    selection.ensure_last_mark(doc, mark)


def _pick_at_point(doc, face, mark: int) -> None:
    """Select ``face`` at its own interior point: the pick point says which piece of a face that a
    trim tool splits is meant (a plain face selection gives SolidWorks no piece to keep)."""
    point = selection.face_geometry(face).get("point")
    manager = pm(doc, "SelectionManager", default=None)
    if point and manager is not None:
        try:
            data = manager.CreateSelectData()
            data.Mark = mark
            data.X, data.Y, data.Z = point[0], point[1], point[2]
            if face.Select4(True, data):
                selection.ensure_last_mark(doc, mark)
                return
        except Exception as exc:
            logger.debug("point selection failed: %s", exc)
    _pick(doc, face, mark, "face to keep")


def _pick_all(doc, entities: list, mark: int, what: str) -> None:
    for entity in entities:
        _pick(doc, entity, mark, what)


def _pick_named(doc, name: str, mark: int, converter) -> None:
    refgeom.select_reference(doc, name, mark, converter)


def _indexed(candidates: list, indices, noun: str) -> list:
    try:
        return selection.entities_at(candidates, list(indices or []), noun)
    except ValueError as exc:
        raise _invalid(
            str(exc),
            hint="Indices count solid bodies first, then surface bodies; read them after the last feature.",
        ) from None


def _faces_of(doc, indices) -> list:
    return _indexed(selection.flatten_faces_all(doc), indices, "face")


def _edges_of(doc, indices) -> list:
    return _indexed(selection.flatten_edges_all(doc), indices, "edge")


def _bodies_of(doc, indices) -> list:
    return _indexed(selection.all_bodies(doc), indices, "body")


def _meters(converter, value, unit, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise _invalid(f"{name} must be a number, got {value!r}.") from None
    return converter.to_meters(number, unit)


def _need(opts: dict, key: str, surface: str, hint: str | None = None):
    value = opts.get(key)
    if value is None or value == [] or value == "":
        raise _missing(f"A {surface} needs {key}.", hint=hint)
    return value


def _manager(doc):
    manager = pm(doc, "FeatureManager", default=None)
    if manager is None:
        raise _fail("The document has no FeatureManager.")
    return manager


def _call(target, name: str, *args):
    """``target.name(*args)`` (raises when the member is missing: the variant loop records it)."""
    return getattr(target, name)(*args)


def _run(doc, variants: list[tuple[str, object, object]], grows=None):
    """Run ``(label, select, call)`` variants until one creates a feature without errors.

    ``grows`` (a ``doc -> int`` counter) additionally demands that the count went up: the mid
    surface call makes an empty feature that must not count as a success.

    Returns ``(feature | None, label | None, tried)``. A feature that exists but is in error
    is deleted and the next variant is tried.
    """
    tried: list[str] = []
    for label, select, call in variants:
        selection.clear(doc)
        select()
        before = compat.last_feature_name(doc)
        count = grows(doc) if grows else 0
        failure = None
        try:
            call()
        except Exception as exc:  # com_error on a build that lacks the call
            failure = f"raised {type(exc).__name__}: {str(exc)[:80]}"
        feature = _new_feature(doc, before)
        if feature is None:
            tried.append(f"{label}: {failure or 'created nothing'}")
            continue
        if _in_error(feature) or (grows and grows(doc) <= count):
            tried.append(f"{label}: feature in error" if _in_error(feature) else f"{label}: made no body")
            _discard(doc, feature)
            continue
        return feature, label, tried
    return None, None, tried


def _finish(feature, label, tried, message: str, hint: str):
    if feature is None:
        raise _fail(message, hint=hint, details={"attempts": tried})
    return feature, label


def _sheet_count(doc) -> int:
    return len(selection.sheet_bodies(doc))


# ---------------------------------------------------------------------------
# Surface types
# ---------------------------------------------------------------------------


def _extrude(doc, o: dict):
    sketch = _need(o, "sketch", "surface extrude", "sketch: the profile sketch name.")
    end = one_of(o.get("end") or "blind", "end", set(END_CONDITIONS))
    both = bool(o.get("both_directions"))
    reverse = bool(o.get("reverse"))
    depth = 0.0
    if end in ("blind", "mid_plane"):
        depth = _meters(o["converter"], _need(o, "depth", "surface extrude"), o["unit"], "depth")
        if depth <= 0:
            raise _invalid("A surface extrude needs a positive depth.")
    reference = []
    if end == "up_to_surface":
        reference = _faces_of(doc, _need(o, "faces", "up_to_surface extrude", "faces: [the end face]")[:1])
    elif end == "up_to_vertex":
        edge = _edges_of(
            doc, _need(o, "edges", "up_to_vertex extrude", "edges: [an edge; its start vertex]")[:1]
        )
        reference = [pm(edge[0], "GetStartVertex", default=None)]
        if reference[0] is None:
            raise _invalid("The edge has no start vertex to extrude up to.")

    def select():
        _pick_named(doc, sketch, 0, o["converter"])
        _pick_all(doc, reference, 1, "end reference")

    manager = _manager(doc)
    cond = _END_VALUES[end]
    second = cond if both else 0
    depth2 = depth if both else 0.0
    args3 = (not both, reverse, 0, 0.0, cond, second, depth, depth2, *_EXTRUDE_TAIL)
    args2 = (not both, False, reverse, cond, second, depth, depth2, *_EXTRUDE_TAIL[:10])
    args2_full = (*args2[:7], *_EXTRUDE_TAIL)
    variants = [
        ("FeatureExtruRefSurface3", select, lambda: _call(manager, "FeatureExtruRefSurface3", *args3)),
        ("FeatureExtruRefSurface2", select, lambda: _call(manager, "FeatureExtruRefSurface2", *args2_full)),
        (
            "IModelDoc2.FeatureExtruRefSurface2",
            select,
            lambda: _call(doc, "FeatureExtruRefSurface2", *args2),
        ),
    ]
    return _finish(
        *_run(doc, variants),
        f"SolidWorks did not create the surface extrude from '{sketch}'.",
        "The sketch must be a valid (closed or open) contour; up_to_surface needs a face.",
    )


def _revolve(doc, o: dict):
    sketch = _need(o, "sketch", "surface revolve", "sketch: the profile sketch name.")
    angle = math.radians(float(360.0 if o.get("angle") is None else o["angle"]))
    angle = units.snap_full_turn(angle)
    reverse = bool(o.get("reverse"))
    manager = _manager(doc)

    def select():
        _pick_named(doc, sketch, 0, o["converter"])
        if o.get("axis"):
            _pick_named(doc, o["axis"], 4, o["converter"])

    # FeatureRevolve2(SingleDir, IsSolid, IsThin, IsCut, ReverseDir, BothDirUpToSame, Dir1Type, Dir2Type,
    #                 Dir1Angle, Dir2Angle, OffsetReverse1, OffsetReverse2, Offset1, Offset2, ThinType,
    #                 Thk1, Thk2, Merge, UseFeatScope, UseAutoSelect)
    args = (True, False, False, False, reverse, False, 0, 0, angle, 0.0, False, False, 0.0, 0.0, 0, 0.0, 0.0)
    variants = [
        (
            "FeatureRevolve2(IsSolid=False)",
            select,
            lambda: _call(manager, "FeatureRevolve2", *args, False, True, True),
        ),
        (
            "InsertRevolvedRefSurface",
            select,
            lambda: _call(manager, "InsertRevolvedRefSurface", angle, reverse, 0.0, 0),
        ),
    ]
    return _finish(
        *_run(doc, variants),
        f"SolidWorks did not create the surface revolve from '{sketch}'.",
        "The sketch needs a centerline (or pass axis: an axis or line name) and a profile on one side of it.",
    )


def _sweep(doc, o: dict):
    profiles = _need(o, "profiles", "surface sweep", "profiles: [the profile sketch].")
    path = _need(o, "path", "surface sweep", "path: a sketch or curve name.")
    guides = list(o.get("guides") or [])
    manager = _manager(doc)

    def select():
        _pick_named(doc, profiles[0], 1, o["converter"])
        if not features._select_sweep_path(doc, path):
            raise _fail(f"Could not select the sweep path '{path}'.")
        for name in guides:
            _pick_named(doc, name, 2, o["converter"])

    variants = [
        (
            "InsertSweepSurface3",
            select,
            lambda: _call(
                manager,
                "InsertSweepSurface3",
                False,
                0,
                False,
                False,
                0,
                0,
                0,
                True,
                True,
                0.0,
                False,
                False,
                0.0,
                0,
            ),
        ),
        (
            "InsertSweepSurface2",
            select,
            lambda: _call(
                manager, "InsertSweepSurface2", False, 0, False, False, 0, 0, 0, True, True, 0.0, False
            ),
        ),
        (
            "InsertSweepRefSurface2",
            select,
            lambda: _call(doc, "InsertSweepRefSurface2", False, 0, False, False, 0, 0),
        ),
    ]
    return _finish(
        *_run(doc, variants),
        f"SolidWorks did not create the surface sweep of '{profiles[0]}' along '{path}'.",
        "The profile must be a sketch that meets the path; guides are sketches or curves.",
    )


def _loft(doc, o: dict):
    profiles = list(_need(o, "profiles", "surface loft", "profiles: [2+ sketch names]."))
    if len(profiles) < 2:
        raise _invalid("A surface loft needs at least 2 profiles.")
    guides = list(o.get("guides") or [])

    def select():
        for name in profiles:
            _pick_named(doc, name, 1, o["converter"])
        for name in guides:
            _pick_named(doc, name, 2, o["converter"])

    variants = [
        (
            "InsertLoftRefSurface2",
            select,
            lambda: _call(doc, "InsertLoftRefSurface2", False, False, False, 0.1, 0, 0),
        ),
        ("InsertLoftRefSurface", select, lambda: _call(doc, "InsertLoftRefSurface", False, False, False)),
    ]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the surface loft.",
        "The profiles must be sketches that do not intersect; guide curves must touch every profile.",
    )


def _boundary(doc, o: dict):
    first = list(_need(o, "profiles", "boundary surface", "profiles: [2+ sketches/curves, direction 1]."))
    second = list(o.get("guides") or [])
    manager = _manager(doc)

    def select():
        for name in first:
            _pick_named(doc, name, 1, o["converter"])
        for name in second:
            _pick_named(doc, name, 2, o["converter"])

    def call(kind):
        return lambda: _call(
            manager,
            "InsertNetBlend2",
            kind,
            len(first),
            len(second),
            False,
            0.1,
            False,
            False,
            True,
            True,
            False,
            0.0,
            0.0,
            False,
            0,
            False,
            False,
            0.0,
            False,
            0.0,
            False,
            False,
        )

    variants = [(f"InsertNetBlend2(type={kind})", select, call(kind)) for kind in (_NETBLEND_SURFACE,)]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the boundary surface.",
        "Give 2+ curves in direction 1 (profiles) and optionally 2+ in direction 2 (guides); they must meet.",
    )


def _fill(doc, o: dict):
    edges = _edges_of(doc, o.get("edges"))
    segments = _segment_entities(doc, o.get("segments"))
    if not edges and not segments:
        raise _missing(
            "A fill surface needs edges and/or segments.",
            hint="A closed boundary of edges or sketch segments.",
        )
    boundary = edges + segments
    curvature = one_of(o.get("curvature") or "contact", "curvature", set(CURVATURE_KINDS))
    manager = _manager(doc)
    options = _FILL_MERGE if o.get("merge") or o.get("merge") is None else 0

    def select(mark):
        return lambda: _pick_all(doc, boundary, mark, "boundary edge")

    kinds = compat.int_array([_FILL_CURVATURE[curvature]] * len(boundary))
    variants = []
    for mark in (1, 0):
        variants.append(
            (
                f"InsertFillSurface2(selection, mark {mark})",
                select(mark),
                lambda: _call(
                    manager,
                    "InsertFillSurface2",
                    0,
                    options,
                    compat.nothing(),
                    compat.nothing(),
                    compat.nothing(),
                    compat.nothing(),
                ),
            )
        )
    variants.append(
        (
            "InsertFillSurface2(arrays)",
            select(1),
            lambda: _call(
                manager,
                "InsertFillSurface2",
                0,
                options,
                compat.dispatch_array(boundary),
                kinds,
                compat.nothing(),
                compat.nothing(),
            ),
        )
    )
    variants.append(("InsertFillSurface", select(1), lambda: _call(manager, "InsertFillSurface", 0)))
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the fill surface.",
        "The edges or segments must form one closed boundary.",
    )


def _segment_entities(doc, groups) -> list:
    entities: list = []
    for group in groups or []:
        indices = list(group.get("segments") or [])
        if not indices:
            continue
        name = str(group.get("sketch") or "")
        sketch = selection.sketch_of(doc, name)
        if sketch is None:
            raise ToolError("SKETCH_NOT_FOUND", f"No sketch named '{name}'.")
        entities += _indexed(selection.sketch_segments(sketch), indices, "sketch segment")
    return entities


def _planar(doc, o: dict):
    sketch, edges = o.get("sketch"), o.get("edges")
    if not sketch and not edges:
        raise _missing("A planar surface needs sketch or edges (a closed planar boundary).")
    entities = _edges_of(doc, edges) if not sketch else []

    def select():
        if sketch:
            _pick_named(doc, sketch, 0, o["converter"])
        _pick_all(doc, entities, 0, "boundary edge")

    variants = [("InsertPlanarRefSurface", select, lambda: pm(doc, "InsertPlanarRefSurface", default=None))]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the planar surface.",
        "The sketch must be a closed, non-intersecting planar contour; edges must form a closed planar loop.",
    )


def _offset(doc, o: dict):
    faces = _faces_of(doc, _need(o, "faces", "offset surface", "faces: [the faces to offset]."))
    distance = _meters(o["converter"], o.get("distance") or 0.0, o["unit"], "distance")
    reverse = bool(o.get("reverse"))
    variants = [
        (
            "InsertOffsetSurface",
            lambda: _pick_all(doc, faces, 0, "face"),
            lambda: pm(doc, "InsertOffsetSurface", distance, reverse, default=None),
        )
    ]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the offset surface.",
        "Select faces (or surface bodies' faces); a distance of 0 copies them.",
    )


def _ruled(doc, o: dict):
    edges = _edges_of(doc, _need(o, "edges", "ruled surface", "edges: [the edges to rule from]."))
    kind = one_of(o.get("ruled_kind") or "tangent", "ruled_kind", set(RULED_KINDS))
    distance = _meters(o["converter"], _need(o, "distance", "ruled surface"), o["unit"], "distance")
    angle = math.radians(float(o.get("angle") or 0.0))
    reverse = bool(o.get("reverse"))
    manager = _manager(doc)
    vector = _direction_vector(doc, o) if kind in _RULED_NEEDS_VECTOR else (0.0, 0.0, 0.0)
    coord = kind in _RULED_NEEDS_VECTOR

    def select():
        _pick_all(doc, edges, 0, "edge")

    # InsertRuledSurfaceFromEdge2(Type, Length, FlipPullDir, FlipDir, TrimAndSew, Angle, CoordInput,
    #                             X, Y, Z, BConnectSurface)
    base = (_RULED_VALUES[kind], distance)
    variants = [
        (
            f"InsertRuledSurfaceFromEdge2(flip={flip})",
            select,
            lambda flip=flip: _call(
                manager,
                "InsertRuledSurfaceFromEdge2",
                *base,
                flip,
                False,
                False,
                angle,
                coord,
                *vector,
                False,
            ),
        )
        for flip in (reverse, not reverse)
    ]
    return _finish(
        *_run(doc, variants),
        f"SolidWorks did not create the {kind} ruled surface.",
        "Select edges of a face or sheet body; the vector kinds need plane: the direction plane's name.",
    )


def _direction_vector(doc, o: dict) -> tuple[float, float, float]:
    """The normal of the plane named by ``plane`` (the direction of a vector ruled surface)."""
    name = o.get("plane")
    if not name:
        raise _missing(
            "The tapered / perpendicular-to-vector ruled surface needs plane (its direction).",
            hint="plane: the name of a reference plane; its normal is the direction.",
        )
    feature = compat.find_feature(doc, str(name))
    specific = pm(feature, "GetSpecificFeature2", default=None) if feature is not None else None
    transform = pm(specific, "Transform", default=None) if specific is not None else None
    data = compat.as_floats(pm(transform, "ArrayData", default=None)) if transform is not None else []
    if len(data) < 9:
        raise _fail(f"Could not read the normal of plane '{name}'.")
    return (data[6], data[7], data[8])


def _radiate(doc, o: dict):
    edges = _edges_of(doc, _need(o, "edges", "radiate surface", "edges: [the edges to radiate from]."))
    plane = _need(o, "plane", "radiate surface", "plane: the direction reference (a plane name).")
    distance = _meters(o["converter"], _need(o, "distance", "radiate surface"), o["unit"], "distance")
    reverse = bool(o.get("reverse"))
    variants = []
    for edge_mark, plane_mark in ((0, 0), (1, 2), (2, 1)):

        def select(em=edge_mark, pmk=plane_mark):
            _pick_all(doc, edges, em, "edge")
            _pick_named(doc, plane, pmk, o["converter"])

        variants.append(
            (
                f"InsertRadiateSurface(marks {edge_mark}/{plane_mark})",
                select,
                lambda: pm(doc, "InsertRadiateSurface", distance, reverse, False, default=None),
            )
        )
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the radiate surface.",
        "Select the edges and the direction plane; the distance must be positive.",
    )


def _mid(doc, o: dict):
    faces = _faces_of(doc, _need(o, "faces", "mid surface", "faces: [pairs of opposed faces]."))
    if len(faces) % 2:
        raise _invalid("A mid surface needs pairs of faces (an even number).")
    body = pm(faces[0], "GetBody", default=None)
    manager = _manager(doc)

    def select():
        _pick_all(doc, faces, 0, "face")

    variants = [
        (
            "FeatureManager.InsertMidSurface",
            select,
            lambda: _call(manager, "InsertMidSurface", body, doc, 0.5, True),
        ),
        ("InsertMidSurfaceExt", select, lambda: pm(doc, "InsertMidSurfaceExt", 0.5, True, default=None)),
    ]
    return _finish(
        *_run(doc, variants, grows=_sheet_count),
        "SolidWorks did not create the mid surface.",
        "Pass pairs of opposed faces of one solid body (for example the two faces of a plate).",
    )


def _flatten(doc, o: dict):
    faces = _faces_of(doc, _need(o, "faces", "flatten surface", "faces: [the face to flatten]."))
    manager = _manager(doc)
    edges = _edges_of(doc, o.get("edges"))
    owner = edges[0] if edges else (compat.as_list(pm(faces[0], "GetEdges", default=None)) or [None])[0]
    vertex = pm(owner, "GetStartVertex", default=None) if owner is not None else None
    if vertex is None:
        raise _fail(
            "A flatten surface needs a fixed vertex and the face has none.",
            hint="edges: [an edge of the face]; its start vertex stays fixed.",
        )

    def select():
        _pick_all(doc, faces, 0, "face")
        _pick(doc, vertex, 0, "fixed vertex")

    variants = [
        ("InsertFlattenSurface2", select, lambda: _call(manager, "InsertFlattenSurface2", 1, False)),
        ("InsertFlattenSurface", select, lambda: _call(manager, "InsertFlattenSurface", 1)),
    ]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the flatten surface.",
        "Pass one developable face (a plane or cylinder-like surface of a sheet body); the start vertex of "
        "edges[0] (default: the face's first edge) is the fixed point.",
    )


def _freeform(doc, o: dict):
    faces = _faces_of(doc, _need(o, "faces", "freeform surface", "faces: [the face to edit]."))
    manager = _manager(doc)
    if not compat.has_member(manager, "InsertFreeform2"):
        raise _unsupported("This SolidWorks build has no Freeform API.")
    variants = [
        (
            "InsertFreeform2",
            lambda: _pick_all(doc, faces, 0, "face"),
            lambda: _call(manager, "InsertFreeform2", False, False, False, 0.0),
        )
    ]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the freeform feature.",
        "Freeform edits one face with 3-4 edges (or n-sided) of a surface or solid body.",
    )


def _parting(doc, o: dict):
    edges = _edges_of(doc, _need(o, "edges", "parting surface", "edges: [the parting line edges]."))
    distance = _meters(o["converter"], o.get("distance") or 0.0, o["unit"], "distance")
    manager = _manager(doc)
    if not compat.has_member(manager, "InsertMoldPartingSurface"):
        raise _unsupported("This SolidWorks build has no Parting Surface API.")

    def select():
        _pick_all(doc, edges, 1, "parting line edge")
        if o.get("plane"):
            _pick_named(doc, o["plane"], 2, o["converter"])

    variants = [
        (
            f"InsertMoldPartingSurface(radiate={kind})",
            select,
            lambda kind=kind: _call(
                manager, "InsertMoldPartingSurface", kind, False, False, distance, 0.0, 1, 0.0, False
            ),
        )
        for kind in (0, 1)
    ]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the parting surface.",
        "A parting surface needs a mold parting line (a Parting Line feature) and a direction.",
    )


def _from_mesh(doc, o: dict):
    raise _unsupported(
        "Surface from mesh has no SolidWorks API: IFeatureManager has no mesh-to-surface call.",
        hint="Use the Surface Wizard / Mesh Prep Wizard in the SolidWorks UI, or import the mesh as a "
        "graphics body and model over it.",
    )


_BUILDERS = {
    "extrude": _extrude,
    "revolve": _revolve,
    "sweep": _sweep,
    "loft": _loft,
    "boundary": _boundary,
    "fill": _fill,
    "planar": _planar,
    "offset": _offset,
    "ruled": _ruled,
    "radiate": _radiate,
    "mid": _mid,
    "flatten": _flatten,
    "freeform": _freeform,
    "parting": _parting,
    "from_mesh": _from_mesh,
}


def _exit_open_sketch(doc) -> None:
    manager = pm(doc, "SketchManager", default=None)
    if manager is not None and pm(manager, "ActiveSketch", default=None) is not None:
        compat.invoke_any(manager, [("InsertSketch", (True,))])


def create_surface(
    session,
    surface_type: str,
    *,
    sketch: str | None = None,
    profiles: list[str] | None = None,
    path: str | None = None,
    guides: list[str] | None = None,
    axis: str | None = None,
    angle: float | None = None,
    depth: float | None = None,
    end: str | None = None,
    both_directions: bool | None = None,
    reverse: bool | None = None,
    faces: list[int] | None = None,
    edges: list[int] | None = None,
    segments: list[dict] | None = None,
    bodies: list[int] | None = None,
    distance: float | None = None,
    plane: str | None = None,
    ruled_kind: str | None = None,
    curvature: str | None = None,
    merge: bool | None = None,
    file_path: str | None = None,
    unit: str | None = None,
    converter=None,
) -> dict:
    """Create one surface feature.

    Per ``surface_type`` (what the DSL validates as required is marked *):

    * ``extrude``: ``sketch``*, ``depth``*, ``end``, ``both_directions``, ``reverse``.
    * ``revolve``: ``sketch``*, ``axis`` (axis / line name; None = the sketch's centerline),
      ``angle`` (360 default).
    * ``sweep``: ``profiles``* (one sketch), ``path``* (sketch or curve), ``guides``.
    * ``loft``: ``profiles``* (2+ sketches), ``guides``.
    * ``boundary``: ``profiles``* (direction-1 sketches/curves), ``guides`` (direction 2).
    * ``fill``: ``edges``* and/or ``segments`` (a closed boundary), ``curvature``
      (contact|tangent|curvature), ``merge``.
    * ``planar``: ``sketch``* or ``edges``* (a closed planar boundary).
    * ``offset``: ``faces``*, ``distance`` (0 = copy), ``reverse``.
    * ``ruled``: ``edges``*, ``distance``*, ``ruled_kind``, ``angle``, ``reverse``.
    * ``radiate``: ``edges``*, ``plane``* (direction reference), ``distance``*, ``reverse``.
    * ``mid``: ``faces``* (pairs of opposed faces).
    * ``flatten``: ``faces``*, ``edges`` (fixed edge or vertex).
    * ``freeform`` / ``parting`` / ``from_mesh``: implemented only where an API exists
      (``faces``; ``plane``; ``file_path``), otherwise ``UNSUPPORTED_CAPABILITY``.

    Returns ``{feature, surface_type, api}`` plus ``bodies`` (sheet body count after).
    """
    surface_type = one_of(surface_type, "surface_type", set(SURFACE_TYPES))
    doc = session.require_doc("PART")
    converter = converter or units.UnitConverter(session.config.default_unit)
    opts = {
        "sketch": sketch,
        "profiles": profiles,
        "path": path,
        "guides": guides,
        "axis": axis,
        "angle": angle,
        "depth": depth,
        "end": end,
        "both_directions": both_directions,
        "reverse": reverse,
        "faces": faces,
        "edges": edges,
        "segments": segments,
        "bodies": bodies,
        "distance": distance,
        "plane": plane,
        "ruled_kind": ruled_kind,
        "curvature": curvature,
        "merge": merge,
        "file_path": file_path,
        "unit": unit,
        "converter": converter,
    }
    _exit_open_sketch(doc)
    selection.clear(doc)
    try:
        feature, api = _BUILDERS[surface_type](doc, opts)
    finally:
        selection.clear(doc)
    return {
        "feature": compat.feature_name(feature),
        "surface_type": surface_type,
        "api": api,
        "bodies": _sheet_count(doc),
    }


# ---------------------------------------------------------------------------
# Edits
# ---------------------------------------------------------------------------


def _tool_names(o: dict) -> list[str]:
    tool = o.get("tool")
    return [str(tool)] if tool else []


def _trim(doc, o: dict):
    kind = one_of(o.get("trim_kind") or "standard", "trim_kind", set(TRIM_KINDS))
    mutual = kind == "mutual"
    keep = _faces_of(doc, _need(o, "keep_faces", "trim", "keep_faces: [the faces/pieces to keep]."))
    tool_bodies = _bodies_of(doc, o.get("tool_bodies") if not mutual else o.get("bodies"))
    names = _tool_names(o)
    if not tool_bodies and not names:
        raise _missing(
            "A trim needs its tool.",
            hint="standard: tool (a plane, sketch or surface name) or tool_bodies; mutual: bodies (2+).",
        )
    manager = _manager(doc)

    def select(tool_mark, keep_mark):
        def run():
            for name in names:
                _pick_named(doc, name, tool_mark, o["converter"])
            _pick_all(doc, tool_bodies, tool_mark, "trim tool body")
            for face in keep:
                _pick_at_point(doc, face, keep_mark)

        return run

    def call(remove: bool, sew: bool):
        def run():
            if not _call(manager, "PreTrimSurface", mutual, False, False, remove):
                raise RuntimeError("PreTrimSurface refused the selection")
            _call(manager, "PostTrimSurface", sew)

        return run

    variants = [
        (
            f"PreTrimSurface/PostTrimSurface(marks {tm}/{km}, remove={remove})",
            select(tm, km),
            call(remove, False),
        )
        for tm, km in ((1, 2), (0, 0), (2, 1))
        for remove in (False,)
    ]
    return _finish(
        *_run(doc, variants),
        f"SolidWorks did not create the {kind} trim.",
        "The tool must cut through the surface; keep_faces are the pieces (faces) that stay.",
    )


def _untrim(doc, o: dict):
    face_idx, edge_idx = o.get("faces"), o.get("edges")
    if not face_idx and not edge_idx:
        raise _missing(
            "An untrim needs faces or edges.", hint="faces: [indices] (surface faces) or edges: [indices]."
        )
    entities = _faces_of(doc, face_idx) if face_idx else _edges_of(doc, edge_idx)
    distance = _meters(o["converter"], o.get("distance") or 0.0, o["unit"], "distance")
    manager = _manager(doc)
    face_type = _UNTRIM_ALL_EDGES
    edge_type = _UNTRIM_EXTEND_EDGES
    variants = [
        (
            f"InsertUntrimSurface(marks {mark})",
            lambda mark=mark: _pick_all(doc, entities, mark, "entity"),
            lambda: _call(manager, "InsertUntrimSurface", face_type, edge_type, distance, True),
        )
        for mark in (0, 1)
    ]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the untrim.",
        "Untrim needs faces or edges of a trimmed surface body (an inner or outer loop).",
    )


def _extend(doc, o: dict):
    if not o.get("edges") and not o.get("faces"):
        raise _missing(
            "An extend needs edges or faces.", hint="edges: [indices] or faces: [indices] of a surface."
        )
    entities = _edges_of(doc, o["edges"]) if o.get("edges") else _faces_of(doc, o["faces"])
    end = one_of(o.get("extend_end") or "distance", "extend_end", set(EXTEND_ENDS))
    kind = one_of(o.get("extend_kind") or "same_surface", "extend_kind", set(EXTEND_KINDS))
    distance = 0.0
    if end == "distance":
        distance = _meters(o["converter"], _need(o, "distance", "distance extend"), o["unit"], "distance")
    elif not o.get("tool"):
        raise _missing(
            f"An extend {end.replace('_', ' ')} needs tool.", hint="tool: the point or surface name."
        )

    def select():
        _pick_all(doc, entities, 0, "entity")
        for name in _tool_names(o):
            _pick_named(doc, name, 1, o["converter"])

    linear = kind == "linear"
    variants = [
        (
            "InsertExtendSurface",
            select,
            lambda: pm(doc, "InsertExtendSurface", linear, _EXTEND_END_VALUES[end], distance, default=None),
        )
    ]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the extend surface.",
        "Pick the edges of a surface body (not edges shared with another face); distance must be positive.",
    )


def _knit(doc, o: dict):
    bodies = _bodies_of(doc, o.get("bodies"))
    faces = _faces_of(doc, o.get("faces")) if o.get("faces") else []
    if len(bodies) + len(faces) < 2:
        raise _missing("A knit needs 2+ surface bodies.", hint="bodies: [indices of sheet bodies].")
    gap = _meters(o["converter"], o["gap"], o["unit"], "gap") if o.get("gap") else 0.0
    manager = _manager(doc)

    def select(mark):
        def run():
            _pick_all(doc, bodies, mark, "surface body")
            _pick_all(doc, faces, mark, "face")

        return run

    # Verified on 2023: the surfaces to knit must carry mark 1 (mark 0 selects them but knits nothing).
    variants = [
        (
            f"InsertSewRefSurface(mark {mark})",
            select(mark),
            lambda: _call(
                manager, "InsertSewRefSurface", bool(gap), bool(o.get("try_solid")), True, gap, gap
            ),
        )
        for mark in (1, 0)
    ]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the knit.",
        "The surface bodies must touch along their edges (or within gap).",
    )


def _delete_face(doc, o: dict):
    faces = _faces_of(doc, _need(o, "faces", "delete face", "faces: [the faces to delete]."))
    option = _DELETE_PATCH if o.get("fill") else _DELETE_PLAIN
    manager = _manager(doc)
    calls = [
        ("InsertDeleteFace2", lambda: pm(doc, "InsertDeleteFace2", option, default=None)),
        ("FeatureManager.EditDeleteFace", lambda: _call(manager, "EditDeleteFace", option)),
        ("Extension.InsertDeleteFace", lambda: pm(doc.Extension, "InsertDeleteFace", option, default=None)),
    ]
    variants = []
    for mark in (0, 1):

        def select(mark=mark):
            _pick_all(doc, faces, mark, "face")

        variants += [(f"{label}(mark {mark})", select, call) for label, call in calls]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the delete face.",
        "Pass face indices of the surface or solid body; fill=true patches the hole.",
    )


def _replace_face(doc, o: dict):
    targets = _faces_of(doc, _need(o, "faces", "replace face", "faces: [the faces to replace]."))
    sources = _faces_of(
        doc, _need(o, "replacement_faces", "replace face", "replacement_faces: [a sheet face].")
    )
    variants = []
    for target_mark, source_mark in ((1, 2), (2, 1), (0, 0)):

        def select(tm=target_mark, sm=source_mark):
            _pick_all(doc, targets, tm, "face to replace")
            _pick_all(doc, sources, sm, "replacement face")

        variants.append(
            (
                f"InsertFeatureReplaceFace(marks {target_mark}/{source_mark})",
                select,
                lambda: pm(doc, "InsertFeatureReplaceFace", default=None),
            )
        )
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the replace face.",
        "faces are on the solid to change, replacement_faces are faces of a surface body that crosses it.",
    )


def _delete_hole(doc, o: dict):
    edges = _edges_of(doc, _need(o, "edges", "delete hole", "edges: [one edge of each hole]."))
    manager = _manager(doc)
    variants = [
        (
            "InsertDeleteHoleForSurface",
            lambda: _pick_all(doc, edges, 0, "hole edge"),
            lambda: pm(manager, "InsertDeleteHoleForSurface", default=None),
        ),
        (
            "InsertDeleteHole",
            lambda: _pick_all(doc, edges, 0, "hole edge"),
            lambda: pm(doc, "InsertDeleteHole", default=None),
        ),
    ]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the delete hole.",
        "Pass one edge of each hole (an inner loop) of a surface body.",
    )


def _cut(doc, o: dict):
    tool_bodies = _bodies_of(doc, o.get("tool_bodies"))
    names = _tool_names(o)
    if not tool_bodies and not names:
        raise _missing(
            "A surface cut needs its tool.", hint="tool: a surface feature name, or tool_bodies: [indices]."
        )
    reverse = bool(o.get("reverse"))
    manager = _manager(doc)

    def select(mark):
        def run():
            for name in names:
                _pick_named(doc, name, mark, o["converter"])
            _pick_all(doc, tool_bodies, mark, "cutting surface")

        return run

    variants = [
        (
            f"InsertCutSurface(flip={flip}, mark {mark})",
            select(mark),
            lambda flip=flip: _call(
                manager, "InsertCutSurface", flip, 0, True, True, compat.nothing(), compat.byref_int(0)
            ),
        )
        for mark in (0, 1)
        for flip in (reverse, not reverse)
    ]
    return _finish(
        *_run(doc, variants),
        "SolidWorks did not create the surface cut.",
        "The cutting surface must pass completely through a solid body.",
    )


_EDITORS = {
    "trim": _trim,
    "untrim": _untrim,
    "extend": _extend,
    "knit": _knit,
    "delete_face": _delete_face,
    "replace_face": _replace_face,
    "delete_hole": _delete_hole,
    "cut": _cut,
}


def edit_surface(
    session,
    edit_type: str,
    *,
    bodies: list[int] | None = None,
    faces: list[int] | None = None,
    edges: list[int] | None = None,
    tool: str | None = None,
    tool_bodies: list[int] | None = None,
    keep_faces: list[int] | None = None,
    trim_kind: str | None = None,
    distance: float | None = None,
    extend_end: str | None = None,
    extend_kind: str | None = None,
    replacement_faces: list[int] | None = None,
    try_solid: bool | None = None,
    gap: float | None = None,
    fill: bool | None = None,
    reverse: bool | None = None,
    unit: str | None = None,
    converter=None,
) -> dict:
    """Edit surface bodies.

    * ``trim``: ``trim_kind`` (standard: ``tool`` = a plane/sketch/surface name or
      ``tool_bodies``; mutual: ``bodies``), ``keep_faces``* (faces to keep).
    * ``untrim``: ``faces``* (or ``edges``), ``distance`` (percentage-free; None = full).
    * ``extend``: ``edges``* or ``faces``*, ``extend_end``, ``distance``, ``extend_kind``.
    * ``knit``: ``bodies``* (2+ sheet bodies), ``try_solid``, ``gap``.
    * ``delete_face``: ``faces``*, ``fill`` (patch the hole).
    * ``replace_face``: ``faces``* (to replace), ``replacement_faces``* (sheet faces).
    * ``delete_hole``: ``edges``* (one edge of each hole in a sheet body).
    * ``cut``: ``tool``* or ``tool_bodies``* (the cutting surface), ``reverse``.

    Returns ``{feature, edit_type, api}`` plus ``bodies`` (body count after).
    """
    edit_type = one_of(edit_type, "edit_type", set(EDIT_TYPES))
    doc = session.require_doc("PART")
    converter = converter or units.UnitConverter(session.config.default_unit)
    opts = {
        "bodies": bodies,
        "faces": faces,
        "edges": edges,
        "tool": tool,
        "tool_bodies": tool_bodies,
        "keep_faces": keep_faces,
        "trim_kind": trim_kind,
        "distance": distance,
        "extend_end": extend_end,
        "extend_kind": extend_kind,
        "replacement_faces": replacement_faces,
        "try_solid": try_solid,
        "gap": gap,
        "fill": fill,
        "reverse": reverse,
        "unit": unit,
        "converter": converter,
    }
    _exit_open_sketch(doc)
    selection.clear(doc)
    try:
        feature, api = _EDITORS[edit_type](doc, opts)
    finally:
        selection.clear(doc)
    return {
        "feature": compat.feature_name(feature),
        "edit_type": edit_type,
        "api": api,
        "bodies": len(selection.all_bodies(doc)),
    }


# ---------------------------------------------------------------------------
# Thicken
# ---------------------------------------------------------------------------


def thicken(
    session,
    *,
    bodies: list[int] | None = None,
    faces: list[int] | None = None,
    thickness: float,
    side: str = "side1",
    cut: bool = False,
    fill_volume: bool | None = None,
    merge: bool | None = None,
    unit: str | None = None,
    converter=None,
) -> dict:
    """Thicken a sheet body (``bodies`` or ``faces`` of it) into a solid, or cut with it
    (``cut=True``: thickened cut). ``fill_volume`` makes a solid from a closed knit body.

    Returns ``{feature, cut, api}`` plus ``bodies`` (solid body count after).
    """
    side = one_of(side or "side1", "side", set(THICKEN_SIDES))
    doc = session.require_doc("PART")
    converter = converter or units.UnitConverter(session.config.default_unit)
    if not bodies and not faces:
        raise _missing(
            "Thicken needs bodies or faces.", hint="bodies: [surface body indices] or faces: [indices]."
        )
    entities = _bodies_of(doc, bodies) if bodies else _faces_of(doc, faces)
    meters = _meters(converter, thickness, unit, "thickness")
    if meters <= 0 and not fill_volume:
        raise _invalid("thickness must be positive (or set fill_volume for a closed body).")
    direction = _THICKEN_SIDE_VALUES[side]
    fill = bool(fill_volume)
    merge_result = True if merge is None else bool(merge)
    manager = _manager(doc)
    _exit_open_sketch(doc)
    if cut:
        name = "FeatureCutThicken"
        args = (meters, direction, 0, fill, True, True)
    else:
        name = "FeatureBossThicken"
        args = (meters, direction, 0, fill, merge_result, True, True)
    variants = []
    for mark in (0, 1):

        def select(mark=mark):
            _pick_all(doc, entities, mark, "surface")

        variants.append((f"{name}(mark {mark})", select, lambda: _call(manager, name, *args)))
        variants.append(
            (
                f"{name}2(mark {mark})",
                select,
                lambda: _call(doc, f"{name}2", meters, direction, 0, fill),
            )
        )
    selection.clear(doc)
    try:
        feature, api = _finish(
            *_run(doc, variants),
            f"SolidWorks did not create the thickened {'cut' if cut else 'body'}.",
            "Thicken a surface body (not a solid); a cut needs a solid it overlaps; fill_volume needs "
            "a closed (watertight) surface body.",
        )
    finally:
        selection.clear(doc)
    return {
        "feature": compat.feature_name(feature),
        "cut": bool(cut),
        "api": api,
        "bodies": len(selection.solid_bodies(doc)),
    }


__all__ = [
    "CURVATURE_KINDS",
    "EDIT_TYPES",
    "END_CONDITIONS",
    "EXTEND_ENDS",
    "EXTEND_KINDS",
    "RULED_KINDS",
    "SURFACE_TYPES",
    "THICKEN_SIDES",
    "TRIM_KINDS",
    "create_surface",
    "edit_surface",
    "thicken",
]
