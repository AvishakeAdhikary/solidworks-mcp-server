"""Semantic face and edge selectors, and a pure matcher for them.

A selector names geometry by meaning instead of by index::

    on: {of: base, select: top}                   # the top face of feature "base"
    up_to: {of: boss, select: "+Z"}
    edges: {of: base, select: top, count: all}    # every edge on the top face's level
    edges: {of: base, type: circular, radius: 4mm, count: all}
    on: {index: 7}                                # the stable index fallback

The matcher works on the same geometry dicts ``analyze_model`` reports
(:func:`~solidworks_mcp.com.selection.face_geometry` / ``edge_geometry``), so it
is plain Python and unit-tested without SolidWorks. At run time the runner reads
the candidate entities on the STA thread, calls :func:`match`, and hands the
winning **stable indices** to the existing ops.

Direction words follow SolidWorks' standard views: ``top`` = +Y,
``bottom`` = -Y, ``front`` = +Z, ``back`` = -Z, ``right`` = +X, ``left`` = -X.

When a selector would match several entities and ``count`` asks for one, that
is an error (``FACE_SELECTION_AMBIGUOUS`` / ``EDGE_SELECTION_AMBIGUOUS``) that
lists the candidates, never a silent first pick.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..com.selection import matches_axis
from .errors import DslError

AXES: dict[str, tuple[float, float, float]] = {
    "+X": (1.0, 0.0, 0.0),
    "-X": (-1.0, 0.0, 0.0),
    "+Y": (0.0, 1.0, 0.0),
    "-Y": (0.0, -1.0, 0.0),
    "+Z": (0.0, 0.0, 1.0),
    "-Z": (0.0, 0.0, -1.0),
}
DIRECTION_WORDS = {
    "top": "+Y",
    "bottom": "-Y",
    "front": "+Z",
    "back": "-Z",
    "right": "+X",
    "left": "-X",
}
SIZE_WORDS = {"largest", "smallest"}
FACE_TYPES = {"planar", "cylindrical"}
EDGE_TYPES = {"straight", "circular"}
BODY_TYPES = {"solid", "sheet"}

#: Selector kinds. ``faces``/``edges`` resolve over solid bodies (the stable index
#: space every existing tool uses); the others were added for surfaces, weldments
#: and curves and resolve in their own spaces (see :mod:`solidworks_mcp.execution.resolve`).
FACE_KINDS = frozenset({"faces", "any_faces"})
EDGE_KINDS = frozenset({"edges", "any_edges", "segments"})
KINDS = FACE_KINDS | EDGE_KINDS | {"bodies"}
NOUNS = {
    "faces": "face",
    "any_faces": "face",
    "edges": "edge",
    "any_edges": "edge",
    "segments": "sketch segment",
    "bodies": "body",
}

#: Parallelism tolerance (1 - cos of the allowed angle, about 11 degrees).
AXIS_TOLERANCE = 0.02
#: Positions closer than this (metres) are "the same level".
POSITION_TOLERANCE = 1e-6
#: Relative tolerance for radius and size ties.
RELATIVE_TOLERANCE = 1e-3
MAX_LISTED_CANDIDATES = 6


@dataclass(frozen=True)
class Selector:
    """A validated, unit-resolved selector (lengths in metres)."""

    kind: str  # "faces" or "edges"
    of: str | None = None
    pick: str | None = None  # an AXES key, "largest" or "smallest"
    type: str | None = None
    axis: tuple[float, float, float] | None = None
    near: tuple[float, float, float] | None = None
    radius: float | None = None
    index: int | None = None
    count: str | int = "one"

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}

    @property
    def ambiguity_code(self) -> str:
        if self.kind in FACE_KINDS:
            return "FACE_SELECTION_AMBIGUOUS"
        if self.kind == "bodies":
            return "BODY_SELECTION_AMBIGUOUS"
        return "EDGE_SELECTION_AMBIGUOUS"

    @property
    def noun(self) -> str:
        return NOUNS.get(self.kind, self.kind.rstrip("s"))


def resolve_axis(word: str, path: str) -> tuple[float, float, float]:
    """``"top"``/``"+Y"``/``"y"`` -> a unit vector."""
    key = str(word).strip()
    key = DIRECTION_WORDS.get(key.lower(), key).upper()
    if key in {"X", "Y", "Z"}:
        key = "+" + key
    if key not in AXES:
        raise DslError(
            "DSL_SELECTOR_INVALID",
            f"Unknown direction {word!r}.",
            hint="Use +X -X +Y -Y +Z -Z, or top bottom front back left right.",
            path=path,
        )
    return AXES[key]


def build(kind: str, spec: dict, *, near=None, radius=None, path: str = "") -> Selector:
    """Validate a selector mapping (already schema-checked) into a :class:`Selector`.

    ``near`` and ``radius`` arrive already converted to metres by the normalizer.
    """
    pick = None
    raw_pick = spec.get("select")
    if raw_pick is not None:
        word = str(raw_pick).strip().lower()
        if word in SIZE_WORDS:
            pick = word
        else:
            axis = resolve_axis(raw_pick, f"{path}.select")
            pick = next(name for name, vec in AXES.items() if vec == axis)

    entity_type = spec.get("type")
    if kind in FACE_KINDS:
        allowed_types = FACE_TYPES
    elif kind == "bodies":
        allowed_types = BODY_TYPES
    else:
        allowed_types = EDGE_TYPES
    if entity_type is not None and entity_type not in allowed_types:
        raise DslError(
            "DSL_SELECTOR_INVALID",
            f"type {entity_type!r} does not apply to {kind}.",
            hint=f"Use one of: {', '.join(sorted(allowed_types))}.",
            path=f"{path}.type",
        )

    axis_key = "normal" if kind in FACE_KINDS else "direction"
    other_key = "direction" if kind in FACE_KINDS else "normal"
    if kind == "bodies" and (spec.get("normal") is not None or spec.get("direction") is not None):
        raise DslError(
            "DSL_SELECTOR_INVALID",
            "normal/direction do not apply to bodies.",
            hint="Pick bodies with of, near, type (solid|sheet), select or index.",
            path=path,
        )
    if spec.get(other_key) is not None:
        raise DslError(
            "DSL_SELECTOR_INVALID",
            f"'{other_key}' does not apply to {kind}; use '{axis_key}'.",
            path=f"{path}.{other_key}",
        )
    axis = resolve_axis(spec[axis_key], f"{path}.{axis_key}") if spec.get(axis_key) is not None else None

    index = spec.get("index")
    if index is not None:
        # A segment index counts within its sketch, so segments keep ``of``.
        keys = ("select", "type", "normal", "direction", "near", "radius")
        others = [k for k in (keys if kind == "segments" else ("of", *keys)) if spec.get(k)]
        if others:
            raise DslError(
                "DSL_SELECTOR_INVALID",
                f"index cannot be combined with {', '.join(others)}.",
                hint="index is the stable-index fallback from analyze_model; use it alone.",
                path=path,
            )
        if index < 0:
            raise DslError("DSL_SELECTOR_INVALID", "index must be 0 or more.", path=f"{path}.index")

    count = spec.get("count", "one")
    if isinstance(count, int) and not isinstance(count, bool) and count < 1:
        raise DslError("DSL_SELECTOR_INVALID", "count must be at least 1.", path=f"{path}.count")

    selector = Selector(
        kind=kind,
        of=spec.get("of"),
        pick=pick,
        type=entity_type,
        axis=axis,
        near=tuple(near) if near is not None else None,
        radius=radius,
        index=index,
        count=count,
    )
    if index is None and not any((selector.of, pick, entity_type, axis, near, radius is not None)):
        raise DslError(
            "DSL_SELECTOR_INVALID",
            "The selector names nothing to select.",
            hint="Give at least one of of, select, type, normal/direction, near, radius, or index.",
            path=path,
        )
    return selector


# ---------------------------------------------------------------------------
# Pure matching
# ---------------------------------------------------------------------------


def _dot(a, b) -> float:
    return sum(a[i] * b[i] for i in range(3))


def _unit(vector) -> list[float] | None:
    length = math.sqrt(sum(v * v for v in vector))
    return [v / length for v in vector] if length else None


def _position(geometry: dict) -> list[float] | None:
    return geometry.get("point") or geometry.get("mid") or geometry.get("start")


def _edge_points(geometry: dict) -> list[list[float]]:
    points = [geometry[key] for key in ("start", "end", "mid") if geometry.get(key)]
    circle = geometry.get("circle")
    if circle and circle.get("center"):
        points.append(circle["center"])
    return points


def _radius_of(geometry: dict) -> float | None:
    if geometry.get("radius") is not None:
        return geometry["radius"]
    circle = geometry.get("circle")
    return circle.get("radius") if circle else None


def _type_ok(selector: Selector, geometry: dict) -> bool:
    if selector.type == "planar":
        return bool(geometry.get("planar"))
    if selector.type == "cylindrical":
        return bool(geometry.get("cylindrical"))
    if selector.type == "circular":
        return bool(geometry.get("circle"))
    if selector.type == "straight":
        return not geometry.get("circle") and bool(geometry.get("start") and geometry.get("end"))
    if selector.type in BODY_TYPES:
        return geometry.get("body_type") == selector.type
    return True


def _axis_ok(selector: Selector, geometry: dict) -> bool:
    if selector.axis is None:
        return True
    if selector.kind in FACE_KINDS:
        normal = geometry.get("normal")
        if not normal:
            return False
        unit = _unit(normal)
        return unit is not None and _dot(unit, selector.axis) >= 1.0 - AXIS_TOLERANCE  # signed
    return matches_axis(geometry, "edges", list(selector.axis), AXIS_TOLERANCE)  # either sense


def _radius_ok(selector: Selector, geometry: dict) -> bool:
    if selector.radius is None:
        return True
    radius = _radius_of(geometry)
    if radius is None:
        return False
    return abs(radius - selector.radius) <= max(1e-9, RELATIVE_TOLERANCE * selector.radius)


def _extreme_along(selector: Selector, candidates: list[tuple[int, dict]]) -> list[tuple[int, dict]]:
    """Faces facing ``pick`` at the outermost level, or edges lying entirely on that level."""
    axis = AXES[selector.pick]
    if selector.kind == "bodies":
        scored = [(i, g, _dot(g["point"], axis)) for i, g in candidates if g.get("point")]
        if not scored:
            return []
        level = max(score for *_, score in scored)
        return [(i, g) for i, g, score in scored if level - score <= POSITION_TOLERANCE]
    if selector.kind in FACE_KINDS:
        facing = [
            (i, g)
            for i, g in candidates
            if g.get("normal") and (u := _unit(g["normal"])) and _dot(u, axis) >= 1.0 - AXIS_TOLERANCE
        ]
        scored = [(i, g, _dot(_position(g), axis)) for i, g in facing if _position(g)]
        if not scored:
            return []
        level = max(score for *_, score in scored)
        return [(i, g) for i, g, score in scored if level - score <= POSITION_TOLERANCE]

    scored = []
    for i, g in candidates:
        points = _edge_points(g)
        if points:
            projections = [_dot(p, axis) for p in points]
            scored.append((i, g, min(projections), max(projections)))
    if not scored:
        return []
    level = max(high for *_, high in scored)
    return [(i, g) for i, g, low, _high in scored if level - low <= POSITION_TOLERANCE]


def _by_size(selector: Selector, candidates: list[tuple[int, dict]]) -> list[tuple[int, dict]]:
    if selector.kind == "bodies":
        sized = [(i, g, g.get("volume", g.get("area"))) for i, g in candidates]
        sized = [(i, g, s) for i, g, s in sized if s is not None]
    else:
        key = "area" if selector.kind in FACE_KINDS else "length"
        sized = [(i, g, g[key]) for i, g in candidates if g.get(key) is not None]
    if not sized:
        return []
    target = max(s for *_, s in sized) if selector.pick == "largest" else min(s for *_, s in sized)
    tolerance = max(1e-12, abs(target) * RELATIVE_TOLERANCE)
    return [(i, g) for i, g, s in sized if abs(s - target) <= tolerance]


def _nearest(selector: Selector, candidates: list[tuple[int, dict]]) -> list[tuple[int, dict]]:
    def distance(geometry):
        point = _position(geometry)
        if point is None:
            return math.inf
        return math.sqrt(sum((point[k] - selector.near[k]) ** 2 for k in range(3)))

    scored = [(i, g, distance(g)) for i, g in candidates]
    finite = [d for *_, d in scored if math.isfinite(d)]
    if not finite:
        return []
    best = min(finite)
    return [(i, g) for i, g, d in scored if d - best <= POSITION_TOLERANCE]


def _summary(index: int, geometry: dict) -> dict:
    item: dict = {"i": index}
    for key in ("normal", "point", "mid", "area", "length", "radius"):
        if geometry.get(key) is not None:
            item[key] = geometry[key]
    if geometry.get("circle", {}).get("radius") is not None:
        item["radius"] = geometry["circle"]["radius"]
    return item


_ANALYSIS = {"any_faces": "faces", "any_edges": "edges"}


def match(selector: Selector, candidates: list[tuple[int, dict]], *, label: str = "") -> list[int]:
    """Stable indices the selector picks from ``candidates``.

    Args:
        selector: The selector.
        candidates: ``(stable_index, geometry)`` pairs. With ``of``, only the
            entities of that feature; otherwise every entity of the part.
        label: Where the selector came from, for error messages.

    Raises:
        DslError: ``SELECTOR_NO_MATCH``, or ``*_SELECTION_AMBIGUOUS`` when the
            count requirement is not met exactly.
    """
    if selector.index is not None:
        known = {i for i, _ in candidates}
        if known and selector.index not in known:
            raise DslError(
                "SELECTOR_NO_MATCH",
                f"{label}: there is no {selector.noun} with index {selector.index}.",
                hint=f"Valid indices run 0..{max(known)}; analyze_model lists them.",
            )
        return [selector.index]

    pool = [(i, g) for i, g in candidates if _type_ok(selector, g)]
    pool = [(i, g) for i, g in pool if _axis_ok(selector, g) and _radius_ok(selector, g)]
    if selector.pick in AXES:
        pool = _extreme_along(selector, pool)
    elif selector.pick in SIZE_WORDS:
        pool = _by_size(selector, pool)
    if selector.near is not None:
        pool = _nearest(selector, pool)

    noun = selector.noun
    if not pool:
        raise DslError(
            "SELECTOR_NO_MATCH",
            f"{label}: no {noun} matches {selector.to_dict()}.",
            hint="Check the selector against analyze_model(analysis_type="
            f"'{_ANALYSIS.get(selector.kind, selector.kind)}'), "
            "or loosen it (drop type/radius, or use count: all).",
            details={"candidates_considered": len(candidates)},
        )

    wanted = selector.count
    if wanted == "all" or (wanted == "one" and len(pool) == 1) or wanted == len(pool):
        return sorted(i for i, _ in pool)

    expected = 1 if wanted == "one" else wanted
    raise DslError(
        selector.ambiguity_code if len(pool) > expected else "SELECTOR_NO_MATCH",
        f"{label}: the selector matches {len(pool)} {selector.kind}, expected {expected}.",
        hint="Add near: [x, y, z], a type or radius, or use count: all (or the exact number). "
        "An explicit index: also works.",
        details={"candidates": [_summary(i, g) for i, g in pool[:MAX_LISTED_CANDIDATES]]},
    )
