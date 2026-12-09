"""Drawing tables: general, hole, BOM, revision, weldment cut list, weld, bend, punch,
general tolerance.

Verified on SolidWorks 2023 SP5 (Professional licence):

* **General.** ``IDrawingDoc.InsertTableAnnotation2(useAnchor, x, y, anchor, template, rows,
  columns)`` (``ModelDocExtension.InsertGeneralTableAnnotation`` is the same call). Cell text is a
  parameterised property put -- ``Text(row, column) = text`` -- which win32com cannot spell, so it
  goes by dispatch id with ``DISPATCH_PROPERTYPUT``. ``Title`` / ``TitleVisible`` set the title; a
  visible title becomes row 0 of the table and shifts the data rows down (``RowCount`` then counts
  it), so the cells are written first and ``rows`` in the result leaves the title row out.
* **BOM.** ``IView.InsertBomTable4`` (``InsertBomTable3`` / ``2`` before 2017). A view of an assembly
  takes every ``BomType`` (parts only, top level, indented); on a part view only *parts only* works
  (top level and indented return null, as a part has no components). An empty template name is the
  SolidWorks default.
* **Revision.** ``ISheet.InsertRevisionTable2(useAnchor, x, y, anchor, template, shape,
  autoUpdateZoomCells)`` on the current sheet.
* **Hole table.** ``IView.InsertHoleTable2(useAnchor, x, y, anchor, startValue, template)`` needs a
  pre-selection in the drawing, picked at sheet coordinates: the datum origin (a vertex, or two edges)
  with **mark 1**, then the holes (hole edges, or a planar face carrying holes) with **mark 2**. Other
  marks give a header-only table with no holes. A view entity's sheet position follows from
  ``IView.ModelToViewTransform`` (``ArrayData``: nine rotation values, translation, scale; a model
  point ``p`` lands at ``scale * p . R + translation``), so model face, edge and vertex indices
  (:func:`selection.flatten_faces` order) are picked without any coordinates from the caller. With no
  holes recognised the table has one row; it is deleted and ``TABLE_FAILED`` is raised.
* **Weldment cut list.** ``IView.InsertWeldmentTable(useAnchor, x, y, anchor, configuration,
  template)``. On 2023 the configuration ``"Default"`` returned null where ``""`` worked, so ``""`` is
  tried first.
* **Weld table.** ``IView.InsertWeldTable`` returns ``True`` whether or not the model has weld beads;
  with none, the table has a header row only, so the table is found afterwards (``IView.
  GetTableAnnotations`` of the sheet view), and deleted with ``TABLE_FAILED`` when it has no rows.
* **Bend table.** ``IView.InsertBendTable`` on the flat-pattern view of a sheet-metal part. An empty
  template returns null, so the standard template file is passed.
* **Punch table.** ``IView.InsertPunchTable``; null on a part without punch (form tool) features.
* **General tolerance.** ``ModelDocExtension.InsertGeneralToleranceTableAnnotation`` embeds an Excel
  sheet and returns null on a machine without Excel, and it cannot take a tolerance class, so a
  ``template`` is needed to use it; without one an ISO 2768-1 *general table* (a two-column table
  filled with the class values) is inserted (route ``general_table``).
* Tables are deleted by selecting their annotation (``IAnnotation.Select2(False, 0)``) and
  ``EditDelete``.

Weld, punch and cut-list tables were checked for their failure paths only (the 2023 machine had
no weld-bead or punch models); the calls are the documented signatures.
"""

from __future__ import annotations

import logging
import math
import os

from ..com import compat, constants, selection
from ..com.compat import pm
from ..util import units
from ..util.result import ToolError
from . import drawings, sheets

logger = logging.getLogger(__name__)

TABLE_TYPES = (
    "general",
    "hole",
    "bom",
    "revision",
    "weldment_cut_list",
    "weld",
    "bend",
    "punch",
    "general_tolerance",
)

#: Anchor word -> swBOMConfigurationAnchorType_e / table anchor member name.
ANCHORS: dict[str, str] = {
    "top_left": "swBOMConfigurationAnchor_TopLeft",
    "top_right": "swBOMConfigurationAnchor_TopRight",
    "bottom_left": "swBOMConfigurationAnchor_BottomLeft",
    "bottom_right": "swBOMConfigurationAnchor_BottomRight",
}
_ANCHOR_FALLBACK = {
    "swBOMConfigurationAnchor_TopLeft": 1,
    "swBOMConfigurationAnchor_TopRight": 2,
    "swBOMConfigurationAnchor_BottomLeft": 3,
    "swBOMConfigurationAnchor_BottomRight": 4,
}

#: BOM kinds.
BOM_KINDS = ("top_level", "parts_only", "indented")
#: swBomType_e
_BOM_TYPES = {"parts_only": 1, "top_level": 2, "indented": 3}

#: Template file stems used when the caller names none and ``""`` is not accepted.
_DEFAULT_TEMPLATES = {
    "hole": ("standard hole table--letters", "standard hole table--numbers"),
    "revision": ("standard revision block",),
    "weldment_cut_list": ("cut list",),
    "weld": ("weldtable-standard",),
    "bend": ("bendtable-standard",),
    "punch": ("punchtable-standard",),
}

#: Table types that have template folders (:func:`sheets.table_template_files`).
_DEFAULT_KINDS = frozenset(sheets.TABLE_TEMPLATE_PATTERNS)

#: Margin from the sheet edge for tables that have no ``at`` and no sheet-format anchor, metres.
_MARGIN = 0.01

#: ISO 2768-1 permissible deviations for linear dimensions, per class f, m, c, v (mm).
_ISO_2768_RANGES = (
    "0.5 up to 3",
    "over 3 up to 6",
    "over 6 up to 30",
    "over 30 up to 120",
    "over 120 up to 400",
    "over 400 up to 1000",
    "over 1000 up to 2000",
    "over 2000 up to 4000",
)
ISO_2768_CLASSES: dict[str, tuple[str, ...]] = {
    "f": ("±0.05", "±0.05", "±0.1", "±0.15", "±0.2", "±0.3", "±0.5", "-"),
    "m": ("±0.1", "±0.1", "±0.2", "±0.3", "±0.5", "±0.8", "±1.2", "±2"),
    "c": ("±0.2", "±0.3", "±0.5", "±0.8", "±1.2", "±2", "±3", "±4"),
    "v": ("-", "±0.5", "±1", "±1.5", "±2.5", "±4", "±6", "±8"),
}
_CLASS_NAMES = {"f": "fine", "m": "medium", "c": "coarse", "v": "very coarse"}


# ---------------------------------------------------------------------------
# Views, templates, placement
# ---------------------------------------------------------------------------


def _anchor_value(word: str | None, default: str) -> int:
    key = word or default
    if key not in ANCHORS:
        raise ToolError(
            "INVALID_PARAMETER", f"Unknown anchor {word!r}.", hint=f"One of: {', '.join(ANCHORS)}."
        )
    found = constants.members("swBOMConfigurationAnchorType_e", _ANCHOR_FALLBACK)
    return found.get(ANCHORS[key], _ANCHOR_FALLBACK[ANCHORS[key]])


def _find_view(doc, name: str | None, *, required: bool = True):
    views = drawings.model_views(doc)
    if name is not None:
        for view in views:
            if pm(view, "Name", default=None) == name:
                return view
        names = [pm(v, "Name", default=None) for v in views]
        raise ToolError(
            "VIEW_NOT_FOUND",
            f"The drawing has no view named {name!r}.",
            hint=f"Existing views: {', '.join(str(n) for n in names) or 'none'}.",
        )
    if views:
        return views[0]
    if required:
        raise ToolError(
            "NO_VIEW",
            "The drawing has no model view for this table.",
            hint="Add a view first (the view op or add_view), then insert the table.",
        )
    return None


def _template_path(app, table_type: str, template: str | None) -> str:
    """The template file to pass: the named one, the standard one, or ``""`` (SolidWorks default)."""
    if template:
        if os.path.isfile(template):
            return template
        wanted = str(template).lower()
        for path in sheets.table_template_files(app, table_type) if table_type in _DEFAULT_KINDS else []:
            base = os.path.basename(path).lower()
            if wanted in (base, os.path.splitext(base)[0]):
                return path
        raise ToolError(
            "TEMPLATE_NOT_FOUND",
            f"No {table_type} table template {template!r} found.",
            hint="Pass a template path, or a name from list_drawing_resources(kind='table_templates').",
        )
    for stem in _DEFAULT_TEMPLATES.get(table_type, ()):
        for path in sheets.table_template_files(app, table_type):
            if os.path.splitext(os.path.basename(path))[0].lower() == stem:
                return path
    if table_type in _DEFAULT_TEMPLATES:
        files = sheets.table_template_files(app, table_type)
        if files:
            return files[0]
    return ""


def _placements(doc, at, anchor: str | None, default_anchor: str, converter, unit) -> list[tuple]:
    """``(useAnchorPoint, x, y, anchorType)`` attempts, in order.

    With ``at`` the table's ``anchor`` corner goes there. Without it the sheet format's own table
    anchor is tried first, then the sheet corner named by the anchor.
    """
    if at is not None:
        if not isinstance(at, (list, tuple)) or len(at) < 2:
            raise ToolError("INVALID_PARAMETER", f"at needs [x, y], got {at!r}.")
        x, y = converter.points_to_meters(at[:2], unit)
        return [(False, x, y, _anchor_value(anchor, "top_left"))]
    props = sheets._properties(sheets._sheet(doc))
    width, height = props[5], props[6]
    word = anchor or default_anchor
    x = _MARGIN if "left" in word else width - _MARGIN
    y = height - _MARGIN if "top" in word else _MARGIN
    value = _anchor_value(word, default_anchor)
    return [(True, 0.0, 0.0, value), (False, x, y, value)]


def _first_table(attempts: list[tuple], call):
    """The first attempt whose ``call`` returns a table (or True)."""
    for attempt in attempts:
        result = call(*attempt)
        if result is not None and result is not False:
            return result
    return None


# ---------------------------------------------------------------------------
# Table objects
# ---------------------------------------------------------------------------


def _sheet_tables(doc) -> list:
    views = list(drawings.iter_views(doc))
    if not views:
        return []
    return compat.as_list(pm(views[0], "GetTableAnnotations", default=None))


def _new_table(doc, before: list, returned):
    """The table an insert call produced: its return value, or the one added after ``before``.

    Verified on 2023: ``InsertWeldTable`` returns ``True``, and ``GetTableAnnotations`` of the sheet
    view lists tables in the order they were added.
    """
    if returned is not None and not isinstance(returned, bool):
        return returned
    after = _sheet_tables(doc)
    return after[-1] if len(after) > len(before) else None


def _delete_table(doc, table) -> None:
    try:
        annotation = pm(table, "GetAnnotation", default=None)
        selection.clear(doc)
        if annotation is not None:
            compat.invoke_first(
                annotation,
                [("Select2", (False, 0)), ("Select3", (False, compat.nothing()))],
                accept=lambda r: bool(r),
            )
        compat.invoke_any(doc, [("EditDelete", ())])
    except Exception as exc:
        logger.warning("Could not delete the empty table: %s", exc)
    finally:
        selection.clear(doc)


def _set_cell(table, row: int, column: int, text: str) -> None:
    """``Text(row, column) = text`` through a dispatch-id property put."""
    ole = getattr(table, "_oleobj_", None)
    if ole is None:
        raise ToolError("TABLE_FAILED", "The table cannot take cell text on this SolidWorks build.")
    ole.Invoke(ole.GetIDsOfNames("Text"), 0, 4, False, row, column, text)  # DISPATCH_PROPERTYPUT


def _fill(table, data: list[list[str]]) -> None:
    for r, row in enumerate(data):
        for c, value in enumerate(row):
            _set_cell(table, r, c, "" if value is None else str(value))


def _dimensions_of(table) -> tuple[int, int]:
    """``(rows, columns)``. A visible title is a row of its own on 2023; it is not counted."""
    rows = int(pm(table, "RowCount", default=0) or 0)
    if pm(table, "TitleVisible", default=False) is True:
        rows -= 1
    return rows, int(pm(table, "ColumnCount", default=0) or 0)


def _table_name(table, table_type: str) -> str:
    annotation = pm(table, "GetAnnotation", default=None)
    name = pm(annotation, "GetName", default=None) if annotation is not None else None
    return str(name or pm(table, "Title", default=None) or table_type)


def _failed(table_type: str, what: str, hint: str, report=None) -> ToolError:
    details = {"attempts": report.diagnostic()} if report is not None and not report.ok else {}
    return ToolError(
        "TABLE_FAILED", f"SolidWorks did not insert the {table_type} table: {what}", hint, details
    )


# ---------------------------------------------------------------------------
# general
# ---------------------------------------------------------------------------


def _grid(rows, columns, data) -> tuple[int, int, list[list[str]]]:
    data = [list(row) for row in (data or [])]
    need_rows = len(data)
    need_cols = max((len(row) for row in data), default=0)
    rows = int(rows) if rows else need_rows
    columns = int(columns) if columns else need_cols
    if rows < 1 or columns < 1:
        raise ToolError(
            "MISSING_PARAMETER",
            "A general table needs rows and columns, or data to size it from.",
            hint="Pass rows and columns, or data as a list of rows of cell text.",
        )
    if need_rows > rows or need_cols > columns:
        raise ToolError(
            "INVALID_PARAMETER",
            f"data is {need_rows} x {need_cols}, larger than the {rows} x {columns} table.",
            hint="Raise rows / columns, or trim data.",
        )
    return rows, columns, data


def _insert_general(doc, template, rows, columns, attempts, title, data):
    ext = pm(doc, "Extension", default=None)

    def call(use_anchor, x, y, anchor):
        reply = compat.invoke_first(
            doc, [("InsertTableAnnotation2", (use_anchor, x, y, anchor, template, rows, columns))]
        )
        if not reply.ok and ext is not None:
            reply = compat.invoke_first(
                ext, [("InsertGeneralTableAnnotation", (use_anchor, x, y, anchor, template, rows, columns))]
            )
        return reply.value

    table = _first_table(attempts, call)
    if table is None:
        raise _failed(
            "general", "InsertTableAnnotation2 returned null.", "Check the template path and the position."
        )
    _fill(table, data)
    if title is not None:
        table.Title = str(title)
    try:
        table.TitleVisible = title is not None
    except Exception as exc:
        logger.debug("TitleVisible failed: %s", exc)
    return table, "InsertTableAnnotation2"


# ---------------------------------------------------------------------------
# view entity picking (hole table)
# ---------------------------------------------------------------------------


def _entities(candidates: list, indices, noun: str) -> list:
    try:
        return selection.entities_at(candidates, indices, noun)
    except ValueError as exc:
        raise ToolError(
            "INVALID_PARAMETER", str(exc), hint=f"analyze_model lists the {noun}s with their indices."
        ) from exc


def _frame(view) -> tuple[list[float], ...]:
    transform = pm(view, "ModelToViewTransform", default=None)
    values = compat.as_floats(pm(transform, "ArrayData", default=None)) if transform is not None else []
    if len(values) < 13:
        raise ToolError("TABLE_FAILED", "The view's model-to-view transform could not be read.")
    return values[0:9], values[9:12], values[12]


def _to_sheet(frame, point) -> tuple[float, float]:
    """Model point -> sheet position (metres) in the view: ``scale * p . R + translation``."""
    rot, trans, scale = frame
    x = sum(point[i] * rot[3 * i] for i in range(3))
    y = sum(point[i] * rot[3 * i + 1] for i in range(3))
    return scale * x + trans[0], scale * y + trans[1]


def _depth(frame, point) -> float:
    rot = frame[0]
    return sum(point[i] * rot[3 * i + 2] for i in range(3))


def _model_of(view):
    model = pm(view, "ReferencedDocument", default=None)
    if model is None:
        raise ToolError(
            "MODEL_NOT_FOUND",
            "The view's model is not loaded.",
            hint="Open the part the view shows (open_document), then insert the table.",
        )
    return model


def _circle_point(circle: dict) -> list[float]:
    """A point on the circle: the centre plus the radius along a direction normal to the axis."""
    centre, axis, radius = circle["center"], circle["axis"], circle["radius"]
    ref = [1.0, 0.0, 0.0] if abs(axis[0]) < 0.9 else [0.0, 1.0, 0.0]
    cross = [
        axis[1] * ref[2] - axis[2] * ref[1],
        axis[2] * ref[0] - axis[0] * ref[2],
        axis[0] * ref[1] - axis[1] * ref[0],
    ]
    norm = math.sqrt(sum(v * v for v in cross)) or 1.0
    return [centre[i] + radius * cross[i] / norm for i in range(3)]


def _edge_target(edge) -> list[float]:
    info = selection.edge_geometry(edge, precision=9)
    if "circle" in info:
        return _circle_point(info["circle"])
    mid = info.get("mid")
    if not mid:
        raise ToolError("EDGE_NOT_FOUND", "An edge has no readable position.")
    return mid


def _vertex_target(model, index: int) -> list[float]:
    vertices = []
    for body in selection.solid_bodies(model):
        vertices.extend(compat.as_list(pm(body, "GetVertices", default=None)))
    if not 0 <= index < len(vertices):
        raise ToolError(
            "INVALID_PARAMETER",
            f"vertex {index} is out of range (the model has {len(vertices)} vertices).",
            hint="Vertices are numbered body by body, in the order of IBody2.GetVertices.",
        )
    point = selection.vertex_point(vertices[index], precision=9)
    if point is None:
        raise ToolError("INVALID_PARAMETER", f"vertex {index} has no readable position.")
    return point


def _all_vertices(model) -> list[list[float]]:
    out = []
    for body in selection.solid_bodies(model):
        for vertex in compat.as_list(pm(body, "GetVertices", default=None)):
            point = selection.vertex_point(vertex, precision=9)
            if point:
                out.append(point)
    return out


#: swSelectType_e of what each pick kind should select (a view always selects itself too).
_PICK_TYPES = {"VERTEX": 3, "EDGE": 1, "FACE": 2}


def _pick(doc, kind: str, sheet_xy, *, mark: int, append: bool) -> bool:
    """Pick a view entity at a sheet position; ``False`` if nothing, or something else, was hit
    (a table lying over the view, say)."""
    if not selection.select_by_id(doc, "", kind, sheet_xy[0], sheet_xy[1], 0.0, append=append, mark=mark):
        return False
    manager = pm(doc, "SelectionManager", default=None)
    count = pm(manager, "GetSelectedObjectCount2", -1, default=0) if manager is not None else 0
    last = pm(manager, "GetSelectedObjectType3", count, -1, default=None) if count else None
    return last is None or last == _PICK_TYPES[kind]


def _select_datum(doc, view, model, frame, datum) -> None:
    """Pre-select the hole-table origin with mark 1."""
    if datum is None:
        points = _all_vertices(model)
        if not points:
            raise ToolError("INVALID_PARAMETER", "The model has no vertices to use as the datum.")
        target = min(_to_sheet(frame, p) for p in points)
        if not _pick(doc, "VERTEX", target, mark=1, append=False):
            raise ToolError("TABLE_FAILED", "Could not pick the datum vertex in the view.")
        return
    if "vertex" in datum:
        sheet_xy = _to_sheet(frame, _vertex_target(model, int(datum["vertex"])))
        if not _pick(doc, "VERTEX", sheet_xy, mark=1, append=False):
            raise ToolError("TABLE_FAILED", f"Could not pick vertex {datum['vertex']} in the view.")
        return
    edges = selection.flatten_edges(model)
    for position, index in enumerate(datum["edges"]):
        edge = _entities(edges, [index], "edge")[0]
        sheet_xy = _to_sheet(frame, _edge_target(edge))
        if not _pick(doc, "EDGE", sheet_xy, mark=1, append=position > 0):
            raise ToolError("TABLE_FAILED", f"Could not pick edge {index} in the view.")


def _face_points(face) -> list[list[float]]:
    """Points on a planar face to try picking at: its centre, then spots towards the corners."""
    info = selection.face_geometry(face, precision=9)
    points = [info["point"]] if info.get("point") else []
    box = info.get("box")
    if box:
        lo, hi = box["min"], box["max"]
        for fraction in (0.15, 0.85, 0.3, 0.7):
            probe = [lo[i] + fraction * (hi[i] - lo[i]) for i in range(3)]
            near = compat.as_floats(pm(face, "GetClosestPointOn", *probe, default=None))
            if len(near) >= 3:
                points.append(near[0:3])
    return points


def _select_hole_face(doc, face, frame) -> bool:
    # the datum is already selected (mark 1), so every hole pick appends
    info = selection.face_geometry(face, precision=9)
    if info.get("cylindrical"):
        for edge in compat.as_list(pm(face, "GetEdges", default=None)):
            geometry = selection.edge_geometry(edge, precision=9)
            if "circle" in geometry:
                xy = _to_sheet(frame, _circle_point(geometry["circle"]))
                return _pick(doc, "EDGE", xy, mark=2, append=True)
        return False
    for point in _face_points(face):
        if _pick(doc, "FACE", _to_sheet(frame, point), mark=2, append=True):
            return True
    return False


def _facing_face(model, frame):
    """The planar face nearest the viewer (the one a hole table normally lists holes of)."""
    best, best_depth = None, -math.inf
    for index, face in enumerate(selection.flatten_faces(model)):
        info = selection.face_geometry(face, precision=9)
        normal, point = info.get("normal"), info.get("point")
        if not (info.get("planar") and normal and point):
            continue
        facing = sum(normal[i] * frame[0][3 * i + 2] for i in range(3))
        if facing > 0.99 and _depth(frame, point) > best_depth:
            best, best_depth = index, _depth(frame, point)
    return best


def _select_holes(doc, model, frame, faces) -> None:
    all_faces = selection.flatten_faces(model)
    indices = list(faces) if faces else []
    if not indices:
        found = _facing_face(model, frame)
        if found is None:
            raise ToolError(
                "INVALID_PARAMETER",
                "No planar face faces this view, so no holes could be chosen.",
                hint="Pass faces: the indices of the hole faces (analyze_model faces).",
            )
        indices = [found]
    for position, face in enumerate(_entities(all_faces, indices, "face")):
        if not _select_hole_face(doc, face, frame):
            raise ToolError("TABLE_FAILED", f"Could not pick face {indices[position]} in the view.")


def _insert_hole(doc, view, template, attempts, datum, faces, start):
    model = _model_of(view)
    frame = _frame(view)
    before = _sheet_tables(doc)

    def call(use_anchor, x, y, anchor):
        selection.clear(doc)
        _select_datum(doc, view, model, frame, datum)
        _select_holes(doc, model, frame, faces)
        reply = compat.invoke_first(view, [("InsertHoleTable2", (use_anchor, x, y, anchor, start, template))])
        return reply.value

    table = _first_table(attempts, call)
    selection.clear(doc)
    if table is None:
        raise _failed(
            "hole",
            "InsertHoleTable2 returned null.",
            "Check the datum (a vertex, or two edges) and that the faces carry holes.",
        )
    table = _new_table(doc, before, table) or table
    if _dimensions_of(table)[0] <= 1:
        _delete_table(doc, table)
        raise _failed(
            "hole",
            "no holes were recognised, so the table was empty and has been removed.",
            "Give faces: the hole faces (or the face carrying the holes) as analyze_model numbers them.",
        )
    return table, "InsertHoleTable2"


# ---------------------------------------------------------------------------
# bom, revision, cut list, weld, bend, punch, general tolerance
# ---------------------------------------------------------------------------


def _config_of(view, configuration: str | None) -> str:
    return configuration or str(pm(view, "ReferencedConfiguration", default="") or "")


def _insert_bom(session, doc, view, template, attempts, bom_kind, configuration):
    model = pm(view, "ReferencedDocument", default=None)
    is_part = model is not None and session.doc_type(model) == "PART"
    kind = bom_kind or ("parts_only" if is_part else "top_level")
    if kind not in _BOM_TYPES:
        raise ToolError(
            "INVALID_PARAMETER", f"Unknown bom_kind {bom_kind!r}.", hint=f"One of: {', '.join(BOM_KINDS)}."
        )
    config = _config_of(view, configuration)
    last = {}

    def call(use_anchor, x, y, anchor):
        head = (use_anchor, x, y, anchor, _BOM_TYPES[kind], config, template)
        reply = compat.invoke_first(
            view,
            [
                ("InsertBomTable4", (*head, False, 0, False)),
                ("InsertBomTable3", (*head, False)),
                ("InsertBomTable2", head),
            ],
        )
        last["report"] = reply
        return reply.value

    table = _first_table(attempts, call)
    if table is None:
        hint = (
            "A part view has no components: use bom_kind: parts_only, or a view of an assembly."
            if is_part
            else "Check the configuration name and the template path."
        )
        raise _failed("bom", f"InsertBomTable4 returned null for bom_kind {kind}.", hint, last.get("report"))
    return table, (last["report"].signature or "InsertBomTable4").split("/")[0]


def _insert_revision(doc, template, attempts):
    sheet = sheets._sheet(doc)
    last = {}

    def call(use_anchor, x, y, anchor):
        reply = compat.invoke_first(
            sheet,
            [
                ("InsertRevisionTable2", (use_anchor, x, y, anchor, template, 1, True)),
                ("InsertRevisionTable", (use_anchor, x, y, anchor, template)),
            ],
        )
        last["report"] = reply
        return reply.value

    table = _first_table(attempts, call)
    if table is None:
        raise _failed(
            "revision", "InsertRevisionTable2 returned null.", "Check the template path.", last.get("report")
        )
    return table, (last["report"].signature or "InsertRevisionTable2").split("/")[0]


def _insert_view_table(doc, view, table_type, template, attempts, configuration, start):
    """Cut list, weld, bend and punch tables: one call on the view each."""
    before = _sheet_tables(doc)
    configs = (
        list(dict.fromkeys(["", _config_of(view, configuration)]))
        if configuration is None
        else [configuration]
    )
    last = {}

    def call(use_anchor, x, y, anchor):
        if table_type == "weldment_cut_list":
            tries = [("InsertWeldmentTable", (use_anchor, x, y, anchor, c, template)) for c in configs]
        elif table_type == "weld":
            tries = [
                ("InsertWeldTable", (use_anchor, True, True, x, y, anchor, c, template)) for c in configs
            ]
        elif table_type == "bend":
            tries = [("InsertBendTable", (use_anchor, x, y, anchor, start, template))]
        else:
            tries = [("InsertPunchTable", (use_anchor, x, y, anchor, start, template))]
        for method, args in tries:
            reply = compat.invoke_first(view, [(method, args)])
            last["report"] = reply
            if reply.ok and reply.value is not False:
                return reply.value
        return None

    table = _first_table(attempts, call)
    hints = {
        "weldment_cut_list": "The view must show a weldment (or sheet-metal) part with a cut list.",
        "weld": "The view must show a weldment or assembly with weld beads.",
        "bend": "Use the flat-pattern view of a sheet-metal part (add_view flat_pattern).",
        "punch": "Use the flat-pattern view of a sheet-metal part that has punch (form tool) features.",
    }
    if table is None:
        raise _failed(table_type, "SolidWorks returned null.", hints[table_type], last.get("report"))
    table = _new_table(doc, before, table)
    if table is None or _dimensions_of(table)[0] < (2 if table_type == "weld" else 1):
        if table is not None:
            _delete_table(doc, table)
        raise _failed(
            table_type, "the table has no rows (nothing to list), so it was removed.", hints[table_type]
        )
    return table, last["report"].signature.split("/")[0]


def _tolerance_rows(tolerance_class: str | None) -> tuple[str, list[list[str]]]:
    key = str(tolerance_class or "m").lower()
    if key not in ISO_2768_CLASSES:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown ISO 2768 class {tolerance_class!r}.",
            hint=f"One of: {', '.join(ISO_2768_CLASSES)} (fine, medium, coarse, very coarse).",
        )
    rows = [["NOMINAL RANGE (mm)", "DEVIATION (mm)"]]
    rows += [[span, value] for span, value in zip(_ISO_2768_RANGES, ISO_2768_CLASSES[key], strict=True)]
    return key, rows


def _insert_general_tolerance(doc, template, user_template, attempts, tolerance_class, title):
    key, data = _tolerance_rows(tolerance_class)
    if user_template:
        ext = pm(doc, "Extension", default=None)
        x, y = attempts[-1][1], attempts[-1][2]
        reply = compat.invoke_first(
            ext, [("InsertGeneralToleranceTableAnnotation", (template, int(x), int(y)))]
        )
        if reply.ok:
            return reply.value, "InsertGeneralToleranceTableAnnotation"
        logger.info("Native general tolerance table unavailable: %s", reply.diagnostic())
    heading = title or f"GENERAL TOLERANCES ISO 2768-{key} ({_CLASS_NAMES[key]})"
    table, _api = _insert_general(doc, "", len(data), 2, attempts, heading, data)
    return table, "general_table"


# ---------------------------------------------------------------------------
# insert_table
# ---------------------------------------------------------------------------

#: Default sheet corner per table type when there is no ``at`` and no format anchor.
_DEFAULT_ANCHOR = {
    "general": "top_left",
    "general_tolerance": "top_left",
    "hole": "top_left",
    "bend": "top_left",
    "punch": "top_left",
}


def insert_table(
    session,
    table_type: str,
    *,
    view: str | None = None,
    at: list[float] | None = None,
    anchor: str | None = None,
    template: str | None = None,
    rows: int | None = None,
    columns: int | None = None,
    data: list[list[str]] | None = None,
    title: str | None = None,
    bom_kind: str | None = None,
    configuration: str | None = None,
    datum: dict | None = None,
    faces: list[int] | None = None,
    tolerance_class: str | None = None,
    unit: str | None = None,
    converter=None,
) -> dict:
    """Insert a table on the active drawing sheet.

    * ``view``: the drawing view the table belongs to (BOM, hole, cut list, weld,
      bend, punch); ``None`` = the first model view.
    * ``at``: ``[x, y]`` on the sheet in ``unit``, where the table's ``anchor`` corner goes
      (default top left); ``None`` = the sheet format's table anchor, else a sheet corner.
    * ``template``: a ``.sldbomtbt``/``.sldholtbt``/... path or name in the matching
      template folder; ``None`` = the SolidWorks default (or the standard template file where
      SolidWorks needs one).
    * general: ``rows``, ``columns`` (both default from ``data``), optional ``data`` (row-major
      cell text), ``title``.
    * bom: ``bom_kind`` (``parts_only``, ``top_level``, ``indented``; default top level for an
      assembly view, parts only for a part view), ``configuration``.
    * hole: ``datum`` = ``{"vertex": i}`` or ``{"edges": [i, j]}`` (the origin; ``vertex`` is the
      index into the model's vertices body by body, ``edges`` are edge indices as ``analyze_model``
      numbers them; ``None`` = the model vertex at the view's lower left), ``faces`` = indices of the
      faces (as ``analyze_model`` numbers them) that carry the holes, or the cylindrical hole faces
      themselves (``None`` = the planar face nearest the viewer). Fails with ``TABLE_FAILED`` when
      no hole is recognised.
    * weldment_cut_list, weld: the view must show a weldment / a model with weld beads;
      bend, punch: the flat-pattern view of a sheet-metal part.
    * general_tolerance: ``tolerance_class`` (ISO 2768 ``f|m|c|v``, default ``m``) -> a general
      table filled with the ISO 2768-1 values (route ``general_table``); a ``template`` (an
      ``.xlsx``) uses the native ``InsertGeneralToleranceTableAnnotation`` instead, which needs
      Excel and ignores the class.

    Returns ``{table, table_type, rows, columns, route, view}`` (``rows`` counts the header row;
    ``route`` is the SolidWorks method that made the table).
    """
    doc = session.require_doc("DRAWING")
    converter = converter or units.UnitConverter(session.config.default_unit)
    key = str(table_type).lower()
    if key not in TABLE_TYPES:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown table_type {table_type!r}.",
            hint=f"One of: {', '.join(TABLE_TYPES)}.",
        )
    needs_view = key in ("hole", "bom", "weldment_cut_list", "weld", "bend", "punch")
    target = _find_view(doc, view, required=needs_view) if (needs_view or view) else None
    path = _template_path(session.app, key, template)
    attempts = _placements(doc, at, anchor, _DEFAULT_ANCHOR.get(key, "top_right"), converter, unit)
    spec = {
        "rows": rows, "columns": columns, "data": data, "title": title, "bom_kind": bom_kind,
        "configuration": configuration, "datum": datum, "faces": faces, "template": template,
        "tolerance_class": tolerance_class,
    }  # fmt: skip
    table, route = _build(session, doc, key, target, path, attempts, spec)
    table_rows, table_columns = _dimensions_of(table)
    return {
        "table": _table_name(table, key),
        "table_type": key,
        "rows": table_rows,
        "columns": table_columns,
        "route": route,
        "view": pm(target, "Name", default=None) if target is not None else None,
    }


def _build(session, doc, key: str, target, path: str, attempts: list, args: dict):
    """Dispatch to the table type's insert routine; returns ``(table, route)``."""
    if key == "general":
        rows, columns, data = _grid(args["rows"], args["columns"], args["data"])
        return _insert_general(doc, path, rows, columns, attempts, args["title"], data)
    if key == "hole":
        start = "1" if "number" in os.path.basename(path).lower() else "A"
        return _insert_hole(doc, target, path, attempts, _check_datum(args["datum"]), args["faces"], start)
    if key == "bom":
        return _insert_bom(session, doc, target, path, attempts, args["bom_kind"], args["configuration"])
    if key == "revision":
        return _insert_revision(doc, path, attempts)
    if key == "general_tolerance":
        return _insert_general_tolerance(
            doc, path, args["template"], attempts, args["tolerance_class"], args["title"]
        )
    return _insert_view_table(doc, target, key, path, attempts, args["configuration"], "A")


def _check_datum(datum):
    if datum is None:
        return None
    if not isinstance(datum, dict) or not (("vertex" in datum) ^ ("edges" in datum)):
        raise ToolError(
            "INVALID_PARAMETER",
            f"datum must be {{'vertex': i}} or {{'edges': [i, j]}}, got {datum!r}.",
        )
    if "edges" in datum and len(datum["edges"]) != 2:
        raise ToolError("INVALID_PARAMETER", "datum edges needs exactly two edge indices.")
    return datum


__all__ = [
    "ANCHORS",
    "BOM_KINDS",
    "ISO_2768_CLASSES",
    "TABLE_TYPES",
    "insert_table",
]
