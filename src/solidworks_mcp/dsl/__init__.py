"""The CAD plan DSL: YAML in, validated and ordered calls on existing ops out.

Pipeline::

    load_plan (safe YAML) -> normalize (schema, parameters, units -> IR)
        -> plan (references, order) -> compile_plan (ops calls)

Nothing in this package imports COM code, so a plan can be inspected, checked
and compiled on any machine. Execution lives in :mod:`solidworks_mcp.execution`.
"""

from __future__ import annotations

from .compiler import compile_plan
from .errors import DslError
from .expand import expand_plan
from .ir import PlanIR
from .normalizer import PlanInvalid, normalize
from .parser import load_plan
from .planner import plan as order_plan
from .registry import REGISTRY
from .steps import CompiledStep

__all__ = [
    "REGISTRY",
    "CompiledStep",
    "DslError",
    "PlanIR",
    "PlanInvalid",
    "compile_plan",
    "expand_plan",
    "inspect",
    "load_plan",
    "normalize",
    "order_plan",
    "prepare",
]


def prepare(plan) -> tuple[PlanIR, list[CompiledStep]]:
    """Parse, validate, order and compile ``plan``. Raises :class:`DslError`."""
    ir = order_plan(normalize(expand_plan(load_plan(plan))))
    return ir, compile_plan(ir)


def inspect(plan, verbose: bool = False) -> dict:
    """Everything ``inspect_cad_plan`` reports. Never raises for plan problems.

    A plan file path or a project (top-level ``documents:``) is inspected as a
    project would be by ``inspect_cad_plan``.
    """
    from . import project

    try:
        raw, base_dir = project.load_source(plan)
    except DslError:
        raw, base_dir = None, None  # reported by prepare() below
    if raw is not None and project.is_project(raw):
        return project.inspect_project(raw, base_dir, verbose)
    try:
        ir, steps = prepare(raw if raw is not None else plan)
    except DslError as exc:
        problems = exc.details.get("problems") or [exc.as_problem()]
        return {"valid": False, "problems": problems}

    report: dict = {
        "valid": True,
        "plan_id": ir.plan_id,
        "document": dict(ir.document),
        "units": ir.units,
        "order": list(ir.order),
        "features": [
            {"id": n.id, "op": n.op, **({"deps": list(n.deps)} if n.deps else {})} for n in ir.ordered_nodes()
        ],
        "calls": sum(len(step.calls) for step in steps),
    }
    if ir.parameters:
        report["parameters"] = {k: _show_param(v) for k, v in ir.parameters.items()}
    if ir.warnings:
        report["warnings"] = list(ir.warnings)
    if verbose:
        report["normalized"] = [n.describe() for n in ir.ordered_nodes()]
        report["compiled"] = [step.describe() for step in steps]
        report["verification"] = dict(ir.verification)
        report["execution"] = dict(ir.execution)
    return report


def _show_param(value: tuple) -> dict:
    number, dim = value
    if dim == "length":
        return {"m": round(number, 12)}
    if dim == "angle":
        return {"deg": round(number, 9)}
    return {"value": number}
