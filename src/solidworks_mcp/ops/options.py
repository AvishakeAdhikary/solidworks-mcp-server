"""Typed ``options`` objects for tools whose settings vary by type.

``sheet_metal_feature`` and ``add_mate`` take one ``options`` object whose fields
depend on the feature or mate type. This validates it against a per-type table
and converts units, so every caller rejects typos the same way.
"""

from __future__ import annotations

from ..util import units
from ..util.result import ToolError


def parse_options(options: dict | None, allowed: dict[str, str], feature_type: str, converter, unit) -> dict:
    """Validate ``options`` against ``allowed`` (name -> kind) and convert values.

    Lengths become metres and angles radians. Unknown keys are an error rather than
    being silently ignored, so a typo never produces a feature with defaults.
    """
    options = options or {}
    if not isinstance(options, dict):
        raise ToolError("INVALID_PARAMETER", "options must be an object.")
    unknown = sorted(set(options) - set(allowed))
    if unknown:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown option(s) for {feature_type}: {', '.join(unknown)}.",
            hint=f"Allowed: {', '.join(sorted(allowed))}.",
        )
    out: dict = {}
    for key, value in options.items():
        if value is None:
            continue
        kind = allowed[key]
        label = f"options.{key}"
        try:
            if kind == "length":
                out[key] = converter.to_meters(float(value), unit)
            elif kind == "angle":
                out[key] = units.deg_to_rad(float(value))
            elif kind == "bool":
                if not isinstance(value, bool):
                    raise ValueError("expected true or false")
                out[key] = value
            elif kind == "int":
                if isinstance(value, bool) or int(value) != value:
                    raise ValueError("expected a whole number")
                out[key] = int(value)
            elif kind == "number":
                out[key] = float(value)
            else:
                out[key] = str(value)
        except (TypeError, ValueError) as exc:
            raise ToolError("INVALID_PARAMETER", f"{label}={value!r}: {exc}.") from None
    return out
