"""Dependency checks and execution order.

Order is a stable topological sort (Kahn's algorithm with declaration order as
the tie-breaker), so a plan written in a sensible order runs in exactly that
order. A reference to a feature declared later is allowed but reported as a
warning, because the feature will run earlier than written.
"""

from __future__ import annotations

import heapq
from dataclasses import replace

from . import registry
from .errors import DslError, join_path
from .ir import PlanIR
from .normalizer import PlanInvalid


def plan(ir: PlanIR) -> PlanIR:
    """Check references and return ``ir`` with ``order`` and ``warnings`` filled in."""
    by_id = {node.id: node for node in ir.nodes}
    problems: list[DslError] = []
    warnings: list[str] = []

    for node in ir.nodes:
        prefix = join_path("features", node.position)
        selector_refs: dict[str, set[str]] = {}
        for sel in node.selectors.values():
            if sel.of:
                selector_refs.setdefault(sel.of, set()).add(sel.kind)
        spec = registry.get(node.op)
        typed_refs = spec.refs(node.args) if spec.refs is not None else {}
        for dep in node.deps:
            if dep == node.id:
                problems.append(
                    DslError("DSL_CIRCULAR_DEPENDENCY", f"'{node.id}' refers to itself.", path=prefix)
                )
                continue
            target = by_id.get(dep)
            if target is None:
                problems.append(
                    DslError(
                        "DSL_UNDEFINED_REFERENCE",
                        f"'{node.id}' refers to '{dep}', which is not a feature in this plan.",
                        hint=f"Known ids: {', '.join(sorted(by_id))}.",
                        path=prefix,
                    )
                )
                continue
            produced = registry.get(target.op).produces
            if dep in node.profile_refs and produced != "sketch":
                problems.append(
                    DslError(
                        "DSL_REFERENCE_KIND",
                        f"'{node.id}' uses '{dep}' as its profile, but '{dep}' is a {target.op}, "
                        "not a sketch.",
                        path=prefix,
                    )
                )
            kinds = selector_refs.get(dep, set())
            if "segments" in kinds and produced != "sketch":
                problems.append(
                    DslError(
                        "DSL_REFERENCE_KIND",
                        f"'{node.id}' selects sketch segments of '{dep}', which is a {target.op}, "
                        "not a sketch.",
                        hint="Point a segments selector's 'of' at a sketch or sketch3d id.",
                        path=prefix,
                    )
                )
            if kinds - {"segments"} and produced != "feature":
                problems.append(
                    DslError(
                        "DSL_REFERENCE_KIND",
                        f"'{node.id}' selects geometry of '{dep}', which is a sketch and has no faces.",
                        hint="Point 'of' at the solid feature built from that sketch "
                        "(or use a segments selector for sketch segments).",
                        path=prefix,
                    )
                )
            wanted = typed_refs.get(dep)
            if wanted and produced != wanted:
                problems.append(
                    DslError(
                        "DSL_REFERENCE_KIND",
                        f"'{node.id}' needs '{dep}' to be a {wanted}, but it is a {target.op}.",
                        path=prefix,
                    )
                )
            if target.position > node.position:
                warnings.append(f"'{node.id}' refers to '{dep}', declared after it; '{dep}' will run first.")

    if problems:
        raise PlanInvalid(problems)

    order = _topological_order(ir)
    return replace(ir, order=tuple(order), warnings=tuple(warnings))


def _topological_order(ir: PlanIR) -> list[str]:
    by_id = {node.id: node for node in ir.nodes}
    indegree = {node.id: len(node.deps) for node in ir.nodes}
    dependents: dict[str, list[str]] = {node.id: [] for node in ir.nodes}
    for node in ir.nodes:
        for dep in node.deps:
            dependents[dep].append(node.id)

    ready = [(node.position, node.id) for node in ir.nodes if indegree[node.id] == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        _, node_id = heapq.heappop(ready)
        order.append(node_id)
        for child in dependents[node_id]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, (by_id[child].position, child))

    if len(order) != len(ir.nodes):
        cycle = _find_cycle(ir, {n for n, d in indegree.items() if d > 0})
        raise DslError(
            "DSL_CIRCULAR_DEPENDENCY",
            f"Features depend on each other in a loop: {' -> '.join(cycle)}.",
            hint="Remove one of the references (profile, of, or after) in the loop.",
            path=join_path("features", by_id[cycle[0]].position),
        )
    return order


def _find_cycle(ir: PlanIR, remaining: set[str]) -> list[str]:
    deps = {node.id: [d for d in node.deps if d in remaining] for node in ir.nodes if node.id in remaining}
    start = min(remaining, key=lambda n: ir.node(n).position)
    path, seen = [start], {start: 0}
    current = start
    while True:
        current = deps[current][0]
        if current in seen:
            return [*path[seen[current] :], current]
        seen[current] = len(path)
        path.append(current)
