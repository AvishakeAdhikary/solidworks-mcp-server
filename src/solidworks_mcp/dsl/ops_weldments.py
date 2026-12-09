"""Weldment ops: ``structural_member``, ``weldment_trim``, ``end_cap``, ``gusset``, ``weld_bead``.

A frame is a 3D sketch (``sketch3d``) or 2D sketch of path segments, turned into
structural members from a weldment profile, trimmed where members meet, closed with end
caps and stiffened with gussets, then welded. Each op compiles to one call into
:mod:`..ops.weldments`, which inserts the Weldment feature first when the part has none,
so a plan needs no separate step for it. ``browse_weldment_profiles`` lists the
standards, profile types and sizes that ``structural_member`` accepts.

Names are words, never enum numbers. Lengths convert to metres and angles stay in
degrees, as everywhere in the DSL. Sketch segments, bodies, faces and edges are chosen
with selectors (``segments``/``bodies``/``faces``/``edges``); a structural member's
``groups`` each carry their own ``segments`` selector, resolved at run time and handed
to the ops function as ``{"sketch": <tree name>, "segments": [i, ...], ...}``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import StrictBool, StrictStr, model_validator

from ..ops import weldments
from .errors import DslError, join_path
from .ir import FeatureNode
from .nested import WithSelectors, selector
from .registry import _PART, CompileState, OpSpec, _require_bool
from .schema import Expr, FeatureBase, SelectorSpec
from .steps import OpCall, RefName, SelectorArg

TrimType = Literal[tuple(weldments.TRIM_TYPES)]  # type: ignore[valid-type]
GussetProfile = Literal[tuple(weldments.GUSSET_PROFILES)]  # type: ignore[valid-type]
GussetSide = Literal[tuple(weldments.GUSSET_SIDES)]  # type: ignore[valid-type]
GussetLocation = Literal[tuple(weldments.GUSSET_LOCATIONS)]  # type: ignore[valid-type]
EndCapDirection = Literal[tuple(weldments.END_CAP_DIRECTIONS)]  # type: ignore[valid-type]
WeldSides = Literal[tuple(weldments.WELD_SIDES)]  # type: ignore[valid-type]
Mirror = Literal["horizontal", "vertical"]
CornerKind = Literal["chamfer", "fillet"]

MIRRORS = ("horizontal", "vertical")
CORNER_KINDS = ("chamfer", "fillet")

#: Keys of one structural-member group.
GROUP_KEYS = ("segments", "corner_treatment", "gap", "rotation", "mirror", "merge_miter")
#: Keys of a weld bead's ``intermittent``.
INTERMITTENT_KEYS = ("length", "pitch")


# ---------------------------------------------------------------------------
# shared validation
# ---------------------------------------------------------------------------


def _bad(message: str, path: str, hint: str = "") -> DslError:
    return DslError("DSL_SCHEMA_INVALID", message, hint=hint, path=path)


def _one_of(value, allowed: tuple[str, ...], what: str, path: str) -> str:
    if value not in allowed:
        raise _bad(f"{what} {value!r} is not valid.", path, f"One of: {', '.join(allowed)}.")
    return value


def _positive(kind: str, *, allow_zero: bool = False):
    """A normalizer: convert to ``kind``, then require a value above (or at) zero."""

    def normalize(raw, convert, path):
        if isinstance(raw, bool):
            raise _bad(f"Expected a number, got {raw!r}.", path)
        value = convert(raw, kind, path)
        if value < 0 or (value == 0 and not allow_zero):
            raise _bad(f"Expected {'0 or more' if allow_zero else 'a value above 0'}, got {raw!r}.", path)
        return value

    return normalize


# ---------------------------------------------------------------------------
# structural_member
# ---------------------------------------------------------------------------


class StructuralMemberOp(FeatureBase):
    op: Literal["structural_member"]
    #: Weldment-profile standard folder (``iso``, ``ansi inch``, ...); ``browse_weldment_profiles``
    #: lists them. With ``profile_type`` and ``size``, instead of ``profile_file``.
    standard: StrictStr | None = None
    #: Profile type folder under the standard (``square tube``, ``pipe``, ``c channel``, ...).
    profile_type: StrictStr | None = None
    #: Profile size as the folder lists it (``40 x 40 x 4``).
    size: StrictStr | None = None
    #: A ``.sldlfp`` weldment-profile path, instead of standard / profile_type / size.
    profile_file: StrictStr | None = None
    #: Give the members the material of the profile file.
    transfer_material: StrictBool | None = None
    #: Rotate the profile about the path (degrees); a group's ``rotation`` overrides it.
    rotation: Expr | None = None
    #: Mirror the profile ``horizontal``ly or ``vertical``ly; a group's ``mirror`` overrides it.
    mirror: Mirror | None = None
    #: One or more ``{segments: <segments selector>, corner_treatment, gap, rotation, mirror,
    #: merge_miter}``. ``segments.of`` names the ``sketch`` or ``sketch3d`` id; without ``count``
    #: the group takes every segment of that sketch.
    groups: list[dict[str, Any]]

    @model_validator(mode="after")
    def _profile(self):
        picked = [n for n in ("standard", "profile_type", "size") if getattr(self, n) is not None]
        if self.profile_file is not None:
            if picked:
                raise ValueError(
                    f"give profile_file or standard/profile_type/size, not both ({', '.join(picked)})"
                )
        elif len(picked) != 3:
            missing = [n for n in ("standard", "profile_type", "size") if getattr(self, n) is None]
            raise ValueError(
                f"name the profile: standard + profile_type + size (missing {', '.join(missing)}), "
                "or profile_file. browse_weldment_profiles lists them"
            )
        if not self.groups:
            raise ValueError("groups needs at least one group")
        return self


def _group_segments(raw: dict, convert, path: str, key: str):
    if "segments" not in raw:
        raise _bad(
            "A group needs segments: a selector of sketch segments.",
            path,
            "segments: {of: Frame_Path, count: all}",
        )
    spec = raw["segments"]
    if isinstance(spec, dict) and "count" not in spec:
        spec = {**spec, "count": "all"}  # a group is a set of segments
    sel = selector("segments", spec, convert, join_path(path, "segments"))
    if not sel.of:
        raise DslError(
            "DSL_SELECTOR_INVALID",
            "A group's segments selector needs of: <sketch id>.",
            hint="Name the sketch or sketch3d whose segments form the group.",
            path=join_path(path, "segments"),
        )
    return sel


def _group_options(raw: dict, convert, path: str) -> dict:
    out: dict = {}
    treatment = raw.get("corner_treatment")
    if treatment is not None:
        out["corner_treatment"] = _one_of(
            treatment, weldments.CORNER_TREATMENTS, "corner_treatment", join_path(path, "corner_treatment")
        )
    if raw.get("gap") is not None:
        if treatment in (None, "none"):
            raise _bad(
                "gap needs a corner_treatment.",
                join_path(path, "gap"),
                f"corner_treatment is one of: {', '.join(weldments.CORNER_TREATMENTS[1:])}.",
            )
        out["gap"] = _positive("length", allow_zero=True)(raw["gap"], convert, join_path(path, "gap"))
    if raw.get("rotation") is not None:
        out["rotation"] = convert(raw["rotation"], "angle", join_path(path, "rotation"))
    if raw.get("mirror") is not None:
        out["mirror"] = _one_of(raw["mirror"], MIRRORS, "mirror", join_path(path, "mirror"))
    if raw.get("merge_miter") is not None:
        if treatment != "end_miter":
            raise _bad("merge_miter applies to corner_treatment: end_miter.", join_path(path, "merge_miter"))
        out["merge_miter"] = _require_bool(raw["merge_miter"], join_path(path, "merge_miter"))
    return out


def _normalize_groups(raw, convert, path):
    if not isinstance(raw, list) or not raw:
        raise _bad(
            "groups lists one or more groups of sketch segments.",
            path,
            "groups: [{segments: {of: Frame_Path, count: all}, corner_treatment: end_miter}]",
        )
    values: list[dict] = []
    selectors: dict = {}
    for index, item in enumerate(raw):
        where = join_path(path, index)
        if not isinstance(item, dict):
            raise _bad("A group is a mapping such as {segments: {of: Frame_Path}}.", where)
        unknown = sorted(set(item) - set(GROUP_KEYS))
        if unknown:
            raise _bad(
                f"Unknown group field(s): {', '.join(unknown)}.", where, f"Fields: {', '.join(GROUP_KEYS)}."
            )
        key = f"groups.{index}.segments"
        sel = _group_segments(item, convert, where, key)
        selectors[key] = sel
        values.append({"selector": key, "of": sel.of, **_group_options(item, convert, where)})
    return WithSelectors(values, selectors)


def _compile_structural_member(node: FeatureNode, state: CompileState):
    a = node.args
    groups = [
        {
            "sketch": RefName(g["of"]),
            "segments": SelectorArg(g["selector"], many=True),
            "corner_treatment": g.get("corner_treatment"),
            "gap": g.get("gap"),
            "rotation": g.get("rotation"),
            "mirror": g.get("mirror"),
            "merge_miter": g.get("merge_miter"),
        }
        for g in a["groups"]
    ]
    kwargs = {
        "groups": groups,
        "standard": a.get("standard"),
        "profile_type": a.get("profile_type"),
        "size": a.get("size"),
        "profile_file": a.get("profile_file"),
        "transfer_material": a.get("transfer_material"),
        "rotation": a.get("rotation"),
        "mirror": a.get("mirror"),
        "unit": "m",
    }
    return [OpCall("weldments.create_structural_member", kwargs)], 0


# ---------------------------------------------------------------------------
# weldment_trim
# ---------------------------------------------------------------------------

_BOUNDARY_KINDS = {"bodies": "bodies", "faces": "faces"}


class WeldmentTrimOp(FeatureBase):
    op: Literal["weldment_trim"]
    type: TrimType
    #: The members to trim (``count: all`` takes every body of the feature).
    bodies: SelectorSpec
    #: The trimming boundary: ``{bodies: <selector>}`` or ``{faces: <selector>}`` (planar faces).
    #: Required for every trim type (SolidWorks 2023 rejects a trim without one).
    boundary: dict[str, Any] | None = None
    #: Extend members that fall short of the boundary.
    allow_extension: StrictBool = True
    #: Gap between the trimmed member and the boundary.
    gap: Expr | None = None

    @model_validator(mode="after")
    def _needs(self):
        if self.boundary is None:
            raise ValueError(f"{self.type} needs boundary: {{bodies: <selector>}} or {{faces: <selector>}}")
        return self


def _normalize_boundary(raw, convert, path):
    if not isinstance(raw, dict) or len(raw) != 1 or next(iter(raw)) not in _BOUNDARY_KINDS:
        raise _bad(
            "boundary is {bodies: <selector>} or {faces: <selector>}.",
            path,
            "boundary: {bodies: {of: Cross_Member, count: all}}",
        )
    ((kind, spec),) = raw.items()
    sel = selector(_BOUNDARY_KINDS[kind], spec, convert, join_path(path, kind))
    return WithSelectors({"kind": kind, "selector": "boundary"}, {"boundary": sel})


def _compile_weldment_trim(node: FeatureNode, state: CompileState):
    a = node.args
    boundary = a.get("boundary")
    kwargs = {
        "trim_type": a["type"],
        "bodies": SelectorArg("bodies", many=True),
        "boundary_bodies": SelectorArg("boundary", many=True)
        if boundary and boundary["kind"] == "bodies"
        else None,
        "boundary_faces": SelectorArg("boundary", many=True)
        if boundary and boundary["kind"] == "faces"
        else None,
        "allow_extension": a["allow_extension"],
        "gap": a.get("gap"),
        "unit": "m",
    }
    return [OpCall("weldments.trim_extend", kwargs)], 0


_TRIM_VARIANTS = {
    "end_trim": "bodies; boundary ({bodies: ...} or {faces: ...}, required); allow_extension, gap",
    "end_miter": "bodies (the members meeting at a corner); boundary (required); allow_extension, gap",
    "end_butt1": "bodies (the first is trimmed by the second); boundary (required); allow_extension, gap",
    "end_butt2": "bodies (the second is trimmed by the first); boundary (required); allow_extension, gap",
}


# ---------------------------------------------------------------------------
# end_cap
# ---------------------------------------------------------------------------


class EndCapOp(FeatureBase):
    op: Literal["end_cap"]
    #: The end faces of the members to close (``count: all`` for several).
    faces: SelectorSpec
    thickness: Expr
    #: ``outward`` grows the cap away from the member, ``inward`` into it.
    direction: EndCapDirection = "outward"
    #: Inset of the cap from the profile's outer edges (length), or ``inset_ratio``: that
    #: fraction of the wall thickness. Not both.
    offset: Expr | None = None
    inset_ratio: Expr | None = None
    #: Round the cap's corners: ``chamfer`` or ``fillet``, with ``corner_size``.
    corner: CornerKind | None = None
    corner_size: Expr | None = None

    @model_validator(mode="after")
    def _needs(self):
        if self.offset is not None and self.inset_ratio is not None:
            raise ValueError("give offset or inset_ratio, not both")
        if self.corner is not None and self.corner_size is None:
            raise ValueError(f"corner: {self.corner} needs corner_size")
        if self.corner is None and self.corner_size is not None:
            raise ValueError("corner_size needs corner: chamfer or fillet")
        return self


def _compile_end_cap(node: FeatureNode, state: CompileState):
    a = node.args
    kwargs = {
        "faces": SelectorArg("faces", many=True),
        "thickness": a["thickness"],
        "direction": a["direction"],
        "offset": a.get("offset"),
        "inset_ratio": a.get("inset_ratio"),
        "corner": a.get("corner"),
        "corner_size": a.get("corner_size"),
        "unit": "m",
    }
    return [OpCall("weldments.end_cap", kwargs)], 0


# ---------------------------------------------------------------------------
# gusset
# ---------------------------------------------------------------------------


class GussetOp(FeatureBase):
    op: Literal["gusset"]
    #: The two planar faces the gusset joins: one selector with ``count: 2``, or a list of two
    #: selectors, one face each.
    faces: dict[str, Any] | list[dict[str, Any]]
    #: ``triangular``, or ``polygonal`` (cut corner: needs ``d3`` or ``angle``).
    profile: GussetProfile = "triangular"
    #: Leg lengths along the first and second face.
    d1: Expr
    d2: Expr
    #: Polygonal: the cut-corner length, or its angle (degrees). One of them.
    d3: Expr | None = None
    angle: Expr | None = None
    thickness: Expr
    side: GussetSide = "both"
    location: GussetLocation = "mid_point"
    #: Distance from the location to the gusset.
    offset: Expr | None = None
    #: Chamfer the gusset's free corner by this length.
    chamfer: Expr | None = None

    @model_validator(mode="after")
    def _needs(self):
        if self.profile == "polygonal":
            if (self.d3 is None) == (self.angle is None):
                raise ValueError("a polygonal gusset needs exactly one of d3 or angle")
        elif self.d3 is not None or self.angle is not None:
            raise ValueError("d3 and angle apply to profile: polygonal only")
        return self


def _normalize_gusset_faces(raw, convert, path):
    if isinstance(raw, list):
        if len(raw) != 2:
            raise _bad("A list of face selectors names exactly two faces.", path)
        names: list[str] = []
        found: dict = {}
        for index, item in enumerate(raw):
            where = join_path(path, index)
            sel = selector("faces", item, convert, where)
            if sel.count not in ("one", 1):
                raise DslError(
                    "DSL_SELECTOR_INVALID",
                    "Each selector in the list picks one face; drop count.",
                    path=where,
                )
            found[f"faces.{index}"] = sel
            names.append(f"faces.{index}")
        return WithSelectors({"selectors": names, "many": False}, found)
    sel = selector("faces", raw, convert, path)
    if sel.count not in (2, "all"):
        raise DslError(
            "DSL_SELECTOR_INVALID",
            "A gusset joins exactly two faces.",
            hint="Use count: 2 on one selector, or give faces as a list of two selectors.",
            path=path,
        )
    return WithSelectors({"selectors": ["faces"], "many": True}, {"faces": sel})


def _compile_gusset(node: FeatureNode, state: CompileState):
    a = node.args
    faces = a["faces"]
    names = list(faces["selectors"])
    kwargs = {
        "faces": SelectorArg(names[0], many=True) if faces["many"] else [SelectorArg(n) for n in names],
        "profile": a["profile"],
        "d1": a["d1"],
        "d2": a["d2"],
        "d3": a.get("d3"),
        "angle": a.get("angle"),
        "thickness": a["thickness"],
        "side": a["side"],
        "location": a["location"],
        "offset": a.get("offset"),
        "chamfer": a.get("chamfer"),
        "unit": "m",
    }
    return [OpCall("weldments.gusset", kwargs)], 0


# ---------------------------------------------------------------------------
# weld_bead
# ---------------------------------------------------------------------------


class WeldBeadOp(FeatureBase):
    op: Literal["weld_bead"]
    #: Route 1: a bead between two face sets, ``faces`` and ``second_faces`` (``count: all``).
    faces: SelectorSpec | None = None
    second_faces: SelectorSpec | None = None
    #: Route 2: a bead along edges.
    edges: SelectorSpec | None = None
    #: Bead size (leg length).
    size: Expr
    #: ``selected`` puts the bead on the selected side only; ``both`` on both sides of a joint.
    sides: WeldSides = "selected"
    #: ``{length: l, pitch: p}``: an intermittent weld. Omit for a continuous bead.
    intermittent: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _route(self):
        faces = self.faces is not None or self.second_faces is not None
        if faces and self.edges is not None:
            raise ValueError("give faces + second_faces, or edges, not both")
        if not faces and self.edges is None:
            raise ValueError("a weld bead needs faces + second_faces, or edges")
        if faces and (self.faces is None or self.second_faces is None):
            raise ValueError("faces and second_faces go together: a bead joins two face sets")
        return self


def _normalize_intermittent(raw, convert, path):
    if not isinstance(raw, dict) or set(raw) != set(INTERMITTENT_KEYS):
        raise _bad(
            "intermittent is {length: <weld length>, pitch: <centre-to-centre distance>}.",
            path,
            "intermittent: {length: 20, pitch: 60}",
        )
    out = {k: _positive("length")(raw[k], convert, join_path(path, k)) for k in INTERMITTENT_KEYS}
    if out["pitch"] <= out["length"]:
        raise _bad("pitch must be longer than length.", join_path(path, "pitch"))
    return out


def _compile_weld_bead(node: FeatureNode, state: CompileState):
    a = node.args
    sel = node.selectors
    kwargs = {
        "faces": SelectorArg("faces", many=True) if "faces" in sel else None,
        "second_faces": SelectorArg("second_faces", many=True) if "second_faces" in sel else None,
        "edges": SelectorArg("edges", many=True) if "edges" in sel else None,
        "size": a["size"],
        "sides": a["sides"],
        "intermittent": dict(a["intermittent"]) if a.get("intermittent") else None,
        "unit": "m",
    }
    return [OpCall("weldments.weld_bead", kwargs)], 0


# ---------------------------------------------------------------------------
# specs
# ---------------------------------------------------------------------------


def specs() -> dict:
    return {
        "structural_member": OpSpec(
            name="structural_member",
            model=StructuralMemberOp,
            produces="feature",
            compile=_compile_structural_member,
            result_key="feature",
            summary="Structural members: a weldment profile (square tube, pipe, angle, ...) swept along "
            "groups of sketch segments, with mitred or butt corner treatments. Adds the Weldment "
            "feature when the part has none.",
            doc_types=_PART,
            fields={"rotation": "angle"},
            normalize={"groups": _normalize_groups},
        ),
        "weldment_trim": OpSpec(
            name="weldment_trim",
            model=WeldmentTrimOp,
            produces="feature",
            compile=_compile_weldment_trim,
            result_key="feature",
            summary="Trim/Extend structural members against a boundary: end trim, mitre or butt corners.",
            doc_types=_PART,
            fields={"gap": "length"},
            selectors={"bodies": "bodies"},
            normalize={"boundary": _normalize_boundary},
            variants=_TRIM_VARIANTS,
        ),
        "end_cap": OpSpec(
            name="end_cap",
            model=EndCapOp,
            produces="feature",
            compile=_compile_end_cap,
            result_key="feature",
            summary="End caps: close the end faces of structural members with a plate, optionally "
            "inset, chamfered or filleted.",
            doc_types=_PART,
            fields={
                "thickness": "length",
                "offset": "length",
                "inset_ratio": "scalar",
                "corner_size": "length",
            },
            selectors={"faces": "faces"},
            normalize={
                "thickness": _positive("length"),
                "offset": _positive("length", allow_zero=True),
                "inset_ratio": _positive("scalar"),
                "corner_size": _positive("length"),
            },
        ),
        "gusset": OpSpec(
            name="gusset",
            model=GussetOp,
            produces="feature",
            compile=_compile_gusset,
            result_key="feature",
            summary="Gusset between two planar faces of a frame: triangular or polygonal, one or both "
            "sides, with an optional chamfer. Best-effort: SolidWorks 2023 rejected gussets in testing.",
            doc_types=_PART,
            fields={
                "d1": "length",
                "d2": "length",
                "d3": "length",
                "angle": "angle",
                "thickness": "length",
                "offset": "length",
                "chamfer": "length",
            },
            normalize={
                "faces": _normalize_gusset_faces,
                "d1": _positive("length"),
                "d2": _positive("length"),
                "d3": _positive("length"),
                "angle": _positive("angle"),
                "thickness": _positive("length"),
                "chamfer": _positive("length"),
            },
        ),
        "weld_bead": OpSpec(
            name="weld_bead",
            model=WeldBeadOp,
            produces="feature",
            compile=_compile_weld_bead,
            result_key="feature",
            summary="Weld bead between two face sets (faces + second_faces) or along edges, "
            "continuous or intermittent (sides: both and intermittent are not applied on 2023).",
            doc_types=_PART,
            fields={"size": "length"},
            selectors={"faces": "faces", "second_faces": "faces", "edges": "edges"},
            normalize={"size": _positive("length"), "intermittent": _normalize_intermittent},
        ),
    }


__all__ = ["CORNER_KINDS", "GROUP_KEYS", "MIRRORS", "specs"]
