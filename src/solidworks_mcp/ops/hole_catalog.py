"""Read-only catalog of what ``hole_wizard`` and ``advanced_hole`` accept.

Standards and fastener types come from :mod:`.holes` (the ``swconst`` enums, with
fallbacks); the sizes come from the Hole Wizard / Toolbox database
(``swbrowser.sldedb``, opened read-only by :mod:`.libraries`). Nothing here needs a
running SolidWorks: with a connected ``session`` the Toolbox location follows the
user's SolidWorks setting, without one the ``SOLIDWORKS_TOOLBOX_DATA`` variable and
the default ``C:\\SOLIDWORKS Data`` are tried.

How the database is read (verified on 2023 SP5):

* ``Standards`` maps a standard to its table prefix: ``SWCONST_ENUM_VALUE`` (the
  ``swWzdHoleStandards_e`` value), ``TableNamePrefix`` (``ISO_``), ``DefaultUnits``
  and ``ScrewClearancesTable``.
* Each standard has fastener tables ``<prefix>TYPE_BS`` (screw heads: counterbore and
  countersink) and ``<prefix>Type_Holes`` (drill sizes, clearances, tapped holes, ...).
  A row's ``SWConst_Enum_Value`` is the ``swWzdHoleStandardFastenerTypes_e`` value,
  ``DataTable`` the size table (``+DATA_BS_X`` means ``<prefix>DATA_BS_X``), and
  ``ValidHoleTypes`` a bit mask: 1 counterbore, 2 countersink, 4 hole, 8 tap, 16 pipe tap.
* A size table has one row per size: ``SIZE`` plus ``DIAMETER``, ``PITCH``,
  ``CBORE_DIA`` ... in the database's units.
"""

from __future__ import annotations

import re
import sqlite3

from ..util.result import ToolError
from . import holes, libraries

#: ``ValidHoleTypes`` bits (hole types a fastener row can be used with).
HOLE_TYPE_BITS = {1: "counterbore", 2: "countersink", 4: "hole", 8: "tap", 16: "pipe_tap"}
_BIT_OF_TYPE = {
    "counterbore": 1,
    "counterbore_slot": 1,
    "countersink": 2,
    "countersink_slot": 2,
    "hole": 4,
    "hole_slot": 4,
    "tap": 8,
    "pipe_tap": 16,
}
HOLE_TYPE_NOTES = {
    "counterbore": "Counterbored hole for a screw head; fastener is a screw (SocketHeadCap, HexBolt, ...).",
    "countersink": "Countersunk hole for a flat head screw (SocketCTSKFlatHead, CTSKFlatHead, ...).",
    "hole": "Plain hole from a table: ScrewClearances (with fit), DrillSizes, TapDrills, DowelHole.",
    "pipe_tap": "Tapered pipe thread (TaperedPipeTap); sizes are pipe sizes such as 1/4.",
    "tap": "Tapped hole (TappedHole, TappedHoleBottoming, ...); sizes such as M8 or #10-24.",
    "legacy": "Old-style hole, no standard size: give diameter and depth.",
    "counterbore_slot": "Counterbore slot; also needs slot_length.",
    "countersink_slot": "Countersink slot; also needs slot_length.",
    "hole_slot": "Straight slot; also needs slot_length.",
}
#: Size-table columns worth returning (lower case), in this order after ``size``.
_KEEP = (
    "diameter",
    "pitch",
    "series",
    "cbore_dia",
    "cbore_depth",
    "head_clearance",
    "head_dia",
    "head_ht",
    "csk_dia",
    "csk_angle",
    "close_fit",
    "normal_fit",
    "loose_fit",
    "tap_drill",
    "thd_depth",
    "thd_length",
    "taper_ang",
    "nominal_fit",
    "clearance_fit",
    "press_fit",
    "transitional_fit",
)
_UNITS = {"MILLIMETER": "mm", "INCH": "in", "CENTIMETER": "cm", "METER": "m"}


# ---------------------------------------------------------------------------
# the database
# ---------------------------------------------------------------------------


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _rows(path: str, table: str) -> list[dict]:
    """Every row of ``table`` as a dict keyed by lower-case column name."""
    names = [c.lower() for c in libraries.columns(path, table)]
    return [
        dict(zip(names, row, strict=False)) for row in libraries.query(path, f"select * from {_quote(table)}")
    ]


def _number(value):
    """``'6.5'`` -> ``6.5``, ``'12'`` -> ``12``; anything else unchanged."""
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return value.replace("\ufffd", "\u00d8")
        return int(number) if number.is_integer() else number
    return value


def _standard_row(path: str, tables: dict[str, str], value: int) -> dict | None:
    if "standards" not in tables:
        return None
    for row in _rows(path, tables["standards"]):
        if row.get("swconst_enum_value") == value:
            return row
    return None


def _real_table(tables: dict[str, str], prefix: str, name: str) -> str | None:
    """``+DATA_BS_X`` -> the real name of ``<prefix>DATA_BS_X``; plain names as they are."""
    wanted = (prefix + name[1:] if name.startswith("+") else name).lower()
    return tables.get(wanted)


def _fastener_rows(path: str, tables: dict[str, str], prefix: str) -> dict[int, dict]:
    """``{fastener enum value: {title, data_table, mask}}`` of one standard."""
    out: dict[int, dict] = {}
    stem = f"{prefix.lower()}type_"
    for lower, real in sorted(tables.items()):
        if not lower.startswith(stem):
            continue
        columns = {c.lower() for c in libraries.columns(path, real)}
        if not {"swconst_enum_value", "datatable"} <= columns:
            continue
        for row in _rows(path, real):
            value = row.get("swconst_enum_value")
            if not isinstance(value, int) or value <= 0 or row.get("enabled") == 0:
                continue
            out.setdefault(
                value,
                {
                    "title": str(row.get("title") or row.get("name") or ""),
                    "data_table": _real_table(tables, prefix, str(row.get("datatable") or "")),
                    "mask": int(row.get("validholetypes") or 0),
                    "units": str(row.get("datatableunits") or ""),
                },
            )
    return out


def _size_rows(path: str, table: str, limit: int) -> tuple[list[dict], bool]:
    out = []
    for row in _rows(path, table):
        if row.get("enabled") == 0 or not row.get("size"):
            continue
        item = {"size": str(_number(row["size"]))}
        for key in _KEEP:
            if row.get(key) not in (None, ""):
                item[key] = _number(row[key])
        out.append(item)
    return out[:limit], len(out) > limit


def _mask_types(mask: int) -> list[str]:
    return [name for bit, name in HOLE_TYPE_BITS.items() if mask & bit]


# ---------------------------------------------------------------------------
# choosing a fastener
# ---------------------------------------------------------------------------


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def _pick_fastener(short: str, wanted: str, by_value: dict[int, dict]) -> tuple[str | None, int]:
    """Resolve ``wanted`` by the enum name, else by the database title."""
    try:
        name, value = holes.resolve_fastener(short, wanted)
        return name, value
    except ToolError:
        if not by_value:
            raise
    key = _key(wanted)
    found = [(v, info) for v, info in by_value.items() if key and key == _key(info["title"])]
    found = found or [(v, info) for v, info in by_value.items() if key and key in _key(info["title"])]
    if len(found) == 1:
        return None, found[0][0]
    names = sorted(holes.fasteners(short)) or sorted(info["title"] for info in by_value.values())
    raise ToolError(
        "INVALID_PARAMETER",
        f"Unknown or ambiguous fastener type {wanted!r} for standard {short}.",
        hint=f"One of: {', '.join(names)}.",
    ) from None


def _fastener_entries(short: str, by_value: dict[int, dict], hole_type: str | None) -> list[dict]:
    """Fastener types of one standard, narrowed to ``hole_type`` when the database knows."""
    bit = _BIT_OF_TYPE.get(hole_type or "")
    out = []
    for name, value in sorted(holes.fasteners(short).items(), key=lambda item: item[1]):
        info = by_value.get(value)
        if bit and by_value and not (info and info["mask"] & bit):
            continue
        entry = {"name": name, "value": value}
        if info:
            entry["title"] = info["title"]
            entry["hole_types"] = _mask_types(info["mask"])
        out.append(entry)
    return out


# ---------------------------------------------------------------------------
# the ready-to-paste snippet
# ---------------------------------------------------------------------------


def _yaml_text(text: str) -> str:
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.\-/]*|[0-9]+/[0-9]+", text):
        return text
    return "'" + text.replace("'", "''") + "'"


def _default_size(standard: str, sizes: list[dict]) -> str:
    names = [str(row["size"]) for row in sizes]
    inch = "inch" in standard.lower()
    for preferred in ("1/4", "#10-24", "#10") if inch else ("M8", "M8x1.25", "M6"):
        if preferred in names:
            return preferred
    if names:
        return names[len(names) // 2]
    return "1/4" if inch else "M8"


def snippet(
    hole_type: str, standard: str, fastener: str | None, size: str, *, clearance: bool = False
) -> str:
    """One ``hole_wizard`` feature, to paste into a plan and adapt."""
    parts = [
        "id: Hole_1",
        "op: hole_wizard",
        f"type: {hole_type}",
        "on: {of: Base_Plate, select: front}",
        "at: [[10, 10, 0]]",
        f"standard: {_yaml_text(standard)}",
    ]
    if fastener:
        parts.append(f"fastener: {_yaml_text(fastener)}")
    parts.append(f"size: {_yaml_text(size)}")
    if clearance:
        parts.append("fit: normal")
    if hole_type in ("tap", "pipe_tap"):
        parts += ["end: blind", "depth: 20"]
    else:
        parts.append("end: through_all")
    if hole_type.endswith("_slot"):
        parts.append("slot_length: 10")
    return "- {" + ", ".join(parts) + "}"


# ---------------------------------------------------------------------------
# browse
# ---------------------------------------------------------------------------


def _static() -> dict:
    return {
        "hole_types": {name: HOLE_TYPE_NOTES[name] for name in holes.HOLE_TYPES},
        "advanced_element_types": list(holes.ADVANCED_ELEMENT_TYPES),
        "end_conditions": list(holes.END_CONDITIONS),
        "fits": list(holes.FITS),
        "standards": holes.standards(),
    }


def _check_hole_type(hole_type: str | None) -> None:
    if hole_type is not None and hole_type not in holes.HOLE_TYPES:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown hole type {hole_type!r}.",
            hint=f"One of: {', '.join(holes.HOLE_TYPES)}.",
        )


def browse(
    session=None,
    hole_type: str | None = None,
    standard: str | None = None,
    fastener_type: str | None = None,
    *,
    data_dir: str | None = None,
    limit: int = 300,
) -> dict:
    """Hole types, standards, a standard's fasteners and a fastener's sizes.

    Runs on the STA thread when ``session`` is connected (it reads the Toolbox
    location setting from SolidWorks); ``session=None`` needs no SolidWorks.
    """
    _check_hole_type(hole_type)
    if fastener_type and not standard:
        raise ToolError(
            "MISSING_PARAMETER",
            "fastener_type needs standard.",
            hint="Pass standard (e.g. 'ISO'); browse_hole_wizard lists them.",
        )
    app = getattr(session, "app", None)
    out = _static()
    out["notes"] = notes = []
    database = libraries.toolbox_paths(app, data_dir).get("database")
    out["database"] = database
    if standard is None:
        if database is None:
            notes.append(_no_database_note())
        out["next"] = "Pass standard (e.g. 'ISO') to list its fastener types, then fastener_type for sizes."
        return out
    short, value = holes.resolve_standard(standard)
    out["standard"] = short
    _standard_section(out, database, short, value, hole_type, fastener_type, limit)
    return out


def _no_database_note() -> str:
    return (
        "The Hole Wizard database (swbrowser.sldedb) was not found, so sizes cannot be listed. Install "
        "the Toolbox / Hole Wizard data, or set SOLIDWORKS_TOOLBOX_DATA to the SOLIDWORKS Data folder."
    )


def _standard_section(
    out: dict, database: str | None, short: str, value: int, hole_type, fastener_type, limit: int
) -> None:
    notes = out["notes"]
    prefix = None
    by_value: dict[int, dict] = {}
    units = ""
    if database is None:
        notes.append(_no_database_note())
    else:
        try:
            tables = libraries.table_names(database)
            row = _standard_row(database, tables, value)
            if row is None:
                notes.append(f"The database has no Hole Wizard tables for standard {short}.")
            else:
                prefix = str(row.get("tablenameprefix") or "")
                units = _UNITS.get(str(row.get("defaultunits") or "").upper(), "")
                by_value = _fastener_rows(database, tables, prefix)
        except sqlite3.Error as exc:
            notes.append(f"The database could not be read ({exc}).")
    out["units"] = units or None
    out["fasteners"] = _fastener_entries(short, by_value, hole_type)
    if by_value and not holes.fasteners(short):
        out["database_fasteners"] = [
            {"value": v, "title": i["title"], "hole_types": _mask_types(i["mask"])}
            for v, i in by_value.items()
            if not _BIT_OF_TYPE.get(hole_type or "") or i["mask"] & _BIT_OF_TYPE[hole_type]
        ]
        notes.append("Fastener names need SolidWorks' type library; database titles are listed instead.")
    if fastener_type is None:
        out["next"] = "Pass fastener_type (a name from fasteners) to list sizes."
        out["snippet"] = snippet(hole_type or "hole", short, None, _default_size(short, []))
        return
    _fastener_section(out, database, short, hole_type, fastener_type, by_value, limit)


def _fastener_section(
    out: dict, database, short: str, hole_type, fastener_type: str, by_value: dict, limit: int
) -> None:
    notes = out["notes"]
    name, value = _pick_fastener(short, fastener_type, by_value)
    info = by_value.get(value)
    out["fastener"] = name or (info or {}).get("title")
    out["fastener_value"] = value
    bit = _BIT_OF_TYPE.get(hole_type or "")
    if info and bit and not info["mask"] & bit:
        notes.append(
            f"{out['fastener']} is not offered for {hole_type} holes (it is for "
            f"{', '.join(_mask_types(info['mask'])) or 'none'})."
        )
    sizes: list[dict] = []
    if info and info["data_table"] and database:
        sizes, truncated = _size_rows(database, info["data_table"], limit)
        out["sizes_table"] = info["data_table"]
        if info["units"]:
            out["units"] = _UNITS.get(info["units"].upper(), info["units"])
        if truncated:
            notes.append(f"Only the first {limit} sizes are listed.")
    elif database:
        notes.append("No size table was found for this fastener type.")
    out["sizes"] = sizes
    if sizes:
        notes.append(f"Size values are in {out['units'] or 'the database units'}; pass size as written.")
    inferred = hole_type
    if inferred is None:
        inferred = (
            (_mask_types(info["mask"]) if info else ["hole"])[0] if not info or info["mask"] else "hole"
        )
    clearance = "clearance" in _key(out["fastener"] or "")
    out["snippet"] = snippet(inferred, short, name, _default_size(short, sizes), clearance=clearance)


__all__ = ["HOLE_TYPE_BITS", "browse", "snippet"]
