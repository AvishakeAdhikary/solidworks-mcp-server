"""Surface ops: ``surface``, ``surface_edit`` and ``thicken``.

``surface`` (one op, a ``type`` of extrude, revolve, sweep, loft, boundary, fill, planar,
offset, ruled, radiate, mid, flatten, freeform, parting or from_mesh) calls
:func:`..ops.surfaces.create_surface`; ``surface_edit`` (trim, untrim, extend, knit,
delete_face, replace_face, delete_hole or cut) calls :func:`..ops.surfaces.edit_surface`;
``thicken`` calls :func:`..ops.surfaces.thicken`. A surface fillet is the ``fillet`` op with
face selections.

Each type takes only its own fields and rejects the rest at plan time, as ``curve`` does.
Sketches, curves, planes and surface features are names or plan ids (:class:`RefName`; a name
already in the model passes through). Faces, edges and bodies are selectors in the
``any_faces`` / ``any_edges`` / ``bodies`` index spaces, so they reach sheet bodies; a
``fill`` surface's ``segments`` is a list of segment selectors, each with ``of: <sketch id>``,
resolved to ``{"sketch": <tree name>, "segments": [i, ...]}``. Lengths convert to metres and
angles stay in degrees.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import StrictBool, StrictStr, model_validator

from ..ops import surfaces
from .errors import DslError, join_path
from .ir import FeatureNode
from .nested import WithSelectors, selector
from .ops_weldments import _positive
from .registry import _PART, CompileState, OpSpec
from .schema import Expr, FeatureBase, SelectorSpec
from .steps import OpCall, RefName, SelectorArg

SurfaceType = Literal[tuple(surfaces.SURFACE_TYPES)]  # type: ignore[valid-type]
EditType = Literal[tuple(surfaces.EDIT_TYPES)]  # type: ignore[valid-type]
#: Words that need a target the contract has no argument for (a vertex, a point, a vector) are
#: left out, so a plan using one is refused with the list of the words that work.
END_WORDS = tuple(w for w in surfaces.END_CONDITIONS if not w.startswith("up_to"))
RULED_WORDS = tuple(w for w in surfaces.RULED_KINDS if not w.endswith("_to_vector"))
EXTEND_END_WORDS = tuple(w for w in surfaces.EXTEND_ENDS if not w.startswith("up_to"))
EndCondition = Literal[END_WORDS]  # type: ignore[valid-type]
RuledKind = Literal[RULED_WORDS]  # type: ignore[valid-type]
ExtendEnd = Literal[EXTEND_END_WORDS]  # type: ignore[valid-type]
ExtendKind = Literal[tuple(surfaces.EXTEND_KINDS)]  # type: ignore[valid-type]
TrimKind = Literal[tuple(surfaces.TRIM_KINDS)]  # type: ignore[valid-type]
ThickenSide = Literal[tuple(surfaces.THICKEN_SIDES)]  # type: ignore[valid-type]
Curvature = Literal["contact", "tangent", "curvature"]

#: Types SolidWorks exposes through its API only in some versions.
API_DEPENDENT = ("freeform", "parting", "from_mesh")

#: The fields each surface type takes; anything else is rejected at plan time.
SURFACE_FIELDS: dict[str, frozenset[str]] = {
    "extrude": frozenset({"sketch", "depth", "end", "both_directions", "reverse"}),
    "revolve": frozenset({"sketch", "axis", "angle"}),
    "sweep": frozenset({"profiles", "path", "guides"}),
    "loft": frozenset({"profiles", "guides"}),
    "boundary": frozenset({"profiles", "guides"}),
    "fill": frozenset({"edges", "segments", "curvature", "merge"}),
    "planar": frozenset({"sketch", "edges"}),
    "offset": frozenset({"faces", "distance", "reverse"}),
    "ruled": frozenset({"edges", "distance", "ruled_kind", "angle", "reverse"}),
    "radiate": frozenset({"edges", "plane", "distance", "reverse"}),
    "mid": frozenset({"faces"}),
    "flatten": frozenset({"faces", "edges"}),
    "freeform": frozenset({"faces", "bodies"}),
    "parting": frozenset({"plane", "faces", "bodies"}),
    "from_mesh": frozenset({"file_path"}),
}
#: The fields each surface type needs (``extrude``'s depth and the "or" rules are checked apart).
SURFACE_REQUIRED: dict[str, tuple[str, ...]] = {
    "extrude": ("sketch",),
    "revolve": ("sketch",),
    "sweep": ("profiles", "path"),
    "loft": ("profiles",),
    "boundary": ("profiles",),
    "fill": (),
    "planar": (),
    "offset": ("faces",),
    "ruled": ("edges", "distance"),
    "radiate": ("edges", "plane", "distance"),
    "mid": ("faces",),
    "flatten": ("faces",),
    "freeform": ("faces",),
    "parting": ("plane",),
    "from_mesh": ("file_path",),
}
_SURFACE_VALUE_FIELDS = tuple(sorted(set().union(*SURFACE_FIELDS.values())))
#: Profile counts: (minimum, maximum or None).
PROFILE_COUNTS = {"sweep": (1, 1), "loft": (2, None), "boundary": (2, None)}

#: The fields each edit type takes, and those it needs.
EDIT_FIELDS: dict[str, frozenset[str]] = {
    "trim": frozenset({"trim_kind", "tool", "tool_bodies", "bodies", "keep_faces"}),
    "untrim": frozenset({"faces", "edges", "distance"}),
    "extend": frozenset({"edges", "faces", "extend_end", "distance", "extend_kind"}),
    "knit": frozenset({"bodies", "try_solid", "gap"}),
    "delete_face": frozenset({"faces", "fill"}),
    "replace_face": frozenset({"faces", "replacement_faces"}),
    "delete_hole": frozenset({"edges"}),
    "cut": frozenset({"tool", "tool_bodies", "reverse"}),
}
EDIT_REQUIRED: dict[str, tuple[str, ...]] = {
    "trim": ("keep_faces",),
    "untrim": (),
    "extend": (),
    "knit": ("bodies",),
    "delete_face": ("faces",),
    "replace_face": ("faces", "replacement_faces"),
    "delete_hole": ("edges",),
    "cut": (),
}
_EDIT_VALUE_FIELDS = tuple(sorted(set().union(*EDIT_FIELDS.values())))

#: Selector fields of ``surface`` and ``surface_edit``, and the index space each resolves in.
SURFACE_SELECTORS = {"faces": "any_faces", "edges": "any_edges", "bodies": "bodies"}
EDIT_SELECTORS = {
    "bodies": "bodies",
    "faces": "any_faces",
    "edges": "any_edges",
    "tool_bodies": "bodies",
    "keep_faces": "any_faces",
    "replacement_faces": "any_faces",
}
THICKEN_SELECTORS = {"bodies": "bodies", "faces": "any_faces"}


# ---------------------------------------------------------------------------
# shared validation
# ---------------------------------------------------------------------------


def _need(given: set[str], what: str, *names: str) -> None:
    missing = [n for n in names if n not in given]
    if missing:
        raise ValueError(f"{what} needs {', '.join(missing)}")


def _exactly_one(given: set[str], what: str, *names: str) -> None:
    found = [n for n in names if n in given]
    if not found:
        raise ValueError(f"{what} needs {' or '.join(names)}")
    if len(found) > 1:
        raise ValueError(f"{what} takes {' or '.join(names)}, not both")


def _stray(given: set[str], takes: frozenset[str], what: str) -> None:
    stray = sorted(given - takes)
    if stray:
        raise ValueError(
            f"{', '.join(stray)} {'does' if len(stray) == 1 else 'do'} not apply to {what}; "
            f"it takes {', '.join(sorted(takes))}"
        )


def _names(values: list[str] | None, field: str) -> None:
    if values is not None and (not values or not all(values)):
        raise ValueError(f"{field} lists names or plan ids, at least one, none empty")


def _count_ok(spec, minimum: int, field: str) -> None:
    """A selector with a fixed count below ``minimum`` can never match enough."""
    count = getattr(spec, "count", None)
    if isinstance(count, int) and not isinstance(count, bool) and count < minimum:
        raise ValueError(f"{field} needs at least {minimum} bodies; use count: all or count: {minimum}")


# ---------------------------------------------------------------------------
# surface
# ---------------------------------------------------------------------------


class SurfaceOp(FeatureBase):
    op: Literal["surface"]
    type: SurfaceType
    #: ``extrude`` / ``revolve`` / ``planar``: the id (or name) of the sketch.
    sketch: StrictStr | None = None
    #: ``sweep`` (one) / ``loft`` / ``boundary``: ids or names of sketches or curves.
    profiles: list[StrictStr] | None = None
    #: ``sweep``: the path, a sketch or curve id or name.
    path: StrictStr | None = None
    #: ``sweep`` / ``loft`` guide curves; for ``boundary`` the second direction.
    guides: list[StrictStr] | None = None
    #: ``revolve``: an axis or line name; omit for the sketch's centerline.
    axis: StrictStr | None = None
    #: ``revolve`` (default 360) and ``ruled`` taper: degrees.
    angle: Expr | None = None
    depth: Expr | None = None
    #: ``extrude``: ``blind`` (default) or ``mid_plane``.
    end: EndCondition | None = None
    both_directions: StrictBool | None = None
    reverse: StrictBool | None = None
    #: ``offset`` / ``mid`` / ``flatten`` / ``freeform`` / ``parting``: faces, solid or surface.
    faces: SelectorSpec | None = None
    #: ``fill`` / ``planar`` / ``ruled`` / ``radiate`` / ``flatten``: edges, solid or surface.
    edges: SelectorSpec | None = None
    #: ``fill``: a list of sketch-segment selectors, each with ``of: <sketch id>``.
    segments: list[dict[str, Any]] | None = None
    #: ``freeform`` / ``parting``: bodies.
    bodies: SelectorSpec | None = None
    #: ``offset`` (0 = copy), ``ruled`` and ``radiate``: the distance.
    distance: Expr | None = None
    #: ``radiate`` direction reference; ``parting`` plane.
    plane: StrictStr | None = None
    ruled_kind: RuledKind | None = None
    curvature: Curvature | None = None
    merge: StrictBool | None = None
    #: ``from_mesh``: the mesh file.
    file_path: StrictStr | None = None

    @model_validator(mode="after")
    def _needs(self):
        given = {n for n in _SURFACE_VALUE_FIELDS if getattr(self, n) is not None}
        what = f"a {self.type} surface"
        _stray(given, SURFACE_FIELDS[self.type], what)
        _need(given, what, *SURFACE_REQUIRED[self.type])
        _names(self.profiles, "profiles")
        _names(self.guides, "guides")
        if "file_path" in given and not self.file_path:
            raise ValueError("file_path names the mesh file")
        _SURFACE_CHECKS.get(self.type, _no_check)(self, given)
        return self


def _no_check(model, given: set[str]) -> None:
    return None


def _check_extrude(model, given: set[str]) -> None:
    _need(given, "an extrude surface", "depth")
    if model.end == "mid_plane" and model.both_directions:
        raise ValueError("mid_plane already extrudes both ways; drop both_directions")


def _check_profiled(model, given: set[str]) -> None:
    low, high = PROFILE_COUNTS[model.type]
    count = len(model.profiles)
    if count < low or (high is not None and count > high):
        want = f"exactly {low}" if low == high else f"at least {low}"
        raise ValueError(f"a {model.type} surface takes {want} profile(s) in profiles, got {count}")


def _check_fill(model, given: set[str]) -> None:
    if not given & {"edges", "segments"}:
        raise ValueError("a fill surface needs edges and/or segments (a closed boundary)")
    if model.segments is not None and not model.segments:
        raise ValueError("segments lists at least one selector, e.g. [{of: Boundary_Sketch}]")


def _check_planar(model, given: set[str]) -> None:
    _exactly_one(given, "a planar surface", "sketch", "edges")


_SURFACE_CHECKS = {
    "extrude": _check_extrude,
    "sweep": _check_profiled,
    "loft": _check_profiled,
    "boundary": _check_profiled,
    "fill": _check_fill,
    "planar": _check_planar,
}


def _normalize_segments(raw, convert, path):
    """``segments``: one selector per item, each naming its sketch (``of``)."""
    values: list[dict] = []
    found: dict = {}
    for index, item in enumerate(raw):
        where = join_path(path, index)
        spec = item
        if isinstance(spec, dict) and "count" not in spec:
            spec = {**spec, "count": "all"}  # an item is a set of segments
        sel = selector("segments", spec, convert, where)
        if not sel.of:
            raise DslError(
                "DSL_SELECTOR_INVALID",
                "A fill surface's segments selector needs of: <sketch id>.",
                hint="segments: [{of: Boundary_Sketch}] takes every segment of that sketch.",
                path=where,
            )
        key = f"segments.{index}"
        found[key] = sel
        values.append({"selector": key, "of": sel.of})
    return WithSelectors(values, found)


def _angle_range(raw, convert, path):
    value = convert(raw, "angle", path)
    if isinstance(raw, bool) or not 0 < value <= 360:
        raise DslError(
            "DSL_SCHEMA_INVALID", f"angle must be above 0 and at most 360 degrees, got {raw!r}.", path=path
        )
    return value


def _refuse(node: FeatureNode, field: str, message: str) -> DslError:
    return DslError("DSL_SCHEMA_INVALID", message, path=join_path("features", node.position, field))


def _check_surface_values(node: FeatureNode) -> None:
    """Value checks that depend on the type (parameters are numbers by now)."""
    a = node.args
    kind = a["type"]
    if kind in ("ruled", "radiate") and not a["distance"] > 0:
        raise _refuse(node, "distance", f"a {kind} surface needs a distance above 0.")
    if kind == "ruled" and a.get("angle") is not None and a["angle"] >= 180:
        raise _refuse(node, "angle", "a ruled surface's angle is below 180 degrees.")


def _surface_refs(a) -> list[str]:
    """Names that are plan ids or existing tree names: they order the plan."""
    names = [a.get(n) for n in ("sketch", "path", "axis", "plane")]
    return [n for n in [*names, *(a.get("profiles") or ()), *(a.get("guides") or ())] if n]


def _compile_surface(node: FeatureNode, state: CompileState):
    a = node.args
    sel = node.selectors
    _check_surface_values(node)

    def many(name: str):
        return SelectorArg(name, many=True) if name in sel else None

    def ref(name: str):
        return RefName(a[name]) if a.get(name) else None

    kwargs = {
        "surface_type": a["type"],
        "sketch": ref("sketch"),
        "profiles": [RefName(n) for n in a["profiles"]] if a.get("profiles") else None,
        "path": ref("path"),
        "guides": [RefName(n) for n in a["guides"]] if a.get("guides") else None,
        "axis": ref("axis"),
        "angle": a.get("angle"),
        "depth": a.get("depth"),
        "end": a.get("end"),
        "both_directions": a.get("both_directions"),
        "reverse": a.get("reverse"),
        "faces": many("faces"),
        "edges": many("edges"),
        "segments": [
            {"sketch": RefName(g["of"]), "segments": SelectorArg(g["selector"], many=True)}
            for g in a.get("segments") or ()
        ]
        or None,
        "bodies": many("bodies"),
        "distance": a.get("distance"),
        "plane": ref("plane"),
        "ruled_kind": a.get("ruled_kind"),
        "curvature": a.get("curvature"),
        "merge": a.get("merge"),
        "file_path": a.get("file_path"),
        "unit": "m",
    }
    return [OpCall("surfaces.create_surface", kwargs)], 0


_UNSUPPORTED = "only where SolidWorks exposes an API; may fail with UNSUPPORTED_CAPABILITY"
_SURFACE_VARIANTS = {
    "extrude": "sketch, depth (required); end (blind | mid_plane), both_directions, reverse",
    "revolve": "sketch (required); axis (a name; omit for the sketch's centerline), angle (default 360)",
    "sweep": "profiles (exactly one sketch or curve), path (sketch or curve): both required; guides",
    "loft": "profiles (two or more sketches or curves, required); guides",
    "boundary": "profiles (two or more, direction 1, required); guides (direction 2)",
    "fill": "edges and/or segments (a closed boundary, one required; segments: [{of: <sketch id>}]); "
    "curvature (contact | tangent | curvature), merge",
    "planar": "sketch or edges (a closed planar boundary: one of them)",
    "offset": "faces (required); distance (0 = copy), reverse",
    "ruled": "edges, distance (required, above 0); ruled_kind (tangent | normal | sweep), angle, reverse"
    "; best-effort: SolidWorks 2023 created none in testing",
    "radiate": "edges, plane (direction reference), distance (all required); reverse",
    "mid": "faces (pairs of opposed faces, required); SolidWorks mid-surfaces the whole body of the faces",
    "flatten": "faces (required); edges (the fixed edge or vertex)",
    "freeform": f"faces (required); bodies ({_UNSUPPORTED})",
    "parting": f"plane (required); faces, bodies ({_UNSUPPORTED})",
    "from_mesh": f"file_path (the mesh file, required) ({_UNSUPPORTED})",
}


# ---------------------------------------------------------------------------
# surface_edit
# ---------------------------------------------------------------------------


class SurfaceEditOp(FeatureBase):
    op: Literal["surface_edit"]
    type: EditType
    #: ``knit``: the sheet bodies to sew (``type: sheet, count: all``); ``trim`` mutual: the bodies.
    bodies: SelectorSpec | None = None
    #: ``untrim`` / ``extend`` / ``delete_face`` / ``replace_face``: the faces.
    faces: SelectorSpec | None = None
    #: ``untrim`` / ``extend`` / ``delete_hole``: the edges.
    edges: SelectorSpec | None = None
    #: ``trim`` (standard) / ``cut``: the cutting plane, sketch or surface, an id or a name.
    tool: StrictStr | None = None
    #: ``trim`` (standard) / ``cut``: the cutting surface bodies.
    tool_bodies: SelectorSpec | None = None
    #: ``trim``: the faces to keep.
    keep_faces: SelectorSpec | None = None
    trim_kind: TrimKind | None = None
    #: ``untrim`` and ``extend`` (the extension length).
    distance: Expr | None = None
    extend_end: ExtendEnd | None = None
    extend_kind: ExtendKind | None = None
    #: ``replace_face``: the sheet faces that take the place.
    replacement_faces: SelectorSpec | None = None
    #: ``knit``: make a solid when the result is closed.
    try_solid: StrictBool | None = None
    #: ``knit``: the gap to close, a length.
    gap: Expr | None = None
    #: ``delete_face``: patch the hole.
    fill: StrictBool | None = None
    reverse: StrictBool | None = None

    @model_validator(mode="after")
    def _needs(self):
        given = {n for n in _EDIT_VALUE_FIELDS if getattr(self, n) is not None}
        what = f"a {self.type} edit"
        if self.type == "trim":
            _stray(given, EDIT_FIELDS["trim"] - _trim_excluded(self), what)
        else:
            _stray(given, EDIT_FIELDS[self.type], what)
        _need(given, what, *EDIT_REQUIRED[self.type])
        _EDIT_CHECKS.get(self.type, _no_check)(self, given)
        return self


def _trim_excluded(model) -> frozenset[str]:
    """A standard trim has no ``bodies``; a mutual trim has no tool."""
    if model.trim_kind == "mutual":
        return frozenset({"tool", "tool_bodies"})
    return frozenset({"bodies"})


def _check_trim(model, given: set[str]) -> None:
    if model.trim_kind == "mutual":
        _need(given, "a mutual trim", "bodies")
        _count_ok(model.bodies, 2, "bodies")
    else:
        _exactly_one(given, "a standard trim", "tool", "tool_bodies")


def _check_untrim(model, given: set[str]) -> None:
    _exactly_one(given, "an untrim edit", "faces", "edges")


def _check_extend(model, given: set[str]) -> None:
    _exactly_one(given, "an extend edit", "edges", "faces")
    _need(given, "an extend edit by distance", "distance")


def _check_knit(model, given: set[str]) -> None:
    _count_ok(model.bodies, 2, "bodies")


def _check_cut(model, given: set[str]) -> None:
    _exactly_one(given, "a cut edit", "tool", "tool_bodies")


_EDIT_CHECKS = {
    "trim": _check_trim,
    "untrim": _check_untrim,
    "extend": _check_extend,
    "knit": _check_knit,
    "cut": _check_cut,
}


def _edit_refs(a) -> list[str]:
    return [a["tool"]] if a.get("tool") else []


def _compile_surface_edit(node: FeatureNode, state: CompileState):
    a = node.args
    sel = node.selectors

    def many(name: str):
        return SelectorArg(name, many=True) if name in sel else None

    kwargs = {
        "edit_type": a["type"],
        "bodies": many("bodies"),
        "faces": many("faces"),
        "edges": many("edges"),
        "tool": RefName(a["tool"]) if a.get("tool") else None,
        "tool_bodies": many("tool_bodies"),
        "keep_faces": many("keep_faces"),
        "trim_kind": a.get("trim_kind"),
        "distance": a.get("distance"),
        "extend_end": a.get("extend_end"),
        "extend_kind": a.get("extend_kind"),
        "replacement_faces": many("replacement_faces"),
        "try_solid": a.get("try_solid"),
        "gap": a.get("gap"),
        "fill": a.get("fill"),
        "reverse": a.get("reverse"),
        "unit": "m",
    }
    return [OpCall("surfaces.edit_surface", kwargs)], 0


_EDIT_VARIANTS = {
    "trim": "keep_faces (required); trim_kind standard (default: tool = a plane, sketch or surface id or "
    "name, or tool_bodies) | mutual (bodies, two or more); best-effort: SolidWorks 2023 created "
    "none in testing; prefer surface_edit cut or delete_face",
    "untrim": "faces or edges (one of them); distance; best-effort: SolidWorks 2023 created none in testing",
    "extend": "edges or faces (one of them); distance (required); extend_kind (same_surface | linear)",
    "knit": "bodies (two or more sheet bodies, required); try_solid, gap",
    "delete_face": "faces (required); fill (patch the hole)",
    "replace_face": "faces (to replace), replacement_faces (sheet faces): both required",
    "delete_hole": "edges (one edge of each hole in a sheet body, required)",
    "cut": "tool (a surface id or name) or tool_bodies (the cutting surface); reverse",
}


# ---------------------------------------------------------------------------
# thicken
# ---------------------------------------------------------------------------


class ThickenOp(FeatureBase):
    op: Literal["thicken"]
    #: The sheet bodies to thicken (``type: sheet``), or...
    bodies: SelectorSpec | None = None
    #: ...faces of a sheet body.
    faces: SelectorSpec | None = None
    thickness: Expr
    #: ``side1`` (along the face normal: outward on an extruded or revolved cylinder, as verified
    #: on 2023), ``side2`` (the opposite way) or ``both`` (centred).
    side: ThickenSide = "side1"
    #: Make a thickened cut instead of a boss.
    cut: StrictBool = False
    #: Make a solid from a closed (knit) sheet body, filling its volume.
    fill_volume: StrictBool | None = None
    merge: StrictBool | None = None

    @model_validator(mode="after")
    def _needs(self):
        if (self.bodies is None) == (self.faces is None):
            raise ValueError("give bodies or faces, one of them")
        return self


def _compile_thicken(node: FeatureNode, state: CompileState):
    a = node.args
    sel = node.selectors
    kwargs = {
        "bodies": SelectorArg("bodies", many=True) if "bodies" in sel else None,
        "faces": SelectorArg("faces", many=True) if "faces" in sel else None,
        "thickness": a["thickness"],
        "side": a["side"],
        "cut": a["cut"],
        "fill_volume": a.get("fill_volume"),
        "merge": a.get("merge"),
        "unit": "m",
    }
    return [OpCall("surfaces.thicken", kwargs)], 0


# ---------------------------------------------------------------------------
# specs
# ---------------------------------------------------------------------------


def specs() -> dict:
    return {
        "surface": OpSpec(
            name="surface",
            model=SurfaceOp,
            produces="feature",
            compile=_compile_surface,
            result_key="feature",
            summary="Surface body: extrude, revolve, sweep, loft, boundary, fill, planar, offset, ruled, "
            "radiate, mid-surface or flatten (freeform, parting and from_mesh only where SolidWorks "
            "exposes an API). Edit with surface_edit; make a solid with thicken.",
            doc_types=_PART,
            fields={"angle": "angle", "depth": "length", "distance": "length"},
            selectors=SURFACE_SELECTORS,
            normalize={
                "segments": _normalize_segments,
                "angle": _angle_range,
                "depth": _positive("length"),
                "distance": _positive("length", allow_zero=True),
            },
            soft_refs=_surface_refs,
            variants=_SURFACE_VARIANTS,
        ),
        "surface_edit": OpSpec(
            name="surface_edit",
            model=SurfaceEditOp,
            produces="feature",
            compile=_compile_surface_edit,
            result_key="feature",
            summary="Edit surface bodies: trim, untrim, extend, knit (sew), delete or replace faces, "
            "delete holes, or cut a solid with a surface.",
            doc_types=_PART,
            fields={"distance": "length", "gap": "length"},
            selectors=EDIT_SELECTORS,
            normalize={
                "distance": _positive("length"),
                "gap": _positive("length", allow_zero=True),
            },
            soft_refs=_edit_refs,
            variants=_EDIT_VARIANTS,
        ),
        "thicken": OpSpec(
            name="thicken",
            model=ThickenOp,
            produces="feature",
            compile=_compile_thicken,
            result_key="feature",
            summary="Thicken a sheet body (or faces of one) into a solid, or cut with the thickness "
            "(cut: true); fill_volume makes a solid from a closed knit body.",
            doc_types=_PART,
            fields={"thickness": "length"},
            selectors=THICKEN_SELECTORS,
            normalize={"thickness": _positive("length")},
        ),
    }


__all__ = ["EDIT_FIELDS", "EDIT_REQUIRED", "SURFACE_FIELDS", "SURFACE_REQUIRED", "specs"]
