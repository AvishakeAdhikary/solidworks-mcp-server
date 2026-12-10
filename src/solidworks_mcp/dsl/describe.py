"""Machine-readable op reference, generated from the registry.

``describe_cad_ops`` returns this, and ``scripts/gen_skill_refs.py`` renders it
into the cad-plans skill's reference files, so the schema an agent reads can
never drift from the schema the validator enforces.
"""

from __future__ import annotations

import types
import typing
from typing import Any

from pydantic.fields import FieldInfo

from .registry import REGISTRY

#: One minimal, valid example per op (YAML flow style, plan units).
EXAMPLES: dict[str, str] = {
    "sketch": "{id: Base_Sketch, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}",
    "extrude": "{id: Base_Plate, op: extrude, profile: Base_Sketch, depth: 10}",
    "cut": "{id: Pocket_Cut, op: cut, profile: Pocket_Sketch, depth: 5}",
    "revolve": "{id: Shaft, op: revolve, profile: Shaft_Profile, axis: [0, 0, 100, 0], angle: 360}",
    "fillet": "{id: Edge_Fillets, op: fillet, edges: {of: Base_Plate, type: straight, direction: z, count: all}, radius: 3}",
    "chamfer": "{id: Top_Chamfer, op: chamfer, edges: {of: Base_Plate, select: front, count: all}, distance: 1}",
    "shell": "{id: Housing_Shell, op: shell, thickness: 2, remove: {of: Base_Plate, select: front}}",
    "material": "{id: Material, op: material, material: 'AISI 304'}",
    "appearance": "{id: Paint, op: appearance, color: '#3366cc'}",
    "save": "{id: Save, op: save, path: 'C:/work/part.SLDPRT'}",
    "base_flange": "{id: Sheet, op: base_flange, profile: Blank_Sketch, thickness: 1.5, bend_radius: 1.5}",
    "edge_flange": "{id: Side_Flange, op: edge_flange, edge: {of: Sheet, type: straight, near: [0, 30, 0]}, length: 20}",
    "hem": "{id: Hem, op: hem, edges: {of: Side_Flange, type: straight, near: [0, 30, 20]}, type: closed}",
    "component": "{id: Housing_1, op: component, file: '@housing', fixed: true}",
    "mate": "{id: Pin_Concentric, op: mate, type: concentric, entities: [{of: Pin_1, kind: face, index: 0}, "
    "{of: Housing_1, kind: face, index: 6}]}",
    "hole": "{id: Mount_Hole, op: hole, on: {of: Base_Plate, select: front}, at: [10, 10, 10], diameter: 6, "
    "through_all: true}",
    "hole_wizard": "{id: Mount_Holes, op: hole_wizard, type: counterbore, on: {of: Base_Plate, select: front}, "
    "at: [[10, 10, 10], [70, 10, 10]], standard: ISO, fastener: SocketHeadCap, size: M6, end: through_all}",
    "advanced_hole": "{id: Pin_Hole, op: advanced_hole, on: {of: Base_Plate, select: front}, at: [[40, 30, 10]], "
    "near: [{type: counterbore, standard: ISO, fastener: SocketHeadCap, size: M6}, "
    "{type: straight, size: M6, end: through_all}]}",
    "pattern": "{id: Hole_Row, op: pattern, type: linear, features: [Mount_Hole], count: 4, spacing: 20, direction: X}",
    "plane": "{id: Offset_Plane, op: plane, base: top, offset: 25}",
    "axis": "{id: Center_Axis, op: axis, between: [front, right]}",
    "point": "{id: Ref_Point, op: point, at: [0, 0, 0]}",
    "coordinate_system": "{id: Datum_CS, op: coordinate_system, at: [50, 0, 0], rotation: [0, 0, 90]}",
    "sketch3d": "{id: Frame_Path, op: sketch3d, entities: [{type: polyline, points: [[0, 0, 0], [500, 0, 0], "
    "[500, 300, 0], [500, 300, 400]], fillet: 20}]}",
    "rib": "{id: Gusset, op: rib, profile: Gusset_Sketch, thickness: 3}",
    "sweep": "{id: Handle, op: sweep, profile: Handle_Profile, path: Handle_Path}",
    "loft": "{id: Transition, op: loft, profiles: [Bottom_Sketch, Top_Sketch]}",
    "dimension": "{id: Set_Width, op: dimension, name: 'D1@Base_Sketch', length: 90}",
    "edit": "{id: Hide_Fillets, op: edit, action: suppress, feature: Edge_Fillets}",
    "configuration": "{id: Use_Long, op: configuration, name: Long}",
    "properties": "{id: Props, op: properties, properties: {PartNo: GBX-P0001, Description: Housing, Revision: A}}",
    "export": "{id: Step_Out, op: export, formats: [STEP], path: 'C:/work/out/housing.STEP'}",
    "macro": "{id: Stamp, op: macro, file: 'C:/macros/stamp.swp', module: Stamp1, procedure: main}",
    "sheet_metal": "{id: Flat, op: sheet_metal, type: flat_pattern}",
    "explode": "{id: Exploded, op: explode, steps: [{components: [Pin_1], direction: {of: Housing_1, kind: edge, "
    "index: 4}, distance: 50}]}",
    "body_as_part": "{id: Split_Body, op: body_as_part, body_index: 1, path: 'C:/work/body2.SLDPRT'}",
    "scene": "{id: Studio, op: scene, element: background, action: update, settings: {type: plain}}",
    "decal": "{id: Logo, op: decal, image: 'C:/art/logo.png', faces: {of: Base_Plate, select: front}}",
    "render": "{id: Hero_Shot, op: render, action: final, path: 'C:/work/renders/hero.png', width: 1920, height: 1080}",
    "view": "{id: Front_View, op: view, view: front, model: '@housing', position: [120, 150], scale: 0.5}",
    "annotate": "{id: Model_Dims, op: annotate, action: model_dimensions}",
    "sheet": "{id: Sheet_Setup, op: sheet, size: A3, scale: [1, 2], projection: first}",
    "table": "{id: Parts_List, op: table, type: bom, view: Front_View, bom_kind: parts_only, "
    "anchor: top_right}",
    "structural_member": "{id: Frame_Members, op: structural_member, standard: iso, profile_type: 'square tube', "
    "size: '40 x 40 x 4', groups: [{segments: {of: Frame_Path, count: all}, corner_treatment: end_miter}]}",
    "weldment_trim": "{id: Trim_Posts, op: weldment_trim, type: end_trim, bodies: {of: Frame_Members, count: all}, "
    "boundary: {bodies: {of: Frame_Members, select: largest}}}",
    "end_cap": "{id: Post_Caps, op: end_cap, faces: {of: Frame_Members, select: top, count: all}, thickness: 3, "
    "direction: outward, offset: 2}",
    "gusset": "{id: Corner_Gusset, op: gusset, faces: [{of: Frame_Members, select: top, near: [0, 0, 0]}, "
    "{of: Frame_Members, select: front, near: [0, 0, 0]}], profile: triangular, d1: 40, d2: 40, thickness: 5}",
    "fastener": "{id: Bolt_1, op: fastener, standard: ISO, category: 'Bolts and Screws/Hex Bolts and Screws', "
    "part: 'Hex Bolt Grade AB (4014)', size: M8, length: 40, position: [20, 20, 40]}",
    "addin": "{id: Toolbox_Addin, op: addin, name: 'SOLIDWORKS Toolbox Library'}",
    "curve": "{id: Spring_Helix, op: curve, type: helix, sketch: Spring_Base, pitch: 8, revolutions: 10}",
    "surface": "{id: Skin, op: surface, type: extrude, sketch: Skin_Profile, depth: 40}",
    "surface_edit": "{id: Sew, op: surface_edit, type: knit, bodies: {type: sheet, count: all}, "
    "try_solid: true}",
    "thicken": "{id: Wall, op: thicken, bodies: {type: sheet, select: largest}, thickness: 2, side: side1}",
    "weld_bead": "{id: Corner_Weld, op: weld_bead, faces: {of: Frame_Members, select: top}, "
    "second_faces: {of: Corner_Gusset, select: front}, size: 4, sides: both}",
}

GROUPS: dict[str, tuple[str, ...]] = {
    "part": (
        "sketch",
        "extrude",
        "cut",
        "revolve",
        "sweep",
        "loft",
        "rib",
        "hole",
        "fillet",
        "chamfer",
        "shell",
        "pattern",
        "dimension",
        "edit",
        "configuration",
        "material",
        "appearance",
        "body_as_part",
    ),
    "holes": ("hole_wizard", "advanced_hole"),
    "weldment": ("structural_member", "weldment_trim", "end_cap", "gusset", "weld_bead"),
    "reference": ("plane", "axis", "point", "coordinate_system", "sketch3d"),
    "curves": ("curve",),
    "surfaces": ("surface", "surface_edit", "thicken"),
    "sheet_metal": ("base_flange", "edge_flange", "hem", "sheet_metal"),
    "assembly": ("component", "fastener", "mate", "explode"),
    "drawing": ("sheet", "view", "annotate", "table"),
    "output": ("properties", "save", "export", "render", "scene", "decal", "macro", "addin"),
}


#: How selector kinds read in the reference.
SELECTOR_LABELS = {
    "faces": "face",
    "edges": "edge",
    "any_faces": "face (solid or surface)",
    "any_edges": "edge (solid or surface)",
    "segments": "sketch-segment",
    "bodies": "body",
}


def _type_name(annotation: Any) -> str:
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin is typing.Annotated:
        return _type_name(args[0])
    if origin is typing.Literal:
        return "|".join(str(a) for a in args)
    if origin in (typing.Union, types.UnionType):
        names = [_type_name(a) for a in args if a is not type(None)]
        names = list(dict.fromkeys(names))
        if set(names) >= {"int", "float", "str"} or names == ["int", "float", "str"]:
            return "number|expr"
        return "|".join(names)
    if origin in (list, tuple):
        return f"list[{_type_name(args[0])}]" if args else "list"
    if origin is dict:
        return "mapping"
    name = getattr(annotation, "__name__", str(annotation))
    return {
        "StrictStr": "str",
        "StrictInt": "int",
        "StrictFloat": "float",
        "StrictBool": "bool",
        "SelectorSpec": "selector",
    }.get(name, name)


def _field(name: str, info: FieldInfo, spec) -> dict:
    out: dict = {"type": _type_name(info.annotation)}
    if name in spec.selectors:
        out["type"] = f"{SELECTOR_LABELS.get(spec.selectors[name], spec.selectors[name])} selector"
    kind = spec.fields.get(name)
    if kind:
        out["unit"] = {"length": "plan units", "angle": "degrees"}.get(kind, kind)
    if info.is_required():
        out["required"] = True
    elif info.default not in (None, [], {}):
        out["default"] = info.default
    return out


def describe(ops: list[str] | None = None) -> dict:
    """All ops in summary, or full field specs for the named ones."""
    if not ops:
        return {
            "ops": {
                group: {name: REGISTRY[name].summary for name in names if name in REGISTRY}
                for group, names in GROUPS.items()
            },
            "hint": "describe_cad_ops(ops=[...]) gives fields and an example for each op.",
        }
    unknown = [op for op in ops if op not in REGISTRY]
    out: dict = {}
    for op in ops:
        spec = REGISTRY.get(op)
        if spec is None:
            continue
        fields = {
            name: _field(name, info, spec)
            for name, info in spec.model.model_fields.items()
            if name not in ("id", "op", "after")
        }
        out[op] = {
            "summary": spec.summary,
            "documents": sorted(spec.doc_types),
            "creates": spec.produces,
            "fields": fields,
            "example": EXAMPLES.get(op),
        }
        if spec.variants:
            out[op]["types"] = dict(spec.variants)
    result: dict = {
        "ops": out,
        "common": "Every feature also takes id (required, becomes the tree name) and after: [ids].",
    }
    if unknown:
        result["unknown"] = unknown
        result["known"] = sorted(REGISTRY)
    return result
