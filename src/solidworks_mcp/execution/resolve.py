"""Run-time selector resolution, on the STA thread.

Reads the candidate entities from the live model, describes them with the same
geometry readers ``analyze_model`` uses, and lets the pure matcher in
:mod:`solidworks_mcp.dsl.selectors` choose. The result is stable indices, which
is what the existing ops already accept.

Each selector kind has its own candidate space:

* ``faces`` / ``edges`` -- every face or edge of the part's **solid** bodies (the
  index space of every pre-existing tool). ``of: <feature>`` restricts candidates
  to that feature's faces (``IFeature.GetFaces``), or the edges of those faces.
* ``any_faces`` / ``any_edges`` -- the same, over solid *and* sheet (surface)
  bodies (:func:`~solidworks_mcp.com.selection.flatten_faces_all`). A solid face
  has the same index in both spaces.
* ``bodies`` -- :func:`~solidworks_mcp.com.selection.all_bodies`; ``of`` keeps the
  bodies that own the feature's faces.
* ``segments`` -- the segments of the sketch named by ``of`` (required), in
  ``GetSketchSegments`` order. Construction geometry is not a candidate.
"""

from __future__ import annotations

from ..com import compat, selection
from ..com.compat import pm
from ..dsl.errors import DslError
from ..dsl.selectors import Selector, match


def resolve(session, selector: Selector, features: dict[str, str], *, label: str) -> list[int]:
    doc = session.active_doc()
    precision = session.config.precision
    if selector.kind == "segments":
        return _resolve_segments(doc, selector, features, precision, label)
    if selector.kind == "bodies":
        return _resolve_bodies(doc, selector, features, precision, label)

    faces = selector.kind in ("faces", "any_faces")
    wide = selector.kind.startswith("any_")
    if faces:
        everything = selection.flatten_faces_all(doc) if wide else selection.flatten_faces(doc)
        describe = selection.face_geometry
    else:
        everything = selection.flatten_edges_all(doc) if wide else selection.flatten_edges(doc)
        describe = selection.edge_geometry

    if selector.index is not None:
        return match(selector, [(i, {}) for i in range(len(everything))], label=label)

    if selector.of:
        entities = _entities_of(doc, selector, features, everything, faces, label)
        indexed = ((selection.index_of_entity(everything, e), e) for e in entities)
        candidates = [(i, describe(e, precision)) for i, e in indexed if i >= 0]
    else:
        candidates = [(i, describe(e, precision)) for i, e in enumerate(everything)]
    return match(selector, candidates, label=label)


def _feature(doc, selector: Selector, features: dict[str, str], label: str):
    name = features.get(selector.of) or selector.of
    feature = compat.find_feature(doc, name) if name else None
    if feature is None:
        raise DslError(
            "SELECTOR_NO_MATCH",
            f"{label}: feature '{selector.of}' is not in the model.",
            hint="It may have failed, been renamed or been deleted; analyze_model(features) lists the tree.",
        )
    return feature


def _entities_of(
    doc, selector: Selector, features: dict[str, str], everything: list, faces_wanted: bool, label: str
) -> list:
    feature = _feature(doc, selector, features, label)
    faces = compat.as_list(pm(feature, "GetFaces", default=None))
    if faces_wanted:
        return faces
    edges: list = []
    seen: set[int] = set()
    for face in faces:
        for edge in compat.as_list(pm(face, "GetEdges", default=None)):
            index = selection.index_of_entity(everything, edge)
            if index >= 0 and index not in seen:
                seen.add(index)
                edges.append(edge)
    return edges


def _resolve_bodies(doc, selector: Selector, features: dict[str, str], precision: int, label: str):
    everything = selection.all_bodies(doc)
    if selector.index is not None:
        return match(selector, [(i, {}) for i in range(len(everything))], label=label)
    indices = range(len(everything))
    if selector.of:
        indices = selection.bodies_of_feature(doc, _feature(doc, selector, features, label))
    candidates = [(i, selection.body_geometry(everything[i], precision)) for i in indices]
    return match(selector, candidates, label=label)


def _resolve_segments(doc, selector: Selector, features: dict[str, str], precision: int, label: str):
    if not selector.of:
        raise DslError(
            "DSL_SELECTOR_INVALID",
            f"{label}: a segments selector needs of: <sketch id>.",
            hint="Name the sketch (sketch or sketch3d op) whose segments to pick.",
        )
    name = features.get(selector.of) or selector.of
    sketch = selection.sketch_of(doc, name)
    if sketch is None:
        raise DslError(
            "SELECTOR_NO_MATCH",
            f"{label}: sketch '{selector.of}' is not in the model.",
            hint="analyze_model(features) lists the tree.",
        )
    segments = selection.sketch_segments(sketch)
    if selector.index is not None:
        return match(selector, [(i, {}) for i in range(len(segments))], label=label)
    candidates = []
    for i, segment in enumerate(segments):
        geometry = selection.segment_geometry(segment, precision)
        if not geometry.get("construction"):
            candidates.append((i, geometry))
    return match(selector, candidates, label=label)
