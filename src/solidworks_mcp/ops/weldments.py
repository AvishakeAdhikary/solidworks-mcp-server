"""Weldments: structural members, trim/extend, end caps, gussets, weld beads, and the
weldment-profile catalog.

The DSL ops in ``dsl/ops_weldments.py`` and the ``browse_weldment_profiles`` tool call the
functions below and read the documented return keys.

Verified on SolidWorks 2023 SP5 (31.5.0), live: :func:`ensure_weldment`, :func:`profiles`,
:func:`create_structural_member`, :func:`trim_extend`, :func:`end_cap`, :func:`weld_bead`.
Implemented to the documented API only: :func:`gusset` (``InsertGussetFeature3/2/1`` return no
feature on 2023 SP5, so it raises ``WELDMENT_FAILED``).

Live findings:

* The profile library is ``<root>/<standard>/<type>.sldlfp``; a *size* is a configuration of that
  file (read by opening it read-only), so ``size`` resolves to a configuration name.
* ``InsertWeldmentFeature`` and ``CreateStructuralMemberGroup`` take no arguments, so win32com
  invokes them on attribute access (called through :func:`..com.compat.invoke_first`).
* ``InsertStructuralWeldment5`` needs ``ConnectedSegmentsOption`` 1 (simple cut) or 2 (coped);
  0 returns nothing.
* Every trim kind (also miter and butt) needs a boundary on 2023. Extension of the trimmed body
  is the "allow extension" option bit.
* ``InsertCosmeticWeldBead2`` returns nothing for face sets; the older ``InsertCosmeticWeldBead``
  with the faces selected creates the bead (result key ``api`` says which call succeeded).
  ``ModifyDefinition`` on a bead returns False, so ``sides="both"`` and ``intermittent`` come back
  as a ``warnings`` entry, not applied.
* Extra optional return keys: ``api`` (the call that worked), ``warnings``, ``configuration``,
  ``bodies_added``.

Conventions shared by every function:

* Lengths arrive in ``unit`` (the DSL passes metres, ``unit="m"``) and convert with
  ``converter`` as in :mod:`.holes`; angles arrive in **degrees**.
* Segment references are ``{"sketch": <sketch feature name>, "segments": [i, ...]}``,
  indices in :func:`..com.selection.sketch_segments` order (the ``segments``
  selector's index space). Face and edge indices are the ``analyze_model`` /
  :func:`..com.selection.flatten_faces` / ``flatten_edges`` numbering.
* Every creating function inserts the weldment feature first when the part has none
  (:func:`ensure_weldment`), so a plan never needs a separate step for it.
"""

from __future__ import annotations

import glob
import logging
import math
import os
import re

from ..com import compat, selection
from ..com.compat import pm
from ..com.connection import SolidWorksSession
from ..util.result import ToolError
from . import libraries

logger = logging.getLogger(__name__)

#: Corner treatments of a structural-member group (swSolidworksWeldmentEndCondOptions_e words).
CORNER_TREATMENTS = ("none", "end_miter", "end_butt1", "end_butt2")

#: Weldment trim/extend kinds.
TRIM_TYPES = ("end_trim", "end_miter", "end_butt1", "end_butt2")

#: Gusset profile shapes.
GUSSET_PROFILES = ("triangular", "polygonal")

#: Gusset thickness side / location words.
GUSSET_SIDES = ("left", "both", "right")
GUSSET_LOCATIONS = ("mid_point", "start", "end")

#: End-cap thickness direction.
END_CAP_DIRECTIONS = ("outward", "inward")

#: Weld-bead sides.
WELD_SIDES = ("selected", "both")


#: swSolidworksWeldmentEndCondOptions_e values of the corner-treatment words.
_CORNER_VALUES = {"none": 0, "end_miter": 1, "end_butt1": 2, "end_butt2": 3}
#: swMirrorProfileOrAlignmentAxis_e
_MIRROR_AXES = {"horizontal": 1, "vertical": 2}
#: swConnectedSegmentsOption_e: simple cut (1) or coped cut (2).
_SIMPLE_CUT = 1

#: Where SolidWorks installs its weldment profiles when no running instance can say.
_DEFAULT_PROFILE_ROOTS = (
    r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\data\weldment profiles",
    r"C:\ProgramData\SOLIDWORKS\SOLIDWORKS {year}\lang\english\weldment profiles",
)
_PROFILE_EXT = ".sldlfp"
#: ``(path, mtime) -> configuration names`` of the profile files already read.
_CONFIG_CACHE: dict[tuple[str, float], list[str]] = {}


def _key(text) -> str:
    return re.sub(r"[^a-z0-9.]", "", str(text).lower())


def _doc(session: SolidWorksSession):
    return session.require_doc("PART")


def _manager(doc):
    manager = pm(doc, "FeatureManager", default=None)
    if manager is None:
        raise ToolError("WELDMENT_FAILED", "The document has no FeatureManager.")
    return manager


def _fail(message: str, report=None, hint: str | None = None, code: str = "WELDMENT_FAILED") -> ToolError:
    details = {"attempts": report.diagnostic()} if report is not None else None
    return ToolError(code, message, hint=hint, details=details)


def _put(obj, name: str, value) -> bool:
    """Set ``obj.name`` (by dispatch id when win32com refuses) and say whether it reads back."""
    try:
        setattr(obj, name, value)
    except Exception:
        ole = getattr(obj, "_oleobj_", None)
        if ole is None:
            return False
        try:
            ole.Invoke(ole.GetIDsOfNames(name), 0, 4, False, value)  # DISPATCH_PROPERTYPUT
        except Exception as exc:
            logger.debug("put %s failed: %s", name, exc)
            return False
    try:
        current = getattr(obj, name)
    except Exception:
        return True
    if isinstance(value, bool):
        return bool(current) == value
    if isinstance(value, (int, float)):
        return abs(float(current) - float(value)) <= 1e-9 + 1e-6 * abs(float(value))
    return True


def _length(converter, value, unit) -> float:
    if converter is None:
        return float(value)
    return converter.to_meters(float(value), unit)


def _discard(doc, feature) -> None:
    """Delete a feature that came out wrong (best effort)."""
    try:
        selection.clear(doc)
        pm(feature, "Select2", False, 0, default=None)
        compat.invoke_any(doc, [("EditDelete", ())])
    except Exception as exc:
        logger.warning("Could not delete the failed weldment feature: %s", exc)


def _solid_count(doc) -> int:
    return len(selection.solid_bodies(doc))


def ensure_weldment(session) -> dict:
    """Insert the Weldment feature in the active part unless it has one.

    Returns ``{feature, created}``.
    """
    doc = _doc(session)
    existing = compat.find_feature_by_type(doc, "WeldmentFeature")
    if existing is not None:
        return {"feature": compat.feature_name(existing), "created": False}
    report = compat.invoke_first(_manager(doc), [("InsertWeldmentFeature", ())])
    if not report.ok:
        raise _fail("Could not insert the Weldment feature.", report)
    return {"feature": compat.feature_name(report.value), "created": True}


# ---------------------------------------------------------------------------
# Profile catalog
# ---------------------------------------------------------------------------


def _profile_roots(session) -> tuple[list[str], str | None]:
    app = getattr(session, "app", None)
    if app is not None:
        roots = libraries.folders(app, "weldment_profiles")
        if roots:
            return roots, None
        note = "The weldment-profile location of this SolidWorks has no existing folder."
        return [], note
    year = getattr(session, "year", None) or ""
    found = []
    for pattern in _DEFAULT_PROFILE_ROOTS:
        pattern = pattern.format(year=year or "*")
        found.extend(p for p in sorted(glob.glob(pattern)) if os.path.isdir(p) and p not in found)
    note = (
        "SolidWorks is not connected, so the installation-default weldment-profile folders were "
        "searched instead of the file-location setting, and profile sizes (the configurations of "
        "each .sldlfp file) were not read."
    )
    return found, note


def _subdirs(folder: str) -> list[str]:
    try:
        return sorted(n for n in os.listdir(folder) if os.path.isdir(os.path.join(folder, n)))
    except OSError:
        return []


def _standard_dirs(roots: list[str]) -> dict[str, list[str]]:
    """Standard name -> folders holding it (a name may exist in several roots)."""
    out: dict[str, list[str]] = {}
    for root in roots:
        for name in _subdirs(root):
            out.setdefault(name, []).append(os.path.join(root, name))
    return out


def _types_of(folders: list[str]) -> dict[str, tuple[str, bool]]:
    """Profile type -> ``(path, is_folder)``. A type is a ``<type>.sldlfp`` file (its sizes are the
    file's configurations) or a ``<type>`` folder of one ``<size>.sldlfp`` file per size."""
    out: dict[str, tuple[str, bool]] = {}
    for folder in folders:
        for name in _subdirs(folder):
            out.setdefault(name, (os.path.join(folder, name), True))
        for path in sorted(glob.glob(os.path.join(folder, "*" + _PROFILE_EXT))):
            out.setdefault(os.path.splitext(os.path.basename(path))[0], (path, False))
    return out


def _match(name: str, table: dict, what: str, hint_extra: str = ""):
    """The key of ``table`` matching ``name`` (case and punctuation ignored)."""
    wanted = _key(name)
    for key in table:
        if _key(key) == wanted:
            return key
    raise ToolError(
        "PROFILE_NOT_FOUND",
        f"No weldment-profile {what} {name!r}.",
        hint=f"Available: {', '.join(sorted(table)) or 'none'}.{hint_extra}",
    )


def configurations(session, path: str) -> list[str]:
    """Configuration names of a ``.sldlfp`` file (its sizes), read by opening it read-only.

    Verified on 2023: the sizes of ``iso/square tube.sldlfp`` are its configurations
    (``20 x 20 x 2``, ...). The file is opened silently and closed again; the previously
    active document is activated afterwards. ``[]`` when SolidWorks is not connected.
    """
    app = getattr(session, "app", None)
    if app is None or not os.path.isfile(path):
        return []
    key = (path, os.path.getmtime(path))
    if key in _CONFIG_CACHE:
        return list(_CONFIG_CACHE[key])
    previous = pm(app, "ActiveDoc", default=None)
    previous_title = pm(previous, "GetTitle", default=None) if previous is not None else None
    errors, warnings = compat.byref_int(), compat.byref_int()
    # swDocPART, swOpenDocOptions_Silent | ReadOnly | OverrideDefaultLoadLightweight
    doc = pm(app, "OpenDoc6", path, 1, 1 | 2 | 64, "", errors, warnings, default=None)
    names: list[str] = []
    if doc is not None:
        names = [str(n) for n in compat.as_list(pm(doc, "GetConfigurationNames", default=None))]
        title = pm(doc, "GetTitle", default=None)
        if title:
            compat.invoke_any(app, [("CloseDoc", (title,))])
        if previous_title:
            compat.invoke_any(app, [("ActivateDoc3", (previous_title, False, 0, compat.byref_int()))])
    _CONFIG_CACHE[key] = names
    return list(names)


def profiles(session, standard: str | None = None, profile_type: str | None = None) -> dict:
    """The weldment-profile catalog from the weldment-profile folders.

    Folder layout on 2023 is ``<root>/<standard>/<profile_type>.sldlfp``, one file per type whose
    **configurations are the sizes** (``iso/square tube.sldlfp`` has ``20 x 20 x 2``,
    ``30 x 30 x 2.6``, ...); a ``<root>/<standard>/<profile_type>/<size>.sldlfp`` folder of one file
    per size is read too. With no arguments returns ``{roots, standards: [...]}``; with
    ``standard`` adds ``profile_types``; with both adds ``sizes: [{name, path, configuration}]``
    (``configuration`` is the size's configuration name, ``None`` for a one-file-per-size folder).
    Works without SolidWorks running (installation-default folders, no sizes for the
    one-file-per-type layout) and adds a ``note`` then.
    """
    roots, note = _profile_roots(session)
    out: dict = {"roots": roots}
    standards = _standard_dirs(roots)
    out["standards"] = sorted(standards)
    if standard is not None:
        std = _match(standard, standards, "standard")
        types = _types_of(standards[std])
        out["standard"] = std
        out["profile_types"] = sorted(types)
        if profile_type is not None:
            ptype = _match(profile_type, types, "type", f" (standard {std})")
            out["profile_type"] = ptype
            out["sizes"] = _sizes_of(session, *types[ptype])
    elif profile_type is not None:
        raise ToolError("MISSING_PARAMETER", "profile_type needs a standard.", hint="Pass standard too.")
    if note:
        out["note"] = note
    return out


def _sizes_of(session, path: str, is_folder: bool) -> list[dict]:
    if is_folder:
        files = sorted(glob.glob(os.path.join(path, "*" + _PROFILE_EXT)))
        return [
            {"name": os.path.splitext(os.path.basename(f))[0], "path": f, "configuration": None}
            for f in files
        ]
    return [{"name": name, "path": path, "configuration": name} for name in configurations(session, path)]


def resolve_profile(
    session, standard=None, profile_type=None, size=None, profile_file=None
) -> tuple[str, str]:
    """``(file path, configuration name)`` of a profile given as a file or as standard/type/size."""
    if profile_file:
        path = str(profile_file)
        if not os.path.isfile(path):
            raise ToolError(
                "PROFILE_NOT_FOUND",
                f"Profile file {path!r} does not exist.",
                hint="Pass a .sldlfp path, or standard + profile_type + size from browse_weldment_profiles.",
            )
        return path, _configuration(session, path, size)
    if not (standard and profile_type):
        raise ToolError(
            "MISSING_PARAMETER",
            "A structural member needs a profile.",
            hint="Pass profile_file, or standard + profile_type + size (browse_weldment_profiles "
            "lists them).",
        )
    catalog = profiles(session, standard, profile_type)
    sizes = catalog["sizes"]
    if not size:
        if len(sizes) == 1:
            size = sizes[0]["name"]
        else:
            raise ToolError(
                "MISSING_PARAMETER",
                "A profile size is required.",
                hint=f"One of: {', '.join(s['name'] for s in sizes) or 'none found'}.",
            )
    for entry in sizes:
        if _key(entry["name"]) == _key(size):
            return entry["path"], entry["configuration"] or ""
    if not sizes and catalog.get("note"):
        # Sizes could not be read (no SolidWorks): hand the name on as given.
        types = _types_of(_standard_dirs(catalog["roots"])[catalog["standard"]])
        path, is_folder = types[catalog["profile_type"]]
        if not is_folder:
            return path, str(size)
    raise ToolError(
        "PROFILE_NOT_FOUND",
        f"No size {size!r} in {standard}/{profile_type}.",
        hint=f"Available: {', '.join(s['name'] for s in sizes) or 'none'}.",
    )


def _configuration(session, path: str, size) -> str:
    names = configurations(session, path)
    if size:
        for name in names:
            if _key(name) == _key(size):
                return name
        if names:
            raise ToolError(
                "PROFILE_NOT_FOUND",
                f"No size {size!r} in {os.path.basename(path)}.",
                hint=f"Available: {', '.join(names)}.",
            )
        return str(size)
    if len(names) == 1:
        return names[0]
    raise ToolError(
        "MISSING_PARAMETER",
        "A profile size is required.",
        hint=f"One of: {', '.join(names) or 'none found'}.",
    )


# ---------------------------------------------------------------------------
# Structural member
# ---------------------------------------------------------------------------


def _group_spec(group: dict, rotation, mirror, converter, unit) -> dict:
    corner = group.get("corner_treatment")
    if corner is not None and corner not in _CORNER_VALUES:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown corner treatment {corner!r}.",
            hint=f"One of: {', '.join(CORNER_TREATMENTS)}.",
        )
    mirror = group.get("mirror") or mirror
    if mirror is not None and mirror not in _MIRROR_AXES:
        raise ToolError(
            "INVALID_PARAMETER", f"Unknown mirror {mirror!r}.", hint="One of: horizontal, vertical."
        )
    angle = group.get("rotation")
    angle = rotation if angle is None else angle
    gap = group.get("gap")
    return {
        "corner": corner,
        "gap": None if gap is None else _length(converter, gap, unit),
        "rotation": angle,
        "mirror": mirror,
        "merge_miter": group.get("merge_miter"),
    }


def _segments_of(doc, group: dict) -> list:
    name = group.get("sketch")
    indices = group.get("segments") or []
    if not name or not indices:
        raise ToolError(
            "INVALID_PARAMETER",
            "Each structural-member group needs a sketch and its segments.",
            hint='A group is {"sketch": <sketch name>, "segments": [0, 1, ...]}.',
        )
    sketch = selection.sketch_of(doc, name)
    if sketch is None:
        raise ToolError(
            "SKETCH_NOT_FOUND",
            f"Sketch {name!r} is not in the model.",
            hint="analyze_model(analysis_type='features') lists the sketches.",
        )
    segments = selection.sketch_segments(sketch)
    out = []
    for index in indices:
        if not isinstance(index, int) or not 0 <= index < len(segments):
            raise ToolError(
                "INVALID_PARAMETER",
                f"Segment {index!r} is out of range for sketch {name!r} ({len(segments)} segments).",
                hint="Segment indices follow the order of GetSketchSegments.",
            )
        out.append(segments[index])
    return out


def _mirror(obj, mirror: str) -> bool:
    return _put(obj, "MirrorProfile", True) and _put(obj, "MirrorProfileAxis", _MIRROR_AXES[mirror])


def _make_group(manager, doc, group: dict, spec: dict, warnings: list[str]):
    obj = pm(manager, "CreateStructuralMemberGroup", default=None)
    if obj is None:
        raise ToolError("WELDMENT_FAILED", "CreateStructuralMemberGroup returned nothing.")
    obj.Segments = compat.dispatch_array(_segments_of(doc, group))
    corner = spec["corner"]
    if corner is not None:
        if corner == "none":
            _put(obj, "ApplyCornerTreatment", False)
        elif not (
            _put(obj, "ApplyCornerTreatment", True)
            and _put(obj, "CornerTreatmentType", _CORNER_VALUES[corner])
        ):
            warnings.append(f"corner_treatment {corner!r} did not stick on group {group.get('sketch')}")
    if spec["gap"] is not None:
        for name in ("GapWithinGroup", "GapForOtherGroups"):
            if not _put(obj, name, spec["gap"]):
                warnings.append(f"{name} did not stick")
    if spec["rotation"] is not None and not _put(obj, "Angle", math.radians(float(spec["rotation"]))):
        warnings.append("rotation did not stick")
    if spec["mirror"] is not None and not _mirror(obj, spec["mirror"]):
        warnings.append(f"mirror {spec['mirror']!r} did not stick")
    if spec["merge_miter"] is not None and not _put(obj, "MiterMergeCondition", bool(spec["merge_miter"])):
        warnings.append("merge_miter did not stick")
    return obj


def create_structural_member(
    session,
    groups: list[dict],
    *,
    standard: str | None = None,
    profile_type: str | None = None,
    size: str | None = None,
    profile_file: str | None = None,
    transfer_material: bool | None = None,
    rotation: float | None = None,
    mirror: str | None = None,
    unit: str | None = None,
    converter=None,
) -> dict:
    """One Structural Member feature from one or more groups of sketch segments.

    The profile is ``profile_file`` (a ``.sldlfp`` path) or ``standard`` /
    ``profile_type`` / ``size`` resolved through :func:`profiles`. Each group is
    ``{"sketch": name, "segments": [i, ...], "corner_treatment": word|None,
    "gap": length|None, "rotation": deg|None, "mirror": "horizontal"|"vertical"|None,
    "merge_miter": bool|None}``; group-level values override the call-level
    ``rotation``/``mirror``.

    Returns ``{feature, profile, groups, bodies}`` (``bodies`` = solid body count after).
    """
    if not groups:
        raise ToolError("MISSING_PARAMETER", "A structural member needs at least one group.")
    doc = _doc(session)
    path, configuration = resolve_profile(session, standard, profile_type, size, profile_file)
    specs = [_group_spec(g, rotation, mirror, converter, unit) for g in groups]
    ensure_weldment(session)
    manager = _manager(doc)
    warnings: list[str] = []
    objects = [_make_group(manager, doc, g, s, warnings) for g, s in zip(groups, specs)]
    selection.clear(doc)
    before = _solid_count(doc)
    # InsertStructuralWeldment5 (2023) -> 4 (2017+); ConnectedSegmentsOption 1 = simple cut. 0 is
    # rejected: the call returns null.
    array = compat.dispatch_array(objects)
    report = compat.invoke_first(
        manager,
        [
            ("InsertStructuralWeldment5", (path, _SIMPLE_CUT, False, array, configuration)),
            ("InsertStructuralWeldment4", (path, _SIMPLE_CUT, False, array)),
        ],
    )
    if not report.ok:
        raise _fail(
            "Could not create the structural member.",
            report,
            hint="Check that the segments are lines/arcs of one sketch and the size exists in the "
            "profile (browse_weldment_profiles).",
            code="STRUCTURAL_MEMBER_FAILED",
        )
    feature = report.value
    if transfer_material is not None:
        _set_transfer_material(doc, feature, bool(transfer_material), warnings)
    out = {
        "feature": compat.feature_name(feature),
        "profile": path,
        "configuration": configuration,
        "groups": len(groups),
        "bodies": _solid_count(doc),
        "bodies_added": _solid_count(doc) - before,
        "api": report.signature,
    }
    if warnings:
        out["warnings"] = warnings
    return out


def _set_transfer_material(doc, feature, value: bool, warnings: list[str]) -> None:
    data = pm(feature, "GetDefinition", default=None)
    if data is None:
        warnings.append("transfer_material could not be applied (no feature definition)")
        return
    try:
        data.AccessSelections(doc, compat.nothing())
    except Exception as exc:
        logger.debug("AccessSelections failed: %s", exc)
    _put(data, "TransferMaterial", value)
    modified = compat.invoke_first(feature, [("ModifyDefinition", (data, doc, compat.nothing()))])
    if not modified.ok or modified.value is False:
        pm(data, "ReleaseSelectionAccess", default=None)
        warnings.append("transfer_material could not be applied")


#: swSolidworksWeldmentEndCondOptions_e of the trim kinds.
_TRIM_VALUES = {"end_miter": 1, "end_butt1": 2, "end_butt2": 3, "end_trim": 4}
#: swWeldmentTrimExtendOptionType_e bits: extension of the trimmed body, and the weld gap.
_TRIM_ALLOW_EXTENSION = 1
_TRIM_WELD_GAP = 8


def _entities(candidates: list, indices, noun: str) -> list:
    try:
        return selection.entities_at(candidates, list(indices), noun)
    except ValueError as exc:
        raise ToolError(
            "INVALID_PARAMETER",
            str(exc),
            hint="Indices come from analyze_model (faces) or a bodies selector; resolve them after the "
            "last feature, because trimming and capping renumber the bodies.",
        ) from exc


def _check_new_feature(doc, feature, what: str, report=None) -> None:
    """Raise when ``feature`` is in error (the weldment commands return an error feature for
    an unusable selection, with code 51), after deleting it."""
    code, warning = compat.feature_error(feature)
    if code and not warning:
        name = compat.feature_name(feature)
        _discard(doc, feature)
        raise ToolError(
            "WELDMENT_FAILED",
            f"{what} was created with error {code} ({name}) and was removed.",
            hint="Check the selection: end_trim and the miter/butt kinds need bodies to trim and a "
            "boundary (bodies or planar faces) that actually meets them.",
            details={"error_code": code},
        )


def trim_extend(
    session,
    trim_type: str,
    bodies: list[int],
    *,
    boundary_bodies: list[int] | None = None,
    boundary_faces: list[int] | None = None,
    allow_extension: bool = True,
    gap: float | None = None,
    unit: str | None = None,
    converter=None,
) -> dict:
    """Weldment Trim/Extend. ``bodies`` are body indices (``bodies`` selector order) to
    trim; the boundary is bodies or planar faces.

    Verified on 2023: every kind needs a boundary. Without one the command returns a feature
    in error (code 51); it is deleted and ``WELDMENT_FAILED`` raised. ``allow_extension`` sets
    option bit 1 (the trimmed body also extends to the boundary); ``gap`` sets bit 8 and the gap value.

    Returns ``{feature, trim_type}``.
    """
    if trim_type not in _TRIM_VALUES:
        raise ToolError(
            "INVALID_PARAMETER", f"Unknown trim_type {trim_type!r}.", hint=f"One of: {', '.join(TRIM_TYPES)}."
        )
    if not bodies:
        raise ToolError("MISSING_PARAMETER", "Trim/Extend needs at least one body to trim.")
    if not boundary_bodies and not boundary_faces:
        raise ToolError(
            "MISSING_PARAMETER",
            f"{trim_type} needs a boundary.",
            hint="Pass boundary_bodies (bodies selector) or boundary_faces (planar faces).",
        )
    doc = _doc(session)
    ensure_weldment(session)
    everything = selection.all_bodies(doc)
    trimmed = _entities(everything, bodies, "body")
    boundary = _entities(everything, boundary_bodies or [], "body") + _entities(
        selection.flatten_faces_all(doc), boundary_faces or [], "face"
    )
    options = _TRIM_ALLOW_EXTENSION if allow_extension else 0
    gap_value = 0.0
    if gap:
        options |= _TRIM_WELD_GAP
        gap_value = _length(converter, gap, unit)
    selection.clear(doc)
    report = compat.invoke_first(
        _manager(doc),
        [
            (
                "InsertWeldmentTrimFeature2",
                (
                    _TRIM_VALUES[trim_type],
                    options,
                    gap_value,
                    compat.dispatch_array(trimmed),
                    compat.dispatch_array(boundary),
                ),
            ),
        ],
    )
    if not report.ok:
        raise _fail(
            "Could not create the Trim/Extend feature.",
            report,
            hint="Check that the bodies to trim and the boundary meet, and that the indices are current.",
        )
    _check_new_feature(doc, report.value, "Trim/Extend")
    return {"feature": compat.feature_name(report.value), "trim_type": trim_type, "api": report.signature}


#: swEndCapThicknessDirection_e
_END_CAP_DIRECTIONS = {"outward": 1, "inward": 2}


def _select_faces(doc, faces: list[int], noun: str = "face") -> list:
    entities = _entities(selection.flatten_faces(doc), faces, noun)
    selection.clear(doc)
    for position, entity in enumerate(entities):
        if not selection.select_entity(entity, append=position > 0, mark=0, doc=doc):
            raise ToolError(
                "SELECTION_FAILED",
                f"Could not select face index {faces[position]}.",
                hint="Face indices come from analyze_model(analysis_type='faces') after the last feature.",
            )
    return entities


def end_cap(
    session,
    faces: list[int],
    *,
    thickness: float,
    direction: str = "outward",
    offset: float | None = None,
    inset_ratio: float | None = None,
    corner: str | None = None,
    corner_size: float | None = None,
    unit: str | None = None,
    converter=None,
) -> dict:
    """End caps on the end faces of structural members.

    ``offset`` is the inset from the profile's outer edges (or ``inset_ratio`` of the
    wall thickness). ``corner`` is ``chamfer`` / ``fillet`` / None, with ``corner_size``.

    Verified on 2023: ``InsertEndCapFeature3`` takes the faces from the selection (mark 0) and
    adds one cap body per face. ``corner`` sets ``BIsCornerTreatment`` (``BIsChamfer`` for
    ``chamfer``) and ``corner_size`` is ``ChamferValue``.

    Returns ``{feature, faces}``.
    """
    if not faces:
        raise ToolError("MISSING_PARAMETER", "end_cap needs at least one face.")
    if direction not in _END_CAP_DIRECTIONS:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown direction {direction!r}.",
            hint=f"One of: {', '.join(END_CAP_DIRECTIONS)}.",
        )
    if corner not in (None, "chamfer", "fillet"):
        raise ToolError("INVALID_PARAMETER", f"Unknown corner {corner!r}.", hint="One of: chamfer, fillet.")
    if thickness is None or float(thickness) <= 0:
        raise ToolError("INVALID_PARAMETER", "thickness must be positive.")
    doc = _doc(session)
    ensure_weldment(session)
    depth = _length(converter, thickness, unit)
    given = inset_ratio is None
    inset = _length(converter, offset, unit) if offset is not None else 0.0
    ratio = float(inset_ratio) if inset_ratio is not None else 0.5
    size = _length(converter, corner_size, unit) if corner_size is not None else 0.0
    _select_faces(doc, list(faces))
    before = _solid_count(doc)
    # Depth, BIsGivenOffset, BIsChamfer, OffsetValue, WallThicknessRatio, ChamferValue,
    # BIsCornerTreatment, DepthOffset, BIsReverse, IsEndCapInward
    report = compat.invoke_first(
        _manager(doc),
        [
            (
                "InsertEndCapFeature3",
                (
                    depth,
                    given,
                    corner == "chamfer",
                    inset,
                    ratio,
                    size,
                    corner is not None,
                    0.0,
                    False,
                    _END_CAP_DIRECTIONS[direction],
                ),
            ),
        ],
    )
    selection.clear(doc)
    if not report.ok:
        raise _fail(
            "Could not create the end cap.",
            report,
            hint="End caps need planar end faces of structural-member bodies (the faces selector).",
        )
    _check_new_feature(doc, report.value, "End cap")
    return {
        "feature": compat.feature_name(report.value),
        "faces": list(faces),
        "bodies_added": _solid_count(doc) - before,
        "api": report.signature,
    }


#: swGussetThicknessType_e (``left`` = the inner side, ``right`` = the outer side) and
#: swGussetProfileLocationType_e.
_GUSSET_SIDES = {"left": 0, "both": 1, "right": 2}
_GUSSET_LOCATIONS = {"start": 0, "mid_point": 1, "end": 2}
_NOT_CREATED_HINT = (
    "On SolidWorks 2023 SP5 (Professional) this API returned no feature for any selection tried; the "
    "feature is only documented, not verified. Build the plate with a sketch and an extrude instead."
)


def gusset(
    session,
    faces: list[int],
    *,
    profile: str = "triangular",
    d1: float,
    d2: float,
    d3: float | None = None,
    angle: float | None = None,
    thickness: float,
    side: str = "both",
    location: str = "mid_point",
    offset: float | None = None,
    chamfer: float | None = None,
    unit: str | None = None,
    converter=None,
) -> dict:
    """A gusset between two planar faces (``faces`` = exactly two face indices).

    ``d1``/``d2`` are the leg lengths; ``polygonal`` adds ``d3`` or ``angle``.

    Not verified live: on 2023 SP5 ``InsertGussetFeature3`` (and ``InsertGussetFeature2`` /
    ``InsertGussetFeature``) returned no feature for faces of two members, for faces of one
    L-shaped body, with the faces selected by object or by coordinates, with every selection mark
    tried, and with a sweep of the profile flags. The call is built as the API documents it
    (``Depth`` = thickness, ``DirType`` the thickness side, ``LocType`` the location,
    ``BIsProfile`` true for a triangle) and ``WELDMENT_FAILED`` is raised when no feature comes back.

    Returns ``{feature, faces}``.
    """
    if len(faces or []) != 2:
        raise ToolError(
            "INVALID_PARAMETER",
            f"A gusset needs exactly two faces, got {len(faces or [])}.",
            hint="Select the two planar faces the gusset joins (a faces selector with count: 2).",
        )
    if profile not in GUSSET_PROFILES:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown profile {profile!r}.",
            hint=f"One of: {', '.join(GUSSET_PROFILES)}.",
        )
    if side not in _GUSSET_SIDES or location not in _GUSSET_LOCATIONS:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown side {side!r} or location {location!r}.",
            hint=f"side: {', '.join(GUSSET_SIDES)}; location: {', '.join(GUSSET_LOCATIONS)}.",
        )
    if profile == "polygonal" and d3 is None and angle is None:
        raise ToolError("MISSING_PARAMETER", "A polygonal gusset needs d3 or angle.")
    if thickness is None or float(thickness) <= 0 or float(d1) <= 0 or float(d2) <= 0:
        raise ToolError("INVALID_PARAMETER", "thickness, d1 and d2 must be positive.")
    doc = _doc(session)
    ensure_weldment(session)
    lengths = [_length(converter, v, unit) for v in (thickness, d1, d2)]
    far = _length(converter, d3, unit) if d3 is not None else 0.0
    chamfer_size = _length(converter, chamfer, unit) if chamfer else 0.0
    lead = (
        lengths[0],
        _GUSSET_SIDES[side],
        _GUSSET_LOCATIONS[location],
        profile == "triangular",
        lengths[1],
        lengths[2],
        far,
        math.radians(float(angle)) if angle is not None else 0.0,
        0.0,
        offset is not None,
        _length(converter, offset, unit) if offset is not None else 0.0,
        0,
        False,
        False,
        d3 is not None or angle is None,
    )
    tail = (chamfer_size, chamfer_size, math.radians(45.0), True, bool(chamfer_size))
    entities = _select_faces(doc, list(faces))
    before = _solid_count(doc)
    report = compat.invoke_first(
        _manager(doc),
        [
            ("InsertGussetFeature3", (*lead, *tail)),
            ("InsertGussetFeature2", (*lead, compat.dispatch_array(entities))),
            ("InsertGussetFeature", lead),
        ],
    )
    selection.clear(doc)
    if not report.ok:
        raise _fail("Could not create the gusset.", report, hint=_NOT_CREATED_HINT)
    _check_new_feature(doc, report.value, "Gusset")
    return {
        "feature": compat.feature_name(report.value),
        "faces": list(faces),
        "bodies_added": _solid_count(doc) - before,
        "api": report.signature,
    }


#: swCosmeticWeldBeadMode_e
_BEAD_GEOMETRY, _BEAD_PATH = 0, 1
#: ICosmeticWeldBeadFeatureData.Side: one side (default, read live) or both
_BEAD_BOTH_SIDES = 2


def _bead_features(value) -> list:
    """The features ``InsertCosmeticWeldBead2`` returns (an array), or the one feature of the older call."""
    items = compat.as_list(value) if not hasattr(value, "GetTypeName2") else [value]
    return [item for item in items if item is not None]


def _apply_bead_options(doc, feature, size: float, sides: str, intermittent, warnings: list[str]) -> None:
    """Both sides and intermittent beads through ``ICosmeticWeldBeadFeatureData``.

    Best effort: on SolidWorks 2023 SP5 ``ModifyDefinition`` returns False for a cosmetic bead
    and the data reads back unchanged, so the options are reported as a warning, not an error.
    """
    data = pm(feature, "GetDefinition", default=None)
    if data is None:
        warnings.append("sides / intermittent could not be applied (no feature definition)")
        return
    try:
        data.AccessSelections(doc, compat.nothing())
    except Exception as exc:
        logger.debug("AccessSelections failed: %s", exc)
    wanted = {"BeadSize": size}
    if sides == "both":
        wanted["Side"] = _BEAD_BOTH_SIDES
    if intermittent:
        wanted.update(
            IntermittentWeld=True,
            IntermittentWeldLength=intermittent["length"],
            GapOrPitch=True,
            Pitch=intermittent["pitch"],
        )
    try:
        for name, value in wanted.items():
            _put(data, name, value)
        modified = compat.invoke_first(feature, [("ModifyDefinition", (data, doc, compat.nothing()))])
        if not modified.ok or modified.value is False:
            warnings.append(
                "sides / intermittent were not applied (SolidWorks refused ModifyDefinition on the bead)"
            )
    except Exception as exc:
        warnings.append(f"sides / intermittent could not be applied: {exc}")
    finally:
        pm(data, "ReleaseSelectionAccess", default=None)


def _bead_spec(faces, second_faces, edges, size, sides, intermittent, converter, unit):
    if sides not in WELD_SIDES:
        raise ToolError(
            "INVALID_PARAMETER", f"Unknown sides {sides!r}.", hint=f"One of: {', '.join(WELD_SIDES)}."
        )
    if bool(edges) == bool(faces or second_faces) or bool(faces) != bool(second_faces):
        raise ToolError(
            "INVALID_PARAMETER",
            "A weld bead takes faces together with second_faces, or edges alone.",
            hint="faces + second_faces: the two face sets the bead joins; edges: a bead along edges.",
        )
    if size is None or float(size) <= 0:
        raise ToolError("INVALID_PARAMETER", "size must be positive.")
    if intermittent is not None and not (intermittent.get("length") and intermittent.get("pitch")):
        raise ToolError("INVALID_PARAMETER", "intermittent needs a length and a pitch.")
    out = None
    if intermittent:
        out = {
            "length": _length(converter, intermittent["length"], unit),
            "pitch": _length(converter, intermittent["pitch"], unit),
        }
    return _length(converter, size, unit), out


def weld_bead(
    session,
    *,
    faces: list[int] | None = None,
    second_faces: list[int] | None = None,
    edges: list[int] | None = None,
    size: float,
    sides: str = "selected",
    intermittent: dict | None = None,
    unit: str | None = None,
    converter=None,
) -> dict:
    """A weld bead between two face sets (``faces`` / ``second_faces``) or along
    ``edges``. ``intermittent`` = ``{"length": l, "pitch": p}`` or None for continuous.

    Verified live (2023 SP5) with faces of two members through ``InsertCosmeticWeldBead`` with
    the faces selected. ``InsertCosmeticWeldBead2`` (weld geometry mode between face sets, weld
    path mode along edges) is tried first but returned no feature there; a bead along edges is
    implemented only. Both sides and intermittent are applied through
    ``ICosmeticWeldBeadFeatureData`` when SolidWorks accepts ``ModifyDefinition`` (it did not on
    2023), otherwise they come back as a ``warnings`` entry. ``WELDMENT_FAILED`` is raised when no
    feature comes back.

    Returns ``{feature, size, sides, api, [warnings]}``.
    """
    size_m, gaps = _bead_spec(faces, second_faces, edges, size, sides, intermittent, converter, unit)
    doc = _doc(session)
    ensure_weldment(session)
    if edges:
        first = _entities(selection.flatten_edges(doc), edges, "edge")
        second = None
        mode = _BEAD_PATH
        entities = first
    else:
        faces_all = selection.flatten_faces(doc)
        first = _entities(faces_all, faces, "face")
        second = _entities(faces_all, second_faces, "face")
        mode = _BEAD_GEOMETRY
        entities = first + second
    selection.clear(doc)
    selection.select_entities(doc, entities, mark=0)
    pair = compat.dispatch_array(second) if second else compat.nothing()
    report = compat.invoke_first(
        _manager(doc),
        [
            ("InsertCosmeticWeldBead2", (mode, compat.dispatch_array(first), pair, size_m)),
            ("InsertCosmeticWeldBead", (size_m,)),
        ],
        accept=lambda r: bool(_bead_features(r)),
    )
    selection.clear(doc)
    if not report.ok:
        raise _fail(
            "Could not create the weld bead.", report, hint=_NOT_CREATED_HINT.replace("plate", "bead")
        )
    feature = _bead_features(report.value)[0]
    warnings: list[str] = []
    if sides == "both" or gaps:
        _apply_bead_options(doc, feature, size_m, sides, gaps, warnings)
    out = {"feature": compat.feature_name(feature), "size": size, "sides": sides, "api": report.signature}
    if warnings:
        out["warnings"] = warnings
    return out
