"""SOLIDWORKS Toolbox: the catalog of standard parts, and fasteners sized for an assembly.

* The catalog comes from the Toolbox data folder (:func:`.libraries.toolbox_paths`): the
  ``browser`` tree of master part files and the ``swbrowser.sldedb`` SQLite database (read-only).
* The shared Toolbox library is never written. A size the master has no configuration for is
  made in a copy (see :func:`prepare_fastener`).

How the database describes the tree (verified on 2023 SP5, the 2023 data; one table family per
standard, its ``TableNamePrefix`` such as ``ISO_``):

* ``Standards``: one row per standard (``IsToolbox`` = 1 for Toolbox, 0 for Hole-Wizard-only
  vendors). ``CategoryID`` names its category table, ``TypeID`` its type table.
* ``<prefix>Categories`` (``Name``, ``TypeID`` = the table that lists the parts of the category,
  ``ISO_TYPE_BS``), ``<prefix>Types`` (``CategoryID``, ``Name``, ``ID``). A browser node is
  ``Category / Type`` (``Bolts and Screws/Hex Bolts and Screws``).
* ``<prefix>TYPE_BS`` and its siblings: one row per part (``ID`` = the type, ``Name``
  ``Hex Bolt Grade AB (4014)``, ``Title``, ``Filename`` of the master part, ``ConfigurationTable``
  and ``DataTable`` with a ``+`` for the prefix). Several parts can share one master file
  (ISO 4014 and ISO 8765 both use ``Hex Bolt GradeAB_ISO``); the configuration name tells them apart.
* ``DataTable`` has one row per size (``SIZE``, ``PITCH``, ``DIAMETER``, ``WIDTH_FLATS``, ...) and
  ``<DataTable>_LENGTHS`` one row per size, length and thread length.
* ``ConfigurationTable`` (the "grid") says how a configuration is made: ``Dimension``
  (``Length@BodySke``), ``ValueList`` (``{[WIDTH_FLATS]}`` = a column of the size row),
  ``AltDataSource`` and ``RelationField`` (another table, filtered), and the
  ``Configuration Name`` template (``{ISO 4014 - [SIZE] x <Grid10> x <Grid20>-<Grid800>}``).
* The browser tree on disk is ``<data>\\browser\\<standard>\\<category>\\<type>\\<master>.sldprt``;
  file names and folders differ in case from the database and the folder of a master can differ
  from its ``Filename``, so masters are found by file name.
* The stock masters hold two configurations (``Default``, ``PreviewCfg``) and named dimensions
  that the equations in the part tie to the grid dimensions (``Length@BodySke``,
  ``Width_flats@Sketch1``, ...); setting those in a new configuration sizes the part.

Routes of :func:`prepare_fastener`:

1. a configuration of the master with the Toolbox name of the size (a Toolbox that has made it);
2. the Toolbox add-in's own sizing: **not available**. The add-in registers no COM API that
   creates a sized part (its API help documents add-in extension points only), so this route is
   skipped;
3. a copy of the master in ``target_dir`` with a configuration made from the database row.
"""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager

from ..com import compat, constants, enums
from ..com.compat import byref_int, pm
from ..com.connection import SolidWorksError
from ..util import units
from ..util.result import ToolError
from . import addins, hole_catalog, libraries

logger = logging.getLogger(__name__)

_DB_UNITS = {"MILLIMETER": "mm", "INCH": "in", "CENTIMETER": "cm", "METER": "m"}
_REL = re.compile(r"\[\s*([^\]=]+?)\s*=\s*([^\]]*?)\s*\]")
_COL = re.compile(r"\[([^\]]+)\]")
_GRID = re.compile(r"<Grid(\d+)>", re.IGNORECASE)
_NUMBER = re.compile(r"\b\d{3,6}(?:-\d+)?\b")
_MAX_LISTED = 40
_NO_APP_NOTE = (
    "SolidWorks is not connected: the installation-default Toolbox folder was used and the "
    "configurations inside the master files were not read."
)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _key(text) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def _natural(text) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(text))]


def _fmt(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(hole_catalog._number(value))


def _float(value) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _same(left, right) -> bool:
    a, b = str(left).strip().lower(), str(right).strip().lower()
    if a == b:
        return True
    fa, fb = _float(a), _float(b)
    return fa is not None and fb is not None and math.isclose(fa, fb, abs_tol=1e-9)


def _factor(db_unit: str) -> float:
    return units.TO_METERS[units.parse_unit(db_unit)]


def _listing(names: list[str]) -> str:
    names = sorted(dict.fromkeys(names), key=_natural)
    text = ", ".join(names[:_MAX_LISTED])
    return text + (f", ... ({len(names)} in all)" if len(names) > _MAX_LISTED else "")


def _not_found(what: str, wanted, names: list[str], where: str = "") -> ToolError:
    return ToolError(
        "TOOLBOX_NOT_FOUND",
        f"No Toolbox {what} named {wanted!r}{where}.",
        hint=f"Call browse_toolbox to list them. Available: {_listing(names) or '(none)'}.",
        details={"available": sorted(dict.fromkeys(names), key=_natural)},
    )


def _ambiguous(what: str, wanted, names: list[str]) -> ToolError:
    return ToolError(
        "TOOLBOX_AMBIGUOUS",
        f"{what.capitalize()} {wanted!r} matches {len(names)} Toolbox entries.",
        hint=f"Use the full name, as browse_toolbox lists it. Matches: {_listing(names)}.",
        details={"matches": names},
    )


def _pick_one(wanted, options: list[tuple[list[str], dict]], what: str, label, where: str = "") -> dict:
    """One option whose keys contain ``wanted`` exactly, else whose keys contain it as a part."""
    key = _key(wanted)
    names = [label(item) for _, item in options]
    if not key:
        raise _not_found(what, wanted, names, where)
    for test in (lambda ks: key in ks, lambda ks: any(key in k for k in ks)):
        found = [item for keys, item in options if test(keys)]
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise _ambiguous(what, wanted, [label(item) for item in found])
    raise _not_found(what, wanted, names, where)


# ---------------------------------------------------------------------------
# the database and the browser tree
# ---------------------------------------------------------------------------


class _Catalog:
    """The Toolbox folder: database tables read lazily, and an index of the master files."""

    def __init__(self, paths: dict):
        self.paths = paths
        self.db = paths.get("database")
        self.browser = paths.get("browser")
        self.tables = libraries.table_names(self.db) if self.db else {}
        self._rows: dict[str, list[dict]] = {}
        self._index: dict[str, list[str]] | None = None

    def rows(self, table: str | None) -> list[dict]:
        real = self.tables.get(str(table or "").lower())
        if not real:
            return []
        if real not in self._rows:
            self._rows[real] = hole_catalog._rows(self.db, real)
        return self._rows[real]

    def real(self, prefix: str, name) -> str | None:
        return hole_catalog._real_table(self.tables, prefix, str(name or "")) if name else None

    def files(self) -> dict[str, list[str]]:
        if self._index is None:
            index: dict[str, list[str]] = {}
            for root, _dirs, names in os.walk(self.browser or ""):
                for name in names:
                    if name.lower().endswith(".sldprt"):
                        index.setdefault(name.lower(), []).append(os.path.join(root, name))
            self._index = index
        return self._index

    def locate(self, std: dict, filename: str) -> str | None:
        base = os.path.basename(str(filename or "").replace("\\", "/")).lower()
        found = sorted(self.files().get(base, []))
        if not found:
            return None
        folder = os.path.join(self.browser, std["folder"]).lower() + os.sep
        mine = [path for path in found if path.lower().startswith(folder)]
        return (mine or found)[0]


def _need_toolbox(paths: dict, *, database: bool = False) -> None:
    if not paths.get("browser"):
        raise ToolError(
            "TOOLBOX_NOT_FOUND",
            "No SOLIDWORKS Toolbox data folder was found (no 'browser' folder).",
            hint="Install the Toolbox, or set SOLIDWORKS_TOOLBOX_DATA to the folder that holds "
            "'browser' (C:\\SOLIDWORKS Data by default).",
        )
    if database and not paths.get("database"):
        raise ToolError(
            "TOOLBOX_NOT_FOUND",
            "The Toolbox database (swbrowser.sldedb) was not found next to the browser folder.",
            hint="Sizes come from <data>\\lang\\<language>\\swbrowser.sldedb; repair the Toolbox "
            "installation or set SOLIDWORKS_TOOLBOX_DATA.",
        )


def _children(folder: str) -> dict[str, str]:
    try:
        return {n.lower(): n for n in os.listdir(folder) if os.path.isdir(os.path.join(folder, n))}
    except OSError:
        return {}


def _standards(cat: _Catalog) -> list[dict]:
    folders = _children(cat.browser)
    out = []
    if not cat.db:
        return [{"name": n, "folder": n, "prefix": "", "units": "mm", "disk": True} for n in folders.values()]
    for row in cat.rows("standards"):
        if not row.get("istoolbox") or row.get("installed") == 0 or row.get("enabled") == 0:
            continue
        name = re.sub(r"[^\w .\-]", "", str(row.get("name") or "")).strip()
        folder = folders.get(name.lower())
        if not folder:
            continue
        out.append(
            {
                "name": name,
                "folder": folder,
                "prefix": str(row.get("tablenameprefix") or ""),
                "units": _DB_UNITS.get(str(row.get("defaultunits") or "").upper(), "mm"),
                "category_table": row.get("categoryid"),
                "type_table": row.get("typeid"),
            }
        )
    return sorted(out, key=lambda s: s["name"].lower())


def _db_categories(cat: _Catalog, std: dict) -> list[dict]:
    types = cat.rows(std["type_table"])
    grouped: dict[str, dict] = {}
    for row in cat.rows(std["category_table"]):
        if not row.get("istoolbox") or row.get("enabled") == 0:
            continue
        table = str(row.get("typeid") or "")
        mine = [t for t in types if str(t.get("categoryid") or "").lower() == table.lower()]
        mine = [t for t in mine if t.get("enabled") != 0]
        for t in mine or [{"name": None, "id": None}]:
            path = f"{row['name']}/{t['name']}" if t.get("name") else str(row["name"])
            node = grouped.setdefault(
                path,
                {"path": path, "category": row["name"], "type": t.get("name"), "table": table, "ids": []},
            )
            if t.get("id"):
                node["ids"].append(str(t["id"]).lower())
    return sorted(grouped.values(), key=lambda c: c["path"].lower())


def _disk_categories(cat: _Catalog, std: dict) -> list[dict]:
    root = os.path.join(cat.browser, std["folder"])
    out = []
    for folder, _dirs, names in os.walk(root):
        if any(n.lower().endswith(".sldprt") for n in names):
            path = os.path.relpath(folder, root).replace(os.sep, "/")
            head, _, tail = path.partition("/")
            out.append({"path": path, "category": head, "type": tail or None, "dir": folder})
    return sorted(out, key=lambda c: c["path"].lower())


def _categories(cat: _Catalog, std: dict) -> list[dict]:
    return _disk_categories(cat, std) if std.get("disk") else _db_categories(cat, std)


def _match_categories(wanted: str, categories: list[dict], standard: str) -> list[dict]:
    """The category nodes ``wanted`` names: ``Category/Type``, a whole ``Category``, or a type."""
    key = _key(wanted)
    where = f" in standard {standard}"
    for field in ("path", "category", "type"):
        found = [c for c in categories if key and _key(c.get(field) or "") == key]
        if found:
            return found
    partial = [c for c in categories if key and key in _key(c["path"])]
    if partial:
        if len({c["category"] for c in partial}) > 1 and len(partial) > 1:
            raise _ambiguous("category", wanted, [c["path"] for c in partial])
        return partial
    raise _not_found("category", wanted, [c["path"] for c in categories], where)


def _db_parts(cat: _Catalog, std: dict, node: dict) -> list[dict]:
    out = []
    for row in cat.rows(node["table"]):
        if row.get("enabled") == 0:
            continue
        if node["ids"] and str(row.get("id") or "").lower() not in node["ids"]:
            continue
        name = str(row.get("name") or row.get("title") or "")
        out.append(
            {
                "name": name,
                "title": str(row.get("title") or name),
                "path": cat.locate(std, row.get("filename")),
                "filename": str(row.get("filename") or ""),
                "config_table": cat.real(std["prefix"], row.get("configurationtable")),
                "data_table": cat.real(std["prefix"], row.get("datatable")),
                "units": _DB_UNITS.get(str(row.get("datatableunits") or "").upper(), std["units"]),
                "category": node["path"],
            }
        )
    return out


def _disk_parts(node: dict) -> list[dict]:
    out = []
    for name in sorted(os.listdir(node["dir"])):
        if name.lower().endswith(".sldprt"):
            stem = os.path.splitext(name)[0]
            path = os.path.join(node["dir"], name)
            out.append({"name": stem, "title": stem, "path": path, "category": node["path"]})
    return out


def _parts(cat: _Catalog, std: dict, nodes: list[dict]) -> list[dict]:
    parts = []
    for node in nodes:
        parts.extend(_disk_parts(node) if std.get("disk") else _db_parts(cat, std, node))
    return sorted(parts, key=lambda p: (p["name"].lower(), p["title"].lower()))


def _part_keys(part: dict, std: dict) -> list[str]:
    stem = os.path.splitext(os.path.basename(part.get("path") or part.get("filename") or ""))[0]
    keys = [_key(part["name"]), _key(part["title"]), _key(stem), _key(part["name"] + part["title"])]
    for number in _NUMBER.findall(part["name"] + " " + part["title"]):
        keys.extend((_key(number), _key(f"{std['name']} {number}")))
    return [k for k in keys if k]


def _match_part(wanted: str, parts: list[dict], std: dict, category: str) -> dict:
    key = _key(wanted)
    where = f" in category {category}"
    for field in ("name", "title"):  # exact name first, then exact title, to split shared keys
        found = [p for p in parts if _key(p[field]) == key]
        if len(found) == 1:
            return found[0]
    options = [(_part_keys(p, std), p) for p in parts]
    names = [p["name"] for p in parts]

    def label(p: dict) -> str:  # several parts can share a name (ANSI: "Regular"): add the title
        return p["name"] if names.count(p["name"]) == 1 else f"{p['name']} [{p['title']}]"

    return _pick_one(wanted, options, "part", label, where)


# ---------------------------------------------------------------------------
# sizes: the grid, the size row, lengths
# ---------------------------------------------------------------------------


def _grid(cat: _Catalog, part: dict) -> list[dict]:
    items = [r for r in cat.rows(part.get("config_table")) if isinstance(r.get("grid_item_number"), int)]
    return sorted(items, key=lambda r: r["grid_item_number"])


def _fill(template, row: dict, grid: dict) -> str:
    text = str(template or "").strip()
    if text.startswith("{") and text.endswith("}"):
        text = text[1:-1]
    text = _GRID.sub(lambda m: grid.get(int(m.group(1)), ""), text)
    return _COL.sub(lambda m: _fmt(row.get(m.group(1).strip().lower())), text)


def _size_template(grid: list[dict]) -> str:
    for item in grid:
        if item["grid_item_number"] == 1 and item.get("valuelist"):
            return str(item["valuelist"])
    return "{[size]}"


def _size_rows(cat: _Catalog, part: dict, grid: list[dict]) -> list[dict]:
    template = _size_template(grid)
    rows = []
    for row in cat.rows(part.get("data_table")):
        if row.get("enabled") == 0 or row.get("size") in (None, ""):
            continue
        rows.append({**row, "_label": _fill(template, row, {})})
    return rows


def _find_size(rows: list[dict], wanted: str) -> list[dict]:
    key = _key(wanted)
    for test in (lambda r: _key(r["_label"]), lambda r: _key(r["size"])):
        found = [r for r in rows if test(r) == key]
        if found:
            return found
    return []


def _rhs(text: str, main: dict, grid: dict):
    m = re.fullmatch(r"Controller@(\w+)", text, re.IGNORECASE)
    if m:
        return main.get(m.group(1).lower())
    g = _GRID.fullmatch(text)
    return grid.get(int(g.group(1)), "") if g else text


def _related(rows: list[dict], relation: str, main: dict, grid: dict) -> list[dict]:
    conds = _REL.findall(relation or "")
    out = []
    for row in rows:
        if row.get("enabled") == 0:
            continue
        if all(_same(row.get(col.lower(), ""), _rhs(rhs, main, grid)) for col, rhs in conds):
            out.append(row)
    return out


def _is_length(item: dict) -> bool:
    return str(item.get("grid_item_name") or "").strip().lower() == "length" and bool(
        item.get("altdatasource")
    )


def _value_column(item: dict) -> str:
    m = _COL.search(str(item.get("valuelist") or ""))
    return m.group(1).strip().lower() if m else ""


def _length_values(cat: _Catalog, std: dict, part: dict, grid: list[dict], main: dict) -> list[float]:
    for item in grid:
        if _is_length(item):
            rows = cat.rows(cat.real(std["prefix"], item["altdatasource"]))
            column = _value_column(item)
            found = {_float(r.get(column)) for r in _related(rows, item.get("relationfield"), main, {})}
            return sorted(v for v in found if v is not None)
    return []


def _lengths_text(values: list[float]) -> str:
    return ", ".join(_fmt(v) for v in values)


# ---------------------------------------------------------------------------
# resolving one size into a configuration recipe
# ---------------------------------------------------------------------------


def _choose(item: dict, rows: list[dict], length_db, thread_db):
    """The row of an alternate table that a grid item takes."""
    column = _value_column(item)
    name = str(item.get("grid_item_name") or "").lower()
    if _is_length(item) and length_db is not None:
        rows = [r for r in rows if (v := _float(r.get(column))) is not None and _close(v, length_db)]
    elif "thread" in name and "length" in name and rows:
        if thread_db is not None:
            rows = [r for r in rows if (v := _float(r.get(column))) is not None and _close(v, thread_db)]
        else:
            rows = sorted(
                rows, key=lambda r: _float(r.get(column)) if _float(r.get(column)) is not None else 1e9
            )
    return rows[0] if rows else None


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-4 * max(1.0, abs(a), abs(b))


class _Recipe:
    """What to do in the copy: configuration name, dimensions, features to suppress."""

    def __init__(self):
        self.name = ""
        self.dims: list[tuple[str, float, bool]] = []  # (dimension, value in db units, no conversion)
        self.suppress: list[str] = []
        self.grid: dict[int, str] = {}
        self.length_db: float | None = None
        self.thread_db: float | None = None
        self.warnings: list[str] = []


def _thread_display(cat: _Catalog, std: dict, item: dict, main: dict, grid: dict, recipe: _Recipe) -> None:
    rows = _related(
        cat.rows(cat.real(std["prefix"], item.get("altdatasource"))), item.get("relationfield"), main, grid
    )
    chosen = next((r for r in rows if str(r.get("description") or "").lower() == "simplified"), None)
    if chosen is None and rows:
        chosen = sorted(rows, key=lambda r: _float(r.get("droplistorder")) or 0)[0]
    if chosen is not None:
        grid[item["grid_item_number"]] = str(chosen.get("description") or "")
        recipe.suppress = [n.strip() for n in str(chosen.get("offfeatures") or "").split(",") if n.strip()]


def _item_value(cat, std, item, main, grid, length_db, thread_db):
    """(value text, error) of one grid item: from the size row or an alternate table."""
    alt = item.get("altdatasource")
    if not alt:
        return _fill(item.get("valuelist"), main, grid), None
    rows = cat.rows(cat.real(std["prefix"], alt))
    row = _choose(item, _related(rows, item.get("relationfield"), main, grid), length_db, thread_db)
    if row is None:
        return "", f"no row in {alt}"
    return _fill(item.get("valuelist"), row, grid), None


def _recipe(cat, std, part, grid_items, main, label, length_db, thread_db) -> _Recipe:
    recipe = _Recipe()
    recipe.length_db, recipe.thread_db = length_db, thread_db
    grid = recipe.grid
    grid[1] = label
    for item in grid_items:
        number = item["grid_item_number"]
        if number <= 1 or str(item.get("grid_item_type") or "").lower() == "edit" and number != 999:
            continue
        dim = str(item.get("dimension") or "")
        if dim.upper() == "SUPPRESSION":
            _thread_display(cat, std, item, main, grid, recipe)
            continue
        text, error = _item_value(cat, std, item, main, grid, length_db, thread_db)
        if error:
            recipe.warnings.append(f"grid item {number} ({dim or item.get('grid_item_name')}): {error}")
            continue
        grid[number] = text
        value = _float(text)
        if dim and "[" in str(item.get("valuelist") or ""):
            if value is None:
                recipe.warnings.append(f"{dim}: value {text!r} is not a number")
            else:
                recipe.dims.append((dim, value, bool(item.get("nounitconversion"))))
    template = grid.get(999)
    recipe.name = _clean_name(template or f"{part['title']} - {label}")
    return recipe


def _clean_name(name: str) -> str:
    return re.sub(r'[@/\\:*?"<>|]', "_", name).strip()


def _needs_length(grid_items: list[dict]) -> bool:
    return any(_is_length(i) for i in grid_items)


# ---------------------------------------------------------------------------
# browse
# ---------------------------------------------------------------------------


def _addin_state(session) -> dict:
    app = getattr(session, "app", None)
    try:
        entries = addins.list_addins(session if app is not None else None)
    except Exception:  # noqa: BLE001 - informational only
        entries = []
    found = [e for e in entries if "toolbox" in (e.get("title") or "").lower()]
    loaded = any(e.get("loaded") for e in found) if found and app is not None else None
    return {"registered": bool(found), "loaded": loaded, "titles": [e["title"] for e in found]}


def _yaml(text) -> str:
    return hole_catalog._yaml_text(str(text))


def _snippet(std: dict, category: str, part: dict, size: str, lengths: list[float]) -> str:
    fields = [
        "id: fastener_1",
        "op: fastener",
        f"standard: {_yaml(std['name'])}",
        f"category: {_yaml(category)}",
        f"part: {_yaml(part['name'])}",
        f"size: {_yaml(size)}",
    ]
    if lengths:
        fields.append(f"length: {_fmt(lengths[len(lengths) // 2])}")
    fields.append("position: [0, 0, 0]")
    return "- {" + ", ".join(fields) + "}"


def _open_configurations(session, path: str | None) -> list[str] | None:
    """Configuration names of a part file, or ``None`` when they cannot be read."""
    if not path or getattr(session, "app", None) is None:
        return None
    try:
        with _opened(session, path, readonly=True) as (doc, _mine):
            return _config_names(doc)
    except Exception as exc:  # noqa: BLE001 - informational
        logger.info("could not read configurations of %s: %s", path, exc)
        return None


def browse(
    session,
    standard: str | None = None,
    category: str | None = None,
    part: str | None = None,
    size: str | None = None,
) -> dict:
    """One level of the Toolbox tree at a time.

    * no arguments: ``{paths: {data, browser, database}, addin: {registered, loaded, titles},
      standards}``
    * ``standard``: adds ``categories`` (``"Bolts and Screws/Hex Bolts and Screws"``: category and
      type, as the Toolbox browser nests them)
    * ``category``: adds ``parts: [{name, title, path}]`` (``path`` is the master file)
    * ``part``: adds ``sizes``, ``lengths`` (every length of the part), ``lengths_by_size``,
      ``units`` and ``configurations`` already in the master
    * ``size``: adds ``lengths`` for that size and a ready-to-paste ``snippet``
      (a ``fastener`` op line)

    Names match case-insensitively; ``category`` also accepts a whole category (``Bolts and
    Screws``) or just a type. Works without SolidWorks running (installation-default data folder;
    ``note`` says so). Unknown names raise ``ToolError`` (``TOOLBOX_NOT_FOUND``) listing what
    exists. Verified on SolidWorks 2023.
    """
    app = getattr(session, "app", None)
    paths = libraries.toolbox_paths(app)
    _need_toolbox(paths)
    cat = _Catalog(paths)
    stds = _standards(cat)
    out: dict = {"paths": paths, "addin": _addin_state(session), "standards": [s["name"] for s in stds]}
    if app is None:
        out["note"] = _NO_APP_NOTE
    if not cat.db:
        out["note"] = (
            out.get("note", "") + " The database was not found: only the folder tree is listed, "
            "without sizes."
        ).strip()
    if standard is None:
        for name, value in (("category", category), ("part", part), ("size", size)):
            if value is not None:
                raise ToolError("MISSING_PARAMETER", f"{name} needs a standard.", hint="Pass standard first.")
        return out
    std = _pick_one(
        standard, [([_key(s["name"]), _key(s["folder"])], s) for s in stds], "standard", lambda s: s["name"]
    )
    categories = _categories(cat, std)
    out.update({"standard": std["name"], "categories": [c["path"] for c in categories]})
    if category is None:
        _no_deeper(part, size, "category")
        return out
    nodes = _match_categories(category, categories, std["name"])
    parts = _parts(cat, std, nodes)
    same = len({n["category"] for n in nodes}) == 1
    out["category"] = nodes[0]["path"] if len(nodes) == 1 else (nodes[0]["category"] if same else category)
    out["parts"] = [{"name": p["name"], "title": p["title"], "path": p["path"]} for p in parts]
    if part is None:
        _no_deeper(None, size, "part")
        return out
    chosen = _match_part(part, parts, std, out["category"])
    _browse_part(session, cat, std, out, chosen, size)
    return out


def _no_deeper(part, size, missing: str) -> None:
    for name, value in (("part", part), ("size", size)):
        if value is not None:
            raise ToolError("MISSING_PARAMETER", f"{name} needs a {missing}.", hint=f"Pass {missing} too.")


def _browse_part(session, cat: _Catalog, std: dict, out: dict, part: dict, size: str | None) -> None:
    out["part"] = part["name"]
    out["title"] = part["title"]
    out["path"] = part["path"]
    configs = _open_configurations(session, part["path"])
    out["configurations"] = configs or []
    if configs is None and getattr(session, "app", None) is None:
        out["note"] = _NO_APP_NOTE
    grid = _grid(cat, part)
    rows = _size_rows(cat, part, grid)
    out["units"] = part.get("units", "mm")
    labels = sorted(dict.fromkeys(r["_label"] for r in rows), key=_natural)
    out["sizes"] = labels
    by_size = {r["_label"]: _length_values(cat, std, part, grid, r) for r in rows}
    if any(by_size.values()):
        out["lengths_by_size"] = {
            k: v for k, v in sorted(by_size.items(), key=lambda kv: _natural(kv[0])) if v
        }
        out["lengths"] = sorted({v for values in by_size.values() for v in values})
    else:
        out["lengths"] = []
    if not rows:
        out["note"] = (out.get("note", "") + f" No size table found for {part['name']}.").strip()
    if size is None:
        return
    found = _find_size(rows, size)
    if not found:
        raise _size_error(part, size, labels)
    out["size"] = found[0]["_label"]
    lengths = by_size[found[0]["_label"]]
    out["lengths"] = lengths
    out["snippet"] = _snippet(std, out["category"], part, out["size"], lengths)


def _size_error(part: dict, size, labels: list[str]) -> ToolError:
    return ToolError(
        "TOOLBOX_SIZE_UNAVAILABLE",
        f"{part['name']} has no size {size!r}.",
        hint=f"Call browse_toolbox with the part to list its sizes. Sizes: {_listing(labels) or '(none)'}.",
        details={"sizes": labels},
    )


# ---------------------------------------------------------------------------
# documents: open, configurations, save
# ---------------------------------------------------------------------------


def _config_names(doc) -> list[str]:
    return [str(n) for n in compat.as_list(pm(doc, "GetConfigurationNames", default=None))]


def _active_title(app) -> str | None:
    active = pm(app, "ActiveDoc", default=None)
    return pm(active, "GetTitle", default=None) if active is not None else None


@contextmanager
def _opened(session, path: str, *, readonly: bool):
    """The part at ``path``, opened silently. Yields ``(doc, mine)``.

    A document that is already open is used as it is (``mine`` False) and never closed. One
    opened here is closed on exit, unsaved, and the previously active document is re-activated.
    """
    app = session.app
    existing = pm(app, "GetOpenDocumentByName", path, default=None)
    if existing is not None and not isinstance(existing, (bool, int, str)):
        yield existing, False
        return
    before = _active_title(app)
    errors, warnings = byref_int(), byref_int()
    options = enums.OPEN_SILENT | (enums.OPEN_READONLY if readonly else 0)
    doc = app.OpenDoc6(path, enums.DOC_PART, options, "", errors, warnings)
    if doc is None:
        raise SolidWorksError(
            "OPEN_FAILED",
            f"Could not open '{os.path.basename(path)}' (errors={errors.value}).",
            {"errors": errors.value, "path": path},
        )
    try:
        yield doc, True
    finally:
        title = pm(doc, "GetTitle", default=None)
        if title:
            pm(app, "CloseDoc", title, default=None)
        if before:
            pm(app, "ActivateDoc3", before, False, enums.ACTIVATE_DONT_REBUILD, byref_int(), default=None)


def _match_config(names: list[str], wanted: str) -> str | None:
    key = _key(wanted)
    for name in names:
        if name == wanted:
            return name
    return next((n for n in names if _key(n) == key), None)


def _angular_type() -> int | None:
    return constants.members("swDimensionType_e").get("swAngularDimension")


def _set_dimensions(doc, recipe: _Recipe, factor: float) -> list[str]:
    """Set the recipe's dimensions in the active configuration; warnings for what failed."""
    warnings: list[str] = []
    angular = _angular_type()
    for name, value, no_conversion in recipe.dims:
        dim = pm(doc, "Parameter", name, default=None)
        if dim is None:
            warnings.append(f"dimension {name} is not in the master part")
            continue
        if angular is not None and pm(dim, "GetType", default=None) == angular:
            target = math.radians(value)
        else:
            target = value if no_conversion else value * factor
        try:
            compat.set_dimension_value(dim, target)
        except Exception as exc:  # noqa: BLE001 - reported
            warnings.append(f"dimension {name} could not be set: {exc}")
    return warnings


def _verify_dimensions(doc, recipe: _Recipe, factor: float) -> list[str]:
    warnings = []
    for name, value, no_conversion in recipe.dims:
        dim = pm(doc, "Parameter", name, default=None)
        if dim is None:
            continue
        actual = compat.dimension_value(dim)
        target = value if no_conversion else value * factor
        angular = pm(dim, "GetType", default=None) == _angular_type()
        off = actual is not None and not math.isclose(actual, target, rel_tol=1e-6, abs_tol=1e-9)
        if off and not angular:
            warnings.append(f"{name} reads {actual} after the rebuild, expected {target}")
    return warnings


def _suppress_threads(doc, names: list[str]) -> None:
    for name in names:
        feature = compat.find_feature(doc, name) or compat.find_sub_feature(doc, name)
        if feature is not None and not pm(feature, "IsSuppressed", default=False):
            pm(feature, "SetSuppression2", 0, 1, compat.nothing(), default=None)


def _add_configuration(doc, name: str) -> None:
    names = _config_names(doc)
    parent = "Default" if "Default" in names else (names[0] if names else "")
    manager = pm(doc, "ConfigurationManager", default=None)
    # Verified on 2023: AddConfiguration2 takes seven arguments (the last one is Rebuild).
    made = pm(manager, "AddConfiguration2", name, "", "", 0, parent, "", False, default=None)
    if made is None:
        pm(manager, "AddConfiguration", name, "", "", 0, parent, "", default=None)
    if _match_config(_config_names(doc), name) is None:
        raise SolidWorksError(
            "TOOLBOX_COPY_FAILED",
            f"AddConfiguration2 did not create configuration '{name}'.",
            {"hint": "Check that the copy is a SolidWorks part with a 'Default' configuration."},
        )
    pm(doc, "ShowConfiguration2", name, default=None)


def _save(doc) -> None:
    errors, warnings = byref_int(), byref_int()
    report = compat.invoke_bool(doc, [("Save3", (enums.SAVE_SILENT, errors, warnings))])
    if not report.ok:
        raise SolidWorksError(
            "TOOLBOX_COPY_FAILED",
            f"Saving the sized copy failed (errors={errors.value}).",
            {"hint": "Is target_dir writable, and is the copy open and locked elsewhere?"},
        )


#: swToolboxPartType_e.swToolboxCopiedPart: SolidWorks then never swaps the copy for the library master.
TOOLBOX_COPIED_PART = 2
_UNSAFE = re.compile(r'[<>:"/\\|?*]+')


def _mark_copy(doc, description: str) -> None:
    """Flag the copy as a copied Toolbox part and give it the Description a BOM shows."""
    extension = pm(doc, "Extension", default=None)
    if extension is None:
        return
    try:
        extension.ToolboxPartType = TOOLBOX_COPIED_PART
    except Exception:  # noqa: BLE001 - older builds: the copy still works, only unflagged
        pass
    props = pm(extension, "CustomPropertyManager", "", default=None)
    if props is not None:
        # Add3(name, swCustomInfoText, value, swCustomPropertyReplaceValue)
        pm(props, "Add3", "Description", 30, description, 2, default=None)


def _copy_path(dest_dir: str, master: str, configuration: str) -> str:
    """One file per size, named after its configuration, as Toolbox's own copied parts are.

    A copy never shares the master's file name: SolidWorks resolves references by name and
    would load the library master (at its preview size) instead.
    """
    stem = _UNSAFE.sub("_", configuration).strip(" .") or os.path.splitext(os.path.basename(master))[0]
    return os.path.join(dest_dir, stem + os.path.splitext(master)[1])


def _build_configuration(doc, recipe: _Recipe, factor: float) -> list[str]:
    _add_configuration(doc, recipe.name)
    warnings = _set_dimensions(doc, recipe, factor)
    _suppress_threads(doc, recipe.suppress)
    compat.invoke_any(doc, [("EditRebuild3", ())])
    warnings += _verify_dimensions(doc, recipe, factor)
    _mark_copy(doc, recipe.name)
    _save(doc)
    return warnings


def _writable(path: str) -> None:
    os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE)


def _copy_configuration(session, master: str, dest_dir: str, recipe: _Recipe, factor: float) -> dict:
    """Route 3: the sized configuration in a copy of the master. Idempotent."""
    os.makedirs(dest_dir, exist_ok=True)
    copy = _copy_path(dest_dir, master, recipe.name)
    fresh = not os.path.isfile(copy)
    try:
        if fresh:
            shutil.copy2(master, copy)
        _writable(copy)
    except OSError as exc:
        raise ToolError(
            "TOOLBOX_COPY_FAILED",
            f"Could not copy the master to '{copy}': {exc}.",
            hint="Pass a writable target_dir.",
        ) from exc
    try:
        with _opened(session, copy, readonly=False) as (doc, mine):
            existing = _match_config(_config_names(doc), recipe.name)
            if existing:
                return {"file_path": copy, "configuration": existing, "created": False, "warnings": []}
            if not mine and pm(doc, "GetSaveFlag", default=False):
                raise ToolError(
                    "TOOLBOX_COPY_BUSY",
                    f"'{os.path.basename(copy)}' is open with unsaved changes, so a size cannot be added.",
                    hint="Save or close that document (or pass another target_dir), then retry.",
                )
            warnings = _build_configuration(doc, recipe, factor)
            return {"file_path": copy, "configuration": recipe.name, "created": True, "warnings": warnings}
    except Exception:
        if fresh:
            try:
                os.remove(copy)
            except OSError:
                pass
        raise


def _target_dir(session, target_dir: str | None) -> tuple[str, list[str]]:
    """The folder for sized copies: ``target_dir`` (relative to the assembly), or ``Toolbox Parts``."""
    notes: list[str] = []
    active = pm(session.app, "ActiveDoc", default=None)
    path = pm(active, "GetPathName", default="") if active is not None else ""
    base = os.path.dirname(path) if path else ""
    fallback = os.path.join(tempfile.gettempdir(), "SolidWorks MCP Toolbox Parts")
    if target_dir and os.path.isabs(target_dir):
        return os.path.normpath(target_dir), notes
    if not base:
        notes.append(
            "The active document has not been saved, so sized fastener copies go to the temporary "
            f"folder '{fallback}'. Pass an absolute target_dir to keep them."
        )
        return (os.path.normpath(os.path.join(fallback, target_dir)) if target_dir else fallback), notes
    return os.path.normpath(os.path.join(base, target_dir or "Toolbox Parts")), notes


# ---------------------------------------------------------------------------
# prepare_fastener
# ---------------------------------------------------------------------------


def _resolve_part(cat: _Catalog, standard: str, category: str, part: str) -> tuple[dict, dict, dict]:
    stds = _standards(cat)
    std = _pick_one(
        standard, [([_key(s["name"]), _key(s["folder"])], s) for s in stds], "standard", lambda s: s["name"]
    )
    nodes = _match_categories(category, _categories(cat, std), std["name"])
    parts = _parts(cat, std, nodes)
    chosen = _match_part(part, parts, std, category)
    if not chosen.get("path") or not os.path.isfile(chosen["path"]):
        raise ToolError(
            "TOOLBOX_NOT_FOUND",
            f"The master part file for {chosen['name']!r} is not in the Toolbox browser folder.",
            hint=f"Expected a file named '{os.path.basename(chosen.get('filename') or '')}' under "
            f"{cat.browser}. Repair the Toolbox installation or pick another part.",
        )
    return std, chosen, nodes[0]


def _row_for(part: dict, rows: list[dict], size: str, labels: list[str]) -> dict:
    found = _find_size(rows, size)
    if not found:
        raise _size_error(part, size, labels)
    return found[0]


def _length_db(part, std_units: str, length, unit, converter, available: list[float], needed: bool):
    """The requested length in the catalog's unit, checked against ``available``."""
    if length is None:
        if needed:
            raise ToolError(
                "TOOLBOX_SIZE_UNAVAILABLE",
                f"{part['name']} needs a length.",
                hint=f"Pass length ({std_units}): {_lengths_text(available) or 'none listed'}.",
                details={"lengths": available},
            )
        return None
    value = converter.to_meters(float(length), unit) / _factor(std_units)
    if available and not any(_close(value, v) for v in available):
        raise ToolError(
            "TOOLBOX_SIZE_UNAVAILABLE",
            f"{part['name']} has no length {_fmt(round(value, 6))} {std_units} for this size.",
            hint=f"Use one of these lengths ({std_units}): {_lengths_text(available)}.",
            details={"lengths": available, "unit": std_units},
        )
    return value


def prepare_fastener(
    session,
    *,
    standard: str,
    category: str,
    part: str,
    size: str,
    length: float | None = None,
    target_dir: str | None = None,
    unit: str | None = None,
    converter=None,
    thread_length: float | None = None,
) -> dict:
    """A file and configuration ready for ``assemblies.insert_component``.

    Routes, in order:

    1. a configuration of the master that already has the Toolbox name of the size;
    2. the Toolbox add-in's own sizing: not available (it has no callable API), skipped;
    3. a copy of the master in ``target_dir`` (default: a ``Toolbox Parts`` folder next to the
       active assembly; the system temp folder when the assembly is unsaved) with a configuration
       made from the database row: named as Toolbox names it (``ISO 4014 - M8 x 40 x 22-N``), its
       dimensions set from the size row, rebuilt and saved. The copy is one file per size, named
       after that configuration, flagged as a copied Toolbox part, with a ``Description``. An
       existing copy and configuration is reused. The shared Toolbox is never written; documents
       of the user are never saved or closed.

    ``length`` is in ``unit`` (metres from the DSL); ``thread_length`` (optional, same unit) picks
    one of several thread lengths of a bolt, the shortest standard one by default. Standard,
    category, part and size match case-insensitively. Thread display is the Toolbox default
    ``Simplified`` (the ``N`` of the name).

    Returns ``{file_path, configuration, route, part, size, length}`` (length in ``unit``,
    ``None`` for parts without one) plus ``standard``, ``category``, ``created``, ``master``,
    and ``warnings`` when there is something to say. ``route`` is ``master`` or ``copy``. No route
    -> ``ToolError`` ``TOOLBOX_SIZE_UNAVAILABLE`` with the available sizes or lengths in the hint.
    """
    converter = converter or units.UnitConverter(session.config.default_unit)
    paths = libraries.toolbox_paths(session.app)
    _need_toolbox(paths, database=True)
    cat = _Catalog(paths)
    std, found, node = _resolve_part(cat, standard, category, part)
    grid = _grid(cat, found)
    rows = _size_rows(cat, found, grid)
    row = _row_for(found, rows, size, sorted(dict.fromkeys(r["_label"] for r in rows), key=_natural))
    label = row["_label"]
    db_unit = found.get("units", std["units"])
    available = _length_values(cat, std, found, grid, row)
    length_db = _length_db(found, db_unit, length, unit, converter, available, _needs_length(grid))
    if length is not None and not available:
        length_db = None
    thread_db = (
        None if thread_length is None else converter.to_meters(float(thread_length), unit) / _factor(db_unit)
    )
    recipe = _recipe(cat, std, found, grid, row, label, length_db, thread_db)
    warnings = list(recipe.warnings)
    if length is not None and length_db is None:
        warnings.append(f"{found['name']} has no length; length was ignored.")
    shown = None if length_db is None else round(converter.from_meters(length_db * _factor(db_unit), unit), 9)
    result = {
        "part": found["name"],
        "size": label,
        "length": shown,
        "standard": std["name"],
        "category": node["path"],
        "master": found["path"],
    }
    names = _open_configurations(session, found["path"]) or []
    hit = _match_config(names, recipe.name)
    if hit:
        return {
            **result,
            "file_path": found["path"],
            "configuration": hit,
            "route": "master",
            "created": False,
            **({"warnings": warnings} if warnings else {}),
        }
    dest, notes = _target_dir(session, target_dir)
    made = _copy_configuration(session, found["path"], dest, recipe, _factor(db_unit))
    warnings = notes + warnings + made.pop("warnings")
    out = {**result, **made, "route": "copy"}
    if warnings:
        out["warnings"] = warnings
    return out


__all__ = ["browse", "prepare_fastener"]
