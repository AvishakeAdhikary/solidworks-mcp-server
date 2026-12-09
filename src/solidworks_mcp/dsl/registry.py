"""The op registry: every plan ``op``, its schema, and how it compiles.

Each :class:`OpSpec` keeps an op's whole definition together:

* ``model`` -- the pydantic model for the feature mapping (``extra="forbid"``).
* ``fields`` -- which fields are values and what they convert to
  (``length`` -> metres, ``angle`` -> degrees, ``count`` -> int, ``scalar``).
* ``selectors`` -- which fields are face or edge selectors.
* ``profile_field`` -- the field naming the sketch this op consumes, if any.
* ``compile`` -- turns the resolved node into calls on existing ops functions.

Adding an op means adding one entry here plus its target names in
:data:`~solidworks_mcp.dsl.steps.TARGETS`; nothing else changes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr, model_validator

from .errors import DslError
from .ir import FeatureNode
from .schema import Expr, FeatureBase, Id, SelectorSpec
from .steps import NodeName, OpCall, SelectorArg


@dataclass
class CompileState:
    """What the compiler knows about the model between steps."""

    #: The plan id of the sketch currently open for editing, if any.
    open_sketch: str | None = None


@dataclass(frozen=True)
class OpSpec:
    name: str
    model: type[FeatureBase]
    produces: Literal["sketch", "feature", "component", "mate", "action"]
    compile: Callable[[FeatureNode, CompileState], tuple[list[OpCall], int]]
    result_key: str | None
    summary: str
    doc_types: frozenset = frozenset({"part"})
    fields: Mapping[str, str] = field(default_factory=dict)
    selectors: Mapping[str, str] = field(default_factory=dict)
    profile_field: str | None = None
    #: Extra normalization for structured fields: ``(raw_value, convert, path) -> value``.
    normalize: Mapping[str, Callable[..., Any]] = field(default_factory=dict)
    #: Extra references in the args and the kind each must produce:
    #: ``args -> {plan id: "component" | "feature" | ...}``.
    refs: Callable[[Mapping], dict[str, str]] | None = None
    #: Names that are *either* a plan id or an existing tree name. Those that turn
    #: out to be plan ids become ordering dependencies; the rest pass through.
    soft_refs: Callable[[Mapping], list[str]] | None = None
    #: For ops with a ``type`` field: each type and the fields it uses, for docs.
    variants: Mapping[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# sketch
# ---------------------------------------------------------------------------

#: Fields per sketch entity type, mirroring ``sketches.add_entities``.
#: Values are the field kinds; ``?`` marks optional fields.
ENTITY_FIELDS: dict[str, dict[str, str]] = {
    "line": {"x1": "length", "y1": "length", "x2": "length", "y2": "length"},
    "centerline": {"x1": "length", "y1": "length", "x2": "length", "y2": "length"},
    "rectangle": {"x1": "length", "y1": "length", "x2": "length", "y2": "length"},
    "center_rectangle": {"cx": "length", "cy": "length", "x1": "length", "y1": "length"},
    "circle": {"cx": "length", "cy": "length", "radius": "length"},
    "arc": {"x1": "length", "y1": "length", "x2": "length", "y2": "length", "xm": "length", "ym": "length"},
    "arc_center": {
        "cx": "length",
        "cy": "length",
        "x1": "length",
        "y1": "length",
        "x2": "length",
        "y2": "length",
        "direction?": "count",
    },
    "ellipse": {
        "cx": "length",
        "cy": "length",
        "x1": "length",
        "y1": "length",
        "x2": "length",
        "y2": "length",
    },
    "spline": {"points": "length[]"},
    "polygon": {"cx": "length", "cy": "length", "radius": "length", "sides": "count", "inscribed?": "bool"},
    "slot": {"x1": "length", "y1": "length", "x2": "length", "y2": "length", "radius": "length"},
    "point": {"x": "length", "y": "length"},
    "fillet": {"vx": "length", "vy": "length", "radius": "length"},
    "chamfer": {"vx": "length", "vy": "length", "distance": "length"},
}


def _normalize_entities(raw: list, convert: Callable, path: str) -> list[dict]:
    """Validate entity records and convert every length to metres."""
    out = []
    for index, record in enumerate(raw):
        where = f"{path}[{index}]"
        if not isinstance(record, dict):
            raise DslError("DSL_SCHEMA_INVALID", "Each entity must be a mapping.", path=where)
        entity_type = record.get("type")
        spec = ENTITY_FIELDS.get(entity_type)
        if spec is None:
            raise DslError(
                "DSL_SCHEMA_INVALID",
                f"Unknown entity type {entity_type!r}.",
                hint=f"Use one of: {', '.join(sorted(ENTITY_FIELDS))}.",
                path=f"{where}.type",
            )
        allowed = {name.rstrip("?") for name in spec} | {"type", "construction"}
        unknown = sorted(set(record) - allowed)
        if unknown:
            raise DslError(
                "DSL_SCHEMA_INVALID",
                f"Unknown field(s) {', '.join(unknown)} for a {entity_type}.",
                hint=f"A {entity_type} takes: {', '.join(sorted(allowed - {'type'}))}.",
                path=where,
            )
        entity: dict = {"entity_type": entity_type}
        for name, kind in spec.items():
            key, optional = name.rstrip("?"), name.endswith("?")
            if key not in record:
                if optional:
                    continue
                raise DslError("DSL_SCHEMA_INVALID", f"A {entity_type} needs '{key}'.", path=f"{where}.{key}")
            entity[key] = _convert_entity_value(record[key], kind, convert, f"{where}.{key}")
        if "construction" in record:
            entity["construction"] = _require_bool(record["construction"], f"{where}.construction")
        out.append(entity)
    return out


def _convert_entity_value(value, kind: str, convert: Callable, path: str):
    if kind == "bool":
        return _require_bool(value, path)
    if kind == "length[]":
        if not isinstance(value, list) or len(value) < 4 or len(value) % 2:
            raise DslError(
                "DSL_SCHEMA_INVALID",
                "points must be a flat list [x1, y1, x2, y2, ...] with at least two points.",
                path=path,
            )
        return [convert(v, "length", f"{path}[{i}]") for i, v in enumerate(value)]
    return convert(value, kind, path)


def _require_bool(value, path: str) -> bool:
    if not isinstance(value, bool):
        raise DslError("DSL_SCHEMA_INVALID", f"Expected true or false, got {value!r}.", path=path)
    return value


class SketchOp(FeatureBase):
    op: Literal["sketch"]
    plane: StrictStr | None = None
    on: SelectorSpec | None = None
    entities: list[Any] = Field(min_length=1)
    #: ``[{type: horizontal|coincident|..., points: [[x, y], ...], entity_types?}]``.
    constraints: list[Any] | None = None
    #: ``[{at: [x, y], value: <length>, angle?: false, label_offset?: [dx, dy]}]``.
    dimensions: list[Any] | None = None

    @model_validator(mode="after")
    def _one_support(self):
        if (self.plane is None) == (self.on is None):
            raise ValueError("give exactly one of 'plane' or 'on' (a face selector)")
        return self


def _compile_sketch(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    if node.args.get("plane"):
        open_call = OpCall("sketches.create_sketch", {"plane": node.args["plane"]})
    else:
        open_call = OpCall("sketches.create_sketch", {"face_index": SelectorArg("on")})
    state.open_sketch = node.id
    entities = OpCall("sketches.add_entities", {"entities": list(node.args["entities"]), "unit": "m"})
    calls = [open_call, entities]
    for constraint in node.args.get("constraints") or ():
        kwargs = {
            "constraint_type": constraint["type"],
            "points": [list(p) for p in constraint["points"]],
            "entity_types": list(constraint["entity_types"]) if constraint.get("entity_types") else None,
            "unit": "m",
        }
        calls.append(OpCall("sketches.add_constraint", kwargs))
    for dimension in node.args.get("dimensions") or ():
        kwargs = {
            "point": list(dimension["at"]),
            "value": dimension["value"],
            "label_offset": list(dimension["label_offset"]) if dimension.get("label_offset") else None,
            "is_angle": dimension["angle"],
            "unit": "m",
        }
        calls.append(OpCall("sketches.add_dimension", kwargs))
    return calls, 0


def _normalize_constraints(raw: list, convert: Callable, path: str) -> list[dict]:
    out = []
    for index, record in enumerate(raw):
        where = f"{path}[{index}]"
        if not isinstance(record, dict) or not isinstance(record.get("type"), str):
            raise DslError("DSL_SCHEMA_INVALID", "Each constraint needs a type.", path=where)
        unknown = sorted(set(record) - {"type", "points", "entity_types"})
        if unknown:
            raise DslError("DSL_SCHEMA_INVALID", f"Unknown field(s) {', '.join(unknown)}.", path=where)
        points = record.get("points")
        if not isinstance(points, list) or not points:
            raise DslError("DSL_SCHEMA_INVALID", "points must list one [x, y] per entity.", path=where)
        converted = []
        for i, point in enumerate(points):
            if not isinstance(point, list) or len(point) != 2:
                raise DslError("DSL_SCHEMA_INVALID", "Each point is [x, y].", path=f"{where}.points[{i}]")
            converted.append([convert(v, "length", f"{where}.points[{i}][{j}]") for j, v in enumerate(point)])
        entry = {"type": record["type"], "points": converted}
        if record.get("entity_types") is not None:
            if not isinstance(record["entity_types"], list):
                raise DslError("DSL_SCHEMA_INVALID", "entity_types must be a list.", path=where)
            entry["entity_types"] = [str(t) for t in record["entity_types"]]
        out.append(entry)
    return out


def _normalize_dimensions(raw: list, convert: Callable, path: str) -> list[dict]:
    out = []
    for index, record in enumerate(raw):
        where = f"{path}[{index}]"
        if not isinstance(record, dict):
            raise DslError("DSL_SCHEMA_INVALID", "Each dimension must be a mapping.", path=where)
        unknown = sorted(set(record) - {"at", "value", "angle", "label_offset"})
        if unknown:
            raise DslError("DSL_SCHEMA_INVALID", f"Unknown field(s) {', '.join(unknown)}.", path=where)
        is_angle = _require_bool(record.get("angle", False), f"{where}.angle")
        at = record.get("at")
        if not isinstance(at, list) or len(at) != 2:
            raise DslError("DSL_SCHEMA_INVALID", "at is the [x, y] pick point.", path=f"{where}.at")
        if "value" not in record:
            raise DslError("DSL_SCHEMA_INVALID", "A dimension needs 'value'.", path=f"{where}.value")
        entry = {
            "at": [convert(v, "length", f"{where}.at[{i}]") for i, v in enumerate(at)],
            "value": convert(record["value"], "angle" if is_angle else "length", f"{where}.value"),
            "angle": is_angle,
        }
        offset = record.get("label_offset")
        if offset is not None:
            if not isinstance(offset, list) or len(offset) != 2:
                raise DslError(
                    "DSL_SCHEMA_INVALID", "label_offset is [dx, dy].", path=f"{where}.label_offset"
                )
            entry["label_offset"] = [
                convert(v, "length", f"{where}.label_offset[{i}]") for i, v in enumerate(offset)
            ]
        out.append(entry)
    return out


# ---------------------------------------------------------------------------
# extrude / cut
# ---------------------------------------------------------------------------


class ExtrudeOp(FeatureBase):
    op: Literal["extrude", "cut"]
    profile: Id
    depth: Expr | None = None
    through_all: StrictBool = False
    mid_plane: StrictBool = False
    up_to: SelectorSpec | None = None
    reverse: StrictBool = False
    draft: Expr | None = None
    draft_outward: StrictBool = False
    #: Wall thickness: makes an ``extrude`` a thin feature.
    thickness: Expr | None = None
    merge: StrictBool = True

    @model_validator(mode="after")
    def _end_condition(self):
        ends = [self.depth is not None and not self.mid_plane, self.through_all, self.up_to is not None]
        if self.mid_plane and self.depth is None:
            raise ValueError("mid_plane needs depth (the total width)")
        if self.mid_plane and (self.through_all or self.up_to is not None):
            raise ValueError("mid_plane conflicts with through_all and up_to")
        if sum(ends) + int(self.mid_plane) != 1:
            raise ValueError("give exactly one end condition: depth, through_all, or up_to")
        if self.op == "cut" and self.thickness is not None:
            raise ValueError("thickness applies to op 'extrude' only (a thin boss)")
        if self.op == "cut" and not self.merge:
            raise ValueError("merge applies to op 'extrude' only")
        return self


def _compile_extrude(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    args = node.args
    calls = []
    profile = args["profile"]
    if state.open_sketch != profile:
        calls.append(OpCall("sketches.edit_sketch", {"sketch_name": NodeName(profile)}))

    if node.op == "cut":
        feature_type = "cut"
    else:
        feature_type = "thin" if args.get("thickness") else "boss"
    kwargs: dict = {
        "feature_type": feature_type,
        "depth": args.get("depth"),
        "through_all": args["through_all"],
        "mid_plane": args["mid_plane"],
        "reverse": args["reverse"],
        "draft_angle": args.get("draft") or 0.0,
        "draft_outward": args["draft_outward"],
        "unit": "m",
    }
    if feature_type == "thin":
        kwargs["thickness"] = args["thickness"]
    if node.op == "extrude" and not args["merge"]:
        kwargs["merge_result"] = False
    if "up_to" in node.selectors:
        kwargs["up_to_face_index"] = SelectorArg("up_to")
    calls.append(OpCall("features.extrude_feature", kwargs))
    state.open_sketch = None
    return calls, len(calls) - 1


# ---------------------------------------------------------------------------
# revolve
# ---------------------------------------------------------------------------


def _profile_open(node: FeatureNode, state: CompileState, field_name: str = "profile") -> list[OpCall]:
    """``edit_sketch`` when the profile is not the sketch currently open."""
    profile = node.args[field_name]
    if state.open_sketch != profile:
        return [OpCall("sketches.edit_sketch", {"sketch_name": NodeName(profile)})]
    return []


def _lengths(count: int):
    def normalize(raw, convert, path):
        if not isinstance(raw, list) or len(raw) != count:
            raise DslError("DSL_SCHEMA_INVALID", f"Expected a list of {count} lengths.", path=path)
        return [convert(v, "length", f"{path}[{i}]") for i, v in enumerate(raw)]

    return normalize


class RevolveOp(FeatureBase):
    op: Literal["revolve"]
    profile: Id
    #: The revolve centreline ``[x1, y1, x2, y2]`` in the profile sketch.
    axis: list[Expr]
    angle: Expr = 360
    reverse: StrictBool = False


def _compile_revolve(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    calls = _profile_open(node, state)
    calls.append(
        OpCall(
            "features.extrude_feature",
            {
                "feature_type": "revolve",
                "angle": node.args["angle"],
                "axis": list(node.args["axis"]),
                "reverse": node.args["reverse"],
                "unit": "m",
            },
        )
    )
    state.open_sketch = None
    return calls, len(calls) - 1


# ---------------------------------------------------------------------------
# fillet / chamfer / shell
# ---------------------------------------------------------------------------


class FilletOp(FeatureBase):
    op: Literal["fillet"]
    edges: SelectorSpec
    radius: Expr


class ChamferOp(FeatureBase):
    op: Literal["chamfer"]
    edges: SelectorSpec
    distance: Expr
    angle: Expr | None = None
    distance2: Expr | None = None

    @model_validator(mode="after")
    def _one_form(self):
        if self.angle is not None and self.distance2 is not None:
            raise ValueError("give angle (distance-angle) or distance2 (distance-distance), not both")
        return self


def _compile_edge_feature(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    args = node.args
    kwargs: dict = {"edge_indices": SelectorArg("edges", many=True), "unit": "m"}
    if node.op == "fillet":
        kwargs.update(feature_type="fillet", size=args["radius"])
    elif args.get("distance2") is not None:
        kwargs.update(
            feature_type="chamfer",
            size=args["distance"],
            chamfer_type="distance_distance",
            distance2=args["distance2"],
        )
    else:
        kwargs.update(
            feature_type="chamfer",
            size=args["distance"],
            chamfer_type="distance_angle",
            angle=args.get("angle") if args.get("angle") is not None else 45.0,
        )
    return [OpCall("features.add_edge_feature", kwargs)], 0


class ShellOp(FeatureBase):
    op: Literal["shell"]
    thickness: Expr
    remove: SelectorSpec | None = None
    outward: StrictBool = False


def _compile_shell(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    kwargs: dict = {"thickness": node.args["thickness"], "outward": node.args["outward"], "unit": "m"}
    if "remove" in node.selectors:
        kwargs["face_indices"] = SelectorArg("remove", many=True)
    return [OpCall("features.create_shell", kwargs)], 0


# ---------------------------------------------------------------------------
# material / save / appearance (actions: they create no feature)
# ---------------------------------------------------------------------------


class MaterialOp(FeatureBase):
    op: Literal["material"]
    material: StrictStr
    library: StrictStr = "SolidWorks Materials"


def _compile_material(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    args = node.args
    return [OpCall("features.set_material", {"material": args["material"], "library": args["library"]})], 0


class SaveOp(FeatureBase):
    op: Literal["save"]
    path: StrictStr | None = None


def _compile_save(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    return [OpCall("documents.save_document", {"file_path": node.args.get("path")})], 0


class AppearanceOp(FeatureBase):
    op: Literal["appearance"]
    color: StrictStr | list[StrictInt]
    transparency: Expr = 0
    #: Colour only this feature (a plan id); otherwise the whole part.
    feature: Id | None = None


def _compile_appearance(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    args = node.args
    color = args["color"]
    kwargs: dict = {
        "action": "apply",
        "color": list(color) if isinstance(color, (list, tuple)) else color,
        "transparency": args["transparency"],
    }
    if args.get("feature"):
        kwargs.update(target="feature", name=NodeName(args["feature"]))
    return [OpCall("rendering.appearance", kwargs)], 0


# ---------------------------------------------------------------------------
# sheet metal
# ---------------------------------------------------------------------------


class BaseFlangeOp(FeatureBase):
    op: Literal["base_flange"]
    profile: Id
    thickness: Expr
    bend_radius: Expr | None = None
    k_factor: Expr = 0.5
    reverse: StrictBool = False


def _compile_base_flange(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    args = node.args
    calls = _profile_open(node, state)
    calls.append(
        OpCall(
            "sheetmetal.sheet_metal_feature",
            {
                "feature_type": "base_flange",
                "thickness": args["thickness"],
                "bend_radius": args.get("bend_radius"),
                "k_factor": args["k_factor"],
                "reverse_thickness": args["reverse"],
                "unit": "m",
            },
        )
    )
    state.open_sketch = None
    return calls, len(calls) - 1


class EdgeFlangeOp(FeatureBase):
    op: Literal["edge_flange"]
    edge: SelectorSpec
    length: Expr
    angle: Expr = 90
    position: StrictStr = "material_inside"


def _compile_edge_flange(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    args = node.args
    kwargs = {
        "feature_type": "edge_flange",
        "edge_index": SelectorArg("edge"),
        "flange_length": args["length"],
        "angle": args["angle"],
        "bend_position": args["position"],
        "unit": "m",
    }
    return [OpCall("sheetmetal.sheet_metal_feature", kwargs)], 0


class HemOp(FeatureBase):
    op: Literal["hem"]
    edges: SelectorSpec
    type: StrictStr = "closed"
    position: StrictStr = "inside"
    length: Expr | None = None
    gap: Expr | None = None
    angle: Expr | None = None
    radius: Expr | None = None
    reverse: StrictBool = False


def _compile_hem(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    args = node.args
    options = {"type": args["type"], "position": args["position"], "reverse": args["reverse"]}
    for key in ("length", "gap", "angle", "radius"):
        if args.get(key) is not None:
            options[key] = args[key]
    kwargs = {
        "feature_type": "hem",
        "edge_indices": SelectorArg("edges", many=True),
        "options": options,
        "unit": "m",
    }
    return [OpCall("sheetmetal.sheet_metal_feature", kwargs)], 0


# ---------------------------------------------------------------------------
# assembly: component / mate
# ---------------------------------------------------------------------------


class ComponentOp(FeatureBase):
    op: Literal["component"]
    file: StrictStr
    position: list[Expr] | None = None
    configuration: StrictStr | None = None
    fixed: StrictBool | None = None


def _compile_component(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    args = node.args
    kwargs = {
        "file_path": args["file"],
        "position": list(args["position"]) if args.get("position") else None,
        "configuration": args.get("configuration"),
        "fixed": args.get("fixed"),
        "unit": "m",
    }
    return [OpCall("assemblies.insert_component", kwargs)], 0


class MateOp(FeatureBase):
    op: Literal["mate"]
    type: StrictStr
    #: ``{of: <component id> | component: "Name-1", kind: face|edge, index: n}``.
    entities: list[Any] = Field(min_length=2)
    alignment: StrictStr = "closest"
    flip: StrictBool = False
    distance: Expr | None = None
    angle: Expr | None = None
    options: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _one_value(self):
        if self.distance is not None and self.angle is not None:
            raise ValueError("give distance or angle, not both")
        return self


def _normalize_mate_entities(raw: list, convert: Callable, path: str) -> list[dict]:
    out = []
    for index, record in enumerate(raw):
        where = f"{path}[{index}]"
        if not isinstance(record, dict):
            raise DslError("DSL_SCHEMA_INVALID", "Each mate entity must be a mapping.", path=where)
        unknown = sorted(set(record) - {"of", "component", "kind", "index"})
        if unknown:
            raise DslError("DSL_SCHEMA_INVALID", f"Unknown field(s) {', '.join(unknown)}.", path=where)
        if ("of" in record) == ("component" in record):
            raise DslError(
                "DSL_SCHEMA_INVALID",
                "Give exactly one of 'of' (a component id in this plan) or 'component' (an instance name).",
                path=where,
            )
        entity_index = record.get("index")
        if isinstance(entity_index, bool) or not isinstance(entity_index, int) or entity_index < 0:
            raise DslError("DSL_SCHEMA_INVALID", "index must be a whole number >= 0.", path=f"{where}.index")
        kind = record.get("kind", "face")
        if kind not in ("face", "edge"):
            raise DslError("DSL_SCHEMA_INVALID", "kind must be face or edge.", path=f"{where}.kind")
        entity = {"kind": kind, "index": entity_index}
        if "of" in record:
            entity["of"] = str(record["of"])
        else:
            entity["component"] = str(record["component"])
        out.append(entity)
    return out


def _normalize_mate_options(raw: dict, convert: Callable, path: str) -> dict:
    """Convert option values by kind, so plan units apply (passed on as metres)."""
    from ..ops.mates import SPECS

    kinds: dict[str, str] = {}
    for spec in SPECS.values():
        for key, (_prop, kind) in spec.options.items():
            kinds.setdefault(key, kind)
    out = {}
    for key, value in raw.items():
        kind = kinds.get(key)
        where = f"{path}.{key}"
        if kind is None:
            raise DslError(
                "DSL_SCHEMA_INVALID",
                f"Unknown mate option '{key}'.",
                hint=f"Known: {', '.join(sorted(kinds))}.",
                path=where,
            )
        if kind == "bool":
            out[key] = _require_bool(value, where)
        elif kind == "length":
            out[key] = convert(value, "length", where)
        elif kind == "angle":
            out[key] = convert(value, "angle", where)
        else:
            out[key] = convert(value, "scalar", where)
    return out


def _mate_refs(args: Mapping) -> dict[str, str]:
    return {entity["of"]: "component" for entity in args.get("entities", ()) if "of" in entity}


def _compile_mate(node: FeatureNode, state: CompileState) -> tuple[list[OpCall], int]:
    args = node.args
    entities = [
        {
            "component": NodeName(e["of"]) if "of" in e else e["component"],
            "kind": e["kind"],
            "index": e["index"],
        }
        for e in args["entities"]
    ]
    value = args.get("distance") if args.get("distance") is not None else args.get("angle")
    kwargs = {
        "mate_type": args["type"],
        "entity_a": entities[0],
        "entity_b": entities[1],
        "entities": entities[2:] or None,
        "alignment": args["alignment"],
        "flip": args["flip"],
        "value": value,
        "options": dict(args["options"]) if args.get("options") else None,
        "unit": "m",
    }
    return [OpCall("assemblies.add_mate", kwargs)], 0


# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------

REGISTRY: dict[str, OpSpec] = {
    "sketch": OpSpec(
        name="sketch",
        model=SketchOp,
        produces="sketch",
        compile=_compile_sketch,
        result_key="sketch",
        summary="Open a sketch on a plane or a selected face and draw entities into it.",
        selectors={"on": "faces"},
        normalize={
            "entities": _normalize_entities,
            "constraints": _normalize_constraints,
            "dimensions": _normalize_dimensions,
        },
        soft_refs=lambda args: [args["plane"]] if args.get("plane") else [],
    ),
}
for _name in ("extrude", "cut"):
    REGISTRY[_name] = OpSpec(
        name=_name,
        model=ExtrudeOp,
        produces="feature",
        compile=_compile_extrude,
        result_key="feature",
        summary="Extrude (boss, or thin with thickness) or cut a profile sketch.",
        fields={"depth": "length", "draft": "angle", "thickness": "length"},
        selectors={"up_to": "faces"},
        profile_field="profile",
    )
del _name

_PART = frozenset({"part"})
_ANY = frozenset({"part", "assembly"})
_ASSEMBLY = frozenset({"assembly"})
REGISTRY.update(
    {
        "revolve": OpSpec(
            name="revolve",
            model=RevolveOp,
            produces="feature",
            compile=_compile_revolve,
            result_key="feature",
            summary="Revolve a profile sketch about an axis line given in sketch coordinates.",
            fields={"angle": "angle"},
            profile_field="profile",
            normalize={"axis": _lengths(4)},
        ),
        "fillet": OpSpec(
            name="fillet",
            model=FilletOp,
            produces="feature",
            compile=_compile_edge_feature,
            result_key="feature",
            summary="Round the selected edges.",
            fields={"radius": "length"},
            selectors={"edges": "edges"},
        ),
        "chamfer": OpSpec(
            name="chamfer",
            model=ChamferOp,
            produces="feature",
            compile=_compile_edge_feature,
            result_key="feature",
            summary="Chamfer the selected edges (distance-angle, or distance-distance with distance2).",
            fields={"distance": "length", "angle": "angle", "distance2": "length"},
            selectors={"edges": "edges"},
        ),
        "shell": OpSpec(
            name="shell",
            model=ShellOp,
            produces="feature",
            compile=_compile_shell,
            result_key="feature",
            summary="Hollow the solid to a wall thickness, removing the selected faces.",
            fields={"thickness": "length"},
            selectors={"remove": "faces"},
        ),
        "material": OpSpec(
            name="material",
            model=MaterialOp,
            produces="action",
            compile=_compile_material,
            result_key=None,
            summary="Assign a material from a SolidWorks material library.",
        ),
        "save": OpSpec(
            name="save",
            model=SaveOp,
            produces="action",
            compile=_compile_save,
            result_key=None,
            summary="Save the document (in place, or to path).",
            doc_types=_ANY | {"drawing"},
        ),
        "appearance": OpSpec(
            name="appearance",
            model=AppearanceOp,
            produces="action",
            compile=_compile_appearance,
            result_key=None,
            summary="Colour the part, or one feature of it.",
            fields={"transparency": "scalar"},
            refs=lambda args: {args["feature"]: "feature"} if args.get("feature") else {},
        ),
        "base_flange": OpSpec(
            name="base_flange",
            model=BaseFlangeOp,
            produces="feature",
            compile=_compile_base_flange,
            result_key="feature",
            summary="Turn a closed profile sketch into a sheet-metal base flange.",
            fields={"thickness": "length", "bend_radius": "length", "k_factor": "scalar"},
            profile_field="profile",
        ),
        "edge_flange": OpSpec(
            name="edge_flange",
            model=EdgeFlangeOp,
            produces="feature",
            compile=_compile_edge_flange,
            result_key="feature",
            summary="Add an edge flange on one selected sheet edge.",
            fields={"length": "length", "angle": "angle"},
            selectors={"edge": "edges"},
        ),
        "hem": OpSpec(
            name="hem",
            model=HemOp,
            produces="feature",
            compile=_compile_hem,
            result_key="feature",
            summary="Hem the selected sheet edges (open, closed, tear_drop, rolled, double).",
            fields={"length": "length", "gap": "length", "angle": "angle", "radius": "length"},
            selectors={"edges": "edges"},
        ),
        "component": OpSpec(
            name="component",
            model=ComponentOp,
            produces="component",
            compile=_compile_component,
            result_key="component",
            summary="Insert a part or sub-assembly file as a component.",
            doc_types=_ASSEMBLY,
            normalize={"position": _lengths(3)},
        ),
        "mate": OpSpec(
            name="mate",
            model=MateOp,
            produces="mate",
            compile=_compile_mate,
            result_key="mate",
            summary="Mate component entities (standard, mechanical or advanced mates).",
            doc_types=_ASSEMBLY,
            fields={"distance": "length", "angle": "angle"},
            normalize={"entities": _normalize_mate_entities, "options": _normalize_mate_options},
            refs=_mate_refs,
        ),
    }
)


#: Modules that add ops, in order. Each exposes ``specs() -> {name: OpSpec}``.
EXTRA_MODULES = (
    "ops_extra",
    "ops_geometry",
    "ops_holes",
    "ops_drawing",
    "ops_weldments",
    "ops_surfaces",
)


def _register_extra() -> None:
    import importlib

    for module_name in EXTRA_MODULES:
        module = importlib.import_module(f"{__package__}.{module_name}")
        for name, spec in module.specs().items():
            if name in REGISTRY:
                raise RuntimeError(f"op '{name}' from {module_name} is already registered")
            REGISTRY[name] = spec


_register_extra()


def get(op) -> OpSpec:
    spec = REGISTRY.get(op) if isinstance(op, str) else None
    if spec is None:
        raise DslError(
            "DSL_UNSUPPORTED_OP",
            f"Unknown op {op!r}.",
            hint=f"Supported ops: {', '.join(sorted(REGISTRY))}.",
        )
    return spec
