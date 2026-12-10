"""Hole Wizard and Advanced Hole ops, and Toolbox fasteners.

``hole_wizard`` cuts a Hole Wizard feature (counterbore, countersink, straight hole,
tapped hole, pipe tap, legacy and the three slot variants) with one hole at every
point of ``at``; ``advanced_hole`` builds an Advanced Hole from a near-side and a
far-side stack of elements. Both compile to one call into :mod:`..ops.holes`.

Names (``type``, ``standard``, ``fastener``, ``end``, ``fit``) are words, never enum
numbers; ``browse_hole_wizard`` lists the valid standards, fastener types and sizes.
Lengths convert to metres and angles stay in degrees, as everywhere in the DSL.

``fastener`` (assembly documents) inserts a SOLIDWORKS Toolbox fastener as a component.
It compiles to two calls: ``toolbox.prepare_fastener`` finds or makes the sized file and
configuration, then ``assemblies.insert_component`` places it, reading ``file_path`` and
``configuration`` from the first call (:class:`~.steps.StepResult`). It produces a
component, so a ``mate`` can reference its id like any ``component``. ``browse_toolbox``
lists the ``standard``, ``category``, ``part`` and ``size`` words.

``hole_wizard.options`` and an advanced element's ``custom`` carry named overrides
of the Hole Wizard dialog's fields. Keys ending ``_diameter``, ``_depth``,
``_clearance`` or ``_length`` are lengths, keys ending ``_angle`` are angles.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import StrictBool, StrictStr, field_validator, model_validator

from ..ops import holes
from ..util.result import ToolError
from .errors import DslError, join_path
from .ir import FeatureNode
from .registry import _ASSEMBLY, _PART, CompileState, OpSpec, _lengths, _require_bool
from .schema import Expr, FeatureBase, SelectorSpec
from .steps import OpCall, SelectorArg, StepResult

HoleType = Literal[tuple(holes.HOLE_TYPES)]  # type: ignore[valid-type]
EndCondition = Literal[tuple(holes.END_CONDITIONS)]  # type: ignore[valid-type]
Fit = Literal[tuple(holes.FITS)]  # type: ignore[valid-type]

SLOT_TYPES = frozenset(name for name in holes.HOLE_TYPES if name.endswith("_slot"))
#: End conditions that need a distance (``depth``) with them.
DEPTH_ENDS = frozenset({"blind", "offset_from_surface"})

#: ``hole_wizard.options`` keys and their kinds: ``length`` (-> metres), ``angle`` (degrees),
#: ``bool`` or ``str``. ``ops/holes.py`` reads these names.
OPTION_KEYS: dict[str, str] = {
    "cbore_diameter": "length",
    "cbore_depth": "length",
    "csink_diameter": "length",
    "csink_angle": "angle",
    "head_clearance": "length",
    "near_csink_diameter": "length",
    "near_csink_angle": "angle",
    "far_csink_diameter": "length",
    "far_csink_angle": "angle",
    "tap_drill_diameter": "length",
    "thread_depth": "length",
    "drill_angle": "angle",
    "thread_class": "str",
    "cosmetic_thread": "bool",
    "reverse": "bool",
}

#: Keys of one Advanced Hole element, and their kinds.
ELEMENT_KEYS: dict[str, str] = {
    "type": "str",
    "standard": "str",
    "fastener": "str",
    "size": "str",
    "diameter": "length",
    "depth": "length",
    "end": "str",
    "angle": "angle",
    "fit": "str",
    "thread_class": "str",
    "custom": "mapping",
}


def _key_kind(key: str) -> str | None:
    """The kind a free-form override key implies, from its suffix."""
    if key.endswith(("_diameter", "_depth", "_clearance", "_length")):
        return "length"
    if key.endswith("_angle"):
        return "angle"
    return None


def _value(raw, kind: str, convert, path: str):
    if kind == "bool":
        return _require_bool(raw, path)
    if kind == "str":
        if not isinstance(raw, str) or not raw:
            raise DslError("DSL_SCHEMA_INVALID", "Expected a non-empty string.", path=path)
        return raw
    if isinstance(raw, bool):
        raise DslError("DSL_SCHEMA_INVALID", f"Expected a {kind}, got {raw!r}.", path=path)
    return convert(raw, kind, path)


def _mapping(raw, convert, path: str, *, known: dict[str, str] | None) -> dict:
    """Normalize a mapping of named overrides: lengths to metres, angles in degrees.

    ``known`` restricts the keys; ``None`` accepts any key, typing it by suffix and
    passing other values through.
    """
    if not isinstance(raw, dict):
        raise DslError("DSL_SCHEMA_INVALID", "Expected a mapping of names to values.", path=path)
    out: dict = {}
    for key, value in raw.items():
        where = join_path(path, key)
        if known is not None:
            if key not in known:
                raise DslError(
                    "DSL_SCHEMA_INVALID",
                    f"Unknown option '{key}'.",
                    hint=f"One of: {', '.join(sorted(known))}.",
                    path=where,
                )
            out[key] = _value(value, known[key], convert, where)
            continue
        kind = _key_kind(str(key))
        out[key] = _value(value, kind, convert, where) if kind else value
    return out


def _normalize_options(raw, convert, path):
    return _mapping(raw, convert, path, known=OPTION_KEYS)


def _normalize_positions(raw, convert, path):
    if not isinstance(raw, list) or not raw:
        raise DslError(
            "DSL_SCHEMA_INVALID",
            "at lists one or more hole positions, each [x, y, z] in model coordinates on the face.",
            path=path,
        )
    one = _lengths(3)
    return [one(point, convert, join_path(path, index)) for index, point in enumerate(raw)]


def _check_standard(name, convert, path):
    try:
        holes.resolve_standard(name)
    except ToolError as exc:
        raise DslError("DSL_SCHEMA_INVALID", exc.message, hint=exc.hint, path=path) from None
    return name


# ---------------------------------------------------------------------------
# hole_wizard
# ---------------------------------------------------------------------------


class HoleWizardOp(FeatureBase):
    op: Literal["hole_wizard"]
    #: Hole Wizard hole type; the ``*_slot`` types need ``slot_length``.
    type: HoleType
    #: The face the holes start on.
    on: SelectorSpec
    #: One ``[x, y, z]`` per hole, in model coordinates on that face.
    at: list[list[Expr]]
    #: Hole Wizard standard (``ISO``, ``AnsiMetric``, ``AnsiInch``, ``DIN``, ``JIS``, ...).
    standard: StrictStr = "ISO"
    #: Fastener or hole kind of the standard: ``SocketHeadCap``, ``TappedHole``,
    #: ``ScrewClearances``, ``DrillSizes``, ... (``browse_hole_wizard`` lists them).
    fastener: StrictStr | None = None
    #: Size as the standard writes it: ``M8``, ``#10``, ``1/4``, ``M6x1.0``.
    size: StrictStr | None = None
    end: EndCondition = "blind"
    #: Hole depth. Needed for ``end: blind`` and ``offset_from_surface``.
    depth: Expr | None = None
    #: Override the standard's hole diameter.
    diameter: Expr | None = None
    #: Screw clearance fit (``close``, ``normal`` or ``loose``) for clearance holes.
    fit: Fit | None = None
    #: Slot length, for the ``*_slot`` types.
    slot_length: Expr | None = None
    #: Named overrides: lengths, angles (degrees), ``thread_class``, ``reverse``, ...
    #: See ``options`` in the reference.
    options: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _needs(self):
        slot = self.type in SLOT_TYPES
        if slot and self.slot_length is None:
            raise ValueError(f"a {self.type} hole needs slot_length")
        if not slot and self.slot_length is not None:
            raise ValueError(f"slot_length applies to the slot types only, not {self.type}")
        if self.type == "legacy":
            if self.diameter is None:
                raise ValueError("a legacy hole needs diameter")
        elif self.size is None:
            raise ValueError(f"a {self.type} hole needs size, e.g. size: M8 (see browse_hole_wizard)")
        if self.end in DEPTH_ENDS and self.depth is None:
            raise ValueError(f"end: {self.end} needs depth (or use end: through_all)")
        return self


def _compile_hole_wizard(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "hole_type": a["type"],
        "face_index": SelectorArg("on"),
        "positions": [list(p) for p in a["at"]],
        "standard": a["standard"],
        "fastener": a.get("fastener"),
        "size": a.get("size"),
        "end": a["end"],
        "depth": a.get("depth"),
        "diameter": a.get("diameter"),
        "fit": a.get("fit"),
        "slot_length": a.get("slot_length"),
        "options": dict(a["options"]) if a.get("options") else None,
        "unit": "m",
    }
    return [OpCall("holes.create_hole_wizard", kwargs)], 0


_HOLE_VARIANTS = {
    "counterbore": "fastener: a screw head (SocketHeadCap, HexBolt, Pan, ...), size, end, depth; "
    "options: cbore_diameter, cbore_depth, head_clearance; fit",
    "countersink": "fastener: a flat or raised head (SocketCTSKFlatHead, ...), size, end, depth; "
    "options: csink_diameter, csink_angle, head_clearance; fit",
    "hole": "fastener: ScrewClearances, DrillSizes, TapDrills, DowelHole, ...; size, end, depth; "
    "fit (clearance only); optional diameter",
    "tap": "fastener: TappedHole or TappedHoleBottoming; size (M8, M6x1.0, #10-24), end, depth; "
    "options: thread_depth, tap_drill_diameter, thread_class, cosmetic_thread, drill_angle",
    "pipe_tap": "fastener: TaperedPipeTap; size (1/4, 3/8, ...), end, depth; options: thread_depth",
    "legacy": "diameter and depth (no standard size); options: cbore_*, csink_*, drill_angle",
    "counterbore_slot": "like counterbore, plus slot_length",
    "countersink_slot": "like countersink, plus slot_length",
    "hole_slot": "like hole, plus slot_length",
}


# ---------------------------------------------------------------------------
# advanced_hole
# ---------------------------------------------------------------------------


class AdvancedHoleOp(FeatureBase):
    op: Literal["advanced_hole"]
    #: The face the holes start on.
    on: SelectorSpec
    #: One ``[x, y, z]`` per hole, in model coordinates on that face.
    at: list[list[Expr]]
    #: Elements from the face inward (the near side): each ``{type: counterbore|countersink|
    #: straight|straight_tap|taper_tap, size, standard?, fastener?, diameter?, depth?, end?,
    #: angle?, fit?, thread_class?, custom?}``.
    near: list[dict[str, Any]]
    #: Elements from the far side of the part (optional), same form.
    far: list[dict[str, Any]] | None = None


def _normalize_element(raw, convert, path: str) -> dict:
    if not isinstance(raw, dict):
        raise DslError(
            "DSL_SCHEMA_INVALID", "An element is a mapping such as {type: straight, size: M8}.", path=path
        )
    unknown = sorted(set(raw) - set(ELEMENT_KEYS))
    if unknown:
        raise DslError(
            "DSL_SCHEMA_INVALID",
            f"Unknown element field(s): {', '.join(unknown)}.",
            hint=f"Element fields: {', '.join(ELEMENT_KEYS)}.",
            path=path,
        )
    kind = raw.get("type")
    if kind not in holes.ADVANCED_ELEMENT_TYPES:
        raise DslError(
            "DSL_SCHEMA_INVALID",
            f"Element type {kind!r} is not valid.",
            hint=f"type is one of: {', '.join(holes.ADVANCED_ELEMENT_TYPES)}.",
            path=join_path(path, "type"),
        )
    if raw.get("size") is None and raw.get("diameter") is None:
        raise DslError("DSL_SCHEMA_INVALID", f"A {kind} element needs size (or diameter).", path=path)
    out: dict = {}
    for key, value in raw.items():
        where = join_path(path, key)
        if value is None:
            continue
        spec = ELEMENT_KEYS[key]
        if key == "standard":
            out[key] = _check_standard(_value(value, "str", convert, where), convert, where)
        elif key == "custom":
            out[key] = _mapping(value, convert, where, known=None)
        elif key == "end" and value not in holes.END_CONDITIONS:
            raise DslError(
                "DSL_SCHEMA_INVALID",
                f"end {value!r} is not valid.",
                hint=f"One of: {', '.join(holes.END_CONDITIONS)}.",
                path=where,
            )
        elif key == "fit" and value not in holes.FITS:
            raise DslError(
                "DSL_SCHEMA_INVALID",
                f"fit {value!r} is not valid.",
                hint=f"One of: {', '.join(holes.FITS)}.",
                path=where,
            )
        else:
            out[key] = _value(value, spec, convert, where)
    return out


def _normalize_stack(raw, convert, path):
    if not isinstance(raw, list) or not raw:
        raise DslError("DSL_SCHEMA_INVALID", "Give at least one element.", path=path)
    return [_normalize_element(item, convert, join_path(path, index)) for index, item in enumerate(raw)]


def _compile_advanced_hole(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "face_index": SelectorArg("on"),
        "positions": [list(p) for p in a["at"]],
        "near": [dict(e) for e in a["near"]],
        "far": [dict(e) for e in a["far"]] if a.get("far") else None,
        "unit": "m",
    }
    return [OpCall("holes.create_advanced_hole", kwargs)], 0


_ELEMENT_VARIANTS = {
    "counterbore": "element of near/far: size (a screw size) or diameter; depth; standard, fastener; "
    "custom: cbore_diameter, cbore_depth",
    "countersink": "element of near/far: size or diameter; angle; standard, fastener; custom: csink_diameter",
    "straight": "element of near/far: size or diameter; depth, end; standard, fastener (clearance, "
    "drill size); fit",
    "straight_tap": "element of near/far: size (M8, #10-24); depth, end; standard, fastener (tapped hole); "
    "thread_class; custom: thread_depth, tap_drill_diameter",
    "taper_tap": "element of near/far: size (pipe size); depth, end; standard, fastener (tapered pipe "
    "tap); thread_class",
}


# ---------------------------------------------------------------------------
# fastener (Toolbox)
# ---------------------------------------------------------------------------


class FastenerOp(FeatureBase):
    op: Literal["fastener"]
    #: Toolbox standard folder, as ``browse_toolbox`` lists it (``ISO``, ``ANSI Inch``, ...).
    standard: StrictStr
    #: Category of that standard (``Bolts and Screws/Hex Head``, ``Nuts``, ``Washers``, ...).
    category: StrictStr
    #: The part within the category, e.g. ``Hex Bolt - Grade AB ISO 4014``.
    part: StrictStr
    #: Size as the catalog writes it: ``M8``, ``1/4-20``, ...
    size: StrictStr
    #: Fastener length (screws and bolts), in plan units.
    length: Expr | None = None
    #: Where the component's bounding-box centre goes, ``[x, y, z]``, as for ``component``.
    position: list[Expr] | None = None
    #: Fix the instance (usually leave it floating and mate it).
    fixed: StrictBool | None = None
    #: Folder for a sized copy when the Toolbox master lacks the size.
    target_dir: StrictStr | None = None

    @field_validator("standard", "category", "part", "size")
    @classmethod
    def _word(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be empty (browse_toolbox lists the words)")
        return value


def _compile_fastener(node: FeatureNode, state: CompileState):
    a = node.args
    prepare = {
        "standard": a["standard"],
        "category": a["category"],
        "part": a["part"],
        "size": a["size"],
        "length": a.get("length"),
        "target_dir": a.get("target_dir"),
        "unit": "m",
    }
    insert = {
        "file_path": StepResult(0, "file_path"),
        "configuration": StepResult(0, "configuration"),
        "position": list(a["position"]) if a.get("position") else None,
        "fixed": a.get("fixed"),
        "unit": "m",
    }
    return [OpCall("toolbox.prepare_fastener", prepare), OpCall("assemblies.insert_component", insert)], 1


# ---------------------------------------------------------------------------
# specs
# ---------------------------------------------------------------------------


def specs() -> dict:
    return {
        "hole_wizard": OpSpec(
            name="hole_wizard",
            model=HoleWizardOp,
            produces="feature",
            compile=_compile_hole_wizard,
            result_key="feature",
            summary="Hole Wizard: counterbore, countersink, straight, tapped, pipe-tap or slot holes "
            "from a standard (ISO, ANSI, DIN, ...), several positions in one feature.",
            doc_types=_PART,
            fields={"depth": "length", "diameter": "length", "slot_length": "length"},
            selectors={"on": "faces"},
            normalize={
                "at": _normalize_positions,
                "standard": _check_standard,
                "options": _normalize_options,
            },
            variants=_HOLE_VARIANTS,
        ),
        "advanced_hole": OpSpec(
            name="advanced_hole",
            model=AdvancedHoleOp,
            produces="feature",
            compile=_compile_advanced_hole,
            result_key="feature",
            summary="Advanced Hole: a near-side and an optional far-side stack of counterbore, "
            "countersink, straight and tapped elements, at several positions.",
            doc_types=_PART,
            selectors={"on": "faces"},
            normalize={
                "at": _normalize_positions,
                "near": _normalize_stack,
                "far": _normalize_stack,
            },
            variants=_ELEMENT_VARIANTS,
        ),
        "fastener": OpSpec(
            name="fastener",
            model=FastenerOp,
            produces="component",
            compile=_compile_fastener,
            result_key="component",
            summary="Insert a Toolbox fastener (bolt, screw, nut, washer, pin) sized for the assembly as a "
            "component; mates can reference its id. Never model fasteners by hand.",
            doc_types=_ASSEMBLY,
            fields={"length": "length"},
            normalize={"position": _lengths(3)},
        ),
    }


__all__ = ["ELEMENT_KEYS", "OPTION_KEYS", "specs"]
