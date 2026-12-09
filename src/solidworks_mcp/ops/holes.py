"""Hole Wizard and Advanced Hole features.

Names (hole types, standards, fastener types, end conditions) are matched against
the installed ``swconst`` enums through :func:`solidworks_mcp.com.constants.members`,
with fallbacks read from the 2023 type library, so callers write ``ISO`` and
``socket head cap`` instead of enum numbers.

Verified on SolidWorks 2023 SP5 (Professional licence):

* **Hole Wizard through a definition.** ``FeatureManager.CreateDefinition(25)``
  (``swFmHoleWzd``) gives an ``IWizardHoleFeatureData2``; ``InitializeHole(generic type,
  standard, fastener, size, end)`` loads the standard's table values (diameters, counterbore
  and countersink dimensions); named properties override them; with the face selected,
  ``FeatureManager.CreateFeature(data)`` builds the hole. ``HoleWizard5`` with its ``Value1..12``
  arguments is only the second route, because its values are not documented and a zero
  there gives a 2 inch / 1.25 inch default (a 50.8 mm cut).
* ``InitializeHole`` takes the round types only (0, 1, 2, 3, 4); the slot types and the
  legacy type go through ``HoleWizard5`` (``Length`` is the slot length, the slot lies along the
  sketch X axis and is centred on the position). The drill angle (118 degrees, radians) must be
  passed as ``Value5``, or ``Value2`` for a plain blind slot; with it the table values are used.
* Pass ``SSize`` as the database writes it. A plain drill size is ``Ø6.0``, not ``6.0`` (the
  call returns null); the sizes are retried with that spelling.
* Property writes: win32com refuses some setters ("can not be set"), so they go by
  dispatch id, and SolidWorks answers some with an exception although the value took
  (``HoleFit``). Angles are radians. ``CreateFeature`` drops some values written before it
  (``CosmeticThreadType``), and ``ThreadDiameter`` / ``ThreadDepth`` cannot be read or
  written before the feature exists. A tapped hole is therefore cut with a 50.8 mm cylinder
  until the created feature's definition is written back: ``feature.GetDefinition()``,
  ``AccessSelections(doc, nothing())``, the values, ``feature.ModifyDefinition(data, doc,
  nothing())``. That second pass applies every requested value that did not stick.
* Positions. The hole feature has two sub-features, the position sketch first (a single
  point, at the pick snapped to the screen) and the profile sketch second. The position sketch is
  opened (select it, ``EditSketch``), its point is moved with ``SetCoords``, one ``CreatePoint(u, v, 0)``
  is added per further hole, and ``InsertSketch(True)`` closes it. The hole feature rebuilds with
  all the holes.
* ``HoleFit`` only labels the fit; the diameter of a clearance hole stays the normal fit's until it
  is written, so ``fit`` reads the ``close_fit`` / ``loose_fit`` column of the size table
  (:mod:`.hole_catalog`) and writes the diameter. Counterbore tables have no such columns; ``fit``
  is then reported in ``ignored_options``.
* ``ThreadClass`` does not stick through the definition (it reads back empty), so ``thread_class``
  is reported in ``ignored_options``. ``near_csink_*`` / ``far_csink_*`` stay unset on a
  counterbore (they need a hole type with that countersink variant).
* ``reverse`` writes ``ReverseDirection`` (the hole is cut away from the material).

Not verified: **Advanced Hole.** ``ModelDocExtension.CreateAdvancedHoleElementData`` and the
element properties work, and ``FeatureManager.AdvancedHole2(near, far, False, False, False,
results)`` accepts the elements (``results`` is ``(0, ...)``, one per element; ``(1, ...)`` for a
rejected one) when both arrays are ``compat.dispatch_array`` values (the far array may be empty;
a null far array leaves ``results`` empty) -- but on this Professional 2023 SP5 it returns no
feature, whatever the elements, standard, selection (face, sketch point, vertex, plane, an open
sketch) or ``AdvancedHole`` / ``AdvancedHole2`` signature. The code builds the call as the API
documents it and raises ``ADVANCED_HOLE_FAILED`` (with the per-element result codes) when no feature
comes back, so it can work on an edition or release that allows it.

``options`` keys of :func:`create_hole_wizard` (:data:`OPTION_KEYS`; lengths in ``unit``, angles in
degrees): ``cbore_diameter``, ``cbore_depth``, ``csink_diameter``, ``csink_angle``,
``head_clearance``, ``near_csink_diameter``, ``near_csink_angle``, ``far_csink_diameter``,
``far_csink_angle``, ``tap_drill_diameter``, ``thread_depth`` (default 3/4 of the tap drill
depth), ``thread_class``, ``cosmetic_thread`` (thread with callout), ``drill_angle`` and ``reverse``.
"""

from __future__ import annotations

import logging
import math
import re

from ..com import compat, constants, selection
from ..com.compat import pm
from ..com.connection import SolidWorksSession
from ..util import units
from ..util.result import ToolError

logger = logging.getLogger(__name__)

#: swWzdGeneralHoleTypes_e
HOLE_TYPES = {
    "counterbore": 0,
    "countersink": 1,
    "hole": 2,
    "pipe_tap": 3,
    "tap": 4,
    "legacy": 5,
    "counterbore_slot": 6,
    "countersink_slot": 7,
    "hole_slot": 8,
}
#: swAdvWzdGeneralHoleTypes_e (Advanced Hole element types)
ADVANCED_ELEMENT_TYPES = {
    "counterbore": 0,
    "countersink": 1,
    "straight": 2,
    "straight_tap": 3,
    "taper_tap": 4,
}
#: swEndConditions_e values a hole can use
END_CONDITIONS = {
    "blind": 0,
    "through_all": 1,
    "through_next": 2,
    "up_to_vertex": 3,
    "up_to_surface": 4,
    "offset_from_surface": 5,
    "up_to_next": 11,
}
#: swWzdHoleScrewClearanceTypes_e
FITS = {"close": 0, "normal": 1, "loose": 2}

#: swWzdHoleStandards_e (2023 type library), used when the live one is unavailable.
_STANDARDS_FALLBACK = {
    "swStandardAnsiInch": 0,
    "swStandardAnsiMetric": 1,
    "swStandardBSI": 2,
    "swStandardDME": 3,
    "swStandardDIN": 4,
    "swStandardHascoMetric": 5,
    "swStandardHelicoilInch": 6,
    "swStandardHelicoilMetric": 7,
    "swStandardISO": 8,
    "swStandardJIS": 9,
    "swStandardPCS": 10,
    "swStandardProgressive": 11,
    "swStandardSuperior": 12,
    "swStandardGB": 13,
    "swStandardKS": 14,
    "swStandardIS": 15,
    "swStandardAS": 16,
    "swStandardPEMInch": 17,
    "swStandardPEMMetric": 18,
}
#: A subset of swWzdHoleStandardFastenerTypes_e (2023), the fallback for ISO.
_FASTENERS_FALLBACK = {
    "swStandardISOCheeseHead": 134,
    "swStandardISOHexBolt": 135,
    "swStandardISOHexCapScrew": 136,
    "swStandardISOHexMachineScrew": 137,
    "swStandardISOPan": 138,
    "swStandardISOSocketHeadCap": 139,
    "swStandardISOSocketCTSKFlatHead": 140,
    "swStandardISOCTSKFlatHead": 141,
    "swStandardISOCTSKRaisedHead": 142,
    "swStandardISODrillSizes": 143,
    "swStandardISOScrewClearances": 144,
    "swStandardISOTapDrills": 145,
    "swStandardISOTappedHoleBottoming": 146,
    "swStandardISOTappedHole": 147,
    "swStandardISOTaperedPipeTap": 148,
    "swStandardISODowelHole": 710,
}


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def standards() -> dict[str, int]:
    """``{short name: value}``, e.g. ``{"ISO": 8, "AnsiMetric": 1, ...}``."""
    found = constants.members("swWzdHoleStandards_e", _STANDARDS_FALLBACK)
    return {name.removeprefix("swStandard"): value for name, value in found.items()}


def resolve_standard(name: str) -> tuple[str, int]:
    """Match a standard name (case and punctuation ignored): ``iso`` -> ``("ISO", 8)``."""
    table = standards()
    wanted = _key(name)
    for short, value in table.items():
        if _key(short) == wanted:
            return short, value
    raise ToolError(
        "INVALID_PARAMETER",
        f"Unknown Hole Wizard standard {name!r}.",
        hint=f"One of: {', '.join(sorted(table))}. browse_hole_wizard lists them.",
    )


def fasteners(standard: str) -> dict[str, int]:
    """``{short name: value}`` of the fastener types of one standard (short name)."""
    found = constants.members("swWzdHoleStandardFastenerTypes_e", _FASTENERS_FALLBACK)
    prefix = f"swStandard{standard}"
    others = [s for s in standards() if s != standard and s.startswith(standard)]
    out = {}
    for name, value in found.items():
        if not name.startswith(prefix):
            continue
        # "swStandardAnsiInch..." must not count as "swStandardAnsi..." members of a longer standard.
        if any(name.startswith(f"swStandard{other}") for other in others):
            continue
        out[name.removeprefix(prefix)] = value
    return out


def resolve_fastener(standard: str, name: str) -> tuple[str, int]:
    """Match a fastener type within ``standard`` (a short name from :func:`standards`).

    Exact match on the normalized name first, then a unique substring match, so
    ``socket head cap`` finds ``SocketHeadCap``.
    """
    table = fasteners(standard)
    wanted = _key(name)
    exact = [(short, v) for short, v in table.items() if _key(short) == wanted]
    if exact:
        return exact[0]
    partial = [(short, v) for short, v in table.items() if wanted and wanted in _key(short)]
    if len(partial) == 1:
        return partial[0]
    raise ToolError(
        "INVALID_PARAMETER",
        f"Unknown or ambiguous fastener type {name!r} for standard {standard}.",
        hint=f"One of: {', '.join(sorted(table))}. browse_hole_wizard lists them.",
    )


# ---------------------------------------------------------------------------
# Hole Wizard
# ---------------------------------------------------------------------------

#: ``options`` keys of :func:`create_hole_wizard` -> (COM property, kind). Lengths are in the
#: ``unit`` of the call, angles in degrees.
_OPTION_PROPS = {
    "cbore_diameter": ("CounterBoreDiameter", "length"),
    "cbore_depth": ("CounterBoreDepth", "length"),
    "csink_diameter": ("CounterSinkDiameter", "length"),
    "csink_angle": ("CounterSinkAngle", "angle"),
    "head_clearance": ("HeadClearance", "length"),
    "near_csink_diameter": ("NearCounterSinkDiameter", "length"),
    "near_csink_angle": ("NearCounterSinkAngle", "angle"),
    "far_csink_diameter": ("FarCounterSinkDiameter", "length"),
    "far_csink_angle": ("FarCounterSinkAngle", "angle"),
    "tap_drill_diameter": ("TapDrillDiameter", "length"),
    "thread_depth": ("ThreadDepth", "length"),
    "thread_class": ("ThreadClass", "text"),
    "cosmetic_thread": ("CosmeticThreadType", "flag"),
    "drill_angle": ("DrillAngle", "angle"),
    "reverse": ("ReverseDirection", "flag"),
}
OPTION_KEYS = tuple(_OPTION_PROPS)

#: The slot types are made from these round types when the database defaults are read.
_ROUND_OF_SLOT = {"counterbore_slot": "counterbore", "countersink_slot": "countersink", "hole_slot": "hole"}
_SLOT_TYPES = frozenset(_ROUND_OF_SLOT)
#: Fastener names tried, in order, when the caller names none (they differ between standards).
_DEFAULT_FASTENERS = {
    "counterbore": ("SocketHeadCap", "SocketCap", "HexBolt"),
    "countersink": ("CTSKFlatHead", "FlatHead", "FlatSocket"),
    "hole": ("ScrewClearances", "Clearance", "DrillSizes"),
    "tap": ("TappedHole", "Tap"),
    "pipe_tap": ("TaperedPipeTap", "PipeTap"),
}
#: End conditions Hole Wizard takes without a reference entity.
_PLAIN_ENDS = ("blind", "through_all", "through_next", "up_to_next")
_DRILL_ANGLE = math.radians(118.0)  # Value5 of HoleWizard5 (see the module docstring)


def _fail_end(end: str) -> ToolError:
    return ToolError(
        "UNSUPPORTED_CAPABILITY",
        f"end {end!r} needs a reference vertex or surface, which hole ops cannot take yet.",
        hint=f"Use one of {', '.join(_PLAIN_ENDS)}, or cut the hole with a sketch and an extruded cut.",
    )


def _length(converter, value, unit) -> float:
    return converter.to_meters(float(value), unit)


def _put(obj, name: str, value, *, verify: bool = True):
    """Set ``obj.name``. ``True`` when it reads back, ``False`` when it does not, ``None`` when
    the property cannot be read (or ``verify`` is off).

    Verified on 2023: win32com's dynamic dispatch refuses some of the data object's setters
    ("can not be set"), and SolidWorks answers others with an exception although the value
    took (``HoleFit``), so the put goes by dispatch id as a second try and the outcome is
    judged by reading the value back.
    """
    try:
        setattr(obj, name, value)
    except Exception:
        ole = getattr(obj, "_oleobj_", None)
        if ole is not None:
            try:
                ole.Invoke(ole.GetIDsOfNames(name), 0, 4, False, value)  # DISPATCH_PROPERTYPUT
            except Exception as exc:
                logger.debug("put %s failed: %s", name, exc)
    if not verify:
        return None
    try:
        current = getattr(obj, name)
    except Exception:
        return None
    if isinstance(value, bool):
        return bool(current) == value
    if isinstance(value, (int, float)):
        try:
            return abs(float(current) - float(value)) <= 1e-9 + 1e-6 * abs(float(value))
        except (TypeError, ValueError):
            return False
    return str(current).lower() == str(value).lower()


def _manager(doc):
    manager = pm(doc, "FeatureManager", default=None)
    if manager is None:
        raise ToolError("HOLE_WIZARD_FAILED", "The document has no FeatureManager.")
    return manager


def _pick_face(doc, face_index: int, point: list[float]) -> None:
    """Select face ``face_index`` by picking it at ``point`` (model metres)."""
    selection.clear(doc)
    if not selection.select_by_id(doc, "", "FACE", *point):
        raise ToolError(
            "FACE_NOT_FOUND",
            f"No face found at or near {point}.",
            hint="The first position must lie on the target face. analyze_model(analysis_type='faces') "
            "reports a point on each face.",
        )
    faces = selection.flatten_faces(doc)
    manager = pm(doc, "SelectionManager", default=None)
    picked = pm(manager, "GetSelectedObject6", 1, -1, default=None) if manager else None
    picked_index = selection.index_of_entity(faces, picked) if picked is not None else -1
    if picked_index != int(face_index):
        raise ToolError(
            "FACE_MISMATCH",
            f"The first position resolved to face index {picked_index}, not face_index {face_index}.",
            hint="Put the first position on the face you named, away from its edges.",
            details={"resolved_face_index": picked_index, "requested_face_index": face_index},
        )


def _points(positions, converter, unit) -> list[list[float]]:
    if not positions:
        raise ToolError("INVALID_PARAMETER", "positions needs at least one [x, y, z].")
    out = []
    for position in positions:
        if not isinstance(position, (list, tuple)) or len(position) < 3:
            raise ToolError("INVALID_PARAMETER", f"Each position needs x, y and z, got {position!r}.")
        out.append(converter.points_to_meters(position[:3], unit))
    return out


def _fastener_for(standard: str, hole_type: str, fastener: str | None) -> tuple[str, int]:
    if fastener:
        return resolve_fastener(standard, fastener)
    if hole_type == "legacy":
        return "", 0
    for name in _DEFAULT_FASTENERS[_ROUND_OF_SLOT.get(hole_type, hole_type)]:
        try:
            return resolve_fastener(standard, name)
        except ToolError:
            continue
    raise ToolError(
        "INVALID_PARAMETER",
        f"No default fastener for a {hole_type} hole in standard {standard}.",
        hint=f"Name one with fastener: one of {', '.join(sorted(fasteners(standard)))}.",
    )


def _size_candidates(size: str | None) -> list[str]:
    """The size as given, then the spellings the database uses for a plain diameter
    (``6`` and ``6.0`` are written ``Ø6.0``)."""
    if not size:
        return [""]
    text = str(size).strip()
    out = [text]
    bare = text.lstrip("Øø⌀�").strip()
    try:
        number = float(bare)
    except ValueError:
        return out
    for candidate in (bare, "Ø" + f"{number:.1f}", "Ø" + f"{number:g}", "Ø" + bare):
        if candidate not in out:
            out.append(candidate)
    return out


def _check_options(options) -> dict:
    options = dict(options or {})
    unknown = sorted(set(options) - set(_OPTION_PROPS))
    if unknown:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown hole option(s): {', '.join(unknown)}.",
            hint=f"Supported options: {', '.join(OPTION_KEYS)}.",
        )
    return options


def _property_puts(spec: dict, converter, unit) -> list[tuple]:
    """``(property, value, verify)`` for every override of one hole wizard call."""
    thru = spec["end"] in ("through_all", "through_next")
    tap = spec["hole_type"] in ("tap", "pipe_tap")
    puts: list[tuple] = []
    diameter = _length(converter, spec["diameter"], unit) if spec.get("diameter") is not None else None
    diameter = diameter or spec.get("fit_diameter")
    if diameter:
        name = (
            ("ThruTapDrillDiameter" if thru else "TapDrillDiameter")
            if tap
            else ("ThruHoleDiameter" if thru else "HoleDiameter")
        )
        puts.append((name, diameter, True))
    if spec["end"] == "blind" and spec.get("depth") is not None:
        depth = _length(converter, spec["depth"], unit)
        puts.append(("TapDrillDepth" if tap else "HoleDepth", depth, True))
    if spec.get("fit"):
        puts.append(("HoleFit", FITS[_check_fit(spec["fit"])], True))
    for key, value in spec["options"].items():
        name, kind = _OPTION_PROPS[key]
        if key == "tap_drill_diameter" and thru:
            name = "ThruTapDrillDiameter"
        if kind == "length":
            puts.append((name, _length(converter, value, unit), True))
        elif kind == "angle":
            puts.append((name, math.radians(float(value)), False))
        elif kind == "flag":
            puts.append((name, (1 if value else 0) if name == "CosmeticThreadType" else bool(value), True))
        else:
            puts.append((name, str(value), True))
        if key.startswith(("near_csink", "far_csink")) and key.endswith("diameter"):
            puts.append(
                ("NearSideCounterSink" if key.startswith("near") else "FarSideCounterSink", True, True)
            )
    return puts


def _check_fit(fit) -> str:
    key = str(fit).lower()
    if key not in FITS:
        raise ToolError("INVALID_PARAMETER", f"fit must be one of {', '.join(FITS)}, got {fit!r}.")
    return key


def _fit_diameter(session, spec: dict, fastener: str, size: str, converter) -> float | None:
    """The hole diameter (metres) the standard gives ``size`` for the requested ``fit``.

    Verified on 2023: ``HoleFit`` only labels the fit; the diameter stays the normal fit's
    until it is written, so it is read from the size table (``close_fit``, ``normal_fit``,
    ``loose_fit`` columns, in the table's units). ``None`` when the database is not found.
    """
    from . import hole_catalog

    column = f"{_check_fit(spec['fit'])}_fit"
    base = _ROUND_OF_SLOT.get(spec["hole_type"], spec["hole_type"])
    try:
        catalog = hole_catalog.browse(session, base, spec["standard_name"], fastener, limit=2000)
    except Exception as exc:
        logger.debug("No size table for the fit: %s", exc)
        return None
    wanted = _key(size)
    for row in catalog.get("sizes") or []:
        value = row.get(column)
        if _key(row.get("size", "")) == wanted and isinstance(value, (int, float)) and value > 0:
            return converter.to_meters(float(value), catalog.get("units") or "mm")
    return None


def _apply_puts(data, puts) -> None:
    """Write ``puts`` to a definition (the ones that do not take are redone after creation)."""
    for name, value, verify in puts:
        _put(data, name, value, verify=verify)


def _read(data, name: str):
    try:
        return getattr(data, name)
    except Exception:
        return None


def _delete_feature(doc, feature) -> None:
    try:
        selection.clear(doc)
        pm(feature, "Select2", False, 0, default=None)
        compat.invoke_any(doc, [("EditDelete", ())])
    except Exception as exc:
        logger.warning("Could not delete the failed hole feature: %s", exc)


def _finalize(doc, feature, spec: dict, puts: list[tuple]) -> list[str]:
    """Second pass on a created hole through ``ModifyDefinition``; returns the names not applied.

    Verified on 2023: ``CreateFeature`` drops some values written before it
    (``CosmeticThreadType`` reads back 1 on the data and 0 on the feature), a tapped hole made
    from ``InitializeHole`` defaults is cut with a 50.8 mm cylinder (warning 51) until
    ``ThreadDiameter`` and ``ThreadDepth`` are written back, and neither of those two can be
    written before the feature exists. So the created feature's definition is read, every
    requested value that is not there is written through ``GetDefinition`` +
    ``AccessSelections`` + ``ModifyDefinition``.
    """
    data = pm(feature, "GetDefinition", default=None)
    if data is None:
        return [item[0] for item in puts if item[2]]
    todo = [item for item in puts if item[2] and _matches(data, item[0], item[1]) is not True]
    if spec["hole_type"] == "tap":
        todo = _tap_thread_puts(data, spec, todo)
    if not todo:
        return []
    try:
        data.AccessSelections(doc, compat.nothing())
    except Exception as exc:
        logger.debug("AccessSelections failed: %s", exc)
    for name, value, verify in todo:
        _put(data, name, value, verify=verify)
    modified = compat.invoke_first(feature, [("ModifyDefinition", (data, doc, compat.nothing()))])
    if not modified.ok or modified.value is False:
        pm(data, "ReleaseSelectionAccess", default=None)
        return [item[0] for item in todo]
    fresh = pm(feature, "GetDefinition", default=None)
    return [name for name, value, verify in todo if verify and _matches(fresh, name, value) is False]


def _matches(data, name: str, value) -> bool | None:
    """Whether ``data.name`` reads as ``value`` (``None`` when it cannot be read)."""
    current = _read(data, name)
    if current is None:
        return None
    if isinstance(value, bool):
        return bool(current) == value
    if isinstance(value, (int, float)):
        try:
            return abs(float(current) - float(value)) <= 1e-9 + 1e-6 * abs(float(value))
        except (TypeError, ValueError):
            return False
    return str(current).lower() == str(value).lower()


def _tap_thread_puts(data, spec: dict, puts: list[tuple]) -> list[tuple]:
    names = {item[0] for item in puts}
    thru = spec["end"] in ("through_all", "through_next")
    if "ThreadDiameter" not in names:
        diameter = _read(data, "ThreadDiameter")
        if diameter:
            puts.append(("ThreadDiameter", float(diameter), True))
    if "ThreadDepth" not in names:
        drill = _read(data, "ThruTapDrillDepth" if thru else "TapDrillDepth")
        if drill:
            puts.append(("ThreadDepth", 0.75 * float(drill), True))
    if thru and "ThreadEndCondition" not in names:
        puts.append(("ThreadEndCondition", 1, True))
    return puts


_DIMENSION_NAMES = {
    "hole_diameter": ("HoleDiameter", "ThruHoleDiameter", "Diameter"),
    "hole_depth": ("HoleDepth", "ThruHoleDepth", "Depth"),
    "cbore_diameter": ("CounterBoreDiameter",),
    "cbore_depth": ("CounterBoreDepth",),
    "csink_diameter": ("CounterSinkDiameter",),
    "tap_drill_diameter": ("TapDrillDiameter", "ThruTapDrillDiameter"),
    "tap_drill_depth": ("TapDrillDepth", "ThruTapDrillDepth"),
    "thread_diameter": ("ThreadDiameter",),
    "thread_depth": ("ThreadDepth",),
    "slot_length": ("Length",),
}


def _dimensions(feature, converter, unit) -> dict:
    """What the hole was built with, read back from its definition (in ``unit``)."""
    data = pm(feature, "GetDefinition", default=None)
    out: dict = {}
    if data is None:
        return out
    for key, names in _DIMENSION_NAMES.items():
        for name in names:
            value = _read(data, name)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                out[key] = round(converter.from_meters(value, unit), 6)
                break
    angle = _read(data, "CounterSinkAngle")
    if isinstance(angle, (int, float)) and angle > 0:
        out["csink_angle"] = round(math.degrees(angle) if angle < 6.3 else angle, 4)
    return out


def _feature_state(doc, feature) -> list[dict]:
    """The feature's warnings; an outright error removes the feature and raises."""
    code, warning = compat.feature_error(feature)
    if not code:
        return []
    if warning:
        return [{"code": code, "warning": True}]
    name = compat.feature_name(feature)
    _delete_feature(doc, feature)
    raise ToolError(
        "HOLE_WIZARD_FAILED",
        f"SolidWorks built {name} with error {code}; it was removed.",
        hint="Check the size, depth and end condition against the face and the body thickness.",
        details={"error_code": code},
    )


def _create_round(doc, manager, spec: dict, size: str, puts, point) -> tuple:
    """Route A: ``CreateDefinition(swFmHoleWzd)`` + ``InitializeHole`` + ``CreateFeature``."""
    data = pm(manager, "CreateDefinition", 25, default=None)
    if data is None:
        return None, "CreateDefinition(25) returned nothing"
    try:
        data.InitializeHole(
            HOLE_TYPES[spec["hole_type"]],
            spec["standard_value"],
            spec["fastener_value"],
            size,
            END_CONDITIONS[spec["end"]],
        )
    except Exception as exc:
        return None, f"InitializeHole failed: {exc}"
    _apply_puts(data, puts)
    _pick_face(doc, spec["face_index"], point)
    feature = pm(manager, "CreateFeature", data, default=None)
    return feature, "CreateFeature returned nothing" if feature is None else ""


def _slot_defaults(manager, spec: dict, size: str) -> float:
    """The standard's hole diameter for a slot type, read from a round definition."""
    data = pm(manager, "CreateDefinition", 25, default=None)
    if data is None:
        return 0.0
    base = HOLE_TYPES[_ROUND_OF_SLOT[spec["hole_type"]]]
    try:
        data.InitializeHole(
            base, spec["standard_value"], spec["fastener_value"], size, END_CONDITIONS[spec["end"]]
        )
    except Exception:
        return 0.0
    for name in ("ThruHoleDiameter", "HoleDiameter"):
        value = _read(data, name)
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    return 0.0


def _wizard5_dimensions(manager, spec: dict, size: str, converter, unit) -> tuple[float, float, float]:
    hole_type = spec["hole_type"]
    if spec.get("diameter") is not None:
        diameter = _length(converter, spec["diameter"], unit)
    else:
        diameter = spec.get("fit_diameter") or 0.0
    if not diameter and hole_type != "legacy":
        diameter = _slot_defaults(manager, spec, size)
    depth = _length(converter, spec["depth"], unit) if spec.get("depth") is not None else 0.0
    slot = _length(converter, spec["slot_length"], unit) if spec.get("slot_length") is not None else 0.0
    return diameter, depth, slot


def _create_wizard5(doc, manager, spec: dict, size: str, point, converter, unit) -> tuple:
    """Route B (slots, legacy): ``HoleWizard5`` with its dimensions as arguments.

    Verified on 2023: the drill angle is one of the ``Value`` arguments and it must be
    non-zero, or the call returns null (plain blind slot) or the counterbore, countersink and
    thread dimensions come out as a 2 inch / 1.25 inch default (a 50.8 mm cut). It is
    ``Value5`` for counterbore, countersink and (the same value) most slots, ``Value2`` for a
    plain blind slot, so the call is tried with each.
    """
    hole_type = spec["hole_type"]
    diameter, depth, slot = _wizard5_dimensions(manager, spec, size, converter, unit)
    variants = [()] if hole_type == "legacy" else [(4,), (1,)]
    reverse = bool(spec["options"].get("reverse"))
    notes = []
    for slots in variants:
        values = [0.0] * 12
        for index in slots:
            values[index] = _DRILL_ANGLE
        args = (
            HOLE_TYPES[hole_type], spec["standard_value"], spec["fastener_value"], size,
            END_CONDITIONS[spec["end"]], diameter, depth, slot, *values,
            str(spec["options"].get("thread_class") or ""), reverse, True, True, False, False, False,
        )  # fmt: skip
        _pick_face(doc, spec["face_index"], point)
        report = compat.invoke_first(manager, [("HoleWizard5", args)])
        if report.ok:
            return report.value, ""
        notes.append(f"Value{slots[0] + 1 if slots else 0} as drill angle: {report.diagnostic()}")
    return None, "; ".join(notes)


def _position_sketch(feature):
    """The sketch of a hole feature that holds its positions (the one with a single point).

    Verified on 2023: a Hole Wizard feature has two sub-features, the position sketch
    first and the profile sketch second; the profile sketch has 6 to 12 points.
    """
    sub = pm(feature, "GetFirstSubFeature", default=None)
    while sub is not None:
        sketch = pm(sub, "GetSpecificFeature2", default=None)
        if sketch is not None and len(compat.as_list(pm(sketch, "GetSketchPoints2", default=None))) == 1:
            return sub, sketch
        sub = pm(sub, "GetNextSubFeature", default=None)
    return None, None


def _place_positions(doc, feature, targets: list[list[float]]) -> dict:
    """Make the hole's positions exact and add the others (model metres).

    The first position is the pick snapped to the screen (see ``features._place_hole_exactly``),
    so the position sketch is edited: ``SetCoords`` on its point, ``CreatePoint`` for each further
    hole, ``InsertSketch(True)`` to close it. Returns ``{"positions", "corrected"}``.
    """
    from . import features
    from .sketches import read_sketch_plane

    result: dict = {"positions": None, "corrected": False}
    profile, sketch = _position_sketch(feature)
    frame = read_sketch_plane(sketch, precision=12) if sketch is not None else None
    if frame is None:
        return result
    o, xa, ya = frame["origin"], frame["x_axis"], frame["y_axis"]

    def to_uv(p):
        offset = [p[k] - o[k] for k in range(3)]
        return sum(offset[k] * xa[k] for k in range(3)), sum(offset[k] * ya[k] for k in range(3))

    def to_model(u, v):
        return [o[k] + u * xa[k] + v * ya[k] for k in range(3)]

    wanted = [to_uv(t) for t in targets]
    selection.clear(doc)
    if not pm(profile, "Select2", False, 0, default=False):
        return result
    view = features._save_view(doc)
    pm(doc, "EditSketch", default=None)
    manager = pm(doc, "SketchManager", default=None)
    try:
        points = compat.as_list(pm(sketch, "GetSketchPoints2", default=None))
        moved = compat.invoke_first(points[0], [("SetCoords", (wanted[0][0], wanted[0][1], 0.0))])
        for u, v in wanted[1:]:
            pm(manager, "CreatePoint", u, v, 0.0, default=None)
    finally:
        pm(manager, "InsertSketch", True, default=None)
        selection.clear(doc)
        features._restore_view(view)
    compat.invoke_any(doc, [("EditRebuild3", ()), ("EditRebuild", ())])
    points = compat.as_list(pm(sketch, "GetSketchPoints2", default=None))
    result["positions"] = [to_model(float(pm(p, "X")), float(pm(p, "Y"))) for p in points]
    result["corrected"] = bool(moved.ok)
    return result


def _described(positions, converter, unit) -> list[list[float]]:
    return [[round(converter.from_meters(v, unit), 9) for v in p] for p in positions]


def _report_positions(doc, feature, targets, converter, unit) -> dict:
    try:
        placed = _place_positions(doc, feature, targets)
    except Exception as exc:  # the hole exists; say where it landed instead of failing
        logger.warning("Could not place the hole positions: %s", exc)
        placed = {"positions": None, "corrected": False}
    exact = placed["positions"]
    return {
        "positions": _described(exact if exact else targets[:1], converter, unit),
        "holes": len(exact) if exact else 1,
        "positions_exact": bool(exact),
    }


def create_hole_wizard(
    session: SolidWorksSession,
    hole_type: str,
    face_index: int,
    positions: list,
    *,
    standard: str = "ISO",
    fastener: str | None = None,
    size: str | None = None,
    end: str = "blind",
    depth: float | None = None,
    diameter: float | None = None,
    fit: str | None = None,
    slot_length: float | None = None,
    options: dict | None = None,
    unit: str | None = None,
    converter: units.UnitConverter | None = None,
) -> dict:
    """Create one Hole Wizard feature with a hole at every position (model coordinates, the
    first on the face ``face_index``).

    Returns ``{"feature", "hole_type", "standard", "fastener", "size", "holes", "positions",
    "api", "dimensions", ...}``. ``options`` takes :data:`OPTION_KEYS`; lengths are in
    ``unit``, angles in degrees. ``end`` is ``blind`` (needs ``depth``), ``through_all``,
    ``through_next`` or ``up_to_next``.
    """
    doc = session.require_doc("PART")
    converter = converter or units.UnitConverter(session.config.default_unit)
    key = str(hole_type).lower()
    if key not in HOLE_TYPES:
        raise ToolError(
            "INVALID_PARAMETER", f"Unknown hole_type {hole_type!r}.", hint=f"One of: {', '.join(HOLE_TYPES)}."
        )
    if end not in END_CONDITIONS:
        raise ToolError(
            "INVALID_PARAMETER", f"Unknown end {end!r}.", hint=f"One of: {', '.join(END_CONDITIONS)}."
        )
    if end not in _PLAIN_ENDS:
        raise _fail_end(end)
    if end == "blind" and depth is None:
        raise ToolError(
            "INVALID_PARAMETER", "A blind hole needs depth.", hint="Pass depth, or end: through_all."
        )
    if key in _SLOT_TYPES and slot_length is None:
        raise ToolError("INVALID_PARAMETER", f"A {key} hole needs slot_length.")
    if key == "legacy" and diameter is None:
        raise ToolError("INVALID_PARAMETER", "A legacy hole needs diameter.")
    if key != "legacy" and not size:
        raise ToolError(
            "INVALID_PARAMETER", f"A {key} hole needs size, e.g. M8.", hint="browse_hole_wizard lists sizes."
        )
    targets = _points(positions, converter, unit)
    standard_name, standard_value = resolve_standard(standard)
    fastener_name, fastener_value = _fastener_for(standard_name, key, fastener)
    spec = {
        "hole_type": key, "face_index": face_index, "standard_value": standard_value,
        "standard_name": standard_name,
        "fastener_value": fastener_value, "end": end, "depth": depth, "diameter": diameter,
        "fit": fit, "slot_length": slot_length, "options": _check_options(options),
    }  # fmt: skip
    if fit and diameter is None:
        spec["fit_diameter"] = _fit_diameter(session, spec, fastener_name, size or "", converter)
    puts = _property_puts(spec, converter, unit)

    from . import features

    features._exit_sketch_capturing_profile(doc)
    manager = _manager(doc)
    feature, api, tried = None, "", []
    for candidate in _size_candidates(size):
        if key in _SLOT_TYPES or key == "legacy":
            feature, note = _create_wizard5(doc, manager, spec, candidate, targets[0], converter, unit)
            api = "HoleWizard5"
        else:
            feature, note = _create_round(doc, manager, spec, candidate, puts, targets[0])
            api = "CreateFeature(IWizardHoleFeatureData2)"
        if feature is not None:
            break
        tried.append(f"{candidate!r}: {note}")
    if feature is None:
        raise ToolError(
            "HOLE_WIZARD_FAILED",
            f"SolidWorks did not create the {key} hole ({standard_name} {fastener_name} {size}).",
            hint="Check size and fastener with browse_hole_wizard (sizes are written as the database "
            "does: M8, #10-24, 1/4, \u00d86.0), and that the first position is on the face.",
            details={"attempts": tried},
        )
    ignored = _finalize(doc, feature, spec, puts)
    if fit and fit != "normal" and diameter is None and not spec.get("fit_diameter"):
        ignored.append("fit")  # no size table: the label is set, the diameter is the normal fit's
    warnings = _feature_state(doc, feature)
    placed = _report_positions(doc, feature, targets, converter, unit)
    features._commit(session, doc)
    return {
        "feature": compat.feature_name(feature),
        "hole_type": key,
        "standard": standard_name,
        "fastener": fastener_name,
        "size": size,
        "end": end,
        **placed,
        "unit": unit or converter.default.value,
        "api": api,
        "dimensions": _dimensions(feature, converter, unit),
        "ignored_options": ignored,
        "warnings": warnings,
        "body": selection.body_summary(doc),
    }


# ---------------------------------------------------------------------------
# Advanced Hole
# ---------------------------------------------------------------------------

_ADVANCED_FASTENERS = {
    "counterbore": ("SocketHeadCap", "SocketCap", "HexBolt"),
    "countersink": ("CTSKFlatHead", "FlatHead", "FlatSocket"),
    "straight": ("ScrewClearances", "DrillSizes", "Clearance"),
    "straight_tap": ("TappedHole", "Tap"),
    "taper_tap": ("TaperedPipeTap", "PipeTap"),
}


def _element_fastener(standard: str, kind: str, fastener: str | None) -> tuple[str, int]:
    if fastener:
        return resolve_fastener(standard, fastener)
    for name in _ADVANCED_FASTENERS[kind]:
        try:
            return resolve_fastener(standard, name)
        except ToolError:
            continue
    raise ToolError(
        "INVALID_PARAMETER",
        f"No default fastener for a {kind} element in standard {standard}.",
        hint=f"Name one with fastener: one of {', '.join(sorted(fasteners(standard)))}.",
    )


def _element_puts(spec: dict, kind: str, side: int, converter, unit) -> list[tuple]:
    """``(property, value, verify)`` for one Advanced Hole element."""
    puts: list[tuple] = []
    if side:
        puts.append(("Orientation", 1, True))
    end = spec.get("end")
    if end is not None and end not in _PLAIN_ENDS:
        raise _fail_end(str(end))
    if spec.get("diameter") is not None:
        puts += [
            ("Diameter", _length(converter, spec["diameter"], unit), True),
            ("DiameterOverride", True, True),
        ]
    if spec.get("depth") is not None:
        puts += [("BlindDepth", _length(converter, spec["depth"], unit), True)]
        end = end or "blind"
        if kind in ("counterbore", "countersink"):
            puts += [("EndConditionOverride", True, True), ("UseStandardDepth", False, True)]
    if end is not None:
        puts.append(("EndCondition", END_CONDITIONS[end], True))
    if spec.get("angle") is not None:
        puts += [("Angle", math.radians(float(spec["angle"])), False), ("AngleOverride", True, True)]
    if spec.get("fit") is not None:
        fit = str(spec["fit"]).lower()
        if fit not in FITS:
            raise ToolError("INVALID_PARAMETER", f"fit must be one of {', '.join(FITS)}, got {fit!r}.")
        puts.append(("FitType", FITS[fit], True))
    if spec.get("thread_class") is not None and kind in ("straight_tap", "taper_tap"):
        match = re.search(r"\d+", str(spec["thread_class"]))
        if match:
            puts += [("ThreadClass", int(match.group()), True), ("ThreadClassOverride", True, True)]
    return puts


#: ``custom`` keys of an element -> properties (lengths in metres already, angles in degrees).
_CUSTOM_PROPS = {
    "cbore_diameter": (("Diameter", "length"), ("DiameterOverride", "flag")),
    "csink_diameter": (("Diameter", "length"), ("DiameterOverride", "flag")),
    "cbore_depth": (("BlindDepth", "length"), ("EndConditionOverride", "flag")),
    "csink_angle": (("Angle", "angle"), ("AngleOverride", "flag")),
}


def _custom_puts(custom, converter, unit) -> tuple[list[tuple], list[str]]:
    puts: list[tuple] = []
    skipped: list[str] = []
    for key, value in dict(custom or {}).items():
        mapping = _CUSTOM_PROPS.get(key)
        if mapping is None:
            skipped.append(key)
            continue
        for name, kind in mapping:
            if kind == "length":
                puts.append((name, _length(converter, value, unit), True))
            elif kind == "angle":
                puts.append((name, math.radians(float(value)), False))
            else:
                puts.append((name, True, True))
    return puts, skipped


def _build_element(ext, spec: dict, side: int, converter, unit) -> tuple:
    """One element object from its spec; ``(element, summary)``."""
    kind = str(spec.get("type", "")).lower()
    if kind not in ADVANCED_ELEMENT_TYPES:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown element type {spec.get('type')!r}.",
            hint=f"One of: {', '.join(ADVANCED_ELEMENT_TYPES)}.",
        )
    if not spec.get("size") and spec.get("diameter") is None:
        raise ToolError("INVALID_PARAMETER", f"A {kind} element needs size or diameter.")
    standard, standard_value = resolve_standard(spec.get("standard") or "ISO")
    fastener, fastener_value = _element_fastener(standard, kind, spec.get("fastener"))
    element = pm(ext, "CreateAdvancedHoleElementData", ADVANCED_ELEMENT_TYPES[kind], default=None)
    if element is None:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "This SolidWorks does not provide Advanced Hole elements (they exist from SolidWorks 2019).",
            hint="Use hole_wizard instead.",
        )
    puts = [("Standard", standard_value, True), ("FastenerType", fastener_value, True)]
    if spec.get("size"):
        puts.append(("Size", str(spec["size"]), True))
    puts += _element_puts(spec, kind, side, converter, unit)
    extra, skipped = _custom_puts(spec.get("custom"), converter, unit)
    ignored = [
        name for name, value, verify in puts + extra if _put(element, name, value, verify=verify) is False
    ]
    summary = {"type": kind, "standard": standard, "fastener": fastener, "size": spec.get("size")}
    if ignored or skipped:
        summary["ignored"] = sorted(set(ignored) | set(skipped))
    return element, summary


def create_advanced_hole(
    session: SolidWorksSession,
    face_index: int,
    positions: list,
    near: list,
    far: list | None = None,
    *,
    unit: str | None = None,
    converter: units.UnitConverter | None = None,
) -> dict:
    """Create an Advanced Hole: ``near``/``far`` are element stacks, each
    ``{"type", "standard", "fastener", "size", "diameter"?, "depth"?, "end"?, "angle"?, "fit"?,
    "thread_class"?, "custom"?}``. Returns ``{"feature", "near", "far", "holes", "positions"}``.

    Raises ``ADVANCED_HOLE_FAILED`` when SolidWorks accepts the elements but creates no feature.
    """
    doc = session.require_doc("PART")
    converter = converter or units.UnitConverter(session.config.default_unit)
    if not near:
        raise ToolError("INVALID_PARAMETER", "An advanced hole needs at least one near element.")
    targets = _points(positions, converter, unit)
    ext = pm(doc, "Extension", default=None)
    near_built = [_build_element(ext, dict(e), 0, converter, unit) for e in near]
    far_built = [_build_element(ext, dict(e), 1, converter, unit) for e in (far or [])]

    from . import features

    features._exit_sketch_capturing_profile(doc)
    manager = _manager(doc)
    _pick_face(doc, face_index, targets[0])
    results = compat.byref_variant()
    near_array = compat.dispatch_array([e for e, _s in near_built])
    far_array = compat.dispatch_array([e for e, _s in far_built])
    report = compat.invoke_first(
        manager,
        [
            ("AdvancedHole2", (near_array, far_array, False, False, False, results)),
            ("AdvancedHole", (near_array, far_array, False, False, results)),
        ],
    )
    codes = list(compat.as_list(getattr(results, "value", None)))
    if not report.ok:
        rejected = [i for i, code in enumerate(codes) if code]
        raise ToolError(
            "ADVANCED_HOLE_FAILED",
            "SolidWorks did not create the advanced hole"
            + (f"; it rejected element(s) {rejected}." if rejected else "."),
            hint="Check each element's standard, fastener and size against browse_hole_wizard. Where "
            "SolidWorks accepts every element but still returns no feature, build the hole with "
            "hole_wizard instead.",
            details={"element_results": codes, "attempts": report.diagnostic()},
        )
    feature = report.value
    placed = _report_positions(doc, feature, targets, converter, unit)
    features._commit(session, doc)
    return {
        "feature": compat.feature_name(feature),
        "near": [s for _e, s in near_built],
        "far": [s for _e, s in far_built],
        **placed,
        "unit": unit or converter.default.value,
        "api": report.signature,
        "warnings": _feature_state(doc, feature),
        "body": selection.body_summary(doc),
    }


__all__ = [
    "ADVANCED_ELEMENT_TYPES",
    "END_CONDITIONS",
    "FITS",
    "HOLE_TYPES",
    "OPTION_KEYS",
    "create_advanced_hole",
    "create_hole_wizard",
    "fasteners",
    "resolve_fastener",
    "resolve_standard",
    "standards",
]
