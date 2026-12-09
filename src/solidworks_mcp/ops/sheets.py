"""Drawing sheets: paper size, sheet format, scale and projection, and drawing resources.

``setup_sheet`` (DSL op ``sheet``) and ``list_resources`` (tool ``list_drawing_resources``)
live here.

Verified on SolidWorks 2023 SP5 (Professional licence):

* ``IDrawingDoc.SetupSheet6`` (17 arguments) sets up the active sheet and ``NewSheet4`` adds one
  (``NewSheet3`` / ``NewSheet2`` and ``SetupSheet5`` / ``SetupSheet4`` are the fallbacks for
  older releases). Both return ``True``; the result is read back from ``ISheet.GetProperties2``
  (paper size, template, scale 1, scale 2, first angle, width, height) and
  ``GetTemplateName`` / ``GetSheetFormatName``. The scale is stored as given, ``Scale1 : Scale2``.
* ``TemplateIn`` picks the sheet format: ``swDwgTemplateCustom`` (12) with ``TemplateName`` a
  ``.slddrt`` path, ``swDwgTemplateNone`` (13) for no format, or the paper size's own value with an
  empty name, which makes SolidWorks load its standard format (``a4 - landscape`` for A4). Width
  and height only matter for ``swDwgPapersUserDefined``. ``SetupSheet6`` leaves the views alone.
* A new drawing opens on ``Sheet1`` with the template's own scale (2:1 in the stock template), so
  ``scale=None`` keeps whatever the sheet has.
* ``ISheet.SheetFormatVisible`` shows or hides the format (``show_format``).
* The sheet-format, table-template and drawing-template folders come from the user's file
  location settings (:mod:`.libraries`); the table-template preferences name the SolidWorks
  ``lang\\english`` folder itself, so template files are searched there without recursing.
"""

from __future__ import annotations

import glob
import logging
import os

from ..com import compat, constants
from ..com.compat import pm
from ..util import units
from ..util.result import ToolError
from . import libraries

logger = logging.getLogger(__name__)

#: Paper size word -> swDwgPaperSizes_e member name (values resolved from swconst).
PAPER_SIZES: dict[str, str] = {
    "A4": "swDwgPaperA4size",
    "A4_portrait": "swDwgPaperA4sizeVertical",
    "A3": "swDwgPaperA3size",
    "A2": "swDwgPaperA2size",
    "A1": "swDwgPaperA1size",
    "A0": "swDwgPaperA0size",
    "ANSI_A": "swDwgPaperAsize",
    "ANSI_A_portrait": "swDwgPaperAsizeVertical",
    "ANSI_B": "swDwgPaperBsize",
    "ANSI_C": "swDwgPaperCsize",
    "ANSI_D": "swDwgPaperDsize",
    "ANSI_E": "swDwgPaperEsize",
    "custom": "swDwgPapersUserDefined",
}

#: Projection word -> first-angle flag.
PROJECTIONS: dict[str, bool] = {"first": True, "third": False}

#: Kinds ``list_drawing_resources`` accepts.
RESOURCE_KINDS = ("sheet_formats", "drawing_templates", "table_templates", "paper_sizes")

#: swDwgPaperSizes_e (2023), used when the live enum is unavailable.
_PAPER_FALLBACK = {
    "swDwgPaperAsize": 0,
    "swDwgPaperAsizeVertical": 1,
    "swDwgPaperBsize": 2,
    "swDwgPaperCsize": 3,
    "swDwgPaperDsize": 4,
    "swDwgPaperEsize": 5,
    "swDwgPaperA4size": 6,
    "swDwgPaperA4sizeVertical": 7,
    "swDwgPaperA3size": 8,
    "swDwgPaperA2size": 9,
    "swDwgPaperA1size": 10,
    "swDwgPaperA0size": 11,
    "swDwgPapersUserDefined": 12,
}
#: swDwgTemplates_e: no sheet format / a format file.
_TEMPLATE_CUSTOM = 12
_TEMPLATE_NONE = 13

#: Paper size word -> (width, height) in millimetres, landscape unless the word says portrait.
PAPER_MM: dict[str, tuple[float, float]] = {
    "A4": (297.0, 210.0),
    "A4_portrait": (210.0, 297.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
    "A1": (841.0, 594.0),
    "A0": (1189.0, 841.0),
    "ANSI_A": (279.4, 215.9),
    "ANSI_A_portrait": (215.9, 279.4),
    "ANSI_B": (431.8, 279.4),
    "ANSI_C": (558.8, 431.8),
    "ANSI_D": (863.6, 558.8),
    "ANSI_E": (1117.6, 863.6),
}

#: Standard sheet formats per size, in order of preference (file stems in the sheet-format folder).
#: ISO formats for the A series (first-angle drawings), landscape formats elsewhere.
_STANDARD_FORMATS: dict[str, tuple[str, ...]] = {
    "A4": ("a4 - landscape",),
    "A4_portrait": ("a4 - portrait",),
    "A3": ("a3 - iso", "a3 - landscape"),
    "A2": ("a2 - iso", "a2 - landscape"),
    "A1": ("a1 - iso", "a1 - landscape"),
    "A0": ("a0 - iso", "a0 - landscape"),
    "ANSI_A": ("a - landscape",),
    "ANSI_A_portrait": ("a - portrait",),
    "ANSI_B": ("b - landscape",),
    "ANSI_C": ("c - landscape",),
    "ANSI_D": ("d - landscape",),
    "ANSI_E": ("e - landscape",),
}

#: Table type -> (preference key, file pattern, name filter) for :func:`table_template_files`.
TABLE_TEMPLATE_PATTERNS: dict[str, str] = {
    "bom": "*.sldbomtbt",
    "hole": "*.sldholtbt",
    "revision": "*.sldrevtbt",
    "weldment_cut_list": "*.sldwldtbt",
    "weld": "*.sldwldtbt",
    "bend": "*.sldbndtbt",
    "punch": "*.sldpuntbt",
    "general": "*.sldtbt",
}


def paper_values() -> dict[str, int]:
    """``{paper size word: swDwgPaperSizes_e value}`` from the installed ``swconst``."""
    found = constants.members("swDwgPaperSizes_e", _PAPER_FALLBACK)
    return {word: found.get(member, _PAPER_FALLBACK[member]) for word, member in PAPER_SIZES.items()}


def _word_of(value) -> str | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    for word, code in paper_values().items():
        if code == number:
            return word
    return None


# ---------------------------------------------------------------------------
# Sheet formats
# ---------------------------------------------------------------------------


def _format_roots(app) -> list[str]:
    return libraries.folders(app, "sheet_formats")


def _resolve_format(app, format: str | None, size: str) -> tuple[int, str]:
    """``(TemplateIn, TemplateName)`` for the ``format`` argument.

    ``None`` -> the standard format of ``size`` (a file when the folder has one, else the paper
    size's own template value with an empty name, which SolidWorks resolves itself).
    """
    sizes = paper_values()
    if format is None:
        if size == "custom":
            return _TEMPLATE_NONE, ""
        roots = _format_roots(app)
        for stem in _STANDARD_FORMATS.get(size, ()):
            found = libraries.find_named(roots, stem, ("*.slddrt",)) if roots else None
            if found:
                return _TEMPLATE_CUSTOM, found
        return sizes[size], ""
    if str(format).strip().lower() in ("none", ""):
        return _TEMPLATE_NONE, ""
    text = str(format).strip()
    found = text if os.path.isfile(text) else libraries.find_named(_format_roots(app), text, ("*.slddrt",))
    if not found:
        raise ToolError(
            "FORMAT_NOT_FOUND",
            f"No sheet format {format!r} found.",
            hint="Pass a .slddrt path, a name from list_drawing_resources(kind='sheet_formats') "
            "(for example 'a3 - iso'), or 'none'.",
        )
    return _TEMPLATE_CUSTOM, found


# ---------------------------------------------------------------------------
# setup_sheet
# ---------------------------------------------------------------------------


def _sheet(doc):
    sheet = pm(doc, "GetCurrentSheet", default=None)
    if sheet is None:
        raise ToolError(
            "NO_SHEET", "The drawing has no current sheet.", hint="Open or create a drawing first."
        )
    return sheet


def _properties(sheet) -> list[float]:
    values = compat.as_floats(pm(sheet, "GetProperties2", default=None))
    return values if len(values) >= 7 else [0.0] * 8


def _sheet_names(doc) -> list[str]:
    return [str(n) for n in compat.as_list(pm(doc, "GetSheetNames", default=None))]


def _unique_name(doc, base: str | None) -> str:
    names = {n.lower() for n in _sheet_names(doc)}
    if base:
        return base
    index = len(names) + 1
    while f"sheet{index}" in names:
        index += 1
    return f"Sheet{index}"


def _dimensions(size: str, width, height, converter, unit) -> tuple[float, float]:
    """Sheet width and height in metres."""
    if size == "custom":
        if width is None or height is None:
            raise ToolError(
                "MISSING_PARAMETER",
                "A custom sheet needs width and height.",
                hint="Pass width and height, or one of the standard sizes: "
                + ", ".join(w for w in PAPER_SIZES if w != "custom")
                + ".",
            )
        if float(width) <= 0 or float(height) <= 0:
            raise ToolError("INVALID_PARAMETER", "width and height must be positive.")
        return converter.to_meters(width, unit), converter.to_meters(height, unit)
    w, h = PAPER_MM[size]
    return w / 1000.0, h / 1000.0


def _scale_pair(scale, current: list[float]) -> tuple[float, float]:
    if scale is None:
        return (current[2] or 1.0, current[3] or 1.0) if len(current) >= 4 else (1.0, 1.0)
    if not isinstance(scale, (list, tuple)) or len(scale) != 2:
        raise ToolError("INVALID_PARAMETER", f"scale must be [numerator, denominator], got {scale!r}.")
    num, den = float(scale[0]), float(scale[1])
    if num <= 0 or den <= 0:
        raise ToolError("INVALID_PARAMETER", "scale numbers must be positive.")
    return num, den


def _check_size(size: str) -> str:
    if size not in PAPER_SIZES:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown sheet size {size!r}.",
            hint=f"One of: {', '.join(PAPER_SIZES)}.",
        )
    return size


def _call_sheet_api(doc, new: bool, args: dict):
    """Run the SetupSheet*/NewSheet* chain, newest signature first."""
    name, paper, template = args["name"], args["paper"], args["template"]
    scale1, scale2, first = args["scale1"], args["scale2"], args["first_angle"]
    path, width, height = args["template_name"], args["width"], args["height"]
    head = (name, paper, template, scale1, scale2, first, path, width, height)
    zones = (0.0, 0.0, 0.0, 0.0, 0, 0)
    if new:
        candidates = [
            ("NewSheet4", (*head, "", *zones)),
            ("NewSheet3", (*head, "")),
            ("NewSheet2", head),
        ]
    else:
        candidates = [
            ("SetupSheet6", (*head, "", False, *zones)),
            ("SetupSheet5", (*head, "", False)),
            ("SetupSheet4", (*head, "")),
            ("SetupSheet3", head),
        ]
    return compat.invoke_bool(doc, candidates)


def _describe(doc, sheet, converter, unit) -> dict:
    props = _properties(sheet)
    template = pm(sheet, "GetTemplateName", default="") or ""
    if template:
        format_name = os.path.splitext(os.path.basename(template))[0]
    else:
        format_name = "none"
    precision = 6
    return {
        "sheet": pm(sheet, "GetName", default=None),
        "size": _word_of(props[0]),
        "width": round(converter.from_meters(props[5], unit), precision),
        "height": round(converter.from_meters(props[6], unit), precision),
        "format": format_name,
        "scale": [props[2], props[3]],
        "projection": "first" if props[4] else "third",
    }


def setup_sheet(
    session,
    *,
    name: str | None = None,
    size: str = "A3",
    width: float | None = None,
    height: float | None = None,
    format: str | None = None,
    show_format: bool | None = None,
    scale: list[float] | None = None,
    projection: str = "first",
    new: bool = False,
    unit: str | None = None,
    converter=None,
) -> dict:
    """Set up the active sheet of the active drawing, or add a new sheet (``new=True``).

    ``size`` is a :data:`PAPER_SIZES` word; ``custom`` needs ``width`` and ``height``
    (lengths in ``unit``). ``format`` is a ``.slddrt`` path, a sheet format name found
    in the sheet-format folders (``a3 - iso``), or ``"none"`` for no format; ``None``
    picks the standard format for ``size`` (the ISO one for the A series). ``scale`` is
    ``[num, den]``; ``None`` keeps the sheet's scale (1:1 on a new sheet). ``name``
    renames the sheet (or names the new one). ``show_format`` shows or hides the format.

    Returns ``{sheet, size, width, height, format, scale, projection, api}``
    (width/height in ``unit``; ``api`` is the SolidWorks method that did the work).
    """
    doc = session.require_doc("DRAWING")
    converter = converter or units.UnitConverter(session.config.default_unit)
    size = _check_size(size)
    key = str(projection).lower()
    if key not in PROJECTIONS:
        raise ToolError("INVALID_PARAMETER", f"projection must be first or third, got {projection!r}.")
    meters_w, meters_h = _dimensions(size, width, height, converter, unit)
    template, template_name = _resolve_format(session.app, format, size)
    current = [] if new else _properties(_sheet(doc))
    scale1, scale2 = _scale_pair(scale, current)
    sheet_name = _unique_name(doc, name) if new else (name or pm(_sheet(doc), "GetName", default="Sheet1"))
    report = _call_sheet_api(
        doc,
        new,
        {
            "name": sheet_name, "paper": paper_values()[size], "template": template,
            "scale1": scale1, "scale2": scale2, "first_angle": PROJECTIONS[key],
            "template_name": template_name, "width": meters_w, "height": meters_h,
        },
    )  # fmt: skip
    if not report.ok:
        raise ToolError(
            "SHEET_SETUP_FAILED",
            f"SolidWorks did not {'add' if new else 'set up'} the sheet {sheet_name!r} ({size}).",
            hint="Check that the name is unique in the drawing and that the format file opens.",
            details={"attempts": report.diagnostic()},
        )
    sheet = _sheet(doc)
    if show_format is not None:
        try:
            sheet.SheetFormatVisible = bool(show_format)
        except Exception as exc:
            logger.debug("SheetFormatVisible failed: %s", exc)
    result = _describe(doc, sheet, converter, unit)
    result["api"] = (report.signature or "").split("/")[0]
    return result


# ---------------------------------------------------------------------------
# list_resources
# ---------------------------------------------------------------------------


def _entries(paths: list[str]) -> list[dict]:
    return [{"name": os.path.splitext(os.path.basename(p))[0], "path": p} for p in paths]


def table_template_files(app, table_type: str) -> list[str]:
    """Table template files of ``table_type`` in its template folders (not recursive below one level).

    The cut-list and weld templates share an extension; names starting with ``weld`` belong to
    the weld table.
    """
    from .libraries import TABLE_TEMPLATE_EXTENSIONS

    pattern = TABLE_TEMPLATE_PATTERNS[table_type]
    found: list[str] = []
    for root in libraries.folders(app, TABLE_TEMPLATE_EXTENSIONS[table_type]):
        for where in (os.path.join(root, pattern), os.path.join(root, "*", pattern)):
            for path in sorted(glob.glob(where)):
                if path not in found:
                    found.append(path)
    if table_type in ("weld", "weldment_cut_list"):
        is_weld = [p for p in found if "weld" in os.path.basename(p).lower()]
        return is_weld if table_type == "weld" else [p for p in found if p not in is_weld]
    return found


def _drawing_templates(app) -> list[dict]:
    paths: list[str] = []
    default = libraries.preference(app, "default_drawing_template")
    if default and os.path.isfile(default):
        paths.append(default)
    for path in libraries.list_files(libraries.folders(app, "document_templates"), ("*.drwdot",)):
        if path not in paths:
            paths.append(path)
    return _entries(paths)


def _paper_sizes() -> list[dict]:
    sizes = paper_values()
    out = []
    for word in PAPER_SIZES:
        mm = PAPER_MM.get(word)
        out.append(
            {
                "name": word,
                "value": sizes[word],
                "width_mm": mm[0] if mm else None,
                "height_mm": mm[1] if mm else None,
            }
        )
    return out


def list_resources(session, kind: str | None = None) -> dict:
    """Sheet formats, drawing templates, table templates and paper sizes.

    Works without SolidWorks running for ``paper_sizes``; the folder kinds use
    :mod:`.libraries` preferences when SolidWorks is reachable. ``kind`` None = all.
    Returns ``{kind: [...]}`` per requested kind; file entries are
    ``{name, path}``, table templates are ``{type: [{name, path}]}``, paper sizes are
    ``{name, value, width_mm, height_mm}``. Without a connected SolidWorks the folder kinds
    are empty and ``note`` says so.
    """
    if kind is not None and kind not in RESOURCE_KINDS:
        raise ToolError(
            "INVALID_PARAMETER", f"Unknown kind {kind!r}.", hint=f"One of: {', '.join(RESOURCE_KINDS)}."
        )
    wanted = [kind] if kind else list(RESOURCE_KINDS)
    app = getattr(session, "app", None)
    out: dict = {}
    for item in wanted:
        if item == "paper_sizes":
            out[item] = _paper_sizes()
        elif item == "sheet_formats":
            out[item] = _entries(libraries.list_files(_format_roots(app), ("*.slddrt",))) if app else []
        elif item == "drawing_templates":
            out[item] = _drawing_templates(app) if app else []
        else:
            out[item] = (
                {t: _entries(table_template_files(app, t)) for t in TABLE_TEMPLATE_PATTERNS} if app else {}
            )
    if app is None and any(k != "paper_sizes" for k in wanted):
        out["note"] = (
            "SolidWorks is not connected, so the sheet-format, drawing-template and table-template "
            "folders (which come from its file-location settings) were not read."
        )
    return out


__all__ = [
    "PAPER_MM",
    "PAPER_SIZES",
    "PROJECTIONS",
    "RESOURCE_KINDS",
    "TABLE_TEMPLATE_PATTERNS",
    "list_resources",
    "paper_values",
    "setup_sheet",
    "table_template_files",
]
