"""Drawing ops: ``sheet`` (paper, format, scale, projection) and ``table``.

``sheet`` sets up the active sheet of the drawing, or adds a new one; it compiles to
:func:`..ops.sheets.setup_sheet`. ``table`` inserts one of nine table types (general,
hole, BOM, revision, weldment cut list, weld, bend, punch, general tolerance) and
compiles to :func:`..ops.tables.insert_table`.

Names are words, never enum numbers (``size: A3``, ``projection: first``,
``anchor: top_right``); ``list_drawing_resources`` lists the valid paper sizes, sheet
formats and templates. Lengths (``width``, ``height``, ``at``) convert to metres.
A table's ``view`` is a ``view`` op's plan id (it orders the table after that view) or
an existing view name.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import StrictBool, StrictFloat, StrictInt, StrictStr, model_validator

from ..ops import sheets, tables
from .errors import DslError, join_path
from .ir import FeatureNode
from .registry import CompileState, OpSpec, _lengths
from .schema import Expr, FeatureBase
from .steps import OpCall, RefName

_DRAWING = frozenset({"drawing"})

PaperSize = Literal[tuple(sheets.PAPER_SIZES)]  # type: ignore[valid-type]
Projection = Literal[tuple(sheets.PROJECTIONS)]  # type: ignore[valid-type]
TableType = Literal[tuple(tables.TABLE_TYPES)]  # type: ignore[valid-type]
Anchor = Literal[tuple(tables.ANCHORS)]  # type: ignore[valid-type]
BomKind = Literal[tuple(tables.BOM_KINDS)]  # type: ignore[valid-type]
ToleranceClass = Literal["f", "m", "c", "v"]

#: Fields every table type takes.
COMMON_FIELDS = ("at", "anchor", "template")

#: The fields each table type uses besides :data:`COMMON_FIELDS`.
TYPE_FIELDS: dict[str, tuple[str, ...]] = {
    "general": ("rows", "columns", "data", "title"),
    "bom": ("view", "bom_kind", "configuration"),
    "hole": ("view", "datum", "faces"),
    "revision": (),
    "weldment_cut_list": ("view",),
    "weld": ("view",),
    "bend": ("view",),
    "punch": ("view",),
    "general_tolerance": ("tolerance_class",),
}

_ALL_TYPE_FIELDS = tuple(dict.fromkeys(f for fields in TYPE_FIELDS.values() for f in fields))

#: Largest table a plan may ask for.
MAX_CELLS = 5000


# ---------------------------------------------------------------------------
# sheet
# ---------------------------------------------------------------------------


class SheetOp(FeatureBase):
    op: Literal["sheet"]
    #: Sheet name: renames the active sheet, or names the new one.
    name: StrictStr | None = None
    #: A paper size word; ``custom`` needs ``width`` and ``height``.
    size: PaperSize = "A3"
    #: Paper width and height, for ``size: custom``.
    width: Expr | None = None
    height: Expr | None = None
    #: A ``.slddrt`` path, a sheet format name (``a3 - iso``) or ``none`` for no format.
    #: Omitted: the standard format for ``size``.
    format: StrictStr | None = None
    #: Show or hide the sheet format's border and title block.
    show_format: StrictBool | None = None
    #: Sheet scale as ``[numerator, denominator]``, e.g. ``[1, 2]`` for 1:2.
    scale: list[StrictInt | StrictFloat] | None = None
    #: ``first`` (ISO) or ``third`` (ANSI) angle projection for new views.
    projection: Projection = "first"
    #: Add a new sheet instead of changing the active one.
    new: StrictBool = False

    @model_validator(mode="after")
    def _needs(self):
        if self.size == "custom":
            if self.width is None or self.height is None:
                raise ValueError("size: custom needs width and height")
        elif self.width is not None or self.height is not None:
            raise ValueError(f"width and height apply to size: custom only, not size: {self.size}")
        if self.name is not None and not self.name.strip():
            raise ValueError("name must not be empty")
        return self


def _normalize_scale(raw, convert, path):
    ok = (
        isinstance(raw, list)
        and len(raw) == 2
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in raw)
    )
    if not ok:
        raise DslError(
            "DSL_SCHEMA_INVALID",
            "scale is [numerator, denominator], two positive numbers.",
            hint="scale: [1, 2] is 1:2; scale: [2, 1] is 2:1.",
            path=path,
        )
    return [float(v) for v in raw]


def _compile_sheet(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "name": a.get("name"),
        "size": a["size"],
        "width": a.get("width"),
        "height": a.get("height"),
        "format": a.get("format"),
        "show_format": a.get("show_format"),
        "scale": list(a["scale"]) if a.get("scale") else None,
        "projection": a["projection"],
        "new": a["new"],
        "unit": "m",
    }
    return [OpCall("sheets.setup_sheet", kwargs)], 0


# ---------------------------------------------------------------------------
# table
# ---------------------------------------------------------------------------


class TableOp(FeatureBase):
    op: Literal["table"]
    type: TableType
    #: The drawing view a BOM, hole, cut-list, weld, bend or punch table belongs to:
    #: a ``view`` op's id, or an existing view name. Omitted: the first model view.
    view: StrictStr | None = None
    #: Table position on the sheet ``[x, y]``. Omitted: at the anchor.
    at: list[Expr] | None = None
    #: Which corner ``at`` (or the sheet corner) holds: top_left, top_right, bottom_left, bottom_right.
    anchor: Anchor | None = None
    #: A table template path or name (``list_drawing_resources(kind=table_templates)``).
    template: StrictStr | None = None
    #: General table: row and column counts, cell text and a title row.
    rows: StrictInt | None = None
    columns: StrictInt | None = None
    data: list[list[Any]] | None = None
    title: StrictStr | None = None
    #: BOM: ``top_level``, ``parts_only`` or ``indented``; and the configuration it lists.
    bom_kind: BomKind | None = None
    configuration: StrictStr | None = None
    #: Hole table: the origin, ``{vertex: i}`` or ``{edges: [i, j]}``, and the hole faces.
    datum: dict[str, Any] | None = None
    faces: list[StrictInt] | None = None
    #: General tolerance table: ISO 2768 class f (fine), m (medium), c (coarse) or v (very coarse).
    tolerance_class: ToleranceClass | None = None

    @model_validator(mode="after")
    def _needs(self):
        allowed = set(TYPE_FIELDS[self.type])
        for name in _ALL_TYPE_FIELDS:
            if name not in allowed and getattr(self, name) is not None:
                users = sorted(t for t, fields in TYPE_FIELDS.items() if name in fields)
                raise ValueError(
                    f"{name} does not apply to a {self.type} table (it is for: {', '.join(users)})"
                )
        if self.type == "general":
            self._check_general()
        if self.type == "hole" and self.datum is None and self.faces is not None and not self.faces:
            raise ValueError("faces must list at least one face index")
        return self

    def _check_general(self):
        if self.data is None and (self.rows is None or self.columns is None):
            raise ValueError("a general table needs rows and columns, or data")
        for name in ("rows", "columns"):
            value = getattr(self, name)
            if value is not None and value < 1:
                raise ValueError(f"{name} must be at least 1")
        if self.data is not None:
            self._check_data_fits()
        rows = self.rows or (len(self.data) if self.data else 0)
        columns = self.columns or max((len(r) for r in self.data or ()), default=0)
        if rows * columns > MAX_CELLS:
            raise ValueError(f"a {rows} x {columns} table is too large (limit {MAX_CELLS} cells)")

    def _check_data_fits(self):
        height, width = len(self.data), max((len(r) for r in self.data), default=0)
        if self.rows is not None and self.rows < height:
            raise ValueError(f"data has {height} rows but rows is {self.rows}")
        if self.columns is not None and self.columns < width:
            raise ValueError(f"data has {width} columns but columns is {self.columns}")


def _normalize_data(raw, convert, path):
    if not isinstance(raw, list) or not raw:
        raise DslError(
            "DSL_SCHEMA_INVALID",
            "data is a list of rows, each a list of cell values.",
            hint="data: [[Item, Qty], [Bolt, 4]]",
            path=path,
        )
    out = []
    for r, row in enumerate(raw):
        if not isinstance(row, list) or not row:
            raise DslError(
                "DSL_SCHEMA_INVALID", "Each row is a non-empty list of cells.", path=join_path(path, r)
            )
        cells = []
        for c, cell in enumerate(row):
            if cell is None:
                cells.append("")
            elif isinstance(cell, (str, int, float)) and not isinstance(cell, bool):
                cells.append(str(cell))
            else:
                raise DslError(
                    "DSL_SCHEMA_INVALID",
                    f"A cell is text or a number, got {cell!r}.",
                    path=join_path(path, r, c),
                )
        out.append(cells)
    return out


def _index(value, path) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise DslError("DSL_SCHEMA_INVALID", f"Expected an index (0 or more), got {value!r}.", path=path)
    return value


def _normalize_datum(raw, convert, path):
    if not isinstance(raw, dict) or len(raw) != 1 or next(iter(raw)) not in ("vertex", "edges"):
        raise DslError(
            "DSL_SCHEMA_INVALID",
            "datum is {vertex: i} or {edges: [i, j]}.",
            hint="The origin of a hole table: one vertex, or two edges that cross.",
            path=path,
        )
    kind, value = next(iter(raw.items()))
    if kind == "vertex":
        return {"vertex": _index(value, join_path(path, "vertex"))}
    if not isinstance(value, list) or len(value) != 2:
        raise DslError(
            "DSL_SCHEMA_INVALID", "edges lists two edge indices [i, j].", path=join_path(path, "edges")
        )
    return {"edges": [_index(v, join_path(path, "edges", i)) for i, v in enumerate(value)]}


def _normalize_faces(raw, convert, path):
    return [_index(v, join_path(path, i)) for i, v in enumerate(raw)]


def _derive_size(data: list[list[str]]) -> tuple[int, int]:
    return len(data), max(len(row) for row in data)


def _compile_table(node: FeatureNode, state: CompileState):
    a = node.args
    rows, columns = a.get("rows"), a.get("columns")
    data = [list(r) for r in a["data"]] if a.get("data") else None
    if data is not None:
        derived = _derive_size(data)
        rows, columns = rows or derived[0], columns or derived[1]
    kwargs = {
        "table_type": a["type"],
        "view": RefName(a["view"]) if a.get("view") else None,
        "at": list(a["at"]) if a.get("at") else None,
        "anchor": a.get("anchor"),
        "template": a.get("template"),
        "rows": rows,
        "columns": columns,
        "data": data,
        "title": a.get("title"),
        "bom_kind": a.get("bom_kind"),
        "configuration": a.get("configuration"),
        "datum": dict(a["datum"]) if a.get("datum") else None,
        "faces": list(a["faces"]) if a.get("faces") else None,
        "tolerance_class": a.get("tolerance_class") or ("m" if a["type"] == "general_tolerance" else None),
        "unit": "m",
    }
    return [OpCall("tables.insert_table", kwargs)], 0


_TABLE_VARIANTS = {
    "general": "rows and columns (or data: [[...], ...] row-major cell text); title; at, anchor, template",
    "bom": "view (the model view, default the first); bom_kind (top_level, parts_only, indented); "
    "configuration; template; at, anchor",
    "hole": "view; datum ({vertex: i} or {edges: [i, j]}, the origin); faces (hole face indices, "
    "default all holes of the view); template; at, anchor",
    "revision": "template; at, anchor (default the sheet's top right)",
    "weldment_cut_list": "view (a view of a weldment); template; at, anchor",
    "weld": "view (a view of a welded assembly); template; at, anchor",
    "bend": "view (a flat-pattern view); template; at, anchor",
    "punch": "view (a flat-pattern view of a punched part); template; at, anchor",
    "general_tolerance": "tolerance_class (f, m, c or v: ISO 2768); at, anchor",
}


def _table_soft_refs(args) -> list[str]:
    return [args["view"]] if args.get("view") else []


# ---------------------------------------------------------------------------
# specs
# ---------------------------------------------------------------------------


def specs() -> dict:
    return {
        "sheet": OpSpec(
            name="sheet",
            model=SheetOp,
            produces="action",
            compile=_compile_sheet,
            result_key=None,
            summary="Set up the drawing sheet: paper size (A3, ISO first-angle by default), sheet "
            "format, scale and projection, or add a new sheet.",
            doc_types=_DRAWING,
            fields={"width": "length", "height": "length"},
            normalize={"scale": _normalize_scale},
        ),
        "table": OpSpec(
            name="table",
            model=TableOp,
            produces="action",
            compile=_compile_table,
            result_key=None,
            summary="Insert a table: general, BOM, hole, revision, weldment cut list, weld, bend, "
            "punch or ISO 2768 general tolerance.",
            doc_types=_DRAWING,
            normalize={
                "at": _lengths(2),
                "data": _normalize_data,
                "datum": _normalize_datum,
                "faces": _normalize_faces,
            },
            soft_refs=_table_soft_refs,
            variants=_TABLE_VARIANTS,
        ),
    }


__all__ = ["COMMON_FIELDS", "TYPE_FIELDS", "specs"]
