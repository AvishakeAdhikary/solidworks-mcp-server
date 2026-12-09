"""Where SolidWorks keeps its libraries, and a read-only reader for the Toolbox database.

Every location comes from the user's own SolidWorks settings
(``ISldWorks.GetUserPreferenceStringValue`` with a ``swUserPreferenceStringValue_e``
member, looked up by name in the installed ``swconst``), so a company that moved
its Toolbox to a network share or its sheet formats to a vault gets those folders,
not the installation defaults. Values may hold several folders separated by ``;``.

The Toolbox / Hole Wizard database (``swbrowser.sldedb``) is SQLite. It is opened
**read-only and immutable** (``mode=ro&immutable=1``): never locked, never written,
safe next to a running SolidWorks.

Verified on 2023 SP5: the Toolbox preference (``swHoleWizardToolBoxFolder``) is the
database folder ``<data>\\lang\\english``; the browser tree of part files is
``<data>\\browser``.
"""

from __future__ import annotations

import glob
import logging
import os
import sqlite3
from contextlib import closing

from ..com import constants
from ..com.compat import pm

logger = logging.getLogger(__name__)

#: location key -> (swUserPreferenceStringValue_e member, fallback value from 2023)
PREFERENCES: dict[str, tuple[str, int]] = {
    "toolbox": ("swHoleWizardToolBoxFolder", 52),
    "weldment_profiles": ("swFileLocationsWeldmentProfiles", 29),
    "sheet_formats": ("swFileLocationsSheetFormat", 7),
    "document_templates": ("swFileLocationsDocumentTemplates", 6),
    "default_drawing_template": ("swDefaultTemplateDrawing", 10),
    "bom_templates": ("swFileLocationsBOMTemplates", 22),
    "hole_table_templates": ("swFileLocationsHoleTableTemplates", 33),
    "revision_table_templates": ("swFileLocationsRevisionTableTemplates", 35),
    "weldment_cut_list_templates": ("swFileLocationsWeldmentCutListTemplates", 34),
    "weld_table_templates": ("swFileLocationsWeldTableTemplate", 78),
    "bend_table_templates": ("swFileLocationsBendTableTemplate", 79),
    "punch_table_templates": ("swFileLocationsPunchTableTemplate", 80),
    "general_table_templates": ("swFileLocationsGeneralTablesTemplate", 108),
    "title_block_templates": ("swFileLocationsTitleBlockTableTemplate", 70),
    "design_library": ("swFileLocationsDesignLibrary", 38),
}

#: Table template extension per table type.
TABLE_TEMPLATE_EXTENSIONS = {
    "bom": "bom_templates",
    "hole": "hole_table_templates",
    "revision": "revision_table_templates",
    "weldment_cut_list": "weldment_cut_list_templates",
    "weld": "weld_table_templates",
    "bend": "bend_table_templates",
    "punch": "punch_table_templates",
    "general": "general_table_templates",
}

TOOLBOX_DATABASE = "swbrowser.sldedb"


def _preference_value(member: str, fallback: int) -> int:
    found = constants.members("swUserPreferenceStringValue_e").get(member)
    return found if found is not None else fallback


def preference(app, key: str) -> str:
    """The raw preference string for ``key`` (see :data:`PREFERENCES`), or ``""``."""
    member, fallback = PREFERENCES[key]
    if app is None:
        return ""
    value = pm(app, "GetUserPreferenceStringValue", _preference_value(member, fallback), default="")
    return value if isinstance(value, str) else ""


def folders(app, key: str) -> list[str]:
    """Existing folders the preference ``key`` names (``;``-separated values split)."""
    raw = preference(app, key)
    out = []
    for part in raw.split(";"):
        part = part.strip().strip('"')
        if part and os.path.isdir(part) and part not in out:
            out.append(part)
    return out


def locations(app) -> dict:
    """Every library location: ``{key: [folders]}`` plus single files where the
    preference is a file (the default drawing template)."""
    out: dict = {}
    for key in PREFERENCES:
        raw = preference(app, key)
        if key == "default_drawing_template":
            out[key] = raw if raw and os.path.isfile(raw) else None
            continue
        out[key] = folders(app, key)
    toolbox = toolbox_paths(app)
    out["toolbox_data"] = toolbox.get("data")
    out["toolbox_browser"] = toolbox.get("browser")
    out["toolbox_database"] = toolbox.get("database")
    return out


# ---------------------------------------------------------------------------
# Toolbox
# ---------------------------------------------------------------------------


def toolbox_paths(app=None, data_dir: str | None = None) -> dict:
    """``{data, browser, database}`` for the Toolbox, each ``None`` when missing.

    ``data_dir`` (or ``SOLIDWORKS_TOOLBOX_DATA``) overrides the SolidWorks setting.
    The setting may name the data root or its ``lang\\<language>`` database folder.
    """
    candidates = []
    if data_dir:
        candidates.append(data_dir)
    if os.environ.get("SOLIDWORKS_TOOLBOX_DATA"):
        candidates.append(os.environ["SOLIDWORKS_TOOLBOX_DATA"])
    candidates.extend(folders(app, "toolbox") if app is not None else [])
    candidates.append(r"C:\SOLIDWORKS Data")
    for candidate in candidates:
        found = _toolbox_from(candidate)
        if found:
            return found
    return {"data": None, "browser": None, "database": None}


def _toolbox_from(folder: str) -> dict | None:
    folder = os.path.normpath(folder)
    roots = [folder]
    parent = os.path.dirname(folder)
    if os.path.basename(parent).lower() == "lang":  # <data>\lang\english
        roots.insert(0, os.path.dirname(parent))
    for root in roots:
        browser = os.path.join(root, "browser")
        if not os.path.isdir(browser):
            continue
        database = None
        direct = os.path.join(folder, TOOLBOX_DATABASE)
        if os.path.isfile(direct):
            database = direct
        else:
            matches = sorted(glob.glob(os.path.join(root, "lang", "*", TOOLBOX_DATABASE)))
            english = [m for m in matches if os.sep + "english" + os.sep in m.lower()]
            database = (english or matches or [None])[0]
        return {"data": root, "browser": browser, "database": database}
    return None


def open_database(path: str) -> sqlite3.Connection:
    """The Toolbox database, read-only and immutable."""
    uri = "file:" + path.replace("\\", "/") + "?mode=ro&immutable=1"
    connection = sqlite3.connect(uri, uri=True)
    connection.text_factory = lambda raw: raw.decode("utf-8", errors="replace")
    return connection


def query(path: str, sql: str, params: tuple = ()) -> list[tuple]:
    """Run one read-only query; returns all rows."""
    with closing(open_database(path)) as connection:
        return connection.execute(sql, params).fetchall()


def table_names(path: str) -> dict[str, str]:
    """Lower-case table name -> real name (the database mixes cases freely)."""
    rows = query(path, "select name from sqlite_master where type='table'")
    return {name.lower(): name for (name,) in rows}


def columns(path: str, table: str) -> list[str]:
    return [row[1] for row in query(path, f'pragma table_info("{_quote(table)}")')]


def _quote(identifier: str) -> str:
    return identifier.replace('"', '""')


# ---------------------------------------------------------------------------
# Files in library folders
# ---------------------------------------------------------------------------


def list_files(roots: list[str], patterns: tuple[str, ...], limit: int = 500) -> list[str]:
    """Files matching ``patterns`` (``*.slddrt``) directly in or below ``roots``."""
    out: list[str] = []
    for root in roots:
        for pattern in patterns:
            for path in sorted(glob.glob(os.path.join(root, "**", pattern), recursive=True)):
                if path not in out:
                    out.append(path)
                if len(out) >= limit:
                    return out
    return out


def find_named(roots: list[str], name: str, patterns: tuple[str, ...]) -> str | None:
    """A library file by file name or stem, case-insensitively (``"a3 - iso"``)."""
    if os.path.isfile(name):
        return name
    wanted = name.lower()
    for path in list_files(roots, patterns):
        base = os.path.basename(path).lower()
        if base == wanted or os.path.splitext(base)[0] == wanted:
            return path
    return None


__all__ = [
    "PREFERENCES",
    "TABLE_TEMPLATE_EXTENSIONS",
    "columns",
    "find_named",
    "folders",
    "list_files",
    "locations",
    "open_database",
    "preference",
    "query",
    "table_names",
    "toolbox_paths",
]
