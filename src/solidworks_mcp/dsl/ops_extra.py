"""The full-coverage op set: every remaining modeling, drawing, assembly,
rendering and output operation, each compiled onto an **existing** ops function.

Kept apart from :mod:`.registry` (the original, live-verified ops) so the two can
be read independently. :func:`register` adds these specs to the registry; the
target names live in :data:`~.steps.TARGETS` and the runner's table like every
other op.

Naming references: fields documented as *names* (``features``, ``axis``,
``plane``, ``path``, ``feature``, ...) accept either a plan id or an existing
tree name such as ``"Front Plane"``. A plan id becomes an ordering dependency
and resolves at run time to the name its feature ended up with
(:class:`~.steps.RefName`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr, model_validator

from .errors import DslError
from .ir import FeatureNode

# The registry imports this module at its end, so these names exist by then.
from .registry import (
    _ANY,
    _ASSEMBLY,
    _PART,
    CompileState,
    OpSpec,
    _lengths,
    _profile_open,
    _require_bool,
)
from .schema import Expr, FeatureBase, Id, SelectorSpec
from .steps import OpCall, RefName, SelectorArg, StepResult

_DRAWING = frozenset({"drawing"})
_ALL = frozenset({"part", "assembly", "drawing"})
_MODEL = _ANY  # part or assembly

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _ref_list(raw, convert, path) -> list[str]:
    if not isinstance(raw, list) or not raw or not all(isinstance(v, str) and v for v in raw):
        raise DslError("DSL_SCHEMA_INVALID", "Expected a non-empty list of names or plan ids.", path=path)
    return list(raw)


def _points(count: int):
    """A list of ``count``-length coordinate lists, converted to metres."""

    def normalize(raw, convert, path):
        if not isinstance(raw, list) or not raw:
            raise DslError("DSL_SCHEMA_INVALID", f"Expected a list of [{count} lengths] points.", path=path)
        out = []
        for i, point in enumerate(raw):
            if not isinstance(point, list) or len(point) != count:
                raise DslError("DSL_SCHEMA_INVALID", f"Each point needs {count} values.", path=f"{path}[{i}]")
            out.append([convert(v, "length", f"{path}[{i}][{j}]") for j, v in enumerate(point)])
        return out

    return normalize


def _names(*values) -> list[str]:
    out: list[str] = []
    for value in values:
        if isinstance(value, str):
            out.append(value)
        elif isinstance(value, (list, tuple)):
            out.extend(v for v in value if isinstance(v, str))
    return out


def _ref(value):
    return RefName(value) if isinstance(value, str) else value


# ---------------------------------------------------------------------------
# part: hole, pattern, reference geometry, rib, sweep, loft
# ---------------------------------------------------------------------------


class HoleOp(FeatureBase):
    op: Literal["hole"]
    #: The face the hole starts on.
    on: SelectorSpec
    #: Hole centre ``[x, y, z]`` in model coordinates, on that face.
    at: list[Expr]
    diameter: Expr
    depth: Expr | None = None
    through_all: StrictBool = False

    @model_validator(mode="after")
    def _end(self):
        if (self.depth is None) == (not self.through_all):
            raise ValueError("give exactly one of depth or through_all: true")
        return self


def _compile_hole(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "face_index": SelectorArg("on"),
        "position": list(a["at"]),
        "diameter": a["diameter"],
        "depth": a.get("depth"),
        "through_all": a["through_all"],
        "unit": "m",
    }
    return [OpCall("features.create_hole", kwargs)], 0


class PatternOp(FeatureBase):
    op: Literal["pattern"]
    type: Literal["linear", "circular", "mirror"]
    #: Seed features: plan ids or tree names. Linear/circular use the first.
    features: list[StrictStr] = Field(min_length=1)
    count: Expr = 2
    spacing: Expr | None = None
    direction: Literal["X", "Y", "Z", "x", "y", "z"] = "X"
    flip: StrictBool = False
    count2: Expr = 1
    spacing2: Expr | None = None
    #: Circular: a reference axis (plan id of an ``axis`` op, or a name).
    axis: StrictStr | None = None
    angle: Expr = 360
    equal_spacing: StrictBool = True
    #: Mirror: the mirror plane (plan id or name).
    plane: StrictStr = "Right Plane"
    geometry_pattern: StrictBool = False

    @model_validator(mode="after")
    def _needs(self):
        if self.type == "linear" and self.spacing is None:
            raise ValueError("a linear pattern needs spacing")
        if self.type == "circular" and not self.axis:
            raise ValueError("a circular pattern needs axis (create one with op: axis)")
        return self


def _compile_pattern(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "pattern_type": a["type"],
        "features": [RefName(f) for f in a["features"]],
        "count": a["count"],
        "spacing": a.get("spacing"),
        "direction": a["direction"].upper(),
        "flip": a["flip"],
        "count2": a["count2"],
        "spacing2": a.get("spacing2"),
        "axis": _ref(a.get("axis")),
        "angle": a["angle"],
        "equal_spacing": a["equal_spacing"],
        "plane": RefName(a["plane"]),
        "geometry_pattern": a["geometry_pattern"],
        "unit": "m",
    }
    return [OpCall("features.create_pattern", kwargs)], 0


class PlaneOp(FeatureBase):
    op: Literal["plane"]
    #: Plane to offset from: ``front``/``top``/``right``, a plan id, or a name.
    base: StrictStr = "front"
    #: Signed offset distance.
    offset: Expr = 0
    hide: StrictBool = True


class AxisOp(FeatureBase):
    op: Literal["axis"]
    #: Two planes or edges (plan ids or names) whose intersection is the axis.
    between: list[StrictStr] = Field(min_length=2, max_length=2)
    types: list[Literal["PLANE", "EDGE", "plane", "edge"]] = ["PLANE", "PLANE"]
    hide: StrictBool = True


class PointOp(FeatureBase):
    op: Literal["point"]
    #: ``[x, y, z]`` of an existing vertex.
    at: list[Expr]
    hide: StrictBool = True


def _compile_reference(node: FeatureNode, state: CompileState):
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
    return [OpCall("features.add_reference_geometry", kwargs)], 0


class RibOp(FeatureBase):
    op: Literal["rib"]
    #: An open-profile sketch (typically one line reaching existing walls).
    profile: Id
    thickness: Expr
    two_sided: StrictBool = True
    reverse_thickness: StrictBool = False
    reverse_material: StrictBool = False
    normal_to_sketch: StrictBool = False
    draft: Expr = 0


def _compile_rib(node: FeatureNode, state: CompileState):
    a = node.args
    calls = _profile_open(node, state)
    calls.append(
        OpCall(
            "features.create_rib",
            {
                "thickness": a["thickness"],
                "two_sided": a["two_sided"],
                "reverse_thickness": a["reverse_thickness"],
                "reverse_material": a["reverse_material"],
                "normal_to_sketch": a["normal_to_sketch"],
                "draft_angle": a["draft"],
                "unit": "m",
            },
        )
    )
    state.open_sketch = None
    return calls, len(calls) - 1


class SweepOp(FeatureBase):
    op: Literal["sweep"]
    #: The closed profile sketch (plan id).
    profile: Id
    #: The path sketch: a plan id or an existing sketch name.
    path: StrictStr
    reverse: StrictBool = False
    merge: StrictBool = True


def _compile_sweep(node: FeatureNode, state: CompileState):
    a = node.args
    calls = _profile_open(node, state)
    kwargs: dict = {
        "feature_type": "sweep",
        "path_sketch": RefName(a["path"]),
        "reverse": a["reverse"],
        "unit": "m",
    }
    if not a["merge"]:
        kwargs["merge_result"] = False
    calls.append(OpCall("features.extrude_feature", kwargs))
    state.open_sketch = None
    return calls, len(calls) - 1


class LoftOp(FeatureBase):
    op: Literal["loft"]
    #: Profile sketches in order (plan ids or names), at least two.
    profiles: list[StrictStr] = Field(min_length=2)
    merge: StrictBool = True


def _compile_loft(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs: dict = {"feature_type": "loft", "profiles": [RefName(p) for p in a["profiles"]], "unit": "m"}
    if not a["merge"]:
        kwargs["merge_result"] = False
    state.open_sketch = None
    return [OpCall("features.extrude_feature", kwargs)], 0


# ---------------------------------------------------------------------------
# part/assembly: dimension, edit, configuration
# ---------------------------------------------------------------------------


class DimensionOp(FeatureBase):
    op: Literal["dimension"]
    #: Full dimension name, e.g. ``D1@base_sketch``.
    name: StrictStr
    #: Exactly one of length or angle.
    length: Expr | None = None
    angle: Expr | None = None

    @model_validator(mode="after")
    def _one(self):
        if (self.length is None) == (self.angle is None):
            raise ValueError("give exactly one of length or angle")
        return self


def _compile_dimension(node: FeatureNode, state: CompileState):
    a = node.args
    is_angle = a.get("angle") is not None
    value = a["angle"] if is_angle else a["length"]
    kwargs = {"name": a["name"], "value": value, "is_angle": is_angle, "unit": "m"}
    return [OpCall("features.modify_dimension", kwargs)], 0


class EditOp(FeatureBase):
    op: Literal["edit"]
    action: Literal["suppress", "unsuppress", "delete", "rollback_to", "rollback_end"]
    #: The feature: a plan id or an existing tree name.
    feature: StrictStr | None = None

    @model_validator(mode="after")
    def _needs(self):
        if self.action != "rollback_end" and not self.feature:
            raise ValueError(f"action '{self.action}' needs feature")
        return self


def _compile_edit(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs: dict = {"action": a["action"]}
    if a.get("feature"):
        kwargs["feature"] = RefName(a["feature"])
    return [OpCall("features.edit_feature", kwargs)], 0


class ConfigurationOp(FeatureBase):
    op: Literal["configuration"]
    name: StrictStr


def _compile_configuration(node: FeatureNode, state: CompileState):
    return [OpCall("documents.set_configuration", {"name": node.args["name"]})], 0


# ---------------------------------------------------------------------------
# any document: properties, export, macro
# ---------------------------------------------------------------------------


class PropertiesOp(FeatureBase):
    op: Literal["properties"]
    #: ``{PartNo: GBX-P0001, Description: Housing, Revision: A, ...}``.
    properties: dict[StrictStr, StrictStr | StrictInt | float]
    configuration: StrictStr | None = None


def _compile_properties(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {"properties": dict(a["properties"]), "configuration": a.get("configuration")}
    return [OpCall("documents.set_custom_properties", kwargs)], 0


class ExportOp(FeatureBase):
    op: Literal["export"]
    #: Format names: STEP, IGES, STL, PARASOLID, 3MF, OBJ, PDF, DWG, DXF, EDRW, JPG, PNG.
    formats: list[StrictStr] = Field(min_length=1)
    #: Output path (a file, or the base path the format extensions are applied to).
    path: StrictStr


def _compile_export(node: FeatureNode, state: CompileState):
    a = node.args
    return [OpCall("documents.export_document", {"formats": list(a["formats"]), "output_path": a["path"]})], 0


class MacroOp(FeatureBase):
    op: Literal["macro"]
    file: StrictStr
    module: StrictStr
    procedure: StrictStr = "main"


def _compile_macro(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {"file_path": a["file"], "module": a["module"], "procedure": a["procedure"]}
    return [OpCall("scripting.run_macro", kwargs)], 0


# ---------------------------------------------------------------------------
# sheet metal: every remaining feature type
# ---------------------------------------------------------------------------

#: Option kinds across ``sheet_metal_feature`` types, so plan units apply.
_SM_OPTION_KINDS = {
    "length": "length",
    "gap": "length",
    "radius": "length",
    "miter_gap": "length",
    "start_offset": "length",
    "end_offset": "length",
    "tab_length": "length",
    "tab_height": "length",
    "slot_clearance": "length",
    "angle": "angle",
    "rotation": "angle",
}


def _normalize_sm_options(raw: dict, convert: Callable, path: str) -> dict:
    out = {}
    for key, value in raw.items():
        where = f"{path}.{key}"
        kind = _SM_OPTION_KINDS.get(key)
        if kind is not None:
            out[key] = convert(value, kind, where)
        elif isinstance(value, (bool, str, int)):
            out[key] = value
        else:
            out[key] = convert(value, "scalar", where)
    return out


class SheetMetalOp(FeatureBase):
    op: Literal["sheet_metal"]
    type: Literal[
        "miter_flange",
        "swept_flange",
        "tab_and_slot",
        "sketched_bend",
        "flat_pattern",
        "fold",
        "forming_tool",
    ]
    #: Sketch consumed by miter/swept flanges and sketched bends (plan id).
    profile: Id | None = None
    edges: SelectorSpec | None = None
    fixed_face: SelectorSpec | None = None
    bend_radius: Expr | None = None
    angle: Expr = 90
    position: StrictStr = "material_inside"
    use_default_radius: StrictBool = False
    flip: StrictBool = False
    #: Per-type settings, as for the sheet_metal_feature tool (plan units apply).
    options: dict[StrictStr, Any] | None = None


def _compile_sheet_metal(node: FeatureNode, state: CompileState):
    a = node.args
    calls: list[OpCall] = []
    if a.get("profile"):
        calls.extend(_profile_open(node, state))
    kwargs: dict = {
        "feature_type": a["type"],
        "angle": a["angle"],
        "bend_position": a["position"],
        "use_default_radius": a["use_default_radius"],
        "flip": a["flip"],
        "unit": "m",
    }
    if a.get("bend_radius") is not None:
        kwargs["bend_radius"] = a["bend_radius"]
    if "edges" in node.selectors:
        kwargs["edge_indices"] = SelectorArg("edges", many=True)
    if "fixed_face" in node.selectors:
        kwargs["fixed_face_index"] = SelectorArg("fixed_face")
    if a.get("options"):
        kwargs["options"] = dict(a["options"])
    calls.append(OpCall("sheetmetal.sheet_metal_feature", kwargs))
    state.open_sketch = None
    return calls, len(calls) - 1


# ---------------------------------------------------------------------------
# assembly: exploded view; part: body_as_part
# ---------------------------------------------------------------------------


class ExplodeOp(FeatureBase):
    op: Literal["explode"]
    configuration: StrictStr | None = None
    #: Each step: ``{components: [ids or names], direction: {of|component, kind, index},
    #: distance, angle?, reverse?}``.
    steps: list[Any] = Field(min_length=1)


def _normalize_explode_steps(raw: list, convert: Callable, path: str) -> list[dict]:
    out = []
    for i, record in enumerate(raw):
        where = f"{path}[{i}]"
        if not isinstance(record, dict):
            raise DslError("DSL_SCHEMA_INVALID", "Each explode step must be a mapping.", path=where)
        unknown = sorted(set(record) - {"components", "direction", "distance", "angle", "reverse"})
        if unknown:
            raise DslError("DSL_SCHEMA_INVALID", f"Unknown field(s) {', '.join(unknown)}.", path=where)
        components = record.get("components")
        if not isinstance(components, list) or not components:
            raise DslError("DSL_SCHEMA_INVALID", "components must be a non-empty list.", path=where)
        direction = record.get("direction")
        if not isinstance(direction, dict) or ("of" in direction) == ("component" in direction):
            raise DslError(
                "DSL_SCHEMA_INVALID",
                "direction needs {of: <component id>} or {component: <instance name>}, plus kind and index.",
                path=f"{where}.direction",
            )
        index = direction.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise DslError("DSL_SCHEMA_INVALID", "direction.index must be >= 0.", path=f"{where}.direction")
        step = {
            "components": [str(c) for c in components],
            "direction": {
                "component": str(direction.get("of") or direction.get("component")),
                "kind": direction.get("kind", "edge"),
                "index": index,
            },
            "distance": convert(record.get("distance", 0), "length", f"{where}.distance"),
            "angle": convert(record.get("angle", 0), "angle", f"{where}.angle"),
            "reverse": _require_bool(record.get("reverse", False), f"{where}.reverse"),
        }
        out.append(step)
    return out


def _explode_names(args: Mapping) -> list[str]:
    names: list[str] = []
    for step in args.get("steps", ()):
        names.extend(step["components"])
        names.append(step["direction"]["component"])
    return names


def _compile_explode(node: FeatureNode, state: CompileState):
    a = node.args
    calls = [OpCall("exploded.exploded_view", {"action": "create", "configuration": a.get("configuration")})]
    for step in a["steps"]:
        direction = dict(step["direction"])
        direction["component"] = RefName(direction["component"])
        calls.append(
            OpCall(
                "exploded.exploded_view",
                {
                    "action": "add_step",
                    "name": StepResult(0, "view"),
                    "configuration": a.get("configuration"),
                    "components": [RefName(c) for c in step["components"]],
                    "direction": direction,
                    "distance": step["distance"],
                    "angle": step["angle"],
                    "reverse": step["reverse"],
                    "unit": "m",
                },
            )
        )
    return calls, 0


class BodyAsPartOp(FeatureBase):
    op: Literal["body_as_part"]
    body_index: StrictInt = Field(ge=0)
    path: StrictStr


def _compile_body_as_part(node: FeatureNode, state: CompileState):
    a = node.args
    return [
        OpCall("assemblies.save_body_as_part", {"body_index": a["body_index"], "file_path": a["path"]})
    ], 0


# ---------------------------------------------------------------------------
# rendering: scene, decal, render
# ---------------------------------------------------------------------------


class SceneOp(FeatureBase):
    op: Literal["scene"]
    element: StrictStr
    action: StrictStr = "update"
    name: StrictStr | None = None
    new_name: StrictStr | None = None
    settings: dict[StrictStr, Any] | None = None
    file: StrictStr | None = None


def _compile_scene(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "element": a["element"],
        "action": a["action"],
        "name": a.get("name"),
        "new_name": a.get("new_name"),
        "settings": dict(a["settings"]) if a.get("settings") else None,
        "file_path": a.get("file"),
        "unit": "m",
    }
    return [OpCall("rendering.scene", kwargs)], 0


class DecalOp(FeatureBase):
    op: Literal["decal"]
    image: StrictStr
    faces: SelectorSpec | None = None
    settings: dict[StrictStr, Any] | None = None


def _compile_decal(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs: dict = {"action": "create", "image": a["image"]}
    if "faces" in node.selectors:
        kwargs["face_indices"] = SelectorArg("faces", many=True)
    if a.get("settings"):
        kwargs["settings"] = dict(a["settings"])
    return [OpCall("rendering.decal", kwargs)], 0


class RenderOp(FeatureBase):
    op: Literal["render"]
    action: Literal["preview", "final", "configure"] = "final"
    path: StrictStr | None = None
    width: StrictInt = 0
    height: StrictInt = 0
    settings: dict[StrictStr, Any] | None = None


def _compile_render(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "action": a["action"],
        "settings": dict(a["settings"]) if a.get("settings") else None,
        "output_path": a.get("path"),
        "width": a["width"],
        "height": a["height"],
    }
    return [OpCall("rendering.render", kwargs)], 0


# ---------------------------------------------------------------------------
# drawing: view, annotate
# ---------------------------------------------------------------------------


class ViewOp(FeatureBase):
    op: Literal["view"]
    #: front, back, left, right, top, bottom, isometric, trimetric, dimetric,
    #: current, flat_pattern or section.
    view: StrictStr
    #: Model path, or ``"@<doc id>"`` inside a project.
    model: StrictStr | None = None
    position: list[Expr] | None = None
    scale: Expr | None = None
    display_mode: StrictStr | None = None
    configuration: StrictStr | None = None
    hide_bend_lines: StrictBool = False
    flip: StrictBool = False
    section_line: list[Expr] | None = None
    section_edge_point: list[Expr] | None = None
    label: StrictStr = "A"


def _compile_view(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "view_type": a["view"],
        "position": list(a["position"]) if a.get("position") else None,
        "scale": a.get("scale"),
        "model_path": a.get("model"),
        "display_mode": a.get("display_mode"),
        "configuration": a.get("configuration"),
        "hide_bend_lines": a["hide_bend_lines"],
        "flip": a["flip"],
        "section_line": list(a["section_line"]) if a.get("section_line") else None,
        "section_edge_point": list(a["section_edge_point"]) if a.get("section_edge_point") else None,
        "label": a["label"],
        "unit": "m",
    }
    return [OpCall("drawings.add_view", kwargs)], 0


class AnnotateOp(FeatureBase):
    op: Literal["annotate"]
    action: Literal["model_dimensions", "center_marks", "hole_callout", "dimension", "note"]
    all_views: StrictBool = True
    include_unmarked: StrictBool = False
    eliminate_duplicates: StrictBool = True
    include_slots: StrictBool = True
    extended_lines: StrictBool = True
    point: list[Expr] | None = None
    value: Expr | None = None
    label_offset: list[Expr] | None = None
    text: StrictStr | None = None


def _compile_annotate(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "action": a["action"],
        "all_views": a["all_views"],
        "include_unmarked": a["include_unmarked"],
        "eliminate_duplicates": a["eliminate_duplicates"],
        "include_slots": a["include_slots"],
        "extended_lines": a["extended_lines"],
        "point": list(a["point"]) if a.get("point") else None,
        "value": a.get("value"),
        "label_offset": list(a["label_offset"]) if a.get("label_offset") else None,
        "text": a.get("text"),
        "unit": "m",
    }
    return [OpCall("drawings.annotate", kwargs)], 0


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------


def specs() -> dict[str, OpSpec]:
    """Every op this module adds, keyed by name."""
    out = {
        "hole": OpSpec(
            name="hole",
            model=HoleOp,
            produces="feature",
            compile=_compile_hole,
            result_key="feature",
            summary="Cut a round Hole feature on a selected face at a model point.",
            fields={"diameter": "length", "depth": "length"},
            selectors={"on": "faces"},
            normalize={"at": _lengths(3)},
        ),
        "pattern": OpSpec(
            name="pattern",
            model=PatternOp,
            produces="feature",
            compile=_compile_pattern,
            result_key="feature",
            summary="Linear, circular or mirror pattern of seed features.",
            fields={
                "count": "count",
                "spacing": "length",
                "count2": "count",
                "spacing2": "length",
                "angle": "angle",
            },
            soft_refs=lambda a: _names(a.get("features"), a.get("axis"), a.get("plane")),
        ),
        "rib": OpSpec(
            name="rib",
            model=RibOp,
            produces="feature",
            compile=_compile_rib,
            result_key="feature",
            summary="Rib from an open profile sketch.",
            fields={"thickness": "length", "draft": "angle"},
            profile_field="profile",
        ),
        "sweep": OpSpec(
            name="sweep",
            model=SweepOp,
            produces="feature",
            compile=_compile_sweep,
            result_key="feature",
            summary="Sweep a closed profile sketch along a path sketch.",
            profile_field="profile",
            soft_refs=lambda a: _names(a.get("path")),
        ),
        "loft": OpSpec(
            name="loft",
            model=LoftOp,
            produces="feature",
            compile=_compile_loft,
            result_key="feature",
            summary="Loft through two or more profile sketches, in order.",
            soft_refs=lambda a: _names(a.get("profiles")),
        ),
        "dimension": OpSpec(
            name="dimension",
            model=DimensionOp,
            produces="action",
            compile=_compile_dimension,
            result_key=None,
            summary="Drive a named dimension (D1@sketch) to a length or angle.",
            doc_types=_MODEL,
            fields={"length": "length", "angle": "angle"},
        ),
        "edit": OpSpec(
            name="edit",
            model=EditOp,
            produces="action",
            compile=_compile_edit,
            result_key=None,
            summary="Suppress, unsuppress, delete or roll back to a feature.",
            doc_types=_MODEL,
            soft_refs=lambda a: _names(a.get("feature")),
        ),
        "configuration": OpSpec(
            name="configuration",
            model=ConfigurationOp,
            produces="action",
            compile=_compile_configuration,
            result_key=None,
            summary="Activate a configuration.",
            doc_types=_MODEL,
        ),
        "properties": OpSpec(
            name="properties",
            model=PropertiesOp,
            produces="action",
            compile=_compile_properties,
            result_key=None,
            summary="Write custom properties (PartNo, Description, Revision, ...) for title blocks/BOMs.",
            doc_types=_ALL,
        ),
        "export": OpSpec(
            name="export",
            model=ExportOp,
            produces="action",
            compile=_compile_export,
            result_key=None,
            summary="Export to STEP, IGES, STL, PARASOLID, 3MF, OBJ, PDF, DWG, DXF, EDRW, JPG or PNG.",
            doc_types=_ALL,
        ),
        "macro": OpSpec(
            name="macro",
            model=MacroOp,
            produces="action",
            compile=_compile_macro,
            result_key=None,
            summary="Run an existing SolidWorks macro (.swp/.swb/.dll) as a plan step.",
            doc_types=_ALL,
        ),
        "sheet_metal": OpSpec(
            name="sheet_metal",
            model=SheetMetalOp,
            produces="feature",
            compile=_compile_sheet_metal,
            result_key="feature",
            summary="Miter/swept flange, tab and slot, sketched bend, flat pattern, fold, forming tool.",
            fields={"bend_radius": "length", "angle": "angle"},
            selectors={"edges": "edges", "fixed_face": "faces"},
            normalize={"options": _normalize_sm_options},
            refs=lambda a: {a["profile"]: "sketch"} if a.get("profile") else {},
        ),
        "explode": OpSpec(
            name="explode",
            model=ExplodeOp,
            produces="action",
            compile=_compile_explode,
            result_key=None,
            summary="Create an exploded view with its steps.",
            doc_types=_ASSEMBLY,
            normalize={"steps": _normalize_explode_steps},
            soft_refs=_explode_names,
        ),
        "body_as_part": OpSpec(
            name="body_as_part",
            model=BodyAsPartOp,
            produces="action",
            compile=_compile_body_as_part,
            result_key=None,
            summary="Save one body of a multibody part as its own part file.",
            doc_types=_PART,
        ),
        "scene": OpSpec(
            name="scene",
            model=SceneOp,
            produces="action",
            compile=_compile_scene,
            result_key=None,
            summary="Scene, lights, cameras and display states.",
            doc_types=_MODEL,
        ),
        "decal": OpSpec(
            name="decal",
            model=DecalOp,
            produces="action",
            compile=_compile_decal,
            result_key=None,
            summary="Apply an image decal, optionally to selected faces.",
            doc_types=_MODEL,
            selectors={"faces": "faces"},
        ),
        "render": OpSpec(
            name="render",
            model=RenderOp,
            produces="action",
            compile=_compile_render,
            result_key=None,
            summary="PhotoView 360 render (configure, preview, final) to an image file.",
            doc_types=_MODEL,
        ),
        "view": OpSpec(
            name="view",
            model=ViewOp,
            produces="view",
            compile=_compile_view,
            result_key="view",
            summary="Place a drawing view (projection, isometric, flat_pattern or section).",
            doc_types=_DRAWING,
            fields={"scale": "scalar"},
            normalize={
                "position": _lengths(2),
                "section_line": _lengths(4),
                "section_edge_point": _lengths(2),
            },
        ),
        "annotate": OpSpec(
            name="annotate",
            model=AnnotateOp,
            produces="action",
            compile=_compile_annotate,
            result_key=None,
            summary="Model dimensions, centre marks, hole callouts, dimensions or notes.",
            doc_types=_DRAWING,
            fields={"value": "length"},
            normalize={"point": _lengths(2), "label_offset": _lengths(2)},
        ),
    }
    for name, summary in (
        ("plane", "Offset reference plane from a base plane."),
        ("axis", "Reference axis at the intersection of two planes or edges."),
        ("point", "Reference point at a vertex."),
    ):
        model = {"plane": PlaneOp, "axis": AxisOp, "point": PointOp}[name]
        out[name] = OpSpec(
            name=name,
            model=model,
            produces="feature",
            compile=_compile_reference,
            result_key="feature",
            summary=summary,
            doc_types=_MODEL,
            fields={"offset": "length"} if name == "plane" else {},
            normalize={"at": _lengths(3)} if name == "point" else {},
            soft_refs=lambda a: _names(a.get("base"), a.get("between")),
        )
    return out


__all__ = ["specs"]
