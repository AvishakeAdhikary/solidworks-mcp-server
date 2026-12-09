"""SolidWorks add-ins: list, load and unload. The registry is **read-only** here.

* Discovery reads ``HKLM\\SOFTWARE\\SolidWorks\\AddIns\\{GUID}`` (``Title``,
  ``Description`` and the default DWORD, where 1 means load at startup), as the
  SolidWorks API Help documents for add-in registration, and
  ``HKCR\\CLSID\\{GUID}\\InprocServer32`` (the standard COM location) for the DLL
  path.
* Loading and unloading use ``ISldWorks.LoadAddIn(dll)`` / ``UnloadAddIn(dll)``.
  ``LoadAddIn`` returns ``swLoadAddinError_e``; ``UnloadAddIn`` returns 0 on
  success and -1 on failure. The loaded state is read back with
  ``GetAddInObject("{GUID}")``. On 2023 SP5 ``LoadAddIn`` can raise
  ``RPC_E_SERVERFAULT`` for an add-in that does load (Presentation Manager), so
  when there is no code, ``GetAddInObject`` decides.
* Unregistering an add-in, or changing whether it loads at startup, would mean
  writing the registry or running regsvr32/RegAsm. This server never does either:
  those requests return ``REQUIRES_USER_ACTION`` with the manual steps.
  ``HKCU\\...\\AddInsStartup`` is not in the official help, so it is not read.
"""

from __future__ import annotations

import logging
import os
import re

from ..com.compat import call_method, pm
from ..com.connection import SolidWorksError, SolidWorksSession
from ..util.result import ToolError

logger = logging.getLogger(__name__)

LOAD_ERRORS = {
    -1: "UnknownError",
    0: "Success",
    1: "AddinNotLoaded",
    2: "AddinAlreadyLoaded",
    3: "FileNotFound",
    4: "AddinsDisabled",
    5: "LoadConflict",
    6: "RegistrationError",
    7: "LicenseError",
}
_GUID = re.compile(r"^\{?([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\}?$")


def _read_registry() -> list[dict]:
    """Registered add-ins from the registry (read-only). Empty off Windows.

    Two keys hold registrations: the shared ``SOFTWARE\\SolidWorks\\AddIns`` and
    the per-release ``SOFTWARE\\SolidWorks\\SOLIDWORKS <year>\\Addins``. Verified on
    2023 SP5: CAM, Design Checker, ScanTo3D, TolAnalyst, Costing and others are
    registered only under the per-release key, so reading the shared key alone
    missed eleven installed add-ins. Entries from the per-release key carry
    ``scope: "SOLIDWORKS <year>"``; a GUID present in both is listed once.
    """
    try:
        import winreg
    except ImportError:
        return []
    flags = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
    entries: list[dict] = []
    seen: set[str] = set()
    for path, scope in _registry_roots(winreg, flags):
        for entry in _read_key(winreg, flags, path):
            if entry["guid"] in seen:
                continue
            seen.add(entry["guid"])
            if scope:
                entry["scope"] = scope
            entries.append(entry)
    return entries


def _registry_roots(winreg, flags) -> list[tuple[str, str | None]]:
    roots: list[tuple[str, str | None]] = [(r"SOFTWARE\SolidWorks\AddIns", None)]
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\SolidWorks", 0, flags) as key:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(key, index)
                except OSError:
                    break
                index += 1
                if re.fullmatch(r"SOLIDWORKS \d{4}", name, flags=re.IGNORECASE):
                    roots.append((rf"SOFTWARE\SolidWorks\{name}\Addins", name))
    except OSError:
        pass
    return roots


def _read_key(winreg, flags, path: str) -> list[dict]:
    entries = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, flags)
    except OSError:
        return []
    with root:
        index = 0
        while True:
            try:
                guid = winreg.EnumKey(root, index)
            except OSError:
                break
            index += 1
            entry = _read_entry(winreg, flags, root, guid)
            if entry is not None:
                entries.append(entry)
    return entries


def _read_entry(winreg, flags, root, guid: str) -> dict | None:
    entry = {
        "guid": guid.strip("{}").lower(),
        "title": None,
        "description": None,
        "load_at_startup": None,
    }
    try:
        with winreg.OpenKey(root, guid, 0, flags) as key:
            for field, name in (("title", "Title"), ("description", "Description")):
                try:
                    entry[field] = winreg.QueryValueEx(key, name)[0]
                except OSError:
                    pass
            try:
                entry["load_at_startup"] = bool(winreg.QueryValueEx(key, "")[0])
            except OSError:
                pass
    except OSError:
        return None
    try:
        with winreg.OpenKey(
            winreg.HKEY_CLASSES_ROOT, rf"CLSID\{{{entry['guid']}}}\InprocServer32", 0, flags
        ) as key:
            entry["dll"] = winreg.QueryValueEx(key, "")[0] or None
    except OSError:
        entry["dll"] = None
    return entry


def list_addins(session: SolidWorksSession | None = None) -> list[dict]:
    """Registered add-ins, with ``loaded`` when a SolidWorks session is available.

    Run on the STA thread when ``session`` is given (``GetAddInObject`` is COM).
    """
    entries = _read_registry()
    app = session.app if session is not None else None
    for entry in entries:
        entry["loaded"] = _is_loaded(app, entry["guid"]) if app is not None else None
    return entries


def _is_loaded(app, guid: str) -> bool | None:
    try:
        return app.GetAddInObject(f"{{{guid}}}") is not None
    except Exception:
        return None


def _resolve(identifier: str) -> dict:
    """GUID (with or without braces), exact title (case-insensitive) or DLL path."""
    if not identifier or not str(identifier).strip():
        raise ToolError("MISSING_PARAMETER", "identifier is required (GUID, title or DLL path).")
    text = str(identifier).strip()
    entries = _read_registry()
    match = _GUID.match(text)
    if match:
        guid = match.group(1).lower()
        found = [e for e in entries if e["guid"] == guid]
    elif text.lower().endswith(".dll"):
        found = [e for e in entries if (e.get("dll") or "").lower() == text.lower()]
        if not found:
            if not os.path.isfile(text):
                raise ToolError("FILE_NOT_FOUND", f"Add-in DLL not found: {text}")
            return {"guid": None, "title": None, "dll": text, "registered": False}
    else:
        found = [e for e in entries if (e.get("title") or "").lower() == text.lower()]
    if not found:
        raise ToolError(
            "ADDIN_NOT_FOUND",
            f"No registered SolidWorks add-in matches '{text}'.",
            hint="get_solidworks_info lists the registered add-ins with their titles and GUIDs.",
            details={"titles": sorted(e["title"] for e in entries if e.get("title"))},
        )
    if len(found) > 1:
        raise ToolError(
            "ADDIN_AMBIGUOUS",
            f"'{text}' matches {len(found)} add-ins.",
            hint="Use the GUID instead.",
            details={"matches": [{"guid": e["guid"], "title": e["title"]} for e in found]},
        )
    return {**found[0], "registered": True}


def _startup_steps(entry: dict, wanted: bool) -> str:
    guid = entry.get("guid") or "<GUID>"
    return (
        f"In SolidWorks: Tools > Add-Ins, then {'tick' if wanted else 'untick'} the Start Up box for "
        f"'{entry.get('title') or guid}'. Or, as an administrator, set the default DWORD of "
        f"HKLM\\SOFTWARE\\SolidWorks\\AddIns\\{{{guid}}} to {1 if wanted else 0}."
    )


def add_addin(session: SolidWorksSession, identifier: str, *, load_at_startup: bool | None = None) -> dict:
    """Load an add-in into the running SolidWorks (STA thread)."""
    entry = _resolve(identifier)
    if load_at_startup is not None:
        raise ToolError(
            "REQUIRES_USER_ACTION",
            "Changing whether an add-in loads at startup means writing the registry, which this "
            "server does not do.",
            hint=_startup_steps(entry, load_at_startup) + " Call add_addin without load_at_startup "
            "to load it for this session.",
        )
    dll = entry.get("dll")
    if not dll:
        raise ToolError(
            "ADDIN_NOT_FOUND",
            "The add-in's DLL path could not be read from HKCR\\CLSID\\{GUID}\\InprocServer32.",
            hint="Pass the DLL path as identifier.",
        )
    app = session.app
    code, fault = _load(app, dll)
    loaded = _is_loaded(app, entry["guid"]) if entry.get("guid") else None
    name = LOAD_ERRORS.get(code, f"code_{code}") if fault is None else "Exception"
    # On 2023 SP5 LoadAddIn threw RPC_E_SERVERFAULT for Presentation Manager although the
    # add-in loaded (GetAddInObject found it; a second LoadAddIn returned AddinAlreadyLoaded).
    # Without a code, GetAddInObject decides.
    if code not in (0, 2) and not (code is None and loaded):
        raise SolidWorksError(
            "ADDIN_LOAD_FAILED",
            f"LoadAddIn returned {name}." if fault is None else f"LoadAddIn raised {fault}.",
            {
                "dll": dll,
                "code": code,
                "hint": "AddinsDisabled and LicenseError need action in SolidWorks itself.",
            },
        )
    if loaded is False:
        raise SolidWorksError(
            "ADDIN_LOAD_FAILED", f"LoadAddIn returned {name}, but GetAddInObject finds no running add-in."
        )
    result = {
        "action": "load",
        "title": entry.get("title"),
        "guid": entry.get("guid"),
        "dll": dll,
        "result": name,
        "loaded": loaded,
        "verification": "live-verified on 2023",
    }
    if code is None:
        result["warning"] = (
            f"LoadAddIn {'raised ' + fault if fault else 'returned nothing'}, but the add-in is "
            "loaded (GetAddInObject finds it)."
        )
    return result


def _load(app, dll: str) -> tuple[int | None, str | None]:
    """``LoadAddIn(dll)`` as (code, None), or (None, error text) when it raises."""
    try:
        code = call_method(app, "LoadAddIn", dll)
    except Exception as exc:  # noqa: BLE001 - reported; GetAddInObject decides
        return None, f"{type(exc).__name__}: {exc}"
    return (int(code) if isinstance(code, int) else None), None


def ensure_loaded(session: SolidWorksSession, title_patterns: tuple[str, ...]) -> dict:
    """Load the first registered add-in whose title matches one of ``title_patterns``.

    Idempotent and best effort: an add-in that is already loaded is left alone, and a
    missing or unloadable one is reported rather than raised, so a feature that only
    *benefits* from an add-in (ScanTo3D for mesh surfaces) can still try its API.
    Returns ``{"addin": title, "loaded": bool, "action": "already_loaded|loaded|not_registered|failed"}``.
    """
    entries = _read_registry()
    for pattern in title_patterns:
        rx = re.compile(pattern, re.IGNORECASE)
        for entry in entries:
            if not entry.get("title") or not rx.search(entry["title"]):
                continue
            if _is_loaded(session.app, entry["guid"]):
                return {"addin": entry["title"], "loaded": True, "action": "already_loaded"}
            try:
                add_addin(session, entry["guid"])
            except (ToolError, SolidWorksError) as exc:
                return {"addin": entry["title"], "loaded": False, "action": "failed", "error": str(exc)}
            return {"addin": entry["title"], "loaded": True, "action": "loaded"}
    return {"addin": None, "loaded": False, "action": "not_registered", "wanted": list(title_patterns)}


def remove_addin(session: SolidWorksSession, identifier: str, *, unregister: bool = False) -> dict:
    """Unload an add-in from the running SolidWorks. Never unregisters it."""
    entry = _resolve(identifier)
    if unregister:
        dll = entry.get("dll") or "<path to the add-in DLL>"
        raise ToolError(
            "REQUIRES_USER_ACTION",
            "Unregistering an add-in changes the registry, which this server does not do.",
            hint=(
                "Use the add-in vendor's uninstaller (Windows Settings > Apps). For a COM add-in "
                f'you built yourself, run as administrator: regsvr32 /u "{dll}" (native) or '
                f'RegAsm /unregister "{dll}" (.NET). Call remove_addin without unregister to '
                "just unload it now."
            ),
        )
    dll = entry.get("dll")
    if not dll:
        raise ToolError("ADDIN_NOT_FOUND", "The add-in's DLL path is unknown.", hint="Pass the DLL path.")
    app = session.app
    code = pm(app, "UnloadAddIn", dll, default=None)
    if code != 0:
        raise SolidWorksError("ADDIN_UNLOAD_FAILED", f"UnloadAddIn returned {code} for {dll}.")
    loaded = _is_loaded(app, entry["guid"]) if entry.get("guid") else None
    if loaded:
        raise SolidWorksError(
            "ADDIN_UNLOAD_FAILED", "UnloadAddIn returned success, but the add-in is still loaded."
        )
    return {
        "action": "unload",
        "title": entry.get("title"),
        "guid": entry.get("guid"),
        "dll": dll,
        "loaded": loaded,
        "registry_changed": False,
        "verification": "live-verified on 2023",
    }
