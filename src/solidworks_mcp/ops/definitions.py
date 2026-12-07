"""Typed read/update of existing features through their feature-data objects.

``edit_feature(inspect|modify)`` uses this module. An *adapter* maps friendly
parameter names onto the properties of a feature-data interface
(``IHemFeatureData``, ``IGearMateFeatureData``...), with the unit conversion for
each. Modification follows the documented pattern the edge-flange code already
uses:
``GetDefinition`` -> ``AccessSelections`` -> set properties -> ``ModifyDefinition``,
with ``ReleaseSelectionAccess`` if anything fails before ``ModifyDefinition``
consumes the access.

Mate adapters are chosen by ``IMate2.Type``, a documented enum, and reuse the
property tables in :data:`solidworks_mcp.ops.mates.SPECS`. Sheet-metal adapters are
chosen by the feature type token (``GetTypeName2``). Those tokens come from
SolidWorks' feature-type naming and are not yet live-verified for every type, so a
type without an adapter falls back to generic information with
``definition_supported: false``. Property names are from the 2025 API Help.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..com import compat, enums
from ..com.compat import nothing, pm
from ..com.connection import SolidWorksError
from ..util import units
from ..util.result import ToolError


@dataclass(frozen=True)
class Field:
    prop: str
    kind: str  # length | angle | bool | int | number | choice
    choices: dict | None = None


@dataclass(frozen=True)
class Adapter:
    interface: str
    fields: dict[str, Field]


_HEM = Adapter(
    "IHemFeatureData",
    {
        "type": Field("Type", "choice", enums.HEM_TYPE_BY_NAME),
        "position": Field("BendPosition", "choice", enums.HEM_POSITION_BY_NAME),
        "reverse": Field("ReverseDirection", "bool"),
        "length": Field("Length", "length"),
        "gap": Field("GapDistance", "length"),
        "angle": Field("Angle", "angle"),
        "radius": Field("Radius", "length"),
        "miter_gap": Field("MiterGap", "length"),
    },
)
_MITER_FLANGE = Adapter(
    "IMiterFlangeFeatureData",
    {
        "gap": Field("GapDistance", "length"),
        "bend_radius": Field("BendRadius", "length"),
        "start_offset": Field("StartOffset", "length"),
        "end_offset": Field("EndOffset", "length"),
        "position": Field("PositionType", "choice", None),
    },
)
_EDGE_FLANGE = Adapter("IEdgeFlangeFeatureData", {"flange_length": Field("OffsetDistance", "length")})

#: Feature type token -> adapter. Tokens are not live-verified for every type.
FEATURE_ADAPTERS: dict[str, Adapter] = {
    "Hem": _HEM,
    "EdgeFlange": _EDGE_FLANGE,
    "MiterFlange": _MITER_FLANGE,
    "SMMiteredFlange": _MITER_FLANGE,
}


def _mate_adapter(mate_kind: str) -> Adapter | None:
    from .mates import SPECS

    spec = SPECS.get(mate_kind)
    if spec is None:
        return None
    fields = {name: Field(prop, kind) for name, (prop, kind) in spec.options.items()}
    if spec.alignment:
        fields["alignment"] = Field("MateAlignment", "choice", enums.ALIGN_BY_NAME)
    return Adapter(f"I{mate_kind.title().replace('_', '')}MateFeatureData", fields)


def adapter_for(feature) -> tuple[Adapter | None, dict]:
    """The adapter for ``feature`` plus identifying info (type token, mate type)."""
    from .mates import type_name

    token = compat.feature_type(feature)
    info: dict = {"type": token}
    specific = pm(feature, "GetSpecificFeature2", default=None)
    mate_code = pm(specific, "Type", default=None) if specific is not None else None
    if isinstance(mate_code, int) and not isinstance(mate_code, bool) and token.startswith("Mate"):
        info["mate_type"] = type_name(mate_code)
        return _mate_adapter(info["mate_type"]), info
    return FEATURE_ADAPTERS.get(token), info


def _choices(field: Field) -> dict:
    if field.choices is not None:
        return field.choices
    if field.prop == "PositionType":
        return enums.FLANGE_POS_BY_NAME
    return {}


def _to_api(name: str, field: Field, value, converter: units.UnitConverter, unit):
    try:
        if field.kind == "length":
            return converter.to_meters(float(value), unit)
        if field.kind == "angle":
            return units.deg_to_rad(float(value))
        if field.kind == "bool":
            if not isinstance(value, bool):
                raise ValueError("expected true or false")
            return value
        if field.kind == "int":
            if isinstance(value, bool) or int(value) != value:
                raise ValueError("expected a whole number")
            return int(value)
        if field.kind == "choice":
            choices = _choices(field)
            key = str(value).strip().lower()
            if key not in choices:
                raise ValueError(f"choose one of {', '.join(sorted(choices))}")
            return choices[key]
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ToolError("INVALID_PARAMETER", f"parameters.{name}={value!r}: {exc}.") from None


def _from_api(field: Field, value, converter: units.UnitConverter, unit):
    if value is None or compat.is_com_object(value):
        return None
    try:
        if field.kind == "length":
            return converter.describe(float(value), unit)
        if field.kind == "angle":
            return round(units.rad_to_deg(float(value)), 6)
        if field.kind == "choice":
            names = {v: k for k, v in _choices(field).items()}
            return names.get(int(value), int(value))
        if field.kind == "bool":
            return bool(value)
    except (TypeError, ValueError):
        return value
    return value


def inspect(doc, feature, converter: units.UnitConverter, unit) -> dict:
    """Generic state plus, when an adapter exists, the typed parameters."""
    adapter, info = adapter_for(feature)
    code, warning = compat.feature_error(feature)
    result = {
        "feature": compat.feature_name(feature),
        **info,
        "suppressed": bool(pm(feature, "IsSuppressed", default=False)),
        "error": enums.FEATURE_ERROR_NAMES.get(code, code) if code else None,
        "error_is_warning": warning if code else None,
        "definition_supported": adapter is not None,
    }
    if adapter is None:
        return result
    definition = pm(feature, "GetDefinition", default=None)
    if definition is None:
        result["definition_supported"] = False
        result["note"] = "GetDefinition returned null for this feature."
        return result
    result["interface"] = adapter.interface
    result["parameters"] = {
        name: _from_api(field, pm(definition, field.prop, default=None), converter, unit)
        for name, field in adapter.fields.items()
    }
    return result


def modify(doc, feature, parameters: dict, converter: units.UnitConverter, unit) -> dict:
    """Apply ``parameters`` through the feature's definition."""
    if not isinstance(parameters, dict) or not parameters:
        raise ToolError("MISSING_PARAMETER", "modify needs a non-empty parameters object.")
    adapter, info = adapter_for(feature)
    if adapter is None:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            f"No typed definition adapter for feature type '{info['type']}'.",
            hint="edit_feature(action='inspect') lists what can be modified; suppress, rename and "
            "delete work on every feature.",
        )
    unknown = sorted(set(parameters) - set(adapter.fields))
    if unknown:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown parameter(s) for {adapter.interface}: {', '.join(unknown)}.",
            hint=f"Allowed: {', '.join(sorted(adapter.fields))}.",
        )
    values = {
        adapter.fields[name].prop: _to_api(name, adapter.fields[name], value, converter, unit)
        for name, value in parameters.items()
    }

    definition = pm(feature, "GetDefinition", default=None)
    if definition is None:
        raise SolidWorksError("DEFINITION_UNAVAILABLE", "GetDefinition returned null for this feature.")
    wanted_ratio = _wanted_ratio(definition, info.get("mate_type"), values)
    accessed = False
    # Mate feature data (IGearMateFeatureData...) has no AccessSelections or
    # ReleaseSelectionAccess: on 2023 the call raised and every mate modify failed.
    # Mates are modified with GetDefinition -> set -> ModifyDefinition alone.
    needs_access = "mate_type" not in info
    try:
        if needs_access:
            accessed = bool(definition.AccessSelections(doc, nothing()))
        for prop, value in values.items():
            setattr(definition, prop, value)
        modified = bool(feature.ModifyDefinition(definition, doc, nothing()))
    except Exception as exc:
        if accessed:
            _release(definition)
        raise SolidWorksError(
            "MODIFY_FAILED", f"Could not modify '{compat.feature_name(feature)}': {compat._short(exc)}"
        ) from None
    if not modified:
        if accessed:
            _release(definition)
        raise SolidWorksError(
            "MODIFY_FAILED",
            f"ModifyDefinition returned false for '{compat.feature_name(feature)}'. "
            "The new values may not be achievable.",
            {"values": values},
        )
    compat.invoke_any(doc, [("EditRebuild3", ())])
    result = {
        "feature": compat.feature_name(feature),
        **info,
        "interface": adapter.interface,
        "modified": sorted(parameters),
        "verification": "live-verified on 2023",
    }
    if wanted_ratio is not None:
        from .mates import settle_ratio

        result["ratio_corrected"] = settle_ratio(doc, feature, info["mate_type"], wanted_ratio)
    _check_kept(feature, values, skip=_ratio_props(info.get("mate_type")) if wanted_ratio else set())
    return result


def _ratio_props(mate_type: str | None) -> set[str]:
    from .mates import RATIO_PAIRS

    pair = RATIO_PAIRS.get(mate_type) if mate_type else None
    return set(pair) if pair else set()


def _check_kept(feature, values: dict, skip: set[str]) -> None:
    """Read the written numbers and flags back; a value that did not take is an error.

    Live on 2023 ModifyDefinition returned true for a hinge mate and kept none of the
    new angle values, so its return value alone does not show that anything changed.
    """
    definition = pm(feature, "GetDefinition", default=None)
    if definition is None:
        return
    not_kept = {}
    for prop, wanted in values.items():
        if prop in skip or isinstance(wanted, str) or not isinstance(wanted, (bool, int, float)):
            continue
        got = pm(definition, prop, default=None)
        if isinstance(wanted, bool) or isinstance(got, bool):
            same = got is not None and bool(got) == bool(wanted)
        else:
            same = isinstance(got, (int, float)) and abs(got - wanted) <= 1e-9 + 1e-6 * abs(wanted)
        if not same:
            not_kept[prop] = {"written": wanted, "read_back": got}
    if not_kept:
        raise SolidWorksError(
            "MODIFY_FAILED",
            f"ModifyDefinition returned true for '{compat.feature_name(feature)}', but "
            f"{', '.join(sorted(not_kept))} did not keep the new value.",
            {"not_kept": not_kept},
        )


def _wanted_ratio(definition, mate_type: str | None, values: dict) -> tuple[float, float] | None:
    """The ratio a mate should read back after ``values`` are written.

    The current read-back is the truth (it matches the mate's dimensions), so it
    is the starting point; requested ratio values replace it. A modify that does
    not touch the ratio still needs this: on 2023 any ModifyDefinition of a gear
    mate reverses its ratio.
    """
    from .mates import RATIO_PAIRS, read_ratio

    current = read_ratio(definition, mate_type) if mate_type else None
    if current is None:
        return None
    numerator, denominator = RATIO_PAIRS[mate_type]
    return (
        float(values.get(numerator, current[0])),
        float(values.get(denominator, current[1])),
    )


def _release(definition) -> None:
    try:
        definition.ReleaseSelectionAccess()
    except Exception:
        pass
