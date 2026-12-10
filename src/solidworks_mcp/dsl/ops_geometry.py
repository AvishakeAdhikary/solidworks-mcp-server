"""Reference geometry and 3D sketch ops.

``plane``, ``axis`` and ``point`` keep their original fields and calls (an offset
plane, an axis between two planes or edges, a point at a vertex); a ``type`` or
``references`` field routes them to :mod:`solidworks_mcp.ops.refgeom`, which
builds every other kind. New fields default to ``None`` and are skipped by the
normalizer, so existing plans keep their ``plan_id``.

A *reference* is one of:

* a name or plan id: ``Front Plane``, ``my_axis``, ``path_sketch``;
* ``{face: <selector>}``, ``{edge: <selector>}``, ``{any_face: ...}``,
  ``{any_edge: ...}``: one entity, picked by a selector;
* ``{segment: {of: <sketch>, index: 0}}``: a sketch segment;
* ``{vertex: [x, y, z]}``: the vertex at those coordinates.

``curve`` (one op, a ``type`` of xyz_points, reference_points, helix, spiral, split_line,
projected or composite) calls :func:`..ops.curves.create_curve`. Its sketches are plan ids
checked to be sketches; its faces, bodies and edges are selectors; a composite curve's
``segments`` is a list of segment selectors, each resolved to
``{"sketch": <tree name>, "segments": [i, ...]}``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import StrictBool, StrictStr, model_validator

from ..ops.curves import CURVE_TYPES, HELIX_DEFINED_BY, PROJECT_KINDS, SPLIT_KINDS
from ..ops.sketch3d import ENTITY_FIELDS as SKETCH3D_FIELDS
from .errors import DslError, join_path
from .ir import FeatureNode
from .nested import WithSelectors, selector
from .ops_weldments import _positive
from .registry import _ANY, _PART, CompileState, OpSpec, _lengths, _require_bool
from .schema import Expr, FeatureBase, SelectorSpec
from .steps import OpCall, RefName, SelectorArg

_MODEL = _ANY
Ref = StrictStr | dict[str, Any]

#: Reference keys that hold a selector, and the selector kind each resolves in.
REF_SELECTORS = {
    "face": "faces",
    "any_face": "any_faces",
    "edge": "edges",
    "any_edge": "any_edges",
    "segment": "segments",
}
PLANE_TYPES = (
    "offset",
    "angle",
    "parallel",
    "perpendicular",
    "normal_to_curve",
    "midplane",
    "three_point",
    "tangent",
    "coincident",
    "live_section",
)
CONSTRAINT_WORDS = Literal[
    "parallel", "perpendicular", "coincident", "distance", "angle", "tangent", "project", "midplane"
]

# ---------------------------------------------------------------------------
# references
# ---------------------------------------------------------------------------


def _one_reference(raw, convert, path: str, key: str) -> tuple[dict, dict]:
    """Normalize one reference; returns (value, selectors)."""
    if isinstance(raw, str) and raw:
        return {"name": raw}, {}
    if isinstance(raw, dict) and len(raw) == 1:
        ((field, value),) = raw.items()
        if field == "name" and isinstance(value, str) and value:
            return {"name": value}, {}
        if field in REF_SELECTORS:
            sel = selector(REF_SELECTORS[field], value, convert, join_path(path, field))
            return {"selector": key, "kind": field, "of": sel.of}, {key: sel}
        if field == "vertex" and isinstance(value, list) and len(value) == 3:
            return {
                "vertex": [convert(v, "length", join_path(path, "vertex", i)) for i, v in enumerate(value)]
            }, {}
    raise DslError(
        "DSL_SCHEMA_INVALID",
        "A reference is a name or plan id, or one of {face|edge|any_face|any_edge|segment: <selector>} "
        "or {vertex: [x, y, z]}.",
        path=path,
    )


def _normalize_references(field: str):
    def normalize(raw, convert, path):
        if not isinstance(raw, list) or not 1 <= len(raw) <= 3:
            raise DslError("DSL_SCHEMA_INVALID", "references takes one to three references.", path=path)
        values, selectors = [], {}
        for index, item in enumerate(raw):
            value, found = _one_reference(item, convert, join_path(path, index), f"{field}.{index}")
            values.append(value)
            selectors.update(found)
        return WithSelectors(values, selectors)

    return normalize


def _normalize_single(field: str):
    def normalize(raw, convert, path):
        value, found = _one_reference(raw, convert, path, field)
        return WithSelectors(value, found)

    return normalize


def _compile_ref(value: dict):
    """A normalized reference -> the runtime form :mod:`..ops.refgeom` reads."""
    if "name" in value:
        return RefName(value["name"])
    if "selector" in value:
        out = {value["kind"]: SelectorArg(value["selector"])}
        if value["kind"] == "segment":
            out["sketch"] = RefName(value["of"])
        return out
    return {"vertex": list(value["vertex"])}


def _ref_names(*values) -> list[str]:
    out: list[str] = []
    for value in values:
        if isinstance(value, str):
            out.append(value)
        elif isinstance(value, dict) and isinstance(value.get("name"), str):
            out.append(value["name"])
        elif isinstance(value, list):
            out.extend(_ref_names(*value))
    return out


def _angles(raw, convert, path):
    if not isinstance(raw, list) or len(raw) != 3:
        raise DslError("DSL_SCHEMA_INVALID", "rotation is [about_x, about_y, about_z] in degrees.", path=path)
    return [convert(v, "angle", join_path(path, i)) for i, v in enumerate(raw)]


def _xyz(raw, convert, path):
    if not isinstance(raw, list) or len(raw) != 3:
        raise DslError("DSL_SCHEMA_INVALID", "Expected [x, y, z].", path=path)
    return [convert(v, "length", join_path(path, i)) for i, v in enumerate(raw)]


# ---------------------------------------------------------------------------
# plane / axis / point (moved from ops_extra; original fields unchanged)
# ---------------------------------------------------------------------------


class PlaneOp(FeatureBase):
    op: Literal["plane"]
    #: Plane to offset from: ``front``/``top``/``right``, a plan id, or a name.
    base: StrictStr = "front"
    #: Signed offset distance (also the distance of a ``distance`` constraint).
    offset: Expr = 0
    hide: StrictBool = True
    #: ``offset`` (default), ``angle``, ``parallel``, ``perpendicular``,
    #: ``normal_to_curve``, ``midplane``, ``three_point``, ``tangent``,
    #: ``coincident`` or ``live_section``.
    type: Literal[PLANE_TYPES] | None = None  # type: ignore[valid-type]
    #: One to three references (see the module docstring), in constraint order.
    references: list[Ref] | None = None
    #: Override the type's constraint per reference.
    constraints: list[CONSTRAINT_WORDS] | None = None
    #: ``angle`` planes: the angle to the first reference (degrees).
    angle: Expr | None = None
    #: Flip the first constraint to the other side.
    flip: StrictBool | None = None

    @model_validator(mode="after")
    def _needs(self):
        if self.type not in (None, "offset") and not self.references:
            raise ValueError(f"a {self.type} plane needs references")
        if self.type == "angle" and self.angle is None:
            raise ValueError("an angle plane needs angle")
        return self


class AxisOp(FeatureBase):
    op: Literal["axis"]
    #: Two planes or edges (plan ids or names) whose intersection is the axis.
    between: list[StrictStr] | None = None
    types: list[Literal["PLANE", "EDGE", "plane", "edge"]] = ["PLANE", "PLANE"]
    hide: StrictBool = True
    #: ``two_planes``, ``edge``, ``cylinder``, ``two_points`` or ``point_face``
    #: (documentation of the references; ``InsertAxis2`` reads the selection).
    type: Literal["two_planes", "edge", "cylinder", "two_points", "point_face"] | None = None
    references: list[Ref] | None = None

    @model_validator(mode="after")
    def _needs(self):
        if (self.between is None) == (self.references is None):
            raise ValueError("give exactly one of between (two planes or edges) or references")
        if self.between is not None and len(self.between) != 2:
            raise ValueError("between names exactly two planes or edges")
        return self


class PointOp(FeatureBase):
    op: Literal["point"]
    #: ``[x, y, z]`` of an existing vertex (or of the point, for ``coordinates``).
    at: list[Expr] | None = None
    hide: StrictBool = True
    #: ``vertex`` (default), ``arc_center``, ``face_center``, ``on_edge``,
    #: ``projection``, ``intersection`` or ``coordinates`` (anywhere in space).
    type: (
        Literal["vertex", "arc_center", "face_center", "on_edge", "projection", "intersection", "coordinates"]
        | None
    ) = None
    references: list[Ref] | None = None
    #: ``on_edge``: distance from the edge start, or ``percent`` of its length.
    distance: Expr | None = None
    percent: Expr | None = None
    #: ``on_edge``: this many evenly spaced points.
    count: Expr | None = None

    @model_validator(mode="after")
    def _needs(self):
        if self.type is None and self.references:
            raise ValueError("references need a type, e.g. type: arc_center")
        if self.type in (None, "vertex", "coordinates") and self.at is None:
            raise ValueError("give at: [x, y, z]")
        if self.type not in (None, "vertex", "coordinates") and not self.references:
            raise ValueError(f"a {self.type} point needs references")
        return self


def _legacy_reference(node: FeatureNode) -> list[OpCall]:
    a = node.args
    kwargs: dict = {"geometry_type": node.op, "hide": a["hide"], "unit": "m"}
    if node.op == "plane":
        kwargs.update(base_plane=RefName(a["base"]), offset=a["offset"])
    elif node.op == "axis":
        first, second = a["between"]
        types = [t.upper() for t in a["types"]]
        kwargs.update(
            entity1=RefName(first), entity1_type=types[0], entity2=RefName(second), entity2_type=types[1]
        )
    else:
        kwargs.update(point=list(a["at"]))
    return [OpCall("features.add_reference_geometry", kwargs)]


def _compile_reference(node: FeatureNode, state: CompileState):
    a = node.args
    if a.get("type") in (None, "vertex") and a.get("references") is None:
        return _legacy_reference(node), 0
    references = [_compile_ref(r) for r in a.get("references") or ()]
    kwargs: dict = {"kind": node.op, "references": references, "hide": a["hide"], "unit": "m"}
    if node.op == "plane":
        kwargs.update(
            reference_type=a.get("type") or "offset",
            constraints=list(a["constraints"]) if a.get("constraints") else None,
            distance=a["offset"],
            angle=a.get("angle"),
            flip=bool(a.get("flip")),
        )
    elif node.op == "axis":
        kwargs["reference_type"] = a.get("type") or "two_planes"
    else:
        kwargs.update(
            reference_type=a["type"],
            point=list(a["at"]) if a.get("at") is not None else None,
            distance=a.get("distance"),
            percent=a.get("percent"),
            count=a.get("count"),
        )
    return [OpCall("refgeom.create", kwargs)], 0


# ---------------------------------------------------------------------------
# coordinate system
# ---------------------------------------------------------------------------


class CoordinateSystemOp(FeatureBase):
    op: Literal["coordinate_system"]
    #: References: the origin (a vertex or point) and the axis directions (edges,
    #: axes or planar faces). Omit all for one at the model origin.
    origin: Ref | None = None
    x_axis: Ref | None = None
    y_axis: Ref | None = None
    z_axis: Ref | None = None
    #: Reverse X, Y, Z.
    flip: list[StrictBool] | None = None
    #: Or numerically (SolidWorks 2021+): position and rotation about X, Y, Z.
    at: list[Expr] | None = None
    rotation: list[Expr] | None = None

    @model_validator(mode="after")
    def _one_way(self):
        refs = any(v is not None for v in (self.origin, self.x_axis, self.y_axis, self.z_axis))
        if refs and (self.at is not None or self.rotation is not None):
            raise ValueError("give references (origin/x_axis/...) or at/rotation, not both")
        if self.rotation is not None and self.at is None:
            raise ValueError("rotation needs at")
        if self.flip is not None and len(self.flip) != 3:
            raise ValueError("flip is [x, y, z] booleans")
        return self


_CSYS_ROLES = {"origin": "origin", "x_axis": "x", "y_axis": "y", "z_axis": "z"}


def _compile_coordinate_system(node: FeatureNode, state: CompileState):
    a = node.args
    references = []
    for field, role in _CSYS_ROLES.items():
        if a.get(field) is not None:
            ref = _compile_ref(a[field])
            references.append({**ref, "role": role} if isinstance(ref, dict) else {"name": ref, "role": role})
    kwargs = {
        "kind": "coordinate_system",
        "references": references,
        "axis_flip": list(a["flip"]) if a.get("flip") else None,
        "point": list(a["at"]) if a.get("at") is not None else None,
        "rotation": list(a["rotation"]) if a.get("rotation") is not None else None,
        "hide": False,
        "unit": "m",
    }
    return [OpCall("refgeom.create", kwargs)], 0


# ---------------------------------------------------------------------------
# 3D sketch
# ---------------------------------------------------------------------------


class Sketch3dOp(FeatureBase):
    op: Literal["sketch3d"]
    #: ``[{type: line|centerline|point|arc|spline|polyline|fillet, ...}]`` in model
    #: coordinates; see the 3D entity table in the selectors guide.
    entities: list[Any]


def _entity_value(value, kind: str, convert, path: str):
    if kind == "xyz":
        return _xyz(value, convert, path)
    if kind == "xyz[]":
        if not isinstance(value, list) or len(value) < 2:
            raise DslError("DSL_SCHEMA_INVALID", "Expected at least two [x, y, z] points.", path=path)
        return [_xyz(p, convert, join_path(path, i)) for i, p in enumerate(value)]
    if kind == "bool":
        return _require_bool(value, path)
    return convert(value, kind, path)


def _normalize_entities3d(raw, convert, path):
    if not isinstance(raw, list) or not raw:
        raise DslError("DSL_SCHEMA_INVALID", "entities lists at least one 3D entity.", path=path)
    out = []
    for index, record in enumerate(raw):
        where = join_path(path, index)
        if not isinstance(record, dict) or record.get("type") not in SKETCH3D_FIELDS:
            raise DslError(
                "DSL_SCHEMA_INVALID",
                f"Unknown 3D entity type {record.get('type') if isinstance(record, dict) else record!r}.",
                hint=f"Use one of: {', '.join(sorted(SKETCH3D_FIELDS))}.",
                path=where,
            )
        spec = SKETCH3D_FIELDS[record["type"]]
        allowed = {name.rstrip("?") for name in spec} | {"type", "construction"}
        unknown = sorted(set(record) - allowed)
        if unknown:
            raise DslError("DSL_SCHEMA_INVALID", f"Unknown field(s) {', '.join(unknown)}.", path=where)
        entity: dict = {"type": record["type"]}
        for name, kind in spec.items():
            key = name.rstrip("?")
            if key not in record:
                if name.endswith("?"):
                    continue
                raise DslError("DSL_SCHEMA_INVALID", f"A {record['type']} needs '{key}'.", path=where)
            entity[key] = _entity_value(record[key], kind, convert, join_path(where, key))
        if "construction" in record:
            entity["construction"] = _require_bool(record["construction"], join_path(where, "construction"))
        out.append(entity)
    return out


def _compile_sketch3d(node: FeatureNode, state: CompileState):
    # create_sketch3d closes any open 2D sketch and its own 3D sketch.
    state.open_sketch = None
    return [OpCall("sketch3d.create_sketch3d", {"entities": list(node.args["entities"]), "unit": "m"})], 0


# ---------------------------------------------------------------------------
# curves
# ---------------------------------------------------------------------------

CurveType = Literal[CURVE_TYPES]  # type: ignore[valid-type]
HelixDefinedBy = Literal[HELIX_DEFINED_BY]  # type: ignore[valid-type]
CurveKind = Literal[SPLIT_KINDS + PROJECT_KINDS]  # type: ignore[valid-type]

#: The fields each curve type takes; anything else is rejected at plan time.
CURVE_FIELDS: dict[str, frozenset[str]] = {
    "xyz_points": frozenset({"points", "closed"}),
    "reference_points": frozenset({"through", "closed"}),
    "helix": frozenset(
        {
            "sketch",
            "defined_by",
            "pitch",
            "height",
            "revolutions",
            "start_angle",
            "clockwise",
            "reverse",
            "taper_angle",
            "taper_outward",
        }
    ),
    "spiral": frozenset({"sketch", "pitch", "revolutions", "start_angle", "clockwise", "reverse"}),
    "split_line": frozenset(
        {"kind", "sketch", "direction", "faces", "bodies", "single_direction", "reverse"}
    ),
    "projected": frozenset({"kind", "sketch", "second_sketch", "faces", "reverse"}),
    "composite": frozenset({"segments", "edges"}),
}
_CURVE_VALUE_FIELDS = tuple(sorted(set().union(*CURVE_FIELDS.values())))

#: ``split_line`` / ``projected`` kinds: the fields each takes, and those it needs.
KIND_FIELDS: dict[str, frozenset[str]] = {
    "projection": frozenset({"sketch", "faces", "single_direction", "reverse"}),
    "silhouette": frozenset({"faces", "direction"}),
    "intersection": frozenset({"faces", "bodies"}),
    "sketch_on_faces": frozenset({"sketch", "faces", "reverse"}),
    "sketch_on_sketch": frozenset({"sketch", "second_sketch"}),
}
KIND_REQUIRED: dict[str, tuple[str, ...]] = {
    "projection": ("sketch", "faces"),
    "silhouette": ("faces", "direction"),
    "intersection": (),
    "sketch_on_faces": ("sketch", "faces"),
    "sketch_on_sketch": ("sketch", "second_sketch"),
}
#: The two measures a helix is defined by, per ``defined_by`` word.
HELIX_COMBOS = {
    "pitch_revolution": ("pitch", "revolutions"),
    "height_revolution": ("height", "revolutions"),
    "height_pitch": ("height", "pitch"),
}


class CurveOp(FeatureBase):
    op: Literal["curve"]
    type: CurveType
    #: ``xyz_points``: ``[[x, y, z], ...]`` (at least two) in model coordinates.
    points: list[list[Expr]] | None = None
    #: ``reference_points``: ids (``point`` ops) or tree names of the reference points, in order.
    through: list[StrictStr] | None = None
    #: ``xyz_points`` / ``reference_points``: close the curve back to its first point.
    closed: StrictBool | None = None
    #: ``helix`` / ``spiral`` base circle, ``split_line`` projection and ``projected`` curve:
    #: the id of a ``sketch`` op.
    sketch: StrictStr | None = None
    #: ``helix``: ``pitch_revolution``, ``height_revolution`` or ``height_pitch``. Optional when
    #: exactly two of pitch, height and revolutions are given.
    defined_by: HelixDefinedBy | None = None
    pitch: Expr | None = None
    height: Expr | None = None
    revolutions: Expr | None = None
    #: Start angle of the helix or spiral, degrees.
    start_angle: Expr | None = None
    clockwise: StrictBool | None = None
    reverse: StrictBool | None = None
    #: ``helix``: taper angle in degrees; ``taper_outward`` makes it grow outward.
    taper_angle: Expr | None = None
    taper_outward: StrictBool | None = None
    #: ``split_line`` (projection, silhouette, intersection) or ``projected`` (sketch_on_faces,
    #: sketch_on_sketch).
    kind: CurveKind | None = None
    #: ``split_line`` silhouette: the plane id or name the silhouette is seen from.
    direction: StrictStr | None = None
    #: Faces to split or project onto (``count: all`` for several).
    faces: SelectorSpec | None = None
    #: ``split_line`` intersection: the splitting or split bodies.
    bodies: SelectorSpec | None = None
    #: ``projected`` sketch_on_sketch: the second sketch.
    second_sketch: StrictStr | None = None
    #: ``split_line`` projection: project in one direction only.
    single_direction: StrictBool | None = None
    #: ``composite``: a list of sketch-segment selectors, each with ``of: <sketch id>``.
    segments: list[dict[str, Any]] | None = None
    #: ``composite``: connected edges, in order.
    edges: SelectorSpec | None = None

    @model_validator(mode="after")
    def _needs(self):
        given = {n for n in _CURVE_VALUE_FIELDS if getattr(self, n) is not None}
        takes = CURVE_FIELDS[self.type]
        stray = sorted(given - takes)
        if stray:
            raise ValueError(
                f"{', '.join(stray)} {'does' if len(stray) == 1 else 'do'} not apply to a {self.type} curve; "
                f"it takes {', '.join(sorted(takes))}"
            )
        _CURVE_CHECKS[self.type](self, given)
        return self


def _need(given: set[str], curve: str, *names: str) -> None:
    missing = [n for n in names if n not in given]
    if missing:
        raise ValueError(f"a {curve} curve needs {', '.join(missing)}")


def _check_points(model, given: set[str]) -> None:
    field = "points" if model.type == "xyz_points" else "through"
    _need(given, model.type, field)
    items = getattr(model, field)
    if len(items) < 2:
        raise ValueError(f"{field} lists at least two {'[x, y, z] points' if field == 'points' else 'names'}")
    if model.closed and len(items) < 3:
        raise ValueError(f"a closed curve needs at least three {field}")
    if field == "through" and not all(items):
        raise ValueError("through lists point ids or names, not empty strings")


def helix_defined_by(values) -> str:
    """The ``defined_by`` word of a helix: given, or inferred from the two measures present."""
    present = {n for n in ("pitch", "height", "revolutions") if values.get(n) is not None}
    named = values.get("defined_by")
    if named is None:
        for word, combo in HELIX_COMBOS.items():
            if present == set(combo):
                return word
        if len(present) == 3:
            raise ValueError(
                "pitch, height and revolutions over-define a helix; set defined_by and drop the unused one"
            )
        raise ValueError(
            "a helix is defined by two of pitch, height and revolutions "
            "(pitch_revolution, height_revolution or height_pitch)"
        )
    combo = HELIX_COMBOS[named]
    missing = [n for n in combo if n not in present]
    if missing:
        raise ValueError(f"defined_by: {named} needs {' + '.join(combo)} (missing {', '.join(missing)})")
    extra = sorted(present - set(combo))
    if extra:
        raise ValueError(f"defined_by: {named} does not take {', '.join(extra)}")
    return named


def _check_helix(model, given: set[str]) -> None:
    _need(given, model.type, "sketch")
    helix_defined_by({n: getattr(model, n) for n in ("defined_by", "pitch", "height", "revolutions")})
    if model.taper_outward is not None and model.taper_angle is None:
        raise ValueError("taper_outward needs taper_angle")


def _check_spiral(model, given: set[str]) -> None:
    _need(given, model.type, "sketch", "pitch", "revolutions")


def _check_kinded(model, given: set[str]) -> None:
    kinds = SPLIT_KINDS if model.type == "split_line" else PROJECT_KINDS
    if model.kind is None:
        raise ValueError(f"a {model.type} curve needs kind: {' | '.join(kinds)}")
    if model.kind not in kinds:
        raise ValueError(f"kind {model.kind!r} is not a {model.type} kind; use {' | '.join(kinds)}")
    stray = sorted(given - KIND_FIELDS[model.kind] - {"kind"})
    if stray:
        raise ValueError(
            f"{', '.join(stray)} {'does' if len(stray) == 1 else 'do'} not apply to {model.type} "
            f"kind {model.kind}; it takes {', '.join(sorted(KIND_FIELDS[model.kind]))}"
        )
    _need(given, f"{model.type} ({model.kind})", *KIND_REQUIRED[model.kind])
    if model.kind == "intersection" and not given & {"faces", "bodies"}:
        raise ValueError("an intersection split line needs faces and/or bodies")


def _check_composite(model, given: set[str]) -> None:
    if not given & {"segments", "edges"}:
        raise ValueError("a composite curve needs segments (sketch segment selectors) and/or edges")
    if model.segments is not None and not model.segments:
        raise ValueError("segments lists at least one selector, e.g. [{of: Path_Sketch}]")


_CURVE_CHECKS = {
    "xyz_points": _check_points,
    "reference_points": _check_points,
    "helix": _check_helix,
    "spiral": _check_spiral,
    "split_line": _check_kinded,
    "projected": _check_kinded,
    "composite": _check_composite,
}


def _normalize_points(raw, convert, path):
    if not isinstance(raw, list) or len(raw) < 2:
        raise DslError(
            "DSL_SCHEMA_INVALID",
            "points lists at least two [x, y, z] points.",
            hint="points: [[0, 0, 0], [10, 5, 20], [30, 0, 40]]",
            path=path,
        )
    return [_xyz(p, convert, join_path(path, i)) for i, p in enumerate(raw)]


def _normalize_curve_segments(raw, convert, path):
    """``segments``: one selector per item, each naming its sketch (``of``)."""
    values: list[dict] = []
    found: dict = {}
    for index, item in enumerate(raw):
        where = join_path(path, index)
        spec = item
        if isinstance(spec, dict) and "count" not in spec:
            spec = {**spec, "count": "all"}  # an item is a set of segments
        sel = selector("segments", spec, convert, where)
        if not sel.of:
            raise DslError(
                "DSL_SELECTOR_INVALID",
                "A composite curve's segments selector needs of: <sketch id>.",
                hint="segments: [{of: Path_Sketch}] takes every segment of that sketch.",
                path=where,
            )
        key = f"segments.{index}"
        found[key] = sel
        values.append({"selector": key, "of": sel.of})
    return WithSelectors(values, found)


def _curve_refs(a) -> dict[str, str]:
    """Sketch ids the curve reads: the planner checks each is a sketch."""
    return {a[name]: "sketch" for name in ("sketch", "second_sketch") if a.get(name)}


def _curve_soft_refs(a) -> list[str]:
    return [*(a.get("through") or ()), *([a["direction"]] if a.get("direction") else [])]


def _compile_curve(node: FeatureNode, state: CompileState):
    a = node.args
    sel = node.selectors
    kind = a.get("kind")
    helix = a["type"] == "helix"
    kwargs = {
        "curve_type": a["type"],
        "points": [list(p) for p in a["points"]] if a.get("points") else None,
        "closed": a.get("closed"),
        "reference_points": [RefName(n) for n in a["through"]] if a.get("through") else None,
        # A silhouette split line takes its direction plane in the ``sketch`` slot.
        "sketch": RefName(a["sketch"]) if a.get("sketch") else None,
        "defined_by": helix_defined_by(a) if helix else None,
        "pitch": a.get("pitch"),
        "height": a.get("height"),
        "revolutions": a.get("revolutions"),
        "start_angle": a.get("start_angle"),
        "clockwise": a.get("clockwise"),
        "reverse": a.get("reverse"),
        "taper_angle": a.get("taper_angle"),
        "taper_outward": a.get("taper_outward"),
        "split_kind": kind if a["type"] == "split_line" else None,
        "faces": SelectorArg("faces", many=True) if "faces" in sel else None,
        "second_sketch": RefName(a["second_sketch"]) if a.get("second_sketch") else None,
        "project_kind": kind if a["type"] == "projected" else None,
        "bodies": SelectorArg("bodies", many=True) if "bodies" in sel else None,
        "segments": [
            {"sketch": RefName(g["of"]), "segments": SelectorArg(g["selector"], many=True)}
            for g in a.get("segments") or ()
        ]
        or None,
        "edges": SelectorArg("edges", many=True) if "edges" in sel else None,
        "single_direction": a.get("single_direction"),
        "unit": "m",
    }
    if a.get("direction"):
        kwargs["sketch"] = RefName(a["direction"])
    return [OpCall("curves.create_curve", kwargs)], 0


_CURVE_VARIANTS = {
    "xyz_points": "points ([[x, y, z], ...], at least 2); closed",
    "reference_points": "through (ids of point ops, or names; at least 2); closed. Built as a curve "
    "through the points' coordinates, not linked to the points",
    "helix": "sketch (a circle); defined_by (pitch_revolution | height_revolution | height_pitch, "
    "inferred from the two of pitch, height, revolutions given); start_angle, clockwise, reverse, "
    "taper_angle, taper_outward",
    "spiral": "sketch (a circle); pitch, revolutions (both required); start_angle, clockwise, reverse",
    "split_line": "kind: projection (sketch, faces; single_direction, reverse) | silhouette (faces, "
    "direction plane) | intersection (faces and/or bodies; best-effort: SolidWorks 2023 created none in "
    "testing)",
    "projected": "kind: sketch_on_faces (sketch, faces; reverse) | sketch_on_sketch (sketch, second_sketch)",
    "composite": "segments ([{of: <sketch id>, ...}], sketch segments) and/or edges (connected, in order)",
}


# ---------------------------------------------------------------------------
# specs
# ---------------------------------------------------------------------------

_PLANE_VARIANTS = {
    "offset": "references: [plane or face], offset (default: base + offset)",
    "angle": "references: [plane or face, edge or axis], angle",
    "parallel": "references: [plane or face, point or vertex]",
    "perpendicular": "references: [edge, axis or curve, point]",
    "normal_to_curve": "references: [edge or curve, point on it]",
    "midplane": "references: [face or plane, face or plane]",
    "three_point": "references: [three vertices or points]",
    "tangent": "references: [cylindrical face, plane]",
    "coincident": "references: [plane or face]",
    "live_section": "references: [plane or planar face]",
}
_AXIS_VARIANTS = {
    "two_planes": "between: [plane, plane] (or references)",
    "edge": "references: [straight edge]",
    "cylinder": "references: [cylindrical or conical face]",
    "two_points": "references: [vertex or point, vertex or point]",
    "point_face": "references: [vertex or point, planar face]",
}
_POINT_VARIANTS = {
    "vertex": "at: [x, y, z] of an existing vertex (default)",
    "arc_center": "references: [circular edge]",
    "face_center": "references: [face]",
    "on_edge": "references: [edge]; distance, percent (0-100), or count (evenly spaced)",
    "projection": "references: [vertex or point, face]",
    "intersection": "references: [edge or axis, edge, axis or plane]",
    "coordinates": "at: [x, y, z] anywhere (adds a one-point 3D sketch)",
}


def specs() -> dict:
    reference = {
        "plane": (
            PlaneOp,
            "Reference plane: offset (default), angle, parallel, perpendicular, midplane, "
            "three-point, tangent, live section.",
            {"offset": "length", "angle": "angle"},
            _PLANE_VARIANTS,
        ),
        "axis": (
            AxisOp,
            "Reference axis: two planes/edges (between), or an edge, cylinder, two points, "
            "point and face (references).",
            {},
            _AXIS_VARIANTS,
        ),
        "point": (
            PointOp,
            "Reference point: vertex (at), arc or face centre, along an edge, projection, "
            "intersection, or coordinates.",
            {"distance": "length", "percent": "scalar", "count": "count"},
            _POINT_VARIANTS,
        ),
    }
    out = {}
    for name, (model, summary, fields, variants) in reference.items():
        normalize = {"references": _normalize_references("references")}
        if name == "point":
            normalize["at"] = _lengths(3)
        out[name] = OpSpec(
            name=name,
            model=model,
            produces="feature",
            compile=_compile_reference,
            result_key="feature",
            summary=summary,
            doc_types=_MODEL,
            fields=fields,
            normalize=normalize,
            soft_refs=lambda a: _ref_names(a.get("base"), a.get("between"), a.get("references")),
            variants=variants,
        )
    out["coordinate_system"] = OpSpec(
        name="coordinate_system",
        model=CoordinateSystemOp,
        produces="feature",
        compile=_compile_coordinate_system,
        result_key="feature",
        summary="Coordinate system from an origin and axis references, or numerically (at + rotation).",
        doc_types=_MODEL,
        normalize={
            **{field: _normalize_single(field) for field in _CSYS_ROLES},
            "at": _lengths(3),
            "rotation": _angles,
        },
        soft_refs=lambda a: _ref_names(*(a.get(f) for f in _CSYS_ROLES)),
    )
    out["sketch3d"] = OpSpec(
        name="sketch3d",
        model=Sketch3dOp,
        produces="sketch",
        compile=_compile_sketch3d,
        result_key="sketch",
        summary="3D sketch: lines, centerlines, points, 3-point arcs, splines, polylines, fillets in XYZ.",
        doc_types=_MODEL,
        normalize={"entities": _normalize_entities3d},
        # Entity types (``entities[].type``) and their fields, for the generated reference.
        variants={
            kind: ", ".join(
                f"{name.rstrip('?')}{' (optional)' if name.endswith('?') else ''}" for name in spec
            )
            for kind, spec in SKETCH3D_FIELDS.items()
        },
    )
    out["curve"] = OpSpec(
        name="curve",
        model=CurveOp,
        produces="feature",
        compile=_compile_curve,
        result_key="feature",
        summary="Curve feature: through XYZ points or reference points, helix, spiral, split line, "
        "projected curve or composite curve (join sketch segments or edges into a sweep path).",
        doc_types=_PART,
        fields={
            "pitch": "length",
            "height": "length",
            "revolutions": "scalar",
            "start_angle": "angle",
            "taper_angle": "angle",
        },
        selectors={"faces": "faces", "bodies": "bodies", "edges": "edges"},
        normalize={
            "points": _normalize_points,
            "segments": _normalize_curve_segments,
            "pitch": _positive("length"),
            "height": _positive("length"),
            "revolutions": _positive("scalar"),
            "start_angle": lambda raw, convert, path: convert(raw, "angle", path),
            "taper_angle": _positive("angle"),
        },
        refs=_curve_refs,
        soft_refs=_curve_soft_refs,
        variants=_CURVE_VARIANTS,
    )
    return out


__all__ = ["CURVE_FIELDS", "REF_SELECTORS", "helix_defined_by", "specs"]
