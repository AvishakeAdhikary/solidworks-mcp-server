"""The tool surface: the 41 original tools keep their names and arguments, nothing
is registered twice, and the new tools are present.

``ORIGINAL`` is a frozen snapshot of every pre-expansion tool as (required args,
optional args), taken from the server before the CAD-DSL expansion. Extending a
tool with new *optional* arguments is allowed; renaming, removing or newly
requiring an argument is not.
"""

from __future__ import annotations

import asyncio

import pytest

ORIGINAL: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "activate_document": (("title",), ()),
    "add_edge_feature": (
        ("feature_type", "size"),
        (
            "edge_indices",
            "edge_points",
            "face_indices",
            "chamfer_type",
            "angle",
            "distance2",
            "flip",
            "propagate",
            "unit",
        ),
    ),
    "add_mate": (("mate_type", "entity_a", "entity_b"), ("alignment", "flip", "value", "unit")),
    "add_reference_geometry": (
        ("geometry_type",),
        (
            "base_plane",
            "offset",
            "entity1",
            "entity1_type",
            "entity2",
            "entity2_type",
            "point",
            "hide",
            "unit",
        ),
    ),
    "add_sketch_constraint": (("constraint_type", "points"), ("entity_types", "unit")),
    "add_sketch_dimension": (("point", "value"), ("label_offset", "is_angle", "unit")),
    "add_sketch_entities": (("entities",), ("unit",)),
    "analyze_assembly": ((), ("analysis_type", "component")),
    "analyze_drawing": ((), ("include_geometry",)),
    "analyze_model": ((), ("analysis_type", "name", "near", "limit", "axis", "unit")),
    "annotate_drawing": (
        ("action",),
        (
            "all_views",
            "include_unmarked",
            "eliminate_duplicates",
            "include_slots",
            "extended_lines",
            "point",
            "value",
            "label_offset",
            "text",
            "unit",
        ),
    ),
    "close_document": ((), ("save", "close_all")),
    "compare_documents": (
        ("document_a", "document_b"),
        ("volume_tolerance_percent", "area_tolerance_percent"),
    ),
    "connect_solidworks": ((), ("launch",)),
    "create_drawing_view": (
        ("view_type",),
        (
            "position",
            "scale",
            "model_path",
            "display_mode",
            "configuration",
            "hide_bend_lines",
            "flip",
            "section_line",
            "section_edge_point",
            "label",
            "unit",
        ),
    ),
    "create_hole": (("face_index", "position", "diameter"), ("depth", "through_all", "unit")),
    "create_pattern": (
        ("pattern_type", "features_list"),
        (
            "count",
            "spacing",
            "direction",
            "flip",
            "count2",
            "spacing2",
            "axis",
            "angle",
            "equal_spacing",
            "plane",
            "geometry_pattern",
            "unit",
        ),
    ),
    "create_rib": (
        ("thickness",),
        ("two_sided", "reverse_thickness", "reverse_material", "normal_to_sketch", "draft_angle", "unit"),
    ),
    "create_shell": (("thickness",), ("face_indices", "outward", "unit")),
    "create_sketch": ((), ("plane", "face_index", "face_point", "unit")),
    "edit_feature": (("action",), ("feature", "new_name")),
    "edit_sketch": (("sketch_name",), ()),
    "execute_python": (("code",), ()),
    "exit_sketch": ((), ()),
    "export_document": (("formats", "output_path"), ()),
    "extrude_feature": (
        (),
        (
            "feature_type",
            "depth",
            "angle",
            "axis",
            "path_sketch",
            "profiles",
            "reverse",
            "through_all",
            "mid_plane",
            "up_to_face_index",
            "draft_angle",
            "draft_outward",
            "thickness",
            "merge_result",
            "unit",
        ),
    ),
    "get_selection": ((), ()),
    "get_solidworks_info": ((), ()),
    "insert_component": (("file_path",), ("position", "configuration", "fixed", "transform", "unit")),
    "list_documents": ((), ()),
    "modify_dimension": (("name", "value"), ("is_angle", "unit")),
    "new_document": ((), ("doc_type", "template_path", "sheet_width", "sheet_height")),
    "open_document": (("file_path",), ("read_only", "as_assembly", "configuration")),
    "rebuild_document": ((), ("force",)),
    "run_macro": (("file_path", "module"), ("procedure",)),
    "save_body_as_part": (("body_index", "file_path"), ()),
    "save_document": ((), ("file_path",)),
    "set_configuration": (("name",), ()),
    "set_material": (("material",), ("library", "configuration")),
    "set_units": (("unit",), ()),
    "sheet_metal_feature": (
        ("feature_type",),
        (
            "thickness",
            "bend_radius",
            "k_factor",
            "reverse_thickness",
            "symmetric_thickness",
            "edge_index",
            "edge_point",
            "flange_length",
            "angle",
            "bend_position",
            "use_default_radius",
            "flip",
            "fixed_face_index",
            "fixed_point",
            "clear_profile",
            "unit",
        ),
    ),
}

NEW_TOOLS = {
    "execute_cad_plan",
    "inspect_cad_plan",
    "exploded_view",
    "appearance",
    "scene",
    "decal",
    "render",
    "add_addin",
    "remove_addin",
    "describe_cad_ops",
    "run_batch",
    "manage_memory",
    "get_skill",
    "browse_hole_wizard",
    "list_drawing_resources",
    "browse_weldment_profiles",
    "browse_toolbox",
}


@pytest.fixture(scope="module")
def tools():
    from solidworks_mcp.server import mcp

    return {tool.name: tool for tool in asyncio.run(mcp.list_tools())}


def test_original_tools_are_all_still_registered(tools):
    assert len(ORIGINAL) == 41
    assert set(ORIGINAL) <= set(tools), f"missing: {set(ORIGINAL) - set(tools)}"


@pytest.mark.parametrize("name", sorted(ORIGINAL))
def test_original_arguments_survive_and_none_became_required(tools, name):
    required, optional = ORIGINAL[name]
    schema = tools[name].input_schema
    params = set(schema.get("properties", {}))
    now_required = set(schema.get("required", []))
    assert set(required) | set(optional) <= params, f"{name} lost {set(required) | set(optional) - params}"
    assert now_required <= set(required), f"{name} newly requires {now_required - set(required)}"
    assert set(required) <= now_required, f"{name} no longer requires {set(required) - now_required}"


def test_new_tools_are_registered(tools):
    assert set(tools) >= NEW_TOOLS, f"missing: {NEW_TOOLS - set(tools)}"


def test_the_surface_is_exactly_original_plus_new(tools):
    assert set(tools) == set(ORIGINAL) | NEW_TOOLS


def test_no_tool_is_registered_twice():
    from solidworks_mcp.server import mcp

    names = [tool.name for tool in asyncio.run(mcp.list_tools())]
    assert len(names) == len(set(names))


def test_every_tool_documents_itself(tools):
    for name, tool in tools.items():
        assert tool.description, name
        assert len(tool.description) > 40, name


def test_server_imports_without_pywin32_at_module_level():
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "src" / "solidworks_mcp"
    offenders = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:  # module level only; lazy imports inside functions are fine
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(n.split(".")[0] in {"pythoncom", "win32com", "pywintypes", "winreg"} for n in names):
                offenders.append(str(path.relative_to(root)))
    assert not offenders, offenders
