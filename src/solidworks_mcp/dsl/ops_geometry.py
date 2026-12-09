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
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import StrictBool, StrictStr, model_validator

from ..ops.sketch3d import ENTITY_FIELDS as SKETCH3D_FIELDS
from .errors import DslError, join_path
from .ir import FeatureNode
from .nested import WithSelectors, selector
from .registry import _ANY, CompileState, OpSpec, _lengths, _require_bool
from .schema import Expr, FeatureBase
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
    return out


__all__ = ["REF_SELECTORS", "specs"]
