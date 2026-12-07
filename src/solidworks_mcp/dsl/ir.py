"""The intermediate representation: what a plan *means*, independent of its text.

Everything here is resolved: parameters substituted, lengths in metres, angles
in degrees, selectors validated. The IR does not know about YAML or about
SolidWorks, which is what lets the planner, compiler and tests work on it
directly.

``plan_id`` is a hash of the normalized content, so two spellings of the same
plan (``10mm`` vs ``0.01m``, reordered keys) get the same id, and a resumed
execution can prove it is running the plan it started.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from .selectors import Selector


def _canonical(value) -> Any:
    if isinstance(value, Selector):
        return {"selector": _canonical(value.to_dict())}
    if isinstance(value, (dict, MappingProxyType)):
        return {str(k): _canonical(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    if isinstance(value, float):
        return round(value, 12)
    return value


def digest(value, length: int = 16) -> str:
    text = json.dumps(_canonical(value), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


@dataclass(frozen=True)
class FeatureNode:
    """One plan feature, resolved."""

    id: str
    op: str
    #: Declaration position in the plan (the planner's tie-breaker).
    position: int
    #: Resolved arguments: lengths in metres, angles in degrees.
    args: MappingProxyType
    #: Selector-valued arguments by name.
    selectors: MappingProxyType
    #: Feature ids this node depends on (references and ``after``).
    deps: tuple[str, ...]
    #: Of those, the ones that are profile references (must be sketches).
    profile_refs: tuple[str, ...] = ()

    @property
    def node_hash(self) -> str:
        return digest({"id": self.id, "op": self.op, "args": self.args, "selectors": self.selectors})

    def describe(self) -> dict:
        out: dict = {"id": self.id, "op": self.op, "args": _canonical(self.args)}
        if self.selectors:
            out["selectors"] = {name: sel.to_dict() for name, sel in self.selectors.items()}
        if self.deps:
            out["deps"] = list(self.deps)
        return out


@dataclass(frozen=True)
class PlanIR:
    version: int
    document: MappingProxyType
    units: str
    unit_m: float
    parameters: MappingProxyType
    nodes: tuple[FeatureNode, ...]
    verification: MappingProxyType
    execution: MappingProxyType
    #: Execution order (filled in by the planner).
    order: tuple[str, ...] = ()
    warnings: tuple[str, ...] = field(default=())

    @property
    def plan_id(self) -> str:
        return digest(
            {
                "version": self.version,
                "document": self.document,
                "nodes": [(n.id, n.node_hash) for n in self.nodes],
                "verification": self.verification,
            }
        )

    def node(self, node_id: str) -> FeatureNode:
        for node in self.nodes:
            if node.id == node_id:
                return node
        raise KeyError(node_id)

    def ordered_nodes(self) -> list[FeatureNode]:
        by_id = {n.id: n for n in self.nodes}
        return [by_id[i] for i in (self.order or [n.id for n in self.nodes])]


def frozen(mapping: dict) -> MappingProxyType:
    return MappingProxyType(dict(mapping))
