"""Typed mate engine for the mates ``AddMate5`` cannot express, plus mate diagnostics.

The ten standard mates keep their live-verified ``AddMate5`` route in
:func:`solidworks_mcp.ops.assemblies.add_mate`. Mechanical and advanced mates go
through ``IAssemblyDoc.CreateMateData(type)``, which returns a typed feature-data
object (``IGearMateFeatureData``, ``IHingeMateFeatureData``...). The engine fills
it and calls ``CreateMate``. Per the SolidWorks 2025 API Help, ``CreateMateData``
supports cam, gear, hinge, rack-pinion, screw, slot and universal joint from
SOLIDWORKS 2019, and profile center, linear coupler, symmetric and width from 2018.
It has **no path mate**, so ``path`` returns ``UNSUPPORTED_CAPABILITY``.

Each spec lists only properties confirmed in the 2025 API Help. Three settings
are deliberately not exposed, because the numeric values of their enums
(``swSlotMateConstraintOptions_e``, ``swRackPinionMateDistanceOptions_e``,
``swScrewMateDistanceOptions_e``) were not confirmed: the slot constraint mode,
the rack-pinion diameter type and the screw revolution type. SolidWorks defaults
apply to them.

After ``CreateMate``, the engine rebuilds and reads ``IFeature.GetErrorCode2``. A
mate in error is reported as a failure and **left in place**: there is no
rollback, and the hint says how to delete it.

Live-verified on 2023 SP5, except the motion of universal_joint, rack_pinion and
linear_coupler mates (created without error, motion not checked).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..com import compat, enums, selection
from ..com.compat import dispatch_array, nothing, pm
from ..com.connection import SolidWorksError, SolidWorksSession
from ..util import units
from ..util.result import ToolError, one_of, require
from .options import parse_options


@dataclass(frozen=True)
class MateSpec:
    """How one mate type maps onto ``CreateMateData``.

    Attributes:
        enum_attr: ``enums`` attribute holding the ``swMateType_e`` value. Read at
            call time, after the type-library sync.
        entities: Exact number of mate entities.
        options: option name -> (feature-data property, option kind).
        alignment: Whether the data object has ``MateAlignment``.
        minimum: The first release documenting this route.
        roles: What the entities are, for error messages.
        indexed: For mates whose ``EntitiesToMate`` is a parameterised property
            (hinge, cam, rack and pinion): ``(enums attribute of the index, first
            entity, end entity)`` per slot. Set with
            :func:`compat.set_indexed_property`; a plain ``setattr`` was refused on
            2023, and pre-selecting the entities instead made ``CreateMate`` return
            null (hinge) or throw (cam).
        indexed_arrays: Whether each indexed slot takes an array (the hinge's
            pairs) or a single entity (cam, rack and pinion: an array is a type
            mismatch on 2023).
        max_entities: The most entities accepted, when fewer than that are also
            valid (a width mate's tab is two faces or one cylinder).
    """

    enum_attr: str
    entities: int
    options: dict[str, tuple[str, str]] = field(default_factory=dict)
    alignment: bool = True
    minimum: str = "SOLIDWORKS 2019"
    roles: str = "two entities"
    indexed: tuple[tuple[str, int, int], ...] = ()
    indexed_arrays: bool = False
    max_entities: int | None = None


SPECS: dict[str, MateSpec] = {
    "gear": MateSpec(
        "MATE_GEAR",
        2,
        {
            "ratio_numerator": ("GearRatioNumerator", "number"),
            "ratio_denominator": ("GearRatioDenominator", "number"),
            "reverse": ("Reverse", "bool"),
        },
        alignment=False,
        roles="two cylindrical or conical faces, axes or linear edges",
    ),
    "cam": MateSpec(
        "MATE_CAMFOLLOWER",
        2,
        roles="a cam face (one face of a closed chain of tangent faces, such as an extruded "
        "slot or profile; a lone cylinder is refused) and a follower face or vertex",
        indexed=(("CAM_ENTITY_PATH", 0, 1), ("CAM_ENTITY_FOLLOWER", 1, 2)),
    ),
    "slot": MateSpec(
        "MATE_SLOT",
        2,
        {"flip": ("FlipDirection", "bool")},
        roles="a slot face and a cylindrical face, axis or second slot face",
    ),
    "hinge": MateSpec(
        "MATE_HINGE",
        4,
        {
            "angle": ("Angle", "angle"),
            "max_angle": ("MaxVal", "angle"),
            "min_angle": ("MinVal", "angle"),
        },
        roles="a concentric pair (2 cylindrical faces), a coincident pair (2 planar faces), "
        "then optionally an angle pair (2 planar faces) for options.angle/min_angle/max_angle",
        indexed=(
            ("HINGE_ENTITY_CONCENTRIC", 0, 2),
            ("HINGE_ENTITY_COINCIDENT", 2, 4),
            ("HINGE_ENTITY_ANGLE", 4, 6),
        ),
        indexed_arrays=True,
        max_entities=6,
    ),
    "rack_pinion": MateSpec(
        "MATE_RACKPINION",
        2,
        {"pitch_diameter": ("DiameterVal", "length"), "reverse": ("Reverse", "bool")},
        alignment=False,
        roles="a linear rack edge and a cylindrical pinion face",
        indexed=(("RACK_ENTITY_RACK", 0, 1), ("RACK_ENTITY_PINION", 1, 2)),
    ),
    "screw": MateSpec(
        "MATE_SCREW",
        2,
        {"revolution_value": ("RevolutionVal", "number"), "reverse": ("Reverse", "bool")},
        roles="two cylindrical faces or axes",
    ),
    "universal_joint": MateSpec(
        "MATE_UNIVERSALJOINT", 2, alignment=False, roles="the cylindrical faces of two shafts"
    ),
    "profile_center": MateSpec(
        "MATE_PROFILECENTER",
        2,
        {
            "offset": ("OffsetDistance", "length"),
            "flip_dimension": ("FlipDimension", "bool"),
            "lock_rotation": ("LockRotation", "bool"),
        },
        minimum="SOLIDWORKS 2018",
        roles="two profile faces or edges (rectangular or circular)",
    ),
    "linear_coupler": MateSpec(
        "MATE_LINEARCOUPLER",
        2,
        {
            "ratio_numerator": ("CouplerRatioNumerator", "number"),
            "ratio_denominator": ("CouplerRatioDenominator", "number"),
            "reverse": ("Reverse", "bool"),
        },
        alignment=False,
        minimum="SOLIDWORKS 2018",
        roles="one linear face or edge on each of two components",
    ),
    # Verified on 2023: AddMate5 cannot make these two with the two entities the
    # standard route selects (a symmetric mate needs its plane, a width mate four
    # faces), so they go through CreateMateData like the mechanical mates.
    "symmetric": MateSpec(
        "MATE_SYMMETRIC",
        2,
        {"plane": ("SymmetryPlane", "text")},
        minimum="SOLIDWORKS 2018",
        roles="two similar entities (planar faces, edges, or cylinders of equal radius) "
        "mirrored about options.plane",
    ),
    "width": MateSpec(
        "MATE_WIDTH",
        3,
        {
            "distance_from_end": ("DistanceFromEnd", "length"),
            "percent_from_end": ("PercentDistanceFromEnd", "number"),
            "free": ("ConstraintType", "bool"),
            "flip_dimension": ("FlipDimension", "bool"),
        },
        alignment=False,
        minimum="SOLIDWORKS 2018",
        roles="the two width faces, then the tab: two faces, or one cylindrical face",
        max_entities=4,
    ),
}

#: Mate types handled by the engine, plus ``path``, which is always unsupported.
ENGINE_TYPES = frozenset(SPECS) | {"path"}

_TYPE_NAMES = {
    "MATE_COINCIDENT": "coincident",
    "MATE_CONCENTRIC": "concentric",
    "MATE_PERPENDICULAR": "perpendicular",
    "MATE_PARALLEL": "parallel",
    "MATE_TANGENT": "tangent",
    "MATE_DISTANCE": "distance",
    "MATE_ANGLE": "angle",
    "MATE_SYMMETRIC": "symmetric",
    "MATE_CAMFOLLOWER": "cam",
    "MATE_GEAR": "gear",
    "MATE_WIDTH": "width",
    "MATE_LOCKTOSKETCH": "lock_to_sketch",
    "MATE_RACKPINION": "rack_pinion",
    "MATE_PATH": "path",
    "MATE_LOCK": "lock",
    "MATE_SCREW": "screw",
    "MATE_LINEARCOUPLER": "linear_coupler",
    "MATE_UNIVERSALJOINT": "universal_joint",
    "MATE_COORDINATE": "coordinate",
    "MATE_SLOT": "slot",
    "MATE_HINGE": "hinge",
    "MATE_SLIDER": "slider",
    "MATE_PROFILECENTER": "profile_center",
    "MATE_MAGNETIC": "magnetic",
}


def type_name(code) -> str:
    """The snake_case name for a ``swMateType_e`` value (post-sync values)."""
    try:
        value = int(code)
    except (TypeError, ValueError):
        return f"code_{code}"
    for attribute, name in _TYPE_NAMES.items():
        if getattr(enums, attribute, None) == value:
            return name
    return f"code_{value}"


def _align_name(code) -> str | None:
    for name, value in enums.ALIGN_BY_NAME.items():
        if code is not None and value == code:
            return name
    return None


# Live on 2023 SP5 these were created without error, but their motion was not checked.
# Motion checked live on 2023 by driving one component with a dimension: a 5 mm rack
# move turned a 10 mm pinion 57.30 degrees; a 1:2 coupler moved the second block twice
# as far as the first; a universal joint on collinear shafts turned both by 30 degrees.
_MATE_VERIFICATION = dict.fromkeys(
    ("universal_joint", "rack_pinion", "linear_coupler"), "live-verified on 2023, motion included"
)


def check_mate_error(kind: str, feature) -> tuple[str | None, int | None]:
    """(name, error code) of a just-built mate; raises ``MATE_ERROR`` for an error.

    Warnings pass through as the code. Both creation routes call this after the
    rebuild: neither AddMate5 nor CreateMate refuses a mate the solver cannot
    satisfy (on 2023 a contradictory coincident mate came back with no error
    status and ``GetErrorCode2`` 51, a code swFeatureError_e does not list).
    """
    name = compat.feature_name(feature) if feature is not None else None
    code, warning = compat.feature_error(feature) if feature is not None else (None, None)
    if code and not warning:
        raise SolidWorksError(
            "MATE_ERROR",
            f"The {kind} mate '{name}' was created but is in error: "
            f"{enums.FEATURE_ERROR_NAMES.get(code, code)}.",
            {
                "mate": name,
                "error_code": code,
                "hint": f"It is left in the tree. Delete it with edit_feature(action='delete', "
                f"feature='{name}'), then check the entities and alignment. "
                "analyze_assembly(analysis_type='mate_diagnostics') shows every mate's status.",
            },
        )
    return name, code


# ---------------------------------------------------------------------------
# Ratio read-back
# ---------------------------------------------------------------------------

#: Mate ratio pairs (numerator property, denominator property). On 2023 SP5 the
#: gear pair's put and get disagree: writing numerator a and denominator b,
#: through CreateMate or ModifyDefinition, reads back as b:a, and the mate's
#: display dimensions D1/D2 follow the read-back. Even a modify that leaves the
#: ratio alone flips it. :func:`settle_ratio` checks the read-back after every
#: write and corrects a reversed pair.
RATIO_PAIRS: dict[str, tuple[str, str]] = {
    "gear": ("GearRatioNumerator", "GearRatioDenominator"),
    "linear_coupler": ("CouplerRatioNumerator", "CouplerRatioDenominator"),
}


def read_ratio(definition, kind: str) -> tuple[float, float] | None:
    """The (numerator, denominator) a mate's definition reports, or ``None``."""
    props = RATIO_PAIRS.get(kind)
    if props is None or definition is None:
        return None
    try:
        return float(pm(definition, props[0])), float(pm(definition, props[1]))
    except Exception:
        return None


def _same(a: tuple[float, float], b: tuple[float, float]) -> bool:
    return all(abs(x - y) <= 1e-9 * max(1.0, abs(y)) for x, y in zip(a, b, strict=True))


def settle_ratio(doc, feature, kind: str, wanted: tuple[float, float] | None) -> bool:
    """Make ``feature``'s ratio read back as ``wanted``.

    Returns True when a correction was written. A read-back that is neither the
    wanted pair nor its reverse is left alone (nothing here can explain it).
    """
    if wanted is None or kind not in RATIO_PAIRS:
        return False
    got = read_ratio(pm(feature, "GetDefinition", default=None), kind)
    if got is None or _same(got, wanted) or not _same(got, wanted[::-1]):
        return False
    numerator, denominator = RATIO_PAIRS[kind]
    definition = pm(feature, "GetDefinition", default=None)
    try:
        setattr(definition, numerator, wanted[1])
        setattr(definition, denominator, wanted[0])
        written = bool(feature.ModifyDefinition(definition, doc, nothing()))
    except Exception as exc:
        raise SolidWorksError(
            "MATE_FAILED", f"Could not correct the {kind} mate's reversed ratio: {compat._short(exc)}"
        ) from None
    compat.invoke_any(doc, [("EditRebuild3", ())])
    got = read_ratio(pm(feature, "GetDefinition", default=None), kind)
    if not written or got is None or not _same(got, wanted):
        raise SolidWorksError(
            "MATE_FAILED",
            f"The {kind} mate's ratio reads back as {got} instead of {wanted}, and rewriting it "
            "did not fix it.",
            {"wanted": list(wanted), "read_back": list(got) if got else None},
        )
    return True


# ---------------------------------------------------------------------------
# Creation
# ---------------------------------------------------------------------------


def _reject_generic_args(kind: str, spec: MateSpec, flip: bool, value) -> None:
    for given, label in ((flip, "flip"), (value is not None, "value")):
        if given:
            raise ToolError(
                "INVALID_PARAMETER",
                f"{label} does not apply to a {kind} mate; use options.",
                hint=f"Options for {kind}: {', '.join(sorted(spec.options)) or 'none'}.",
            )


def _resolve_entities(assembly, entity_specs: list[dict]) -> tuple[list, list, list[dict]]:
    """(entity objects, their components, described specs)."""
    from .assemblies import _component_entity, _component_names, _find_component

    objects, components, described = [], [], []
    for position, item in enumerate(entity_specs):
        label = f"entities[{position}]"
        if not isinstance(item, dict):
            raise ToolError("INVALID_PARAMETER", f'{label} must be like {{"component": "A-1", "index": 3}}.')
        name = require(item.get("component"), f"{label}.component")
        entity_kind = one_of(item.get("kind", "face"), f"{label}.kind", {"face", "edge"})
        index = item.get("index")
        if index is None:
            raise ToolError("MISSING_PARAMETER", f"{label}.index is required.")
        entity, error = _component_entity(assembly, name, entity_kind, int(index))
        if entity is None:
            raise ToolError(
                "ENTITY_NOT_FOUND", f"{label}: {error}", details={"components": _component_names(assembly)}
            )
        objects.append(entity)
        components.append(_find_component(assembly, name))
        described.append({"component": name, "kind": entity_kind, "index": int(index)})
    return objects, components, described


def _data_values(kind: str, spec: MateSpec, objects, components, alignment: str, opts: dict) -> dict:
    """The feature-data properties to set, in a stable order."""
    values: dict = {}
    if kind == "linear_coupler":
        # ReferenceComponent1/2 are left to SolidWorks, as in the API Help's example:
        # they are what each entity's motion is measured against, and setting them to
        # the entities' own components (as before) coupled nothing on 2023 (warning 51).
        values.update(MateEntity1=objects[0], MateEntity2=objects[1])
    elif kind == "width":
        values["WidthSelection"] = dispatch_array(objects[:2])
        values["TabSelection"] = dispatch_array(objects[2:])
    elif not spec.indexed:
        values["EntitiesToMate"] = dispatch_array(objects)
    if spec.alignment:
        align = one_of(alignment, "alignment", set(enums.ALIGN_BY_NAME))
        values["MateAlignment"] = enums.ALIGN_BY_NAME[align]
    if kind == "hinge" and len(objects) == 6:
        values["AngleSelection"] = True  # the Angle/MaxVal/MinVal limits need it and the angle pair
    if kind == "width":
        return values | _width_values(opts)
    for key, (prop, _kind) in spec.options.items():
        if key in opts:
            values[prop] = opts[key]
    return values


def _set_data(data, kind: str, values: dict) -> None:
    for prop, item in values.items():
        try:
            setattr(data, prop, item)
        except Exception as exc:
            raise SolidWorksError(
                "MATE_FAILED", f"Could not set {prop} on the {kind} mate data: {compat._short(exc)}"
            ) from None


def _width_values(opts: dict) -> dict:
    """``ConstraintType`` (``swMateWidthOptions_e``) follows from the options given."""
    chosen = [key for key in ("distance_from_end", "percent_from_end", "free") if opts.get(key)]
    if len(chosen) > 1:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Width options {', '.join(chosen)} conflict: give at most one of them.",
            hint="Leave all three out for a centred tab.",
        )
    values: dict = {"ConstraintType": enums.MATE_WIDTH_CENTERED}
    if "distance_from_end" in chosen:
        values.update(ConstraintType=enums.MATE_WIDTH_DIMENSION, DistanceFromEnd=opts["distance_from_end"])
    elif "percent_from_end" in chosen:
        values.update(
            ConstraintType=enums.MATE_WIDTH_PERCENT, PercentDistanceFromEnd=opts["percent_from_end"]
        )
    elif "free" in chosen:
        values["ConstraintType"] = enums.MATE_WIDTH_FREE
    if "flip_dimension" in opts:
        values["FlipDimension"] = opts["flip_dimension"]
    return values


def _check_hinge(given: int, opts: dict) -> None:
    """A hinge's angle options need the angle pair.

    Live on 2023: angle limits set without the angle pair (EntitiesToMate slot
    swHingeMateEntityType_Angle) were dropped -- min 0 / max 90 read back 0 / 0.
    """
    angle_options = sorted(key for key in ("angle", "min_angle", "max_angle") if key in opts)
    if angle_options and given != 6:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Hinge option(s) {', '.join(angle_options)} need the angle pair: pass 6 entities, the "
            "last two being the planar faces whose angle is measured.",
            hint="Without the angle pair SolidWorks ignores the angle and its limits.",
        )


_HINGE_ANGLES = (("angle", "Angle"), ("min_angle", "MinVal"), ("max_angle", "MaxVal"))


def _verify_hinge_angle(assembly, feature, opts: dict) -> None:
    """Read a hinge's angle and limits back; delete the mate if they did not take.

    Live on 2023 CreateMate kept the default angle (30 degrees) whatever ``Angle``
    was, and stored the limits as offsets from the requested angle (min 0 / max 90
    at angle 45 read back as 45 / -45). Setting the entities before or after the
    values, pre-selecting them with the documented marks, ``ModifyDefinition`` and
    setting the angle dimension all left it so. A mate whose angle is not the one
    asked for is removed rather than reported as made.
    """
    wanted = {prop: opts[key] for key, prop in _HINGE_ANGLES if key in opts}
    if not wanted:
        return
    definition = pm(feature, "GetDefinition", default=None)
    got = {prop: pm(definition, prop, default=None) for prop in wanted}
    if all(
        isinstance(got[prop], (int, float)) and abs(got[prop] - value) < 1e-6
        for prop, value in wanted.items()
    ):
        return
    selection.clear(assembly)
    if selection.select_feature(feature):
        compat.invoke_any(assembly, [("EditDelete", ())])
    compat.invoke_any(assembly, [("EditRebuild3", ())])
    raise ToolError(
        "UNSUPPORTED_CAPABILITY",
        "SolidWorks did not keep the hinge's angle or angle limits, so the mate was removed.",
        details={
            "requested_degrees": {
                key: round(math.degrees(opts[key]), 6) for key, _ in _HINGE_ANGLES if key in opts
            },
            "read_back_degrees": {
                key: round(math.degrees(got[prop]), 6) if isinstance(got[prop], (int, float)) else None
                for key, prop in _HINGE_ANGLES
                if prop in got
            },
        },
        hint="Create the hinge without angle options (4 entities) and set its angle limits in the "
        "SolidWorks UI, or use an angle mate with limits.",
    )


def _check_entities(assembly, kind: str, spec: MateSpec, given: int, opts: dict) -> dict:
    """Validate the entity count; resolve a symmetric mate's plane name to the plane."""
    counts = tuple(range(spec.entities, (spec.max_entities or spec.entities) + 1))
    if kind == "hinge":
        counts = (4, 6)  # pairs only
    if given not in counts:
        expected = " or ".join(str(n) for n in counts)
        raise ToolError(
            "INVALID_PARAMETER",
            f"A {kind} mate takes {expected} entities ({spec.roles}); got {given}.",
            hint="Pass entity_a and entity_b, plus any further entities in entities.",
        )
    if kind == "hinge":
        _check_hinge(given, opts)
    if kind == "symmetric" and not opts.get("plane"):
        raise ToolError(
            "MISSING_PARAMETER",
            "A symmetric mate needs options.plane: the assembly plane to mirror about.",
            hint='e.g. options={"plane": "Right Plane"}. A component face is not accepted as '
            "the plane (CreateMate returned null for one on 2023).",
        )
    if kind == "symmetric":
        plane = pm(assembly, "FeatureByName", opts["plane"], default=None)
        if plane is None:
            raise ToolError(
                "ENTITY_NOT_FOUND",
                f"No plane named '{opts['plane']}' in this assembly.",
                hint="Use an assembly plane: 'Front Plane', 'Top Plane', 'Right Plane' or a "
                "reference plane's name.",
            )
        opts = {**opts, "plane": plane}
    return opts


def create_mate(
    session: SolidWorksSession,
    assembly,
    kind: str,
    entity_specs: list[dict],
    *,
    alignment: str,
    flip: bool,
    value: float | None,
    options: dict | None,
    unit: str | None,
    converter: units.UnitConverter,
) -> dict | None:
    """Create a mechanical or advanced mate. Returns ``None`` only for a gear mate
    on a build without ``CreateMateData``, so the caller can fall back to
    ``AddMate5``, which carries the gear ratio."""
    from .assemblies import _transform_values

    if kind == "path":
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "Path mates cannot be created through the API: CreateMateData has no path type and "
            "AddMate5 does not document swMatePATH.",
            hint="Create the path mate in the SolidWorks UI; analyze_assembly(mate_diagnostics) "
            "and edit_feature work on it afterwards.",
        )
    spec = SPECS[kind]
    _reject_generic_args(kind, spec, flip, value)
    allowed = {key: option_kind for key, (_prop, option_kind) in spec.options.items()}
    opts = parse_options(options, allowed, kind, converter, unit)
    opts = _check_entities(assembly, kind, spec, len(entity_specs), opts)
    objects, components, described = _resolve_entities(assembly, entity_specs)

    data = pm(assembly, "CreateMateData", getattr(enums, spec.enum_attr), default=None)
    if data is None:
        if kind == "gear":
            return None
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            f"CreateMateData returned null for a {kind} mate. This route needs {spec.minimum} or later.",
        )
    values = _data_values(kind, spec, objects, components, alignment, opts)
    # Option values go in after EntitiesToMate, as in the API Help's examples: live on
    # 2023 a hinge's Angle, MinVal and MaxVal set before the entities were not kept.
    option_props = {prop for prop, _kind in spec.options.values()} if spec.indexed else set()
    early = {prop: item for prop, item in values.items() if prop not in option_props}
    late = {prop: item for prop, item in values.items() if prop in option_props}
    _set_data(data, kind, early)

    for attr, start, end in spec.indexed:
        group = objects[start:end]
        if not group:  # an optional slot (the hinge's angle pair) left out
            continue
        try:
            compat.set_indexed_property(
                data,
                "EntitiesToMate",
                getattr(enums, attr),
                dispatch_array(group) if spec.indexed_arrays else group[0],
            )
        except Exception as exc:
            raise SolidWorksError(
                "MATE_FAILED", f"Could not set EntitiesToMate on the {kind} mate data: {compat._short(exc)}"
            ) from None
    _set_data(data, kind, late)
    # The data object round-trips the ratio; the created mate may not (see RATIO_PAIRS).
    wanted_ratio = read_ratio(data, kind)
    # A cam whose face is not part of a tangent chain makes CreateMate throw on
    # 2023 rather than return null; pm's default turns both into the error below.
    feature = pm(assembly, "CreateMate", data, default=None)
    selection.clear(assembly)
    if feature is None:
        status = pm(data, "ErrorStatus", default=None)
        raise SolidWorksError(
            "MATE_FAILED",
            f"CreateMate created no {kind} mate. Expected {spec.roles}.",
            {"error_status": enums.ADD_MATE_ERROR_NAMES.get(status, status), "entities": described},
        )

    compat.invoke_any(assembly, [("EditRebuild3", ())])
    if kind == "hinge":
        _verify_hinge_angle(assembly, feature, opts)
    name, code = check_mate_error(kind, feature)

    result = {
        "mate": name,
        "mate_type": kind,
        "alignment": alignment if spec.alignment else None,
        "entities": described,
        "options": {key: options[key] for key in opts} if options else {},
        "status": "warning" if code else "ok",
        "warning": enums.FEATURE_ERROR_NAMES.get(code, code) if code else None,
        "transforms": {
            item["component"]: _transform_values(component)
            for item, component in zip(described, components, strict=True)
        },
        "api": "CreateMateData/CreateMate",
        "verification": _MATE_VERIFICATION.get(kind, "live-verified on 2023"),
    }
    if kind in RATIO_PAIRS:
        result["ratio_corrected"] = settle_ratio(assembly, feature, kind, wanted_ratio)
        got = read_ratio(pm(feature, "GetDefinition", default=None), kind)
        result["ratio"] = list(got) if got else None
    return result


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------


def mate_diagnostics(assembly) -> dict:
    """Per-mate status from ``GetErrorCode2`` plus the mate's type and references.

    No SolidWorks API reports redundant mates as such: a redundant, conflicting
    mate shows up as ``MateOverdefined``.
    """
    mates = []
    counts = {"ok": 0, "warning": 0, "error": 0, "suppressed": 0}
    for feature in compat.iter_features(assembly):
        if compat.feature_type(feature) != "MateGroup":
            continue
        for sub in compat.iter_sub_features(feature):
            mate = pm(sub, "GetSpecificFeature2", default=None)
            code, warning = compat.feature_error(sub)
            suppressed = bool(pm(sub, "IsSuppressed", default=False))
            if suppressed:
                status = "suppressed"
            elif code:
                status = "warning" if warning else "error"
            else:
                status = "ok"
            counts[status] += 1
            record = {
                "name": compat.feature_name(sub),
                "type": type_name(pm(mate, "Type", default=None)) if mate is not None else None,
                "status": status,
                "error": enums.FEATURE_ERROR_NAMES.get(code, code) if code else None,
                "alignment": _align_name(pm(mate, "Alignment", default=None)) if mate is not None else None,
                "flipped": pm(mate, "Flipped", default=None) if mate is not None else None,
            }
            if mate is not None:
                count = pm(mate, "GetMateEntityCount", default=None)
                references = []
                for slot in range(int(count) if isinstance(count, int) else 2):
                    entity = pm(mate, "MateEntity", slot, default=None)
                    if entity is None:
                        continue
                    owner = pm(entity, "ReferenceComponent", default=None)
                    references.append(pm(owner, "Name2", default=None) if owner else None)
                record["components"] = references
            mates.append(record)
    return {
        "analysis_type": "mate_diagnostics",
        "mate_count": len(mates),
        "status_counts": counts,
        "rebuild_errors": compat.error_count(assembly),
        "mates": mates,
        "note": "No API reports redundant mates directly; they appear as MateOverdefined errors.",
    }
