"""Compile an ordered plan into steps that call existing ops functions.

The compiler only produces data (:class:`~.steps.CompiledStep`); it imports no
COM code and generates no code. It also tracks which sketch is open between
steps, so it can re-open a profile with ``edit_sketch`` when the profile is not
the sketch drawn immediately before, and close a sketch that a non-sketch op
would otherwise run inside.
"""

from __future__ import annotations

from . import registry
from .ir import PlanIR
from .steps import CompiledStep, OpCall


def compile_plan(ir: PlanIR) -> list[CompiledStep]:
    """``ir`` must already be ordered by :func:`~.planner.plan`."""
    state = registry.CompileState()
    steps: list[CompiledStep] = []
    for node in ir.ordered_nodes():
        spec = registry.get(node.op)
        prefix: list[OpCall] = []
        if spec.produces != "sketch" and spec.profile_field is None and state.open_sketch:
            prefix.append(OpCall("sketches.exit_sketch", {}))
            state.open_sketch = None
        calls, result_call = spec.compile(node, state)
        steps.append(
            CompiledStep(
                node_id=node.id,
                op=node.op,
                calls=tuple(prefix + calls),
                result_call=result_call + len(prefix),
                result_key=spec.result_key,
                is_sketch=spec.produces == "sketch",
                kind=spec.produces,
            )
        )
    return steps
