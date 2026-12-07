"""Run-time selector resolution, on the STA thread.

Reads the candidate entities from the live model, describes them with the same
geometry readers ``analyze_model`` uses, and lets the pure matcher in
:mod:`solidworks_mcp.dsl.selectors` choose. The result is stable indices, which
is what the existing ops already accept.

* ``of: <feature>`` restricts candidates to that feature's faces
  (``IFeature.GetFaces``), or to the edges of those faces.
* Without ``of``, every face or edge of the part's solid bodies is a candidate.
"""

from __future__ import annotations

from ..com import compat, selection
from ..com.compat import pm
from ..dsl.errors import DslError
from ..dsl.selectors import Selector, match


def resolve(session, selector: Selector, features: dict[str, str], *, label: str) -> list[int]:
    doc = session.active_doc()
    precision = session.config.precision
    if selector.kind == "faces":
        everything = selection.flatten_faces(doc)
        describe = selection.face_geometry
    else:
        everything = selection.flatten_edges(doc)
        describe = selection.edge_geometry

    if selector.index is not None:
        return match(selector, [(i, {}) for i in range(len(everything))], label=label)

    if selector.of:
        entities = _entities_of(doc, selector, features, everything, label)
        indexed = ((selection.index_of_entity(everything, e), e) for e in entities)
        candidates = [(i, describe(e, precision)) for i, e in indexed if i >= 0]
    else:
        candidates = [(i, describe(e, precision)) for i, e in enumerate(everything)]
    return match(selector, candidates, label=label)


def _entities_of(doc, selector: Selector, features: dict[str, str], everything: list, label: str) -> list:
    name = features.get(selector.of)
    feature = compat.find_feature(doc, name) if name else None
    if feature is None:
        raise DslError(
            "SELECTOR_NO_MATCH",
            f"{label}: feature '{selector.of}' is not in the model.",
            hint="It may have failed, been renamed or been deleted; analyze_model(features) lists the tree.",
        )
    faces = compat.as_list(pm(feature, "GetFaces", default=None))
    if selector.kind == "faces":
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
