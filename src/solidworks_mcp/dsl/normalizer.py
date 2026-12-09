"""Validate a parsed plan and resolve it into the IR.

Problems are collected per feature rather than stopping at the first one, so
``inspect_cad_plan`` can report everything wrong with a plan in one round trip.
"""

from __future__ import annotations

from dataclasses import replace

from pydantic import ValidationError

from ..util import units
from . import expressions, registry
from .errors import DslError, join_path
from .expressions import Quantity
from .ir import FeatureNode, PlanIR, frozen
from .nested import WithSelectors
from .schema import SUPPORTED_VERSIONS, PlanSpec
from .selectors import build as build_selector

_MAX_PROBLEMS = 25


class PlanInvalid(DslError):
    """One or more problems; ``details['problems']`` lists them all."""

    def __init__(self, problems: list[DslError]):
        first = problems[0]
        more = f" (+{len(problems) - 1} more)" if len(problems) > 1 else ""
        super().__init__(
            first.code,
            first.message + more,
            hint=first.hint,
            path=first.path,
            details={"problems": [p.as_problem() for p in problems[:_MAX_PROBLEMS]]},
        )
        self.problems = problems


def schema_problems(exc: ValidationError, prefix: str = "") -> list[DslError]:
    """pydantic errors -> DslErrors with plan paths and plain messages."""
    problems = []
    for error in exc.errors(include_url=False):
        loc = [part for part in error["loc"] if not (isinstance(part, str) and part.startswith("function-"))]
        path = join_path(prefix, *loc)
        kind = error["type"]
        if kind == "extra_forbidden":
            message, hint = (
                f"Unknown field '{loc[-1]}'.",
                "Check the spelling; see docs/dsl.md for the fields.",
            )
        elif kind == "missing":
            message, hint = f"Missing required field '{loc[-1]}'.", ""
        else:
            message, hint = error["msg"].removeprefix("Value error, "), ""
        problems.append(DslError("DSL_SCHEMA_INVALID", message, hint=hint, path=path or None))
    return problems


class _Parameters:
    """Lazy parameter evaluation with cycle detection."""

    def __init__(self, raw: dict, unit_m: float):
        self._raw = raw
        self._unit_m = unit_m
        self._values: dict[str, Quantity] = {}
        self._stack: list[str] = []

    def resolve(self, name: str) -> Quantity:
        if name in self._values:
            return self._values[name]
        if name not in self._raw:
            raise DslError(
                "DSL_UNDEFINED_REFERENCE",
                f"Unknown parameter '{name}'.",
                hint=f"Defined parameters: {', '.join(sorted(self._raw)) or 'none'}.",
            )
        if name in self._stack:
            cycle = " -> ".join([*self._stack[self._stack.index(name) :], name])
            raise DslError("DSL_CIRCULAR_DEPENDENCY", f"Parameters refer to each other: {cycle}.")
        self._stack.append(name)
        try:
            value = expressions.evaluate(self._raw[name], self.resolve, self._unit_m)
        finally:
            self._stack.pop()
        self._values[name] = value
        return value

    def all(self) -> dict[str, Quantity]:
        for name in self._raw:
            self.resolve(name)
        return dict(self._values)


def normalize(raw: dict) -> PlanIR:
    """Validate ``raw`` (from :func:`~.parser.load_plan`) and build the IR (unordered)."""
    version = raw.get("version")
    if version not in SUPPORTED_VERSIONS:
        raise DslError(
            "DSL_VERSION_UNSUPPORTED",
            f"Plan version {version!r} is not supported.",
            hint=f"Set version: {SUPPORTED_VERSIONS[-1]}.",
            path="version",
        )
    try:
        spec = PlanSpec.model_validate(raw)
    except ValidationError as exc:
        raise PlanInvalid(schema_problems(exc)) from None

    try:
        unit = units.parse_unit(spec.units)
    except units.UnknownUnitError as exc:
        raise DslError("DSL_UNIT_INVALID", str(exc), path="units") from None
    unit_m = units.TO_METERS[unit]

    problems: list[DslError] = []
    params = _Parameters(dict(spec.parameters), unit_m)
    try:
        resolved = params.all()
    except DslError as exc:
        problems.append(exc if exc.path else _at(exc, "parameters"))
        resolved = {}

    nodes: list[FeatureNode] = []
    seen: dict[str, int] = {}
    for position, feature in enumerate(spec.features):
        prefix = join_path("features", position)
        try:
            node = _normalize_feature(feature, position, prefix, params, unit_m, spec.document.type)
        except PlanInvalid as exc:
            problems.extend(exc.problems)
            continue
        except DslError as exc:
            problems.append(exc if exc.path else _at(exc, prefix))
            continue
        if node.id in seen:
            problems.append(
                DslError(
                    "DSL_DUPLICATE_ID",
                    f"Feature id '{node.id}' is used more than once (also features[{seen[node.id]}]).",
                    hint="Each feature needs a unique id.",
                    path=join_path(prefix, "id"),
                )
            )
            continue
        seen[node.id] = position
        nodes.append(node)

    if problems:
        raise PlanInvalid(problems)

    nodes = _with_soft_refs(nodes)

    return PlanIR(
        version=spec.version,
        document=frozen(spec.document.model_dump()),
        units=unit.value,
        unit_m=unit_m,
        parameters=frozen({k: (q.value, q.dim) for k, q in resolved.items()}),
        nodes=tuple(nodes),
        verification=frozen(_verification(spec, params, unit_m)),
        execution=frozen(spec.execution.model_dump()),
    )


def _with_soft_refs(nodes: list[FeatureNode]) -> list[FeatureNode]:
    """Add ordering dependencies for name fields that turned out to be plan ids.

    A field such as a pattern's ``features`` or a sketch's ``plane`` may name a
    plan feature or something already in the model (``"Front Plane"``). Only
    the plan ids order the plan; deps are not part of a node's hash, so plans
    without such references keep their ``plan_id``.
    """
    ids = {node.id for node in nodes}
    out = []
    for node in nodes:
        spec = registry.get(node.op)
        if spec.soft_refs is None:
            out.append(node)
            continue
        extra = [ref for ref in spec.soft_refs(node.args) if ref in ids and ref != node.id]
        if extra:
            node = replace(node, deps=tuple(dict.fromkeys([*node.deps, *extra])))
        out.append(node)
    return out


def _at(exc: DslError, path: str) -> DslError:
    return DslError(exc.code, exc.message, hint=exc.hint, path=path, details=exc.details)


def _normalize_feature(feature: dict, position: int, prefix: str, params, unit_m: float, doc_type: str):
    op_spec = registry.get(feature.get("op"))
    if doc_type not in op_spec.doc_types:
        raise DslError(
            "DSL_UNSUPPORTED_OP",
            f"op '{op_spec.name}' does not apply to a {doc_type} document.",
            path=join_path(prefix, "op"),
        )
    try:
        model = op_spec.model.model_validate(feature)
    except ValidationError as exc:
        raise PlanInvalid(schema_problems(exc, prefix)) from None

    def convert(value, kind: str, path: str):
        try:
            return expressions.to_field(expressions.evaluate(value, params.resolve, unit_m), kind, unit_m)
        except DslError as exc:
            raise _at(exc, exc.path or path) from None

    args: dict = {}
    selectors: dict = {}
    for name, value in model:
        if name in {"id", "op", "after"}:
            continue
        path = join_path(prefix, name)
        if value is None:
            continue
        if name in op_spec.selectors:
            selectors[name] = _selector(op_spec.selectors[name], value, convert, path)
        elif name in op_spec.normalize:
            normalized = op_spec.normalize[name](value, convert, path)
            if isinstance(normalized, WithSelectors):
                selectors.update(normalized.selectors)
                normalized = normalized.value
            args[name] = normalized
        elif name in op_spec.fields:
            args[name] = convert(value, op_spec.fields[name], path)
        else:
            args[name] = value

    deps: list[str] = []
    profile_refs: tuple[str, ...] = ()
    if op_spec.profile_field:
        profile_refs = (args[op_spec.profile_field],)
        deps.append(args[op_spec.profile_field])
    deps.extend(sel.of for sel in selectors.values() if sel.of)
    if op_spec.refs is not None:
        deps.extend(op_spec.refs(args))
    deps.extend(model.after)
    return FeatureNode(
        id=model.id,
        op=op_spec.name,
        position=position,
        args=frozen(args),
        selectors=frozen(selectors),
        deps=tuple(dict.fromkeys(deps)),
        profile_refs=profile_refs,
    )


def _selector(kind: str, spec, convert, path: str):
    near = None
    if spec.near is not None:
        near = [convert(v, "length", join_path(path, "near", i)) for i, v in enumerate(spec.near)]
    radius = convert(spec.radius, "length", join_path(path, "radius")) if spec.radius is not None else None
    return build_selector(kind, spec.model_dump(), near=near, radius=radius, path=path)


def _verification(spec: PlanSpec, params, unit_m: float) -> dict:
    expect = spec.verification.expect
    out: dict = {"rebuild": spec.verification.rebuild, "max_errors": expect.max_errors}
    if expect.bodies is not None:
        out["bodies"] = expect.bodies
    if expect.volume is not None:
        try:
            quantity = expressions.evaluate(expect.volume.value, params.resolve, unit_m)
        except DslError as exc:
            raise _at(exc, "verification.expect.volume.value") from None
        if quantity.dim is not None:
            raise DslError(
                "DSL_UNIT_INVALID",
                "volume is given as a plain number in plan units cubed.",
                path="verification.expect.volume.value",
            )
        out["volume_m3"] = quantity.value * unit_m**3
        out["volume_tolerance"] = expect.volume.tolerance
    return out
