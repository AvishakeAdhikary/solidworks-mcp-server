"""
The MCP server: tool definitions and dispatch.

Every tool follows the same three steps -- validate arguments, marshal the
operation onto the STA COM thread, wrap the outcome in the standard envelope. The
``@tool`` decorator does the marshalling and error handling so each tool body stays
about the SolidWorks work.

Tool inventory (58 tools, deliberately deduplicated -- five ``draw_*`` tools collapse
into one batch ``add_sketch_entities``, six drawing tools into two, and separate
extrude/cut/revolve/sweep/loft tools into one ``extrude_feature``). The tests list
every name (``tests/test_tool_surface.py``); ``docs/tools.md`` is generated:

======================  ==========================================================
Connection              ``connect_solidworks``, ``get_solidworks_info``, ``set_units``
Documents               ``new_document``, ``open_document``, ``save_document``,
                        ``close_document``, ``activate_document``, ``list_documents``,
                        ``rebuild_document``, ``export_document``,
                        ``set_configuration``
Sketching               ``create_sketch``, ``edit_sketch``, ``exit_sketch``,
                        ``add_sketch_entities``, ``add_sketch_constraint``,
                        ``add_sketch_dimension``
Features                ``extrude_feature``, ``add_edge_feature``, ``create_rib``,
                        ``create_shell``, ``create_hole``, ``add_reference_geometry``,
                        ``create_pattern``, ``set_material``, ``modify_dimension``,
                        ``edit_feature``
Sheet metal             ``sheet_metal_feature``
Drawings                ``create_drawing_view``, ``annotate_drawing``
Assemblies              ``insert_component``, ``add_mate``, ``analyze_assembly``,
                        ``save_body_as_part``, ``exploded_view``
Analysis                ``analyze_model``, ``analyze_drawing``, ``get_selection``,
                        ``compare_documents``
Catalogs                ``browse_hole_wizard``, ``list_drawing_resources``,
                        ``browse_weldment_profiles``, ``browse_toolbox``
Rendering               ``appearance``, ``scene``, ``decal``, ``render``
Add-ins                 ``add_addin``, ``remove_addin``
Scripting               ``execute_python``, ``run_macro``
CAD plans               ``inspect_cad_plan``, ``execute_cad_plan``, ``describe_cad_ops``,
                        ``run_batch``
Memory and skills       ``manage_memory``, ``get_skill``
======================  ==========================================================
"""

from __future__ import annotations

import functools
import json
import logging
import logging.handlers
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from . import dsl
from .com import constants as swconst
from .com.connection import SolidWorksSession
from .config import load_config
from .dsl import project as dsl_project
from .execution import CheckpointStore, Runner
from .execution.project import ProjectRunner, ProjectStore, is_project_execution
from .memory import MemoryGuard
from .ops import (
    addins,
    analysis,
    assemblies,
    documents,
    drawings,
    exploded,
    features,
    hole_catalog,
    rendering,
    scripting,
    sheetmetal,
    sheets,
    sketches,
    toolbox,
    weldments,
)
from .skills import (
    SkillsCatalogExtension,
    register_skill_prompts,
    register_skill_resources,
    server_instructions,
)
from .util import result as R
from .util import units

logger = logging.getLogger("solidworks_mcp")

CONFIG = load_config()
SESSION = SolidWorksSession(CONFIG)
CONVERTER = units.UnitConverter(CONFIG.default_unit)
CHECKPOINTS = CheckpointStore(CONFIG.state_dir or None)
RUNNER = Runner(SESSION, CHECKPOINTS)
GUARD = MemoryGuard(CONFIG)
PROJECTS = ProjectRunner(SESSION, RUNNER, ProjectStore(CHECKPOINTS), GUARD)
#: Plans and projects run one at a time per server process, so concurrent
#: sub-agents sharing this server cannot interleave their steps.
RUN_LOCK = threading.RLock()

mcp = MCPServer(
    "solidworks",
    instructions=server_instructions(),
    extensions=[SkillsCatalogExtension()],
)
register_skill_resources(mcp)
register_skill_prompts(mcp)


def _configure_logging() -> None:
    """Log to a file only -- stdout is the MCP transport and must stay clean."""
    root = logging.getLogger("solidworks_mcp")
    root.setLevel(CONFIG.numeric_log_level())
    if root.handlers:
        return
    if not CONFIG.log_file:
        root.addHandler(logging.NullHandler())
        return
    path = Path(CONFIG.log_file)
    if not path.is_absolute():
        path = Path(__file__).resolve().parent / path
    try:
        handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=4_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
        root.addHandler(handler)
    except OSError:
        root.addHandler(logging.NullHandler())


_configure_logging()


def tool(operation: str, *, needs_connection: bool = True) -> Callable:
    """Wrap an operation as an MCP tool.

    Handles the three concerns every tool shares: ensuring a live connection,
    marshalling the call onto the STA COM thread, and converting the outcome (or any
    exception) into the standard JSON envelope. Tool bodies receive the session and
    return ``(message, data)``.
    """

    def decorator(func: Callable[..., tuple[str, dict]]) -> Callable[..., str]:
        @functools.wraps(func)
        def wrapper(*args, **kwargs) -> str:
            try:
                if needs_connection:
                    SESSION.ensure()

                def run() -> tuple[str, dict]:
                    return func(*args, **kwargs)

                memory = _memory_check(operation) if needs_connection else None
                message, data = SESSION.com.call(run)
                state = (
                    SESSION.com.call(documents.doc_state, SESSION, timeout=30.0) if needs_connection else None
                )
                if state is not None:
                    GUARD.touch(state.get("document"), state.get("path"))
                    if memory:
                        state["memory"] = memory
                return R.ok(operation, message, data, state)
            except BaseException as exc:  # noqa: BLE001 - every failure is reported
                return R.from_exception(operation, exc)

        return wrapper

    return decorator


def _open_titles() -> set[str]:
    """Titles of every open document (STA thread)."""
    from .com import compat

    return {
        str(compat.pm(d, "GetTitle", default=""))
        for d in compat.as_list(compat.pm(SESSION.app, "GetDocuments", default=None))
    }


def _close_opened_since(before: set[str]) -> list[str]:
    """Close documents a read-only tool opened from disk, if unchanged (STA thread).

    Comparing files from disk used to leave both open for the rest of the
    session -- the commonest way an agent fills memory without noticing.
    """
    from .com import compat

    closed = []
    for doc in compat.as_list(compat.pm(SESSION.app, "GetDocuments", default=None)):
        title = str(compat.pm(doc, "GetTitle", default=""))
        if not title or title in before or compat.pm(doc, "GetSaveFlag", default=False):
            continue
        if not compat.pm(doc, "Visible", default=True):
            continue  # a component an open assembly loaded; it goes with its parent
        try:
            SESSION.app.CloseDoc(title)
            closed.append(title)
        except Exception:  # noqa: BLE001 - cleanup only
            pass
    return closed


def _memory_check(operation: str) -> dict | None:
    """The memory guard's pre-call pass (see memory.py). Cheap unless memory is low.

    May close idle, saved documents; raises ``MEMORY_LOW`` for a heavy operation
    when memory is critical. A guard failure never blocks the tool itself.
    """
    try:
        if not GUARD.needs_attention():
            return None
        return SESSION.com.call(GUARD.check, SESSION, operation, timeout=120.0)
    except R.ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - the guard is advisory
        logger.info("memory guard skipped: %s", exc)
        return None


# ===========================================================================
# Connection and system
# ===========================================================================


@mcp.tool()
def connect_solidworks(launch: bool = True) -> str:
    """Connect to SolidWorks, starting it if it is not already running.

    Every other tool connects automatically, so this is only needed to warm up the
    connection or to check the version before doing anything else.

    Args:
        launch: Start SolidWorks when no running instance is found. With false, the
            call fails instead of launching.
    """
    try:
        info = SESSION.ensure(launch=launch)
        capabilities = SESSION.capabilities()
        supported = sum(1 for value in capabilities.values() if value)
        version_support = info.get("version_support", {})
        message = f"Connected to SolidWorks {info['version_year'] or info['revision']}" + (
            " (launched it)" if info["launched"] else " (already running)"
        )
        if version_support.get("level") not in ("verified", "compatible"):
            message += f" -- WARNING: {version_support.get('message')}"
        return R.ok(
            "connect_solidworks",
            message,
            {
                **info,
                "capabilities": capabilities,
                "capability_summary": f"{supported}/{len(capabilities)} probed APIs available",
            },
        )
    except BaseException as exc:  # noqa: BLE001
        return R.from_exception("connect_solidworks", exc)


def _addin_listing() -> list[dict] | dict:
    """Registered add-ins (read-only registry), with loaded state when connected."""
    try:
        if SESSION.app is None:
            return addins.list_addins(None)
        return SESSION.com.call(addins.list_addins, SESSION, timeout=15.0)
    except BaseException as exc:  # noqa: BLE001 - informational only
        return {"error": f"{type(exc).__name__}: {exc}"}


@mcp.tool()
def get_solidworks_info() -> str:
    """Report the SolidWorks installation, version, and which APIs are available.

    Capabilities are probed from the live COM object rather than inferred from the
    version number, because availability also depends on installed add-ins -- sheet
    metal and the 3D Interconnect translators especially. Useful when a feature
    tool fails and you need to know whether the API exists at all on this install.

    Also reports whether SolidWorks' enum constants were read from the install's own
    type library (``constants.verified``) or are resting on the built-in fallbacks.
    A couple of operations that would mutate user preferences are skipped when
    unverified, so this is worth checking if an import route seems to be missing.

    ``data.version_support`` names the concrete version this install reports and
    whether this server trusts it: ``"verified"`` (directly tested), ``"compatible"``
    (untested but its own type library confirmed every constant this server uses),
    ``"degraded"`` (recognized but constants could not be verified -- real risk of
    wrong values), or ``"unsupported"`` (an unrecognized SolidWorks release entirely).

    ``data.addins`` lists the registered add-ins (title, GUID, DLL, load-at-startup
    from the registry, read-only) and whether each is loaded now.
    """
    try:
        info = SESSION.info()
        message = (
            f"SolidWorks {info.get('version_year') or 'not connected'}"
            f" ({len(info.get('installed_versions', []))} install(s) registered)"
        )
        version_support = info.get("version_support")
        if version_support and version_support.get("level") not in ("verified", "compatible"):
            message += f" -- WARNING: {version_support.get('message')}"
        return R.ok(
            "get_solidworks_info",
            message,
            {
                **info,
                "constants": swconst.diagnostics(),
                "config": CONFIG.to_dict(),
                "addins": _addin_listing(),
            },
        )
    except BaseException as exc:  # noqa: BLE001
        return R.from_exception("get_solidworks_info", exc)


@mcp.tool()
def set_units(unit: str) -> str:
    """Set the default length unit for every later tool call.

    The COM layer always works in metres; this only changes the tool boundary. Any
    tool can still override it per-call with its own ``unit`` argument.

    Args:
        unit: ``mm`` (default), ``cm``, ``m``, ``um``, ``in`` or ``ft``. Common
            aliases such as ``inch`` and ``millimeters`` are accepted.
    """
    try:
        resolved = units.parse_unit(unit)
        CONVERTER.default = resolved
        CONFIG.default_unit = resolved.value
        return R.ok(
            "set_units",
            f"Default length unit is now {resolved.value}.",
            {"unit": resolved.value, "note": "Angles are always in degrees, regardless of this setting."},
        )
    except BaseException as exc:  # noqa: BLE001
        return R.from_exception("set_units", exc)


# ===========================================================================
# Documents
# ===========================================================================


@mcp.tool()
def new_document(
    doc_type: str = "part",
    template_path: str | None = None,
    sheet_width: float | None = None,
    sheet_height: float | None = None,
) -> str:
    """Create a blank part, assembly or drawing.

    Args:
        doc_type: ``part`` (default), ``assembly`` or ``drawing``.
        template_path: Explicit template file. Resolved automatically when omitted --
            the configured default template first, then a filesystem search, so this
            works even on installs where no default template was ever set.
        sheet_width: Drawing only -- sheet width in the current default unit.
            Defaults to A3 landscape (420 x 297 mm).
        sheet_height: Drawing only -- sheet height in the current default unit.
    """

    @tool("new_document")
    def run() -> tuple[str, dict]:
        kind = R.one_of(doc_type, "doc_type", {"part", "assembly", "drawing"})
        width = CONVERTER.to_meters(sheet_width) if sheet_width else 0.420
        height = CONVERTER.to_meters(sheet_height) if sheet_height else 0.297
        data = documents.new_document(SESSION, kind, template_path, width, height)
        return f"Created {kind} '{data['document']}'.", data

    return run()


@mcp.tool()
def open_document(
    file_path: str,
    read_only: bool = False,
    as_assembly: bool = False,
    configuration: str | None = None,
) -> str:
    """Open an existing file and make it active.

    Native ``.sldprt``/``.sldasm``/``.slddrw`` open directly. Foreign formats -- STEP,
    IGES, Parasolid, and native NX/CATIA/Creo files -- escalate through three import
    routes automatically, because a plain open returns a misleading "file requires
    repair" error whenever 3D Interconnect is switched off.

    Args:
        file_path: Absolute path including the extension.
        read_only: Open without taking write access.
        as_assembly: Foreign files only -- import a structured assembly STEP as a
            real assembly with components rather than as a single multibody part.
        configuration: Configuration to activate on open.
    """

    @tool("open_document")
    def run() -> tuple[str, dict]:
        data = documents.open_document(SESSION, file_path, read_only, as_assembly, configuration)
        return (
            f"Opened {data['type'].lower()} '{data['document']}' via {data['opened_via']}.",
            data,
        )

    return run()


@mcp.tool()
def save_document(file_path: str | None = None) -> str:
    """Save the active document.

    A part must be saved to disk before a drawing view can reference it.

    Args:
        file_path: Target path for a Save As, including the extension. Parent
            directories are created. Omit for an in-place save, which requires the
            document to already have a path.
    """

    @tool("save_document")
    def run() -> tuple[str, dict]:
        data = documents.save_document(SESSION, file_path)
        return f"Saved to {data['path']}.", data

    return run()


@mcp.tool()
def close_document(save: bool = False, close_all: bool = False) -> str:
    """Close the active document, or every open document.

    Args:
        save: Save before closing. With false, unsaved changes are discarded.
        close_all: Close everything, including invisibly-loaded component documents.
            Worth doing between unrelated tasks: a lingering document with the same
            title blocks opening another folder's part and keeps files locked.
    """

    @tool("close_document")
    def run() -> tuple[str, dict]:
        data = documents.close_document(SESSION, save, close_all)
        return (
            "Closed all documents." if close_all else f"Closed '{data['closed']}'.",
            data,
        )

    return run()


@mcp.tool()
def activate_document(title: str) -> str:
    """Switch to an already-open document by title.

    Args:
        title: Document title, with or without the extension.
    """

    @tool("activate_document")
    def run() -> tuple[str, dict]:
        data = documents.activate_document(SESSION, title)
        return f"'{data['document']}' is now active.", data

    return run()


@mcp.tool()
def list_documents() -> str:
    """List every open document, flagging the active one and unsaved changes."""

    @tool("list_documents")
    def run() -> tuple[str, dict]:
        data = documents.list_documents(SESSION)
        return f"{data['count']} document(s) open; active: {data['active'] or 'none'}.", data

    return run()


@mcp.tool()
def rebuild_document(force: bool = False) -> str:
    """Rebuild the active document and report any feature errors.

    The cheapest way to confirm a model is still valid after a batch of parametric
    edits.

    Args:
        force: Force-rebuild every feature rather than only what is out of date.
            Slower, but surfaces latent failures.
    """

    @tool("rebuild_document")
    def run() -> tuple[str, dict]:
        data = documents.rebuild_document(SESSION, force)
        errors = data.get("feature_errors")
        return (
            f"Rebuilt{' (forced)' if force else ''}."
            + (f" {errors} feature error(s)." if errors else " No feature errors."),
            data,
        )

    return run()


@mcp.tool()
def export_document(formats: Any, output_path: str) -> str:
    """Export the active document to one or more formats.

    Args:
        formats: One format, or a list of them: ``STEP``, ``IGES``, ``STL``,
            ``PARASOLID``, ``3MF``, ``OBJ``, ``PDF``, ``DWG``, ``DXF``, ``JPG``,
            ``PNG``. ``DWG`` and ``DXF`` require an active drawing.
        output_path: For a single format, the full output path. For several, the
            path without an extension -- one file per format is written.
    """

    @tool("export_document")
    def run() -> tuple[str, dict]:
        requested = formats if isinstance(formats, str) else R.parse_json_arg(formats, "formats", list)
        data = documents.export_document(SESSION, requested, output_path)
        return f"Exported {data['exported']}/{data['requested']} format(s).", data

    return run()


@mcp.tool()
def set_configuration(name: str) -> str:
    """Activate a named configuration on the active document.

    Configurations are how one SolidWorks file carries size variants, so this is the
    read half of parametric family work -- ``modify_dimension`` being the write half.

    Args:
        name: Configuration name. ``analyze_model(analysis_type='configurations')``
            lists them.
    """

    @tool("set_configuration")
    def run() -> tuple[str, dict]:
        data = documents.set_configuration(SESSION, name)
        return f"Configuration '{name}' is now active.", data

    return run()


# ===========================================================================
# Sketching
# ===========================================================================


@mcp.tool()
def create_sketch(
    plane: str | None = None,
    face_index: int | None = None,
    face_point: Any = None,
    unit: str | None = None,
) -> str:
    """Open a new sketch on a plane or an existing model face.

    Any already-open sketch is closed first, so sketch mode never needs tracking.

    Args:
        plane: ``"Front Plane"``, ``"Top Plane"``, ``"Right Plane"``, a short form
            like ``"front"`` or ``"XY"``, or a created plane like ``"Plane1"``.
            Localised default-plane names resolve correctly on non-English installs.
        face_index: Sketch on a model face, from
            ``analyze_model(analysis_type='faces')``. **Preferred over
            ``face_point``** -- an index is unambiguous where a coordinate is not.
        face_point: ``[x, y, z]`` of a point on the target planar face.
        unit: Unit for ``face_point``.
    """

    @tool("create_sketch")
    def run() -> tuple[str, dict]:
        point = R.parse_json_arg(face_point, "face_point", list) if face_point else None
        data = sketches.create_sketch(SESSION, plane, face_index, point, unit, CONVERTER)
        return f"Sketch '{data['sketch']}' opened on {data['on']}.", data

    return run()


@mcp.tool()
def edit_sketch(sketch_name: str) -> str:
    """Reopen an existing sketch for editing.

    Args:
        sketch_name: Exact sketch feature name, e.g. ``"Sketch1"``.
    """

    @tool("edit_sketch")
    def run() -> tuple[str, dict]:
        data = sketches.edit_sketch(SESSION, sketch_name)
        return f"Editing '{data['sketch']}' ({data['segments']} segment(s)).", data

    return run()


@mcp.tool()
def exit_sketch() -> str:
    """Close the active sketch without consuming it.

    Feature tools exit sketch mode themselves, so this is only needed to abandon a
    sketch. Reports success even when no sketch was open.
    """

    @tool("exit_sketch")
    def run() -> tuple[str, dict]:
        data = sketches.exit_sketch(SESSION)
        return (
            f"Closed sketch '{data['sketch']}'." if data["was_open"] else "No sketch was open.",
            data,
        )

    return run()


@mcp.tool()
def add_sketch_entities(entities: Any, unit: str | None = None) -> str:
    """Draw one or many entities in the active sketch, in a single call.

    All entities are created under one batch bracket with SolidWorks' input
    inference disabled, so coordinates and radii land exactly as given rather than
    snapping to nearby geometry.

    Entity records by ``entity_type`` (lengths in ``unit``, angles in degrees):

    * ``line`` / ``centerline`` -- ``x1, y1, x2, y2``
    * ``rectangle`` -- ``x1, y1, x2, y2`` (opposite corners)
    * ``center_rectangle`` -- ``cx, cy, x1, y1``
    * ``circle`` -- ``cx, cy, radius``
    * ``arc`` -- ``x1, y1`` start, ``x2, y2`` end, ``xm, ym`` a point on the arc
    * ``arc_center`` -- ``cx, cy, x1, y1, x2, y2``, ``direction`` +1 CCW / -1 CW.
      Radius-exact; prefer it for shallow arcs.
    * ``ellipse`` -- ``cx, cy``, ``x1, y1`` major point, ``x2, y2`` minor point
    * ``spline`` -- ``points: [x1, y1, x2, y2, ...]``
    * ``polygon`` -- ``cx, cy, radius, sides``, optional ``inscribed``
    * ``slot`` -- ``x1, y1, x2, y2`` centre-line ends, ``radius``
    * ``point`` -- ``x, y``
    * ``fillet`` -- ``vx, vy`` the vertex to round, ``radius``
    * ``chamfer`` -- ``vx, vy`` the vertex to cut, ``distance``

    Any record may add ``"construction": true`` to make it reference geometry -- how
    you create a revolve axis.

    Args:
        entities: List of entity records, e.g.
            ``[{"entity_type": "circle", "cx": 0, "cy": 0, "radius": 25}]``.
        unit: Unit for every coordinate in this call.

    Example:
        A 100x60 plate outline with a 10 mm hole::

            entities=[
              {"entity_type": "rectangle", "x1": 0, "y1": 0, "x2": 100, "y2": 60},
              {"entity_type": "circle", "cx": 50, "cy": 30, "radius": 5}
            ]
    """

    @tool("add_sketch_entities")
    def run() -> tuple[str, dict]:
        records = R.parse_json_arg(entities, "entities", list)
        data = sketches.add_entities(SESSION, records, unit, CONVERTER)
        summary = ", ".join(f"{count} {name}" for name, count in data["counts"].items())
        return f"Created {summary} in '{data['sketch']}'.", data

    return run()


@mcp.tool()
def add_sketch_constraint(
    constraint_type: str,
    points: Any,
    entity_types: Any = None,
    unit: str | None = None,
) -> str:
    """Apply a geometric relation between sketch entities.

    Entities are picked by a point lying on each one -- a line's midpoint, or a point
    on a circle's perimeter.

    Args:
        constraint_type: One entity -- ``horizontal``, ``vertical``, ``fix``.
            Two entities -- ``coincident``, ``parallel``, ``perpendicular``,
            ``tangent``, ``equal``, ``concentric``, ``collinear``, ``midpoint``.
            Three -- ``symmetric`` (two entities plus the symmetry line).
        points: ``[[x1, y1], [x2, y2], ...]``, one per entity the relation needs.
        entity_types: Per-entity selection type -- ``"SKETCHSEGMENT"`` (default) or
            ``"SKETCHPOINT"``. Endpoint relations such as ``midpoint`` need
            ``SKETCHPOINT``.
        unit: Unit for the coordinates.
    """

    @tool("add_sketch_constraint")
    def run() -> tuple[str, dict]:
        picks = R.parse_json_arg(points, "points", list)
        types = R.parse_json_arg(entity_types, "entity_types", list) if entity_types else None
        data = sketches.add_constraint(SESSION, constraint_type, picks, types, unit, CONVERTER)
        return (
            f"Applied {data['constraint']} to {data['entities']} entity(ies); "
            f"sketch is {data['fully_defined'] or 'unknown'}.",
            data,
        )

    return run()


@mcp.tool()
def add_sketch_dimension(
    point: Any,
    value: float,
    label_offset: Any = None,
    is_angle: bool = False,
    unit: str | None = None,
) -> str:
    """Add a driving dimension to the sketch segment nearest a point.

    Works in parts and in drawings. For drawings, prefer
    ``annotate_drawing(action='model_dimensions')`` -- it pulls the model's own
    dimensions in without any coordinate picking.

    Args:
        point: ``[x, y]`` on the target segment. A line's midpoint works well.
        value: Value to drive the dimension to, in ``unit`` (or degrees when
            ``is_angle``).
        label_offset: ``[dx, dy]`` for the dimension text. Defaults to 15 mm below
            the pick point.
        is_angle: Treat ``value`` as an angle in degrees.
        unit: Unit for the coordinates and for ``value``.
    """

    @tool("add_sketch_dimension")
    def run() -> tuple[str, dict]:
        pick = R.parse_json_arg(point, "point", list)
        offset = R.parse_json_arg(label_offset, "label_offset", list) if label_offset else None
        data = sketches.add_dimension(SESSION, pick, value, offset, unit, is_angle, CONVERTER)
        return f"Dimension '{data['dimension']}' set; sketch is {data['fully_defined']}.", data

    return run()


# ===========================================================================
# Features
# ===========================================================================


@mcp.tool()
def extrude_feature(
    feature_type: str = "boss",
    depth: float | None = None,
    angle: float = 360.0,
    axis: Any = None,
    path_sketch: str | None = None,
    profiles: Any = None,
    reverse: bool = False,
    through_all: bool = False,
    mid_plane: bool = False,
    up_to_face_index: int | None = None,
    draft_angle: float = 0.0,
    draft_outward: bool = False,
    thickness: float | None = None,
    merge_result: bool = True,
    unit: str | None = None,
) -> str:
    """Turn the active sketch into a 3D feature. The sketch is consumed.

    Args:
        feature_type: ``boss`` (default solid extrusion), ``cut`` (remove material),
            ``revolve``, ``sweep``, ``loft``, or ``thin`` (thin-walled extrusion).
        depth: Depth in ``unit``. Required for a blind or mid-plane boss/cut/thin.
        angle: Revolve angle in degrees. 360 is a full revolve.
        axis: Revolve only -- ``[x1, y1, x2, y2]``, the two endpoints of the
            centreline. It is converted to construction geometry automatically.
        path_sketch: Sweep only -- the path sketch's name. Create the *profile*
            sketch last so it is the active one.
        profiles: Loft only -- ``["Sketch1", "Sketch2", ...]``, at least two.
        reverse: Flip the direction. Needed for a cut or boss sketched on a model
            face where material is on the other side. A null cut is retried in the
            opposite direction automatically, so this is usually optional.
        through_all: Through-all end condition; ``depth`` is ignored.
        mid_plane: Extrude symmetrically about the sketch plane; ``depth`` is the
            **total** width.
        up_to_face_index: Terminate exactly on this face, from
            ``analyze_model(analysis_type='faces')``; ``depth`` is ignored.
        draft_angle: Draft in degrees.
        draft_outward: Draft outward rather than inward.
        thickness: Wall thickness for ``feature_type='thin'``, in ``unit``.
        merge_result: Merge into the existing body rather than making a new one.
        unit: Unit for all lengths.
    """

    @tool("extrude_feature")
    def run() -> tuple[str, dict]:
        axis_values = R.parse_json_arg(axis, "axis", list) if axis else None
        profile_names = R.parse_json_arg(profiles, "profiles", list) if profiles else None
        data = features.extrude_feature(
            SESSION,
            feature_type,
            depth,
            angle=angle,
            axis=axis_values,
            path_sketch=path_sketch,
            profiles=profile_names,
            reverse=reverse,
            through_all=through_all,
            mid_plane=mid_plane,
            up_to_face_index=up_to_face_index,
            draft_angle=draft_angle,
            draft_outward=draft_outward,
            thickness=thickness,
            merge_result=merge_result,
            unit=unit,
            converter=CONVERTER,
        )
        body = data["body"]
        return (
            f"Created {data['feature']} ({data['feature_type']}). "
            f"Body now has {body['faces']} faces, {body['edges']} edges.",
            data,
        )

    return run()


@mcp.tool()
def add_edge_feature(
    feature_type: str,
    size: float,
    edge_indices: Any = None,
    edge_points: Any = None,
    face_indices: Any = None,
    chamfer_type: str = "distance_angle",
    angle: float = 45.0,
    distance2: float | None = None,
    flip: bool = False,
    propagate: bool = True,
    unit: str | None = None,
) -> str:
    """Round or chamfer solid-body edges.

    Selection priority: ``edge_indices`` (robust), then ``face_indices`` (every edge
    of those faces), then ``edge_points``. Get indices from
    ``analyze_model(analysis_type='edges')`` -- coordinate picks cannot disambiguate
    crowded or concave edges.

    Args:
        feature_type: ``fillet`` or ``chamfer``.
        size: Fillet radius, or the chamfer's first-face setback, in ``unit``.
        edge_indices: ``[3, 5, 7]`` from ``analyze_model(edges)``.
        face_indices: Fillet or chamfer every edge of these faces.
        edge_points: ``[[x, y, z], ...]`` points on the target edges.
        chamfer_type: ``distance_angle`` (default), ``distance_distance``, or
            ``equal_distance``.
        angle: Chamfer angle in degrees, for ``distance_angle``.
        distance2: Second-face setback for ``distance_distance``, in ``unit``.
        flip: Swap which face gets which setback.
        propagate: Continue the fillet around tangent edges.
        unit: Unit for ``size`` and ``distance2``.
    """

    @tool("add_edge_feature")
    def run() -> tuple[str, dict]:
        data = features.add_edge_feature(
            SESSION,
            feature_type,
            size,
            edge_indices=R.parse_json_arg(edge_indices, "edge_indices", list) if edge_indices else None,
            edge_points=R.parse_json_arg(edge_points, "edge_points", list) if edge_points else None,
            face_indices=R.parse_json_arg(face_indices, "face_indices", list) if face_indices else None,
            chamfer_type=chamfer_type,
            angle=angle,
            distance2=distance2,
            flip=flip,
            propagate=propagate,
            unit=unit,
            converter=CONVERTER,
        )
        return f"Created {data['feature']} on {data['selected']}.", data

    return run()


@mcp.tool()
def create_rib(
    thickness: float,
    two_sided: bool = True,
    reverse_thickness: bool = False,
    reverse_material: bool = False,
    normal_to_sketch: bool = False,
    draft_angle: float = 0.0,
    unit: str | None = None,
) -> str:
    """Create a rib from the active sketch, which is consumed.

    The profile is **open** geometry -- typically one line whose extensions reach
    existing walls, like an L-bracket's diagonal. SolidWorks extends and thickens
    it. If the chosen material direction has nothing to fill, the opposite is
    retried automatically.

    Args:
        thickness: Rib thickness in ``unit``.
        two_sided: Thicken symmetrically about the sketch.
        reverse_thickness: Single-sided only -- thicken the other side.
        reverse_material: Flip which way the material grows.
        normal_to_sketch: Extrude normal to the sketch rather than parallel to it.
        draft_angle: Draft in degrees.
        unit: Unit for ``thickness``.
    """

    @tool("create_rib")
    def run() -> tuple[str, dict]:
        data = features.create_rib(
            SESSION,
            thickness,
            two_sided=two_sided,
            reverse_thickness=reverse_thickness,
            reverse_material=reverse_material,
            normal_to_sketch=normal_to_sketch,
            draft_angle=draft_angle,
            unit=unit,
            converter=CONVERTER,
        )
        return f"Created rib {data['feature']}.", data

    return run()


@mcp.tool()
def create_shell(
    thickness: float,
    face_indices: Any = None,
    outward: bool = False,
    unit: str | None = None,
) -> str:
    """Hollow the solid to a uniform wall, optionally opening it through faces.

    Args:
        thickness: Wall thickness in ``unit``. It must be less than half the part's
            thinnest section.
        face_indices: Faces to remove, from ``analyze_model(analysis_type='faces')``.
            Omit for a closed hollow body.
        outward: Add the wall outward, growing the part, instead of inward.
        unit: Unit for ``thickness``.
    """

    @tool("create_shell")
    def run() -> tuple[str, dict]:
        data = features.create_shell(
            SESSION,
            thickness,
            face_indices=R.parse_json_arg(face_indices, "face_indices", list) if face_indices else None,
            outward=outward,
            unit=unit,
            converter=CONVERTER,
        )
        return (
            f"Created {data['feature']} ({data['faces_removed']} face(s) removed).",
            data,
        )

    return run()


@mcp.tool()
def create_hole(
    face_index: int,
    position: Any,
    diameter: float,
    depth: float | None = None,
    through_all: bool = False,
    unit: str | None = None,
) -> str:
    """Cut a round hole on a face in one call.

    Simpler than sketching a circle and cut-extruding it, and the result stays a
    recognisable Hole feature, so drawings can auto-generate hole callouts for it.

    Args:
        face_index: Target face, from ``analyze_model(analysis_type='faces')``.
        position: ``[x, y, z]`` hole centre in model coordinates, on that face.
        diameter: Hole diameter in ``unit``.
        depth: Blind depth in ``unit``. Required unless ``through_all``.
        through_all: Cut through the whole body.
        unit: Unit for ``diameter``, ``depth`` and ``position``.
    """

    @tool("create_hole")
    def run() -> tuple[str, dict]:
        data = features.create_hole(
            SESSION,
            face_index,
            R.parse_json_arg(position, "position", list),
            diameter,
            depth=depth,
            through_all=through_all,
            unit=unit,
            converter=CONVERTER,
        )
        return f"Created {data['feature']}.", data

    return run()


@mcp.tool()
def add_reference_geometry(
    geometry_type: str,
    base_plane: str | None = None,
    offset: float = 0.0,
    entity1: str | None = None,
    entity1_type: str = "PLANE",
    entity2: str | None = None,
    entity2_type: str = "PLANE",
    point: Any = None,
    hide: bool = True,
    unit: str | None = None,
    reference_type: str | None = None,
    references: Any = None,
    constraints: Any = None,
    distance: float | None = None,
    angle: float | None = None,
    percent: float | None = None,
    count: int | None = None,
    flip: bool | None = None,
    axis_flip: Any = None,
    rotation: Any = None,
) -> str:
    """Create a reference plane, axis, point or coordinate system.

    A reference axis is required before a circular pattern; offset planes are how
    you sketch away from the default three. In a CAD plan use the ``plane``,
    ``axis``, ``point`` and ``coordinate_system`` ops instead.

    The original arguments make an offset plane, a plane/edge axis and a vertex
    point. Pass ``reference_type`` or ``references`` (or
    ``geometry_type="coordinate_system"``) for everything else. A reference is a
    tree name (``"Front Plane"``, ``"Axis1"``), ``{"face": i}``, ``{"edge": i}``,
    ``{"any_face": i}``, ``{"any_edge": i}`` (indices from ``analyze_model``),
    ``{"segment": i, "sketch": "3DSketch1"}`` or ``{"vertex": [x, y, z]}``.

    Args:
        geometry_type: ``plane``, ``axis`` or ``point``.
        base_plane: Plane only -- the plane to offset from.
        offset: Plane only -- **signed** offset distance in ``unit``. A negative
            value offsets the other way (handled correctly, unlike a raw API call,
            where a negative distance is silently ignored and the new plane lands on
            top of its parent).
        entity1: Axis only -- first plane or edge name.
        entity1_type: ``PLANE`` or ``EDGE``.
        entity2: Axis only -- second plane or edge name.
        entity2_type: ``PLANE`` or ``EDGE``.
        point: Point only -- ``[x, y, z]`` of an existing vertex.
        hide: Hide the created geometry so it does not clutter the view. Selection
            by name still works when hidden.
        unit: Unit for ``offset``, ``distance``, ``point`` and vertex references.
        reference_type: Plane: ``offset``, ``angle``, ``parallel``,
            ``perpendicular``, ``normal_to_curve``, ``midplane``, ``three_point``,
            ``tangent``, ``coincident``, ``live_section``. Axis: ``two_planes``,
            ``edge``, ``cylinder``, ``two_points``, ``point_face``. Point:
            ``arc_center``, ``face_center``, ``on_edge``, ``projection``,
            ``intersection``, ``coordinates`` (at ``point``, anywhere).
        references: One to three references, in constraint order (plane: e.g.
            angle = [plane or face, edge]; coordinate system: each a mapping with
            ``role``: ``origin``, ``x``, ``y`` or ``z``).
        constraints: Plane only -- override the type's constraint per reference:
            ``parallel``, ``perpendicular``, ``coincident``, ``distance``,
            ``angle``, ``tangent``, ``project``, ``midplane``.
        distance: Plane distance constraint, or a point's distance along an edge.
        angle: Angle plane, in degrees.
        percent: ``on_edge`` point position, 0-100 % of the edge length.
        count: ``on_edge``: this many evenly spaced points.
        flip: Plane: flip the first constraint to the other side.
        axis_flip: Coordinate system: ``[x, y, z]`` booleans to reverse axes.
        rotation: Coordinate system at ``point`` (no references): rotation about
            X, Y, Z in degrees (SolidWorks 2021+).
    """

    @tool("add_reference_geometry")
    def run() -> tuple[str, dict]:
        data = features.add_reference_geometry(
            SESSION,
            geometry_type,
            base_plane=base_plane,
            offset=offset,
            entity1=entity1,
            entity1_type=entity1_type,
            entity2=entity2,
            entity2_type=entity2_type,
            point=R.parse_json_arg(point, "point", list) if point else None,
            hide=hide,
            unit=unit,
            converter=CONVERTER,
            reference_type=reference_type,
            references=R.parse_json_arg(references, "references", list) if references else None,
            constraints=R.parse_json_arg(constraints, "constraints", list) if constraints else None,
            distance=distance,
            angle=angle,
            percent=percent,
            count=count,
            flip=flip,
            axis_flip=R.parse_json_arg(axis_flip, "axis_flip", list) if axis_flip else None,
            rotation=R.parse_json_arg(rotation, "rotation", list) if rotation else None,
        )
        return f"Created {data['geometry_type']} '{data['feature']}'.", data

    return run()


@mcp.tool()
def create_pattern(
    pattern_type: str,
    features_list: Any,
    count: int = 2,
    spacing: float | None = None,
    direction: str = "X",
    flip: bool = False,
    count2: int = 1,
    spacing2: float | None = None,
    axis: str | None = None,
    angle: float = 90.0,
    equal_spacing: bool = True,
    plane: str = "Right Plane",
    geometry_pattern: bool = False,
    unit: str | None = None,
) -> str:
    """Repeat features linearly or circularly, or mirror them about a plane.

    Args:
        pattern_type: ``linear``, ``circular`` or ``mirror``.
        features_list: Seed feature names, e.g. ``["Boss-Extrude1"]``. Linear and
            circular use the first; mirror uses all of them.
        count: Instances **including** the seed.
        spacing: Distance between instances in ``unit`` (linear).
        direction: ``X``, ``Y`` or ``Z`` for a linear pattern.
        flip: Pattern toward the negative axis.
        count2: Second-direction count (linear).
        spacing2: Second-direction spacing in ``unit``.
        axis: Circular only -- the reference axis name. Create one first with
            ``add_reference_geometry(geometry_type='axis')``.
        angle: Circular only, in degrees. With ``equal_spacing`` it is the **total**
            spread (360 for a full ring); otherwise the angle **between** instances.
        equal_spacing: See ``angle``.
        plane: Mirror only -- the mirror plane name.
        geometry_pattern: Pattern geometry without re-solving each feature. Faster,
            but fails on some configurations, so it is off by default.
        unit: Unit for ``spacing`` and ``spacing2``.
    """

    @tool("create_pattern")
    def run() -> tuple[str, dict]:
        names = R.parse_json_arg(features_list, "features_list", list)
        data = features.create_pattern(
            SESSION,
            pattern_type,
            features=names,
            count=count,
            spacing=spacing,
            direction=direction,
            flip=flip,
            count2=count2,
            spacing2=spacing2,
            axis=axis,
            angle=angle,
            equal_spacing=equal_spacing,
            plane=plane,
            geometry_pattern=geometry_pattern,
            unit=unit,
            converter=CONVERTER,
        )
        return f"Created {data['pattern_type']} pattern {data['feature']}.", data

    return run()


@mcp.tool()
def set_material(
    material: str,
    library: str = "SolidWorks Materials",
    configuration: str = "",
) -> str:
    """Assign a material to the active part.

    Required before mass or centre-of-gravity figures mean anything.

    Args:
        material: Exact library name. SolidWorks is unforgiving -- ``"1060 Alloy"``
            not ``"Aluminum 1060 Alloy"``; ``"AISI 1020"``; ``"ABS"``.
        library: Material database name.
        configuration: Configuration to apply to. Empty means all of them.
    """

    @tool("set_material")
    def run() -> tuple[str, dict]:
        data = features.set_material(SESSION, material, library, configuration)
        return f"Applied '{data['material']}' from {data['library']}.", data

    return run()


@mcp.tool()
def modify_dimension(
    name: str,
    value: float,
    is_angle: bool = False,
    unit: str | None = None,
) -> str:
    """Drive a named dimension to a new value -- the way to build size variants.

    Pairs with ``analyze_model(analysis_type='features')``, which reports every
    dimension's full name and current value. The effective value is read back after
    rebuilding and flagged if SolidWorks clamped it, since an equation silently
    overriding your value is the failure worth catching immediately.

    Args:
        name: Dimension full name exactly as analysis reports it, e.g.
            ``"D1@Boss-Extrude1@bracket.Part"``.
        value: New value in ``unit``, or degrees when ``is_angle``.
        is_angle: Treat ``value`` as an angle.
        unit: Unit for a length value.
    """

    @tool("modify_dimension")
    def run() -> tuple[str, dict]:
        data = features.modify_dimension(
            SESSION, name, value, is_angle=is_angle, unit=unit, converter=CONVERTER
        )
        note = " (SolidWorks clamped it -- an equation is driving this)" if data["clamped"] else ""
        return f"Set {name} to {value}{note}.", data

    return run()


@mcp.tool()
def edit_feature(
    action: str,
    feature: str | None = None,
    new_name: str | None = None,
    parameters: Any = None,
    unit: str | None = None,
) -> str:
    """Suppress, unsuppress, delete, rename, inspect or modify a feature, or move the
    rollback bar. Works on mates too (they live inside the MateGroup).

    Suppress, delete and rollback all change topology, so face and edge indices
    captured earlier will point elsewhere -- re-run ``analyze_model`` afterwards.

    Args:
        action: ``suppress``, ``unsuppress``, ``delete``, ``rename``,
            ``rollback_to`` (roll the bar to just before ``feature``),
            ``rollback_end``, ``inspect`` (state, error and typed parameters), or
            ``modify`` (change ``parameters`` through the feature definition).
        feature: Exact feature-tree name. Not needed for ``rollback_end``.
        new_name: Required for ``rename``.
        parameters: ``modify`` only. An object of the names ``inspect`` reports,
            e.g. ``{"length": 6}`` for a hem or ``{"ratio_numerator": 2}`` for a
            gear mate. Lengths in ``unit``, angles in degrees.
        unit: Unit for length parameters.
    """

    @tool("edit_feature")
    def run() -> tuple[str, dict]:
        data = features.edit_feature(
            SESSION,
            action,
            feature=feature,
            new_name=new_name,
            parameters=R.parse_json_arg(parameters, "parameters", dict) if parameters else None,
            unit=unit,
            converter=CONVERTER,
        )
        return f"{data['action']} applied to '{feature or 'tree'}'.", data

    return run()


# ===========================================================================
# Sheet metal
# ===========================================================================


@mcp.tool()
def sheet_metal_feature(
    feature_type: str,
    thickness: float | None = None,
    bend_radius: float | None = None,
    k_factor: float = 0.5,
    reverse_thickness: bool = False,
    symmetric_thickness: bool = False,
    edge_index: int | None = None,
    edge_point: Any = None,
    flange_length: float | None = None,
    angle: float = 90.0,
    bend_position: str = "material_inside",
    use_default_radius: bool = False,
    flip: bool = False,
    fixed_face_index: int | None = None,
    fixed_point: Any = None,
    clear_profile: bool = True,
    edge_indices: Any = None,
    options: Any = None,
    unit: str | None = None,
) -> str:
    """Create or modify sheet-metal geometry.

    Args:
        feature_type:
            * ``base_flange`` -- convert the active sketch into the sheet-metal base.
              Needs ``thickness``.
            * ``edge_flange`` -- add a default-profile flange to an edge.
            * ``edge_flange_sketch`` -- step 1 of a custom-profile flange: generate
              the edge-linked profile sketch and leave it open. Returns the sketch's
              measured frame, which you must use when drawing into it.
            * ``edge_flange_finish`` -- step 2: create the flange from the drawn
              profile, using the **same** ``edge_index``.
            * ``sketched_bend`` -- bend about the bend line(s) in the active sketch.
              Needs the fixed face.
            * ``flat_pattern`` -- unfold all bends.
            * ``fold`` -- re-fold.
            * ``hem`` -- hem ``edge_indices``. ``options``: type (open, closed,
              tear_drop, rolled, double), position (inside, outside), reverse,
              length, gap, angle, radius, miter_gap. A double hem that SolidWorks
              does not create (2023) returns ``UNSUPPORTED_CAPABILITY``.
            * ``miter_flange`` -- flange from an open profile sketch (the open
              sketch, or ``options.sketch``) along ``edge_indices``. ``options``:
              sketch, gap, trim_side_bends, start_offset, end_offset.
            * ``swept_flange`` -- sweep a profile sketch along the path edges
              ``edge_indices`` (2021+). ``options``: sketch, reverse,
              material_inside, flatten_along_path.
            * ``tab_and_slot`` -- tabs on one edge, slots in
              ``options.slot_face_index`` (2019+). ``options``: tab_length,
              tab_height, instances, slot_clearance, start_offset, end_offset,
              reverse. Where the tab edge cannot be set through the API (2023)
              it returns ``UNSUPPORTED_CAPABILITY``.
            * ``forming_tool`` -- place ``options.path`` on ``options.face_index``.
              ``options``: rotation (degrees), configuration, link_to_part.
            * ``vent`` -- not available: the SolidWorks API cannot create vents.
              Returns ``UNSUPPORTED_CAPABILITY``.
            Delete, suppress or rename any of these with ``edit_feature``.
        thickness: Sheet thickness in ``unit`` (base flange).
        bend_radius: Bend radius in ``unit``. Defaults to the sheet thickness.
        k_factor: Bend-allowance K-factor.
        reverse_thickness: Thicken to the opposite side of the sketch plane. This
            also sets the sheet's intrinsic orientation, which later bends fold
            against -- when reproducing an existing part, match its flag.
        symmetric_thickness: Thicken both ways about the sketch plane.
        edge_index: Attach edge, from ``analyze_model(analysis_type='edges')``.
            **Preferred** over ``edge_point``.
        edge_point: ``[x, y, z]`` on the attach edge.
        flange_length: Edge flange length in ``unit``.
        angle: Bend angle in degrees.
        bend_position: ``material_inside`` (default), ``material_outside``,
            ``bend_outside``, ``centerline`` or ``bend_sharp``.
        use_default_radius: Use the sheet's default bend radius.
        flip: Reverse the bend direction.
        fixed_face_index: Sketched bend -- the face that stays put, from
            ``analyze_model(analysis_type='faces')``.
        fixed_point: ``[x, y, z]`` on the fixed face.
        clear_profile: ``edge_flange_sketch`` only -- wipe the generated default
            rectangle so you can draw a custom outline.
        edge_indices: Edge indices (list) for hem, miter_flange, swept_flange and
            tab_and_slot.
        options: Per-type settings object (see ``feature_type``). Lengths in
            ``unit``, angles in degrees. Unknown keys are rejected.
        unit: Unit for all lengths.
    """

    @tool("sheet_metal_feature")
    def run() -> tuple[str, dict]:
        data = sheetmetal.sheet_metal_feature(
            SESSION,
            feature_type,
            thickness=thickness,
            bend_radius=bend_radius,
            k_factor=k_factor,
            reverse_thickness=reverse_thickness,
            symmetric_thickness=symmetric_thickness,
            edge_index=edge_index,
            edge_point=R.parse_json_arg(edge_point, "edge_point", list) if edge_point else None,
            flange_length=flange_length,
            angle=angle,
            bend_position=bend_position,
            use_default_radius=use_default_radius,
            flip=flip,
            fixed_face_index=fixed_face_index,
            fixed_point=R.parse_json_arg(fixed_point, "fixed_point", list) if fixed_point else None,
            clear_profile=clear_profile,
            edge_indices=R.parse_json_arg(edge_indices, "edge_indices", list) if edge_indices else None,
            options=R.parse_json_arg(options, "options", dict) if options else None,
            unit=unit,
            converter=CONVERTER,
        )
        label = data.get("feature") or data.get("sketch")
        return f"{data['feature_type']}: {label}.", data

    return run()


# ===========================================================================
# Appearance, scene, decals, render
# ===========================================================================


@mcp.tool()
def appearance(
    action: str,
    target: str = "part",
    index: int | None = None,
    name: str | None = None,
    color: Any = None,
    transparency: float = 0.0,
    p2m: str | None = None,
) -> str:
    """Apply, read, remove, copy or paste appearances (colours and .p2m materials).

    Args:
        action: ``apply`` (needs ``color`` or ``p2m``), ``read``, ``remove``
            (part colour, or ``.p2m`` materials when ``p2m`` is given; ``""`` = all),
            ``copy`` / ``paste`` (SolidWorks' own appearance clipboard).
        target: ``part`` (default), ``face``, ``body``, ``feature`` or ``component``.
        index: Face or body index from ``analyze_model``.
        name: Feature or component name.
        color: ``[r, g, b]`` 0-255 or ``"#rrggbb"``. Read back after applying.
        transparency: 0-1 with ``color``.
        p2m: A ``.p2m`` appearance file; needs a face, body, feature or component.
    """

    @tool("appearance")
    def run() -> tuple[str, dict]:
        data = rendering.appearance(
            SESSION,
            action,
            target=target,
            index=index,
            name=name,
            color=color,
            transparency=transparency,
            p2m=p2m,
        )
        return f"appearance {data['action']} on {data.get('target', 'model')}.", data

    return run()


@mcp.tool()
def scene(
    element: str,
    action: str,
    name: str | None = None,
    new_name: str | None = None,
    settings: Any = None,
    file_path: str | None = None,
    unit: str | None = None,
) -> str:
    """Read and change the scene, lights, cameras and display states.

    Args:
        element / action:
            * ``scene``: ``read``, ``update`` (settings: background_type none|plain|
              graduated|image|environment|color, background_top_color,
              background_bottom_color, background_image, environment_image,
              environment_rotation, floor_alignment view|xy|yz|zx, floor_offset,
              floor_width, floor_depth, floor_rotation, floor_reflections,
              floor_shadows, floor_auto_size), ``apply_file`` (a ``.p2s`` file).
            * ``light``: ``list``, ``add`` (``name``; settings: type ambient|spot|
              point|directional, color, x, y, z, ambient, diffuse, specular),
              ``delete`` (``name``).
            * ``camera``: ``list``, ``add`` / ``update`` (settings: id for update,
              type aimed|floating, position [x, y, z] in ``unit``). The field of
              view is read-only in the API.
            * ``display_state``: ``list``, ``create``, ``apply``, ``delete``,
              ``rename`` (``name``, ``new_name``).
        settings: Object of settings for update/add. Colours are [r, g, b].
        file_path: ``.p2s`` scene file for ``apply_file``.
        unit: Unit for camera positions.
    """

    @tool("scene")
    def run() -> tuple[str, dict]:
        data = rendering.scene(
            SESSION,
            element,
            action,
            name=name,
            new_name=new_name,
            settings=R.parse_json_arg(settings, "settings", dict) if settings else None,
            file_path=file_path,
            unit=unit,
            converter=CONVERTER,
        )
        return f"{data['element']} {data['action']}.", data

    return run()


@mcp.tool()
def decal(
    action: str,
    decal_id: int | None = None,
    image: str | None = None,
    face_indices: Any = None,
    settings: Any = None,
) -> str:
    """Create, list, read, update and delete decals.

    Args:
        action: ``create`` (``image`` + ``face_indices``), ``list``, ``read``,
            ``update`` (``settings``), ``delete``.
        decal_id: Decal id from ``list`` (read/update/delete).
        image: Image file for ``create``.
        face_indices: Face indices from ``analyze_model(faces)``.
        settings: hidden, mask_type (none|image|selective_color|image_alpha),
            mask_file, mask_invert.
    """

    @tool("decal")
    def run() -> tuple[str, dict]:
        data = rendering.decal(
            SESSION,
            action,
            decal_id=decal_id,
            image=image,
            face_indices=R.parse_json_arg(face_indices, "face_indices", list) if face_indices else None,
            settings=R.parse_json_arg(settings, "settings", dict) if settings else None,
        )
        return f"decal {data['action']}.", data

    return run()


@mcp.tool()
def render(
    action: str,
    settings: Any = None,
    output_path: str | None = None,
    width: int = 0,
    height: int = 0,
    job_id: str | None = None,
) -> str:
    """PhotoView 360 rendering (SOLIDWORKS 2018-2023 with the add-in and a Premium
    licence; PhotoView 360 was retired after 2023 SP5).

    Args:
        action: ``get_settings``, ``configure`` (``settings``: width, height,
            format png|jpeg|bmp|tif|hdr|targa|exr, preview_quality /
            final_quality good|better|best|maximum, default_image_path,
            reflections, refractions), ``preview`` (integrated preview),
            ``final`` (with ``output_path``: a background job, returns ``job_id``;
            without: opens the final-render window), ``status`` (``job_id``) or
            ``cancel`` (``job_id`` for a queued file job; otherwise aborts a UI
            render).
        output_path: Image file for ``final``.
        width / height: Pixels for ``final``; 0 uses the configured size.
        job_id: For ``status`` and ``cancel``.

    A running file render occupies SolidWorks: other tools wait until it is done.
    """
    try:
        if action == "status":
            return R.ok("render", "render job status.", rendering.job_status(job_id))
        if action == "cancel" and job_id:
            return R.ok("render", "render job cancelled.", rendering.cancel_job(job_id))
        SESSION.ensure()
        data = SESSION.com.call(
            rendering.render,
            SESSION,
            action,
            settings=R.parse_json_arg(settings, "settings", dict) if settings else None,
            output_path=output_path,
            width=width,
            height=height,
        )
        # No document-state snapshot here: it would queue behind a started render.
        return R.ok("render", f"render {data['action']}.", data)
    except BaseException as exc:  # noqa: BLE001 - every failure is reported
        return R.from_exception("render", exc)


# ===========================================================================
# Add-ins
# ===========================================================================


@mcp.tool()
def add_addin(identifier: str, load_at_startup: bool | None = None) -> str:
    """Load a registered SolidWorks add-in into the running session.

    Args:
        identifier: The add-in's GUID, its exact title (as ``get_solidworks_info``
            lists it) or its DLL path.
        load_at_startup: Not changed by this server: passing it returns
            ``REQUIRES_USER_ACTION`` with the manual steps, because it means
            writing the registry.
    """

    @tool("add_addin")
    def run() -> tuple[str, dict]:
        data = addins.add_addin(SESSION, identifier, load_at_startup=load_at_startup)
        return f"Loaded add-in {data['title'] or data['dll']} ({data['result']}).", data

    return run()


@mcp.tool()
def remove_addin(identifier: str, unregister: bool = False) -> str:
    """Unload an add-in from the running session. Never unregisters it.

    Args:
        identifier: GUID, exact title or DLL path.
        unregister: Unloading is all this tool does. ``unregister=true`` returns
            ``REQUIRES_USER_ACTION`` with the manual uninstall steps; no registry
            or file is changed.
    """

    @tool("remove_addin")
    def run() -> tuple[str, dict]:
        data = addins.remove_addin(SESSION, identifier, unregister=unregister)
        return f"Unloaded add-in {data['title'] or data['dll']}.", data

    return run()


# ===========================================================================
# Drawings
# ===========================================================================


@mcp.tool()
def create_drawing_view(
    view_type: str,
    position: Any = None,
    scale: float | None = None,
    model_path: str | None = None,
    display_mode: str | None = None,
    configuration: str | None = None,
    hide_bend_lines: bool = False,
    flip: bool = False,
    section_line: Any = None,
    section_edge_point: Any = None,
    label: str = "A",
    unit: str | None = None,
) -> str:
    """Place a view on the active drawing sheet.

    The referenced model must be saved to disk -- views resolve by file path.

    Args:
        view_type: A projection (``front``, ``back``, ``left``, ``right``, ``top``,
            ``bottom``, ``isometric``, ``trimetric``, ``dimetric``, ``current``);
            ``flat_pattern`` for the unfolded sheet-metal blank (the correct way to
            detail sheet metal); or ``section`` to expose internal features as
            dimensionable edges.
        position: ``[x, y]`` on the sheet in ``unit``. Defaults to 100, 100.
        scale: View scale. Inherits the sheet's when omitted.
        model_path: Part or assembly path. Auto-detects the first saved open model.
        display_mode: ``wireframe``, ``hlv``, ``hlr``, ``shaded``, ``shaded_edges``.
            Omitted gives the drafting default: hidden-lines-visible for
            orthographic views, document default for isometric.
        configuration: Model configuration to show.
        hide_bend_lines: Flat pattern only.
        flip: Mirror a flat pattern, or reverse a section's cut direction.
        section_line: Section only -- ``[x1, y1, x2, y2]``. Use this to cut through
            a pocket's interior where no edge exists.
        section_edge_point: Section only -- ``[x, y]`` on an existing projected edge
            to cut along.
        label: Section letter, e.g. ``"A"`` gives "SECTION A-A".
        unit: Unit for all sheet coordinates.
    """

    @tool("create_drawing_view")
    def run() -> tuple[str, dict]:
        data = drawings.add_view(
            SESSION,
            view_type,
            position=R.parse_json_arg(position, "position", list) if position else None,
            scale=scale,
            model_path=model_path,
            display_mode=display_mode,
            configuration=configuration,
            hide_bend_lines=hide_bend_lines,
            flip=flip,
            section_line=R.parse_json_arg(section_line, "section_line", list) if section_line else None,
            section_edge_point=R.parse_json_arg(section_edge_point, "section_edge_point", list)
            if section_edge_point
            else None,
            label=label,
            unit=unit,
            converter=CONVERTER,
        )
        return f"Added {data['view_type']} view '{data['view']}'.", data

    return run()


@mcp.tool()
def annotate_drawing(
    action: str,
    all_views: bool = True,
    include_unmarked: bool = False,
    eliminate_duplicates: bool = True,
    include_slots: bool = True,
    extended_lines: bool = True,
    point: Any = None,
    value: float | None = None,
    label_offset: Any = None,
    text: str | None = None,
    unit: str | None = None,
) -> str:
    """Annotate the active drawing.

    Args:
        action:
            * ``model_dimensions`` -- pull the model's own driving dimensions into
              the views. **The robust default**: correctly placed, no coordinate
              picking, values guaranteed to match the model.
            * ``center_marks`` -- auto-place centre marks with centrelines on every
              hole and slot in every view.
            * ``hole_callout`` -- a callout on the hole nearest ``point``.
            * ``dimension`` -- a dimension on the projected edge nearest ``point``.
            * ``note`` -- free text at ``point``.
        all_views: ``model_dimensions`` -- insert into every view.
        include_unmarked: ``model_dimensions`` -- also insert dimensions not marked
            for drawing. Noisier but complete; try it when the default inserts zero.
        eliminate_duplicates: ``model_dimensions`` -- do not repeat a dimension
            across views.
        include_slots: ``center_marks`` -- also mark linear and arc slots.
        extended_lines: ``center_marks`` -- full centrelines rather than a small cross.
        point: ``[x, y]`` sheet coordinates, for the picking actions.
        value: ``dimension`` -- the value to drive to, in ``unit``.
        label_offset: ``dimension`` -- ``[dx, dy]`` for the label.
        text: ``note`` -- the note text.
        unit: Unit for sheet coordinates and ``value``.
    """

    @tool("annotate_drawing")
    def run() -> tuple[str, dict]:
        data = drawings.annotate(
            SESSION,
            action,
            all_views=all_views,
            include_unmarked=include_unmarked,
            eliminate_duplicates=eliminate_duplicates,
            include_slots=include_slots,
            extended_lines=extended_lines,
            point=R.parse_json_arg(point, "point", list) if point else None,
            value=value,
            label_offset=R.parse_json_arg(label_offset, "label_offset", list) if label_offset else None,
            text=text,
            unit=unit,
            converter=CONVERTER,
        )
        counted = data.get("inserted", data.get("center_marks"))
        return (
            f"{data['action']}" + (f": {counted} placed." if counted is not None else " applied."),
            data,
        )

    return run()


@mcp.tool()
def analyze_drawing(include_geometry: bool = False) -> str:
    """Read the active drawing's views, dimensions and optionally projected geometry.

    Use it to verify a produced drawing's dimensions match the model, or to
    reverse-engineer a part from its drawing.

    Args:
        include_geometry: Also return each view's projected 2D primitives, in
            model-scale metres centred on the view.
    """

    @tool("analyze_drawing")
    def run() -> tuple[str, dict]:
        data = drawings.analyze_drawing(SESSION, include_geometry, CONVERTER)
        return (
            f"{data['view_count']} view(s), {data['dimension_count']} dimension(s).",
            data,
        )

    return run()


# ===========================================================================
# Assemblies
# ===========================================================================


@mcp.tool()
def insert_component(
    file_path: str,
    position: Any = None,
    configuration: str | None = None,
    fixed: bool | None = None,
    transform: Any = None,
    unit: str | None = None,
) -> str:
    """Insert a component into the active assembly.

    Args:
        file_path: Part or sub-assembly file to insert.
        position: ``[x, y, z]`` in ``unit`` where the component's bounding-box
            centre is placed (not its origin), as ``AddComponent5`` does. Defaults
            to the assembly origin.
        configuration: Referenced configuration name.
        fixed: Fix or float the instance explicitly. Worth passing -- SolidWorks
            auto-fixes the first component in some flows, so this makes the state
            deterministic.
        transform: Full placement as 13 numbers -- 3x3 rotation row-major, then
            translation xyz in **metres**, then scale. Needed for arbitrary
            rotations; overrides ``position``.
        unit: Unit for ``position``.
    """

    @tool("insert_component")
    def run() -> tuple[str, dict]:
        data = assemblies.insert_component(
            SESSION,
            file_path,
            position=R.parse_json_arg(position, "position", list) if position else None,
            configuration=configuration,
            fixed=fixed,
            transform=R.parse_json_arg(transform, "transform", list) if transform else None,
            unit=unit,
            converter=CONVERTER,
        )
        return (
            f"Inserted '{data['component']}' "
            f"({'fixed' if data['fixed'] else 'floating'}); "
            f"{data['component_count']} component(s) total.",
            data,
        )

    return run()


@mcp.tool()
def add_mate(
    mate_type: str,
    entity_a: Any,
    entity_b: Any,
    alignment: str = "closest",
    flip: bool = False,
    value: float | None = None,
    entities: Any = None,
    options: Any = None,
    unit: str | None = None,
) -> str:
    """Mate two component entities in the active assembly.

    Entity selection is index-based, from
    ``analyze_assembly(analysis_type='faces'|'edges', component=...)``. Coordinate
    picking is not offered: components overlap in space, so a point that looks
    unambiguous routinely resolves to the wrong body.

    Args:
        mate_type: Standard: ``coincident``, ``concentric``, ``perpendicular``,
            ``parallel``, ``tangent``, ``distance``, ``angle``, ``lock``.
            Advanced and mechanical (CreateMateData; 2018+ for ``symmetric``,
            ``width``, ``profile_center``, ``linear_coupler``, 2019+ for the rest):
            ``symmetric``, ``width``, ``gear``, ``cam``, ``slot``, ``hinge``,
            ``rack_pinion``, ``screw``, ``universal_joint``, ``profile_center``,
            ``linear_coupler``. ``path`` returns ``UNSUPPORTED_CAPABILITY``.
        entity_a: ``{"component": "Shaft-1", "kind": "face", "index": 3}``.
            ``kind`` is ``face`` (default) or ``edge``.
        entity_b: Side B, same shape.
        alignment: ``aligned``, ``anti_aligned`` or ``closest`` (default).
        flip: Flip the mate (standard mates).
        value: Distance in ``unit`` for a distance mate, or degrees for an angle mate.
        entities: More entities after A and B, same shape. A ``hinge`` takes four
            (the concentric pair, then the coincident pair) or six (plus the angle
            pair, needed for its angle options). A ``width`` mate takes A and B as
            the width faces, then the tab: two faces (or one cylinder). A ``cam``
            takes the cam face first: one face of a closed chain of tangent faces.
        options: Advanced and mechanical mates only. symmetric: plane (required;
            an assembly plane such as "Right Plane"). width: distance_from_end,
            percent_from_end or free (default centred), flip_dimension. gear: ratio_numerator,
            ratio_denominator, reverse. slot: flip. hinge: angle, min_angle,
            max_angle (degrees; need the angle pair; a hinge whose angle does not
            read back is removed and reported as ``UNSUPPORTED_CAPABILITY``, as on
            2023). rack_pinion: pitch_diameter, reverse. screw:
            revolution_value, reverse. profile_center: offset, flip_dimension,
            lock_rotation. linear_coupler: ratio_numerator, ratio_denominator,
            reverse.
        unit: Unit for a distance value.

    Returns:
        The mate name plus both components' resulting transforms, so you can confirm
        the mate positioned things as intended rather than solving to a different
        valid configuration.
    """

    @tool("add_mate")
    def run() -> tuple[str, dict]:
        data = assemblies.add_mate(
            SESSION,
            mate_type,
            R.parse_json_arg(entity_a, "entity_a", dict),
            R.parse_json_arg(entity_b, "entity_b", dict),
            alignment=alignment,
            flip=flip,
            value=value,
            entities=R.parse_json_arg(entities, "entities", list) if entities else None,
            options=R.parse_json_arg(options, "options", dict) if options else None,
            unit=unit,
            converter=CONVERTER,
        )
        return f"Added {data['mate_type']} mate '{data['mate']}'.", data

    return run()


@mcp.tool()
def analyze_assembly(analysis_type: str = "components", component: str | None = None) -> str:
    """Read the active assembly without modifying it.

    Args:
        analysis_type:
            * ``components`` -- top-level occurrences with path, configuration,
              fixed and suppressed state, and the full 13-number transform.
            * ``components_flat`` -- leaf occurrences across all nesting levels.
            * ``mates`` -- mates in creation order with type, alignment and SI value.
            * ``mate_diagnostics`` -- per-mate status (ok, warning, error,
              suppressed) with the error name, plus the rebuild error count.
              Redundant mates show up as ``MateOverdefined``.
            * ``faces`` / ``edges`` -- that component's entities with the stable
              indices ``add_mate`` consumes. Requires ``component``. Coordinates are
              component-local; the component transform is included for mapping.
        component: Component instance name, e.g. ``"Shaft-1"``. Required for
            ``faces`` and ``edges``.
    """

    @tool("analyze_assembly")
    def run() -> tuple[str, dict]:
        data = assemblies.analyze_assembly(SESSION, analysis_type, component=component, converter=CONVERTER)
        counts = {k: v for k, v in data.items() if k.endswith("_count")}
        return f"{analysis_type}: " + ", ".join(f"{v} {k[:-6]}" for k, v in counts.items()), data

    return run()


@mcp.tool()
def exploded_view(
    action: str,
    name: str | None = None,
    configuration: str | None = None,
    components: Any = None,
    direction: Any = None,
    distance: float | None = None,
    angle: float = 0.0,
    reverse: bool = False,
    step: str | None = None,
    parameters: Any = None,
    unit: str | None = None,
) -> str:
    """Create, read, update and delete exploded views of the active assembly.

    Args:
        action: ``create``, ``list``, ``inspect`` (steps of ``name``), ``add_step``,
            ``modify_step``, ``delete_step``, ``delete`` (removes every step; the
            API cannot remove the empty view itself), ``show`` or ``collapse``.
        name: Exploded view name, from ``list``. Needed except for create/list.
        configuration: Defaults to the active configuration.
        components: ``add_step``: component instance names, e.g. ``["Lid-1"]``.
        direction: ``add_step``: the entity giving the direction,
            ``{"component": "Base-1", "kind": "edge", "index": 4}`` (indices from
            ``analyze_assembly(edges|faces)``).
        distance: ``add_step``: explode distance in ``unit``.
        angle: ``add_step``: rotation in degrees.
        reverse: ``add_step``: reverse the direction.
        step: Step name for ``modify_step`` / ``delete_step``.
        parameters: ``modify_step``: distance, angle, reverse_direction,
            reverse_rotation. Values are read back; unapplied ones are an error.
        unit: Unit for lengths.
    """

    @tool("exploded_view")
    def run() -> tuple[str, dict]:
        data = exploded.exploded_view(
            SESSION,
            action,
            name=name,
            configuration=configuration,
            components=R.parse_json_arg(components, "components", list) if components else None,
            direction=R.parse_json_arg(direction, "direction", dict) if direction else None,
            distance=distance,
            angle=angle,
            reverse=reverse,
            step=step,
            parameters=R.parse_json_arg(parameters, "parameters", dict) if parameters else None,
            unit=unit,
            converter=CONVERTER,
        )
        return f"exploded_view {data['action']}: {data.get('view') or data.get('views')}.", data

    return run()


@mcp.tool()
def save_body_as_part(body_index: int, file_path: str) -> str:
    """Extract one body of a multibody part into its own part file.

    The missing half of flattened-assembly reconstruction: a structured assembly STEP
    with no per-part files imports as one multibody part, and each body must become a
    referenced part file before an assembly can be rebuilt. Geometry keeps the source
    coordinates, so placements survive.

    Args:
        body_index: Body index from ``analyze_model(analysis_type='bodies')``.
        file_path: Target ``.sldprt`` path. Parent directories are created.
    """

    @tool("save_body_as_part")
    def run() -> tuple[str, dict]:
        data = assemblies.save_body_as_part(SESSION, body_index, file_path)
        return f"Saved body {body_index} to {data['path']}.", data

    return run()


# ===========================================================================
# Analysis
# ===========================================================================


@mcp.tool()
def analyze_model(
    analysis_type: str = "summary",
    name: str | None = None,
    near: Any = None,
    limit: int | None = None,
    axis: Any = None,
    unit: str | None = None,
    select: Any = None,
) -> str:
    """Inspect the active part. Never modifies anything.

    This is the source of the **stable indices** every selection-based tool consumes.

    Args:
        analysis_type:
            * ``summary`` (default) -- topology, volume, mass, bounding box and
              material in one cheap call. Start here.
            * ``mass_properties`` -- volume, area, mass, centre of gravity.
            * ``geometry`` -- body, face, edge and vertex counts.
            * ``bodies`` -- per-body counts, volume, area, centroid.
            * ``faces`` -- every face with index ``i``; planar faces carry a normal,
              area and a point. Feed ``i`` to ``create_sketch(face_index=...)`` or
              ``extrude_feature(up_to_face_index=...)``.
            * ``edges`` -- every edge with index ``i``, endpoints, midpoint, length.
              Feed ``i`` to ``add_edge_feature(edge_indices=[...])``.
            * ``any_faces`` / ``any_edges`` -- the same over solid *and* surface
              bodies (solid first, so solid indices match ``faces``/``edges``).
            * ``features`` -- the feature tree with types, suppression states and
              driving dimensions. The source of the names ``modify_dimension`` needs.
            * ``sketch`` -- one sketch's full geometry. Requires ``name``.
            * ``configurations`` -- configuration names and the active one.
        name: Sketch name, for ``analysis_type='sketch'``.
        near: ``[x, y, z]`` -- faces and edges only: return just the entities nearest
            this point, annotated with distance. Turns a 5000-face import into a few
            relevant candidates.
        limit: With ``near``, keep only the closest ``limit`` entities.
        axis: ``[x, y, z]`` -- faces and edges only: keep only entities roughly
            parallel to this direction.
        unit: Unit for ``near`` and reported display lengths.
        select: a semantic selector, the same one CAD plans use, e.g.
            ``{"of": "Boss-Extrude1", "select": "top"}`` or
            ``{"type": "cylindrical", "radius": 5, "count": "all"}``. ``of`` is a
            feature tree name. Works with ``faces``, ``edges``, ``any_faces``,
            ``any_edges``, ``bodies`` and ``segments`` (``of`` names the sketch).
            Returns just the matching indices; an ambiguous match is an error that
            lists the candidates.
    """

    @tool("analyze_model")
    def run() -> tuple[str, dict]:
        if select:
            data = analysis.select_entities(
                SESSION,
                analysis_type,
                R.parse_json_arg(select, "select", dict),
                unit=unit,
                converter=CONVERTER,
            )
            return f"{analysis_type}: {len(data['indices'])} match(es) {data['indices']}", data
        data = analysis.analyze_model(
            SESSION,
            analysis_type,
            name=name,
            near=R.parse_json_arg(near, "near", list) if near else None,
            limit=limit,
            axis=R.parse_json_arg(axis, "axis", list) if axis else None,
            unit=unit,
            converter=CONVERTER,
        )
        counts = {k: v for k, v in data.items() if k.endswith("_count")}
        headline = ", ".join(f"{v} {k[:-6]}" for k, v in counts.items()) or analysis_type
        return f"{analysis_type}: {headline}", data

    return run()


@mcp.tool()
def get_selection() -> str:
    """Report what the user currently has selected in the SolidWorks window.

    The bridge between a human pointing at geometry and a tool call: each selected
    face or edge is mapped to the **same stable index** ``analyze_model`` reports, so
    "fillet this edge" becomes ``add_edge_feature(edge_indices=[i])``.

    Read-only, and it does not clear the selection -- but call it *before* any tool
    that does (``create_sketch``, ``add_edge_feature``, any cut).
    """

    @tool("get_selection")
    def run() -> tuple[str, dict]:
        data = analysis.get_selection(SESSION)
        return f"{data['selected_count']} entity(ies) selected.", data

    return run()


@mcp.tool()
def compare_documents(
    document_a: str,
    document_b: str,
    volume_tolerance_percent: float = 1.0,
    area_tolerance_percent: float = 1.0,
) -> str:
    """Objectively compare two parts or assemblies.

    The verification half of any rebuild workflow: prove a rebuilt part matches the
    original instead of eyeballing it. Each argument is either a file path (opened
    from disk) or the title of an already-open document, so unsaved rebuilds compare
    too.

    Args:
        document_a: Reference document -- deltas are relative to it.
        document_b: Candidate document.
        volume_tolerance_percent: Volume delta allowed for a pass.
        area_tolerance_percent: Surface-area delta allowed for a pass.
    """

    @tool("compare_documents")
    def run() -> tuple[str, dict]:
        before = _open_titles()
        try:
            data = analysis.compare_documents(
                SESSION,
                document_a,
                document_b,
                volume_tolerance_percent=volume_tolerance_percent,
                area_tolerance_percent=area_tolerance_percent,
            )
        finally:
            closed = _close_opened_since(before)
        if closed:
            data["closed_after_compare"] = closed
        return (
            f"{'PASS' if data['passed'] else 'FAIL'} -- topology "
            f"{'matches' if data['topology_matches'] else 'differs'}, "
            f"volume delta {data['volume_delta_percent']}%.",
            data,
        )

    return run()


# ===========================================================================
# Scripting
# ===========================================================================


@mcp.tool()
def execute_python(code: str) -> str:
    """Run Python against the live SolidWorks COM objects.

    Advanced escape hatch for API operations or queries not covered by the tools
    or CAD DSL. Prefer ``execute_cad_plan`` for multi-step supported workflows.
    This runs arbitrary Python with server-process privileges and has no plan
    checkpoint or resume support. It runs on the same apartment-threaded COM thread
    as every other call, so the full API surface behaves as it does inside the tools.

    Available names: ``sw`` (the application), ``doc`` (the active document),
    ``session``, ``compat`` (use ``compat.pm(obj, "GetTitle")`` for
    version-portable attribute access, plus ``invoke_first`` and ``iter_features``),
    ``sel`` (selection and topology helpers such as ``sel.flatten_faces(doc)``),
    ``enums``, ``units``, ``uc`` (a unit converter), ``math``, ``json``, ``os``.

    Set a ``result`` variable or just ``print`` -- both come back.

    Args:
        code: Python source to execute.

    Example::

        faces = sel.flatten_faces(doc)
        result = [{"i": i, "area": compat.pm(f, "GetArea")} for i, f in enumerate(faces)]
    """

    @tool("execute_python")
    def run() -> tuple[str, dict]:
        data = scripting.execute_python(SESSION, code, CONVERTER)
        return "Script completed.", data

    return run()


@mcp.tool()
def run_macro(file_path: str, module: str, procedure: str = "main") -> str:
    """Run an existing SolidWorks macro (``.swp``, ``.swb`` or ``.dll``).

    Lets accumulated VBA macro work stay usable from an agent instead of needing a
    rewrite.

    Args:
        file_path: Absolute path to the macro file.
        module: Module name inside the macro. For a text macro (``.swb``) it is the file
            name without the extension (live-verified on 2023).
        procedure: Procedure to call.
    """

    @tool("run_macro")
    def run() -> tuple[str, dict]:
        data = scripting.run_macro(SESSION, file_path, module, procedure)
        return f"Ran {module}.{procedure}.", data

    return run()


# ===========================================================================
# CAD plans (the YAML DSL)
# ===========================================================================


def _compact(payload: dict) -> str:
    """Compact JSON for the plan tools, whose whole point is saving tokens."""
    return json.dumps(payload, separators=(",", ":"), default=str, ensure_ascii=False)


@mcp.tool()
def inspect_cad_plan(plan: Any, verbose: bool = False) -> str:
    """Check a CAD plan without touching SolidWorks.

    Parses and validates the plan, resolves parameters and units, and reports the
    execution order, dependencies and every problem found (all of them, with their
    location such as ``features[2].depth``). Use it before ``execute_cad_plan``.

    Args:
        plan: The plan as a YAML (or JSON) string, an object, or the path of a
            ``.yaml``/``.yml``/``.json`` file. A top-level ``documents:`` list makes it a
            **project** (parts, assemblies and drawings in one plan, with ``@doc``
            references, families and industry-standard naming); the report then
            includes the resolved layout and every file path. See docs/dsl.md.
            Minimal example::

                version: 1
                units: mm
                features:
                  - {id: s1, op: sketch, plane: front,
                     entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}
                  - {id: base, op: extrude, profile: s1, depth: 10}

        verbose: Also return the normalized features (SI values) and the exact ops
            calls each feature compiles to.
    """
    try:
        raw, base_dir = dsl_project.load_source(plan)
        if dsl_project.is_project(raw):
            report = dsl_project.inspect_project(raw, base_dir, verbose)
            if report["valid"]:
                message = (
                    f"Project is valid: {len(report['documents'])} documents, {report['calls']} ops calls, "
                    f"layout {report['layout']['source']} at {report['layout']['root']}."
                )
            else:
                message = f"Project is invalid: {len(report['problems'])} problem(s)."
            return R.ok("inspect_cad_plan", message, report)
        report = dsl.inspect(raw, verbose)
    except BaseException as exc:  # noqa: BLE001
        return R.from_exception("inspect_cad_plan", exc)
    if report["valid"]:
        message = f"Plan is valid: {len(report['order'])} features, {report['calls']} ops calls."
    else:
        message = f"Plan is invalid: {len(report['problems'])} problem(s)."
    return R.ok("inspect_cad_plan", message, report)


@mcp.tool()
def execute_cad_plan(
    plan: Any,
    dry_run: bool = False,
    verify: bool = True,
    resume_from: str | None = None,
    verbose: bool = False,
) -> str:
    """Build parts, assemblies and drawings from a YAML CAD plan in one call.

    The default route for any multi-step modeling: one call instead of one per
    feature. ``plan`` may be a single-document plan, a **project** (top-level
    ``documents:``: several parts, assemblies and drawings, ordered by their
    ``@doc`` references, saved with industry-standard names, closed when no
    longer needed), or a path to either. ``describe_cad_ops`` lists every op.

    Each feature runs as one step through the same code the individual tools use;
    created features are renamed to their plan ``id``. On failure the run stops,
    keeps what was built (no rollback) and returns
    ``{ok: false, status: "partial", completed, failed, error: {code, hint}}``
    plus an ``execution_id`` to resume from after fixing the cause.

    Args:
        plan: The plan or project (YAML/JSON string, object, or file path), as for
            ``inspect_cad_plan``.
        dry_run: Validate and compile only; SolidWorks is not touched.
        verify: After the run, rebuild and check errors, that every feature is
            present, and the plan's ``verification.expect`` (bodies, volume).
        resume_from: An ``execution_id`` from an earlier partial run of the *same*
            plan (a project's id starts with ``prj-``). The model is inspected first:
            completed steps are skipped, a step that timed out is adopted if it finished.
        verbose: Add per-step API signatures, timings and the document.
    """
    try:
        raw, base_dir = dsl_project.load_source(plan)
        if dsl_project.is_project(raw) or is_project_execution(resume_from):
            return _execute_project(raw, base_dir, dry_run, verify, resume_from, verbose)
        ir, steps = dsl.prepare(raw)
        if dry_run:
            payload: dict = {
                "ok": True,
                "op": "execute_cad_plan",
                "status": "dry_run",
                "plan_id": ir.plan_id,
                "order": list(ir.order),
                "calls": sum(len(step.calls) for step in steps),
            }
            if ir.warnings:
                payload["warnings"] = list(ir.warnings)
            if verbose:
                payload["compiled"] = [step.describe() for step in steps]
            return _compact(payload)
        SESSION.ensure()
        memory = _memory_check("execute_cad_plan")
        with RUN_LOCK:
            result = RUNNER.run(ir, steps, verify=verify, resume_from=resume_from, verbose=verbose)
        _touch_active()
        if memory:
            result["memory"] = memory
        return _compact({"ok": result.pop("ok"), "op": "execute_cad_plan", **result})
    except BaseException as exc:  # noqa: BLE001 - every failure is reported
        return R.from_exception("execute_cad_plan", exc)


def _touch_active() -> None:
    """Record the active document as used (memory-guard ledger)."""
    try:
        state = SESSION.com.call(documents.doc_state, SESSION, timeout=30.0)
        GUARD.touch(state.get("document"), state.get("path"))
    except Exception:  # noqa: BLE001 - bookkeeping only
        pass


def _execute_project(raw, base_dir, dry_run: bool, verify: bool, resume_from, verbose: bool) -> str:
    if not dsl_project.is_project(raw):
        raise R.ToolError(
            "RESUME_MISMATCH",
            f"'{resume_from}' is a project execution, but the plan is not a project.",
            hint="Resume a project with the same project plan.",
        )
    pir = dsl_project.prepare_project(raw, base_dir)
    if dry_run:
        payload: dict = {
            "ok": True,
            "op": "execute_cad_plan",
            "status": "dry_run",
            "kind": "project",
            "project_id": pir.project_id,
            "layout": pir.naming.describe(),
            "order": pir.order,
            "documents": [d.describe(verbose) for d in pir.ordered()],
        }
        if pir.advice:
            payload["advice"] = pir.advice
        return _compact(payload)
    SESSION.ensure()
    with RUN_LOCK:
        result = PROJECTS.run(pir, verify=verify, resume_from=resume_from, verbose=verbose)
    _touch_active()
    if pir.advice and verbose:
        result["advice"] = pir.advice
    return _compact({"ok": result.pop("ok"), "op": "execute_cad_plan", **result})


@mcp.tool()
def describe_cad_ops(ops: Any = None) -> str:
    """The CAD plan schema, straight from the validator: write plans right first time.

    Never touches SolidWorks. With no argument, lists every op by group (part,
    sheet_metal, assembly, drawing, output) with a one-line summary. With ``ops``,
    returns each op's fields (type, unit, required, default), the document types
    it applies to, and a valid example.

    Args:
        ops: Op names, e.g. ``["hole", "pattern", "view"]``. Omit for the overview.
    """
    from .dsl.describe import describe

    try:
        names = R.parse_json_arg(ops, "ops", list) if ops else None
        if isinstance(names, list):
            names = [str(n) for n in names]
        data = describe(names)
    except BaseException as exc:  # noqa: BLE001
        return R.from_exception("describe_cad_ops", exc)
    message = f"{len(data['ops'])} op(s) described." if names else "All CAD plan ops, by group."
    return R.ok("describe_cad_ops", message, data)


@mcp.tool()
def browse_hole_wizard(
    hole_type: str | None = None,
    standard: str | None = None,
    fastener_type: str | None = None,
    limit: int = 300,
) -> str:
    """List what the ``hole_wizard`` and ``advanced_hole`` plan ops accept: standards, fastener types, sizes.

    Read-only; SolidWorks need not be running (sizes come from the Hole Wizard / Toolbox
    database, ``swbrowser.sldedb``; when SolidWorks is connected its Toolbox location
    setting decides where). With no arguments, returns the hole types, end conditions,
    fits and standards. With ``standard``, adds that standard's fastener types (narrowed
    to ``hole_type`` when given). With ``standard`` and ``fastener_type``, adds the sizes
    (with diameters, pitches, counterbore dimensions, ...) and a ready-to-paste
    ``hole_wizard`` snippet. Callable inside ``run_batch``.

    Args:
        hole_type: counterbore, countersink, hole, pipe_tap, tap, legacy, or a ``*_slot`` variant.
        standard: A Hole Wizard standard, e.g. ``ISO``, ``AnsiMetric``, ``AnsiInch``, ``DIN``.
        fastener_type: A fastener type of that standard, e.g. ``SocketHeadCap``, ``TappedHole``,
            ``ScrewClearances`` (case and spaces ignored). Needs ``standard``.
        limit: Most sizes to return (default 300).
    """
    try:
        args = (hole_type, standard, fastener_type)
        if SESSION.app is None:
            data = hole_catalog.browse(None, *args, limit=limit)
        else:
            data = SESSION.com.call(hole_catalog.browse, SESSION, *args, limit=limit, timeout=30.0)
    except BaseException as exc:  # noqa: BLE001
        return R.from_exception("browse_hole_wizard", exc)
    if "sizes" in data:
        message = f"{len(data['sizes'])} size(s) for {data['standard']} {data.get('fastener')}."
    elif "fasteners" in data:
        message = f"{len(data['fasteners'])} fastener type(s) for {data['standard']}."
    else:
        message = "Hole Wizard hole types and standards."
    return R.ok("browse_hole_wizard", message, data)


@mcp.tool()
def list_drawing_resources(kind: str | None = None) -> str:
    """List what the ``sheet`` and ``table`` plan ops accept: paper sizes, sheet formats, templates.

    Read-only. ``paper_sizes`` works without SolidWorks; the folder kinds (sheet formats,
    drawing templates, table templates) are read from the SolidWorks file-location
    settings when it is connected. Use it before writing a ``format`` or ``template``
    name in a ``sheet`` or ``table`` op. Callable inside ``run_batch``.

    Args:
        kind: One of ``sheet_formats``, ``drawing_templates``, ``table_templates`` or
            ``paper_sizes``. Omit for all of them.
    """
    try:
        if kind is not None and kind not in sheets.RESOURCE_KINDS:
            raise R.ToolError(
                "INVALID_PARAMETER",
                f"kind {kind!r} is not valid.",
                hint=f"One of: {', '.join(sheets.RESOURCE_KINDS)}.",
            )
        if SESSION.app is None:
            data = sheets.list_resources(SESSION, kind)
        else:
            data = SESSION.com.call(sheets.list_resources, SESSION, kind, timeout=30.0)
    except BaseException as exc:  # noqa: BLE001
        return R.from_exception("list_drawing_resources", exc)
    shown = [k for k in sheets.RESOURCE_KINDS if k in data]
    return R.ok("list_drawing_resources", f"Drawing resources: {', '.join(shown) or 'none'}.", data)


@mcp.tool()
def browse_weldment_profiles(standard: str | None = None, profile_type: str | None = None) -> str:
    """List the weldment profiles the ``structural_member`` plan op accepts: standards, profile types, sizes.

    Read-only; SolidWorks need not be running (the installation's default weldment-profile
    folders are read then, and the result carries a ``note``). The folder layout is
    ``<root>/<standard>/<profile type>/<size>.sldlfp``. With no arguments, returns the
    profile roots and the standards. With ``standard``, adds its profile types (square tube,
    pipe, c channel, ...). With ``standard`` and ``profile_type``, adds the sizes, each with
    the ``.sldlfp`` path usable as ``profile_file``. Use the names exactly as listed in a
    ``structural_member`` op. Callable inside ``run_batch``.

    Args:
        standard: A standard folder, e.g. ``iso``, ``ansi inch``.
        profile_type: A profile type of that standard, e.g. ``square tube``. Needs ``standard``.
    """
    try:
        if profile_type is not None and standard is None:
            raise R.ToolError(
                "INVALID_PARAMETER",
                "profile_type needs standard.",
                hint="Call browse_weldment_profiles() for the standards, then with standard=...",
            )
        if SESSION.app is None:
            data = weldments.profiles(SESSION, standard, profile_type)
        else:
            data = SESSION.com.call(weldments.profiles, SESSION, standard, profile_type, timeout=30.0)
    except BaseException as exc:  # noqa: BLE001
        return R.from_exception("browse_weldment_profiles", exc)
    if "sizes" in data:
        message = f"{len(data['sizes'])} size(s) for {standard} / {profile_type}."
    elif "profile_types" in data:
        message = f"{len(data['profile_types'])} profile type(s) for {standard}."
    else:
        message = f"{len(data.get('standards', []))} weldment profile standard(s)."
    return R.ok("browse_weldment_profiles", message, data)


@mcp.tool()
def browse_toolbox(
    standard: str | None = None,
    category: str | None = None,
    part: str | None = None,
    size: str | None = None,
) -> str:
    """List the Toolbox fasteners the ``fastener`` plan op inserts: standards, categories, parts, sizes.

    Read-only; SolidWorks need not be running (the installation's default Toolbox data
    folder is read then, and the result carries a ``note``). Walk the tree one level at a
    time. With no arguments: the Toolbox paths, whether the Toolbox add-in is loaded and the
    standards. With ``standard``: its categories (``Bolts and Screws/Hex Head``, ``Nuts``,
    ``Washers``, ...). With ``category``: its parts. With ``part``: its sizes (and lengths)
    and the configurations the master file already has. With ``size``: the lengths for that
    size and a ready-to-paste ``fastener`` op. Use the names exactly as listed. Never model a
    standard fastener by hand: call this, then add a ``fastener`` op to the assembly plan.
    Callable inside ``run_batch``.

    Args:
        standard: A Toolbox standard, e.g. ``ISO``, ``ANSI Inch``, ``DIN``.
        category: A category of that standard. Needs ``standard``.
        part: A part of that category. Needs ``category``.
        size: A size of that part, e.g. ``M8``. Needs ``part``.
    """
    try:
        _check_toolbox_order(standard, category, part, size)
        args = (standard, category, part, size)
        if SESSION.app is None:
            data = toolbox.browse(SESSION, *args)
        else:
            data = SESSION.com.call(toolbox.browse, SESSION, *args, timeout=30.0)
    except BaseException as exc:  # noqa: BLE001
        return R.from_exception("browse_toolbox", exc)
    if "snippet" in data:
        message = f"Toolbox size {size} of {part}: {len(data.get('lengths') or [])} length(s)."
    elif "sizes" in data:
        message = f"{len(data['sizes'])} size(s) for {part}."
    elif "parts" in data:
        message = f"{len(data['parts'])} part(s) in {standard} / {category}."
    elif "categories" in data:
        message = f"{len(data['categories'])} category(ies) for {standard}."
    else:
        message = f"{len(data.get('standards', []))} Toolbox standard(s)."
    return R.ok("browse_toolbox", message, data)


def _check_toolbox_order(standard, category, part, size) -> None:
    """Each browse_toolbox argument needs the one before it."""
    chain = (("standard", standard), ("category", category), ("part", part), ("size", size))
    for (earlier, earlier_value), (name, value) in zip(chain, chain[1:], strict=False):
        if value is not None and earlier_value is None:
            raise R.ToolError(
                "INVALID_PARAMETER",
                f"{name} needs {earlier}.",
                hint=f"Call browse_toolbox() for the standards, then add {earlier}=..., one level at a time.",
            )


#: Tools run_batch will not dispatch: itself (no nesting).
_BATCH_EXCLUDED = frozenset({"run_batch"})


@functools.cache
def _batch_tools() -> dict[str, Callable[..., str]]:
    """Registered tool name -> the function defined in this module."""
    try:
        names = [t.name for t in mcp._tool_manager.list_tools()]
    except AttributeError:
        import asyncio

        with ThreadPoolExecutor(max_workers=1) as pool:  # list_tools is async; never nest loops
            names = [t.name for t in pool.submit(asyncio.run, mcp.list_tools()).result()]
    return {n: globals()[n] for n in names if n not in _BATCH_EXCLUDED and callable(globals().get(n))}


def _lookup(results: dict, ref: str):
    head, _, rest = ref.partition(".")
    if head not in results:
        raise R.ToolError(
            "BATCH_REF_INVALID", f"$ref '{ref}' names no earlier call.", hint="Give the earlier call an id."
        )
    value = results[head]
    for part in rest.split(".") if rest else ():
        if isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        elif isinstance(value, dict) and part in value:
            value = value[part]
        else:
            raise R.ToolError("BATCH_REF_INVALID", f"$ref '{ref}': no '{part}' in the earlier result.")
    return value


def _resolve_refs(value, results: dict):
    if isinstance(value, dict):
        if set(value) == {"$ref"} and isinstance(value["$ref"], str):
            return _lookup(results, value["$ref"])
        return {k: _resolve_refs(v, results) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_refs(v, results) for v in value]
    return value


def _batch_call(table: dict, item, index: int, by_id: dict, entry: dict) -> dict:
    """Run one run_batch call and return its parsed envelope."""
    try:
        if not isinstance(item, dict) or not isinstance(item.get("tool"), str):
            raise R.ToolError("INVALID_PARAMETER", f"calls[{index}] needs a 'tool' name.")
        name = item["tool"]
        entry["tool"] = name
        if name not in table:
            raise R.ToolError(
                "UNKNOWN_TOOL",
                f"'{name}' is not a tool run_batch can call.",
                hint=f"Tools: {', '.join(sorted(table))}.",
            )
        args = item.get("args") or {}
        if not isinstance(args, dict):
            raise R.ToolError("INVALID_PARAMETER", f"calls[{index}].args must be an object.")
        args = _resolve_refs(args, by_id)
        payload = json.loads(table[name](**args))
    except TypeError as exc:
        payload = json.loads(R.fail("run_batch", "INVALID_PARAMETER", str(exc)))
    except BaseException as exc:  # noqa: BLE001
        payload = json.loads(R.from_exception("run_batch", exc))
    return payload


@mcp.tool()
def run_batch(calls: Any, stop_on_error: bool = True, include_data: bool = True) -> str:
    """Run several tool calls in one round trip, in order.

    For work a CAD plan cannot express -- analysis, reads, drawings detail,
    comparisons, add-ins -- chain the calls here instead of making one request
    each. Modeling belongs in execute_cad_plan.

    Args:
        calls: ``[{"tool": "analyze_model", "args": {"analysis_type": "mass"}, "id": "mass"}, ...]``.
            ``id`` is optional; a later call's argument may be ``{"$ref": "mass.data.volume"}``
            to reuse an earlier result (path into its JSON). Any tool except run_batch.
        stop_on_error: Stop at the first failing call (default). Otherwise run all.
        include_data: Return each call's ``data``; set false for a pass/fail summary.

    Returns:
        ``{ok, results: [{id, tool, ok, message, data?, error?}], state}`` -- only the
        final document state is returned, once.
    """
    try:
        items = R.parse_json_arg(calls, "calls", list)
        if not items:
            raise R.ToolError("MISSING_PARAMETER", "calls is an empty list.")
        if len(items) > 200:
            raise R.ToolError("INVALID_PARAMETER", "A batch is limited to 200 calls.", hint="Split it.")
        table = _batch_tools()
    except BaseException as exc:  # noqa: BLE001
        return R.from_exception("run_batch", exc)

    results: list[dict] = []
    by_id: dict[str, dict] = {}
    state = None
    failed = 0
    for index, item in enumerate(items):
        call_id = str(item.get("id", index)) if isinstance(item, dict) else str(index)
        entry: dict = {"id": call_id}
        payload = _batch_call(table, item, index, by_id, entry)
        entry["ok"] = bool(payload.get("ok"))
        if payload.get("message"):
            entry["message"] = payload["message"]
        if not entry["ok"]:
            entry["error"] = payload.get("error")
            failed += 1
        elif include_data and payload.get("data") is not None:
            entry["data"] = payload["data"]
        if payload.get("state") is not None:
            state = payload["state"]
        by_id[call_id] = payload
        results.append(entry)
        if not entry["ok"] and stop_on_error:
            break

    out: dict = {
        "ok": failed == 0 and len(results) == len(items),
        "op": "run_batch",
        "message": f"{len(results) - failed}/{len(items)} call(s) succeeded"
        + (
            f"; stopped at call {len(results) - 1}"
            if failed and stop_on_error and len(results) < len(items)
            else ""
        ),
        "results": results,
    }
    if state is not None:
        out["state"] = state
    return _compact(out)


@mcp.tool()
def manage_memory(
    action: str = "status",
    documents: Any = None,
    save: Any = None,
    target_free_mb: float | None = None,
    dry_run: bool = False,
) -> str:
    """Watch and free system memory so SolidWorks and other apps never run out.

    The server already closes idle, saved documents automatically when memory is
    low, and reports unsaved ones in ``state.memory.needs_confirmation``. Use this
    to see the picture, or to release documents the user agreed to.

    Args:
        action: ``status`` (memory, thresholds, open documents and why each is
            kept), ``release`` (close documents), ``pin`` / ``unpin`` (never close /
            allow closing a document you still need).
        documents: Titles or paths for release/pin/unpin. For release, omit to
            close every eligible idle document.
        save: Titles or paths of documents with unsaved changes that the **user has
            approved** saving; they are saved, then closed. Never pass this without
            asking -- saving overwrites the file.
        target_free_mb: Release until this much memory is free (default: the
            configured threshold plus headroom). Ignored when ``documents`` is given.
        dry_run: Report what release would do without closing anything.
    """

    @tool("manage_memory")
    def run() -> tuple[str, dict]:
        kind = R.one_of(action, "action", {"status", "release", "pin", "unpin"})
        names = R.parse_json_arg(documents, "documents", list) if documents else None
        approved = R.parse_json_arg(save, "save", list) if save else None
        if kind == "status":
            data = GUARD.status(SESSION)
            return f"{data['memory']['free_mb']} MB free; {len(data['documents'])} document(s) open.", data
        if kind in ("pin", "unpin"):
            if not names:
                raise R.ToolError("MISSING_PARAMETER", f"{kind} needs documents.")
            done = GUARD.pin([str(n) for n in names], SESSION, pinned=kind == "pin")
            return f"{kind.capitalize()}ned {len(done)} document(s).", {kind + "ned": done}
        data = GUARD.release(
            SESSION,
            documents=[str(n) for n in names] if names else None,
            save=[str(n) for n in approved] if approved else None,
            target_free_mb=None if names else target_free_mb,
            dry_run=dry_run,
        )
        data["memory"] = GUARD._snapshot(SESSION).describe()
        return f"Closed {len(data['closed'])} document(s).", data

    return run()


@mcp.tool()
def get_skill(name: str | None = None, file: str | None = None) -> str:
    """Load a SolidWorks workflow skill: how to do a task in the fewest calls.

    Call this before a multi-step CAD task. With no arguments, lists the skills
    (name, description, files). With ``name``, returns that skill's instructions;
    with ``file`` too, one of its reference files (e.g. ``references/part-ops.md``).

    Args:
        name: Skill name, e.g. ``part-design`` or ``cad-plans``.
        file: A file inside the skill, from the listing. Defaults to SKILL.md.
    """
    from . import skills as skill_catalog

    try:
        if not name:
            items = skill_catalog.catalog()
            return R.ok("get_skill", f"{len(items)} skills.", {"skills": items})
        data = skill_catalog.read_skill(name, file)
    except KeyError as exc:
        return R.fail(
            "get_skill", "SKILL_NOT_FOUND", str(exc.args[0]), hint="Call get_skill() to list skills."
        )
    except BaseException as exc:  # noqa: BLE001
        return R.from_exception("get_skill", exc)
    return R.ok("get_skill", f"Skill {data['skill']}/{data['file']}.", data)


# ===========================================================================


def main() -> None:
    """Run the server over stdio."""
    logger.info("Starting SolidWorks MCP server (config: %s)", CONFIG.to_dict()["config_source"])
    try:
        mcp.run()
    finally:
        SESSION.shutdown()


if __name__ == "__main__":
    main()
