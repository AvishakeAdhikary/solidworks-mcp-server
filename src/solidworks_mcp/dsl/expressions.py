"""A small, safe arithmetic language for plan values. There is no ``eval``.

A value in a plan is a number, or a string expression such as::

    "$width / 2 + 5mm"      "max($t, 1.5)"      "30deg"      "2 * $hole_d"

* ``$name`` (or a bare ``name``) refers to a plan parameter.
* Operators: ``+ - * / % **`` and unary ``-``/``+``.
* Functions: ``min max abs sqrt round``.
* Unit literals: ``mm cm m um in ft`` (lengths) and ``deg rad`` (angles).

Values carry a *dimension*: length, angle, or none. Lengths are held in metres
and angles in degrees. A bare number has no dimension and takes the meaning of
the field it lands in, so ``depth: 10`` is 10 of the plan's ``units`` and
``draft: 3`` is 3 degrees. Mixing dimensions in a way that has no meaning
(adding a length to an angle, multiplying two lengths) is an error rather than
a silent guess.

Parsing uses :mod:`ast` and then evaluates a whitelist of node types, so
attribute access, subscripts, comprehensions, lambdas and every other Python
construct are rejected before anything runs.
"""

from __future__ import annotations

import ast
import math
import re
from collections.abc import Callable
from dataclasses import dataclass

from ..util import units
from .errors import DslError

LENGTH = "length"
ANGLE = "angle"

MAX_EXPRESSION_CHARS = 500
MAX_NODES = 200
MAX_EXPONENT = 64

_LENGTH_UNITS = {"mm", "cm", "m", "um", "in", "ft"}
_ANGLE_UNITS = {"deg": 1.0, "rad": 180.0 / math.pi}

_UNIT_LITERAL = re.compile(
    r"(?<![\w.$])((?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*(mm|cm|um|m|in|ft|deg|rad)(?![\w.])"
)
_PARAM_REF = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
_QUANTITY_FUNC = "__quantity__"


@dataclass(frozen=True)
class Quantity:
    """A value and its dimension (``"length"`` in metres, ``"angle"`` in degrees, or ``None``)."""

    value: float
    dim: str | None = None


def _dim_name(dim: str | None) -> str:
    return dim or "a plain number"


def _unify_additive(a: Quantity, b: Quantity, plan_unit_m: float, op: str) -> tuple[float, float, str | None]:
    """Line up two operands of ``+``/``-``/``min``/``max``/``%``.

    A bare number next to a length is read in the plan's units; next to an angle,
    in degrees.
    """
    if a.dim == b.dim:
        return a.value, b.value, a.dim
    if a.dim is None or b.dim is None:
        known = a.dim or b.dim
        scale = plan_unit_m if known == LENGTH else 1.0
        av = a.value * scale if a.dim is None else a.value
        bv = b.value * scale if b.dim is None else b.value
        return av, bv, known
    raise DslError(
        "DSL_UNIT_INVALID",
        f"Cannot {op} {_dim_name(a.dim)} and {_dim_name(b.dim)}.",
        hint="Keep lengths and angles in separate expressions.",
    )


class _Evaluator:
    def __init__(self, resolve: Callable[[str], Quantity], plan_unit_m: float):
        self._resolve = resolve
        self._plan_unit_m = plan_unit_m

    def visit(self, node) -> Quantity:
        if isinstance(node, ast.Expression):
            return self.visit(node.body)
        if isinstance(node, ast.Constant):
            return self._constant(node.value)
        if isinstance(node, ast.Name):
            return self._resolve(node.id)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            operand = self.visit(node.operand)
            sign = -1.0 if isinstance(node.op, ast.USub) else 1.0
            return Quantity(sign * operand.value, operand.dim)
        if isinstance(node, ast.BinOp):
            return self._binop(node)
        if isinstance(node, ast.Call):
            return self._call(node)
        raise DslError(
            "DSL_EXPRESSION_INVALID",
            f"'{type(node).__name__}' is not allowed in an expression.",
            hint="Use numbers, $parameters, + - * / % **, and min max abs sqrt round.",
        )

    @staticmethod
    def _constant(value) -> Quantity:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise DslError("DSL_EXPRESSION_INVALID", f"Only numbers are allowed, got {value!r}.")
        return Quantity(float(value))

    def _binop(self, node: ast.BinOp) -> Quantity:
        left, right = self.visit(node.left), self.visit(node.right)
        op = node.op
        if isinstance(op, (ast.Add, ast.Sub, ast.Mod)):
            name = {ast.Add: "add", ast.Sub: "subtract", ast.Mod: "take the remainder of"}[type(op)]
            a, b, dim = _unify_additive(left, right, self._plan_unit_m, name)
            if isinstance(op, ast.Mod):
                if b == 0:
                    raise DslError("DSL_EXPRESSION_INVALID", "Remainder by zero.")
                return Quantity(math.fmod(a, b), dim)
            return Quantity(a + b if isinstance(op, ast.Add) else a - b, dim)
        if isinstance(op, ast.Mult):
            if left.dim and right.dim:
                raise DslError("DSL_UNIT_INVALID", "Multiplying two dimensioned values is not supported.")
            return Quantity(left.value * right.value, left.dim or right.dim)
        if isinstance(op, ast.Div):
            return self._divide(left, right)
        if isinstance(op, ast.Pow):
            return self._power(left, right)
        raise DslError("DSL_EXPRESSION_INVALID", f"Operator '{type(op).__name__}' is not allowed.")

    def _divide(self, left: Quantity, right: Quantity) -> Quantity:
        if right.value == 0:
            raise DslError("DSL_EXPRESSION_INVALID", "Division by zero.")
        if right.dim is None:
            return Quantity(left.value / right.value, left.dim)
        if left.dim == right.dim:
            return Quantity(left.value / right.value)  # a ratio
        if left.dim is None:
            raise DslError(
                "DSL_UNIT_INVALID", "A plain number divided by a length or angle has no meaning here."
            )
        raise DslError("DSL_UNIT_INVALID", f"Cannot divide {left.dim} by {right.dim}.")

    @staticmethod
    def _power(left: Quantity, right: Quantity) -> Quantity:
        if left.dim or right.dim:
            raise DslError("DSL_UNIT_INVALID", "Exponents only apply to plain numbers.")
        if abs(right.value) > MAX_EXPONENT:
            raise DslError("DSL_EXPRESSION_INVALID", f"Exponent {right.value} is larger than {MAX_EXPONENT}.")
        try:
            result = math.pow(left.value, right.value)
        except (OverflowError, ValueError) as exc:
            raise DslError("DSL_EXPRESSION_INVALID", f"Power failed: {exc}.") from None
        return Quantity(result)

    def _call(self, node: ast.Call) -> Quantity:
        if not isinstance(node.func, ast.Name) or node.keywords:
            raise DslError("DSL_EXPRESSION_INVALID", "Only plain function calls are allowed.")
        name = node.func.id
        if name == _QUANTITY_FUNC:
            return self._unit_literal(node)
        args = [self.visit(arg) for arg in node.args]
        if name in {"min", "max"}:
            if len(args) < 2:
                raise DslError("DSL_EXPRESSION_INVALID", f"{name}() needs at least two values.")
            result = args[0]
            pick = min if name == "min" else max
            for other in args[1:]:
                a, b, dim = _unify_additive(result, other, self._plan_unit_m, f"compare ({name})")
                result = Quantity(pick(a, b), dim)
            return result
        if name in {"abs", "round", "sqrt"}:
            if len(args) != 1:
                raise DslError("DSL_EXPRESSION_INVALID", f"{name}() takes exactly one value.")
            (arg,) = args
            if name == "abs":
                return Quantity(abs(arg.value), arg.dim)
            if name == "round":
                return Quantity(float(round(arg.value)), arg.dim)
            if arg.dim:
                raise DslError("DSL_UNIT_INVALID", "sqrt() only applies to plain numbers.")
            if arg.value < 0:
                raise DslError("DSL_EXPRESSION_INVALID", "sqrt() of a negative number.")
            return Quantity(math.sqrt(arg.value))
        raise DslError(
            "DSL_EXPRESSION_INVALID",
            f"Unknown function '{name}'.",
            hint="Available: min, max, abs, sqrt, round.",
        )

    @staticmethod
    def _unit_literal(node: ast.Call) -> Quantity:
        number, unit = (arg.value for arg in node.args)  # built by _rewrite, always 2 constants
        if unit in _ANGLE_UNITS:
            return Quantity(float(number) * _ANGLE_UNITS[unit], ANGLE)
        return Quantity(float(number) * units.TO_METERS[units.parse_unit(unit)], LENGTH)


def _rewrite(text: str) -> str:
    """``$w/2 + 5mm`` -> ``w/2 + __quantity__(5, 'mm')`` (still to be validated by ast)."""
    text = _PARAM_REF.sub(r"\1", text)
    return _UNIT_LITERAL.sub(lambda m: f"{_QUANTITY_FUNC}({m.group(1)}, '{m.group(2)}')", text)


def parse(text: str) -> ast.Expression:
    """Parse and structurally validate an expression string."""
    if len(text) > MAX_EXPRESSION_CHARS:
        raise DslError(
            "DSL_EXPRESSION_INVALID",
            f"Expression is longer than {MAX_EXPRESSION_CHARS} characters.",
        )
    if _QUANTITY_FUNC in text:
        raise DslError("DSL_EXPRESSION_INVALID", f"'{_QUANTITY_FUNC}' is reserved.")
    try:
        tree = ast.parse(_rewrite(text.strip()), mode="eval")
    except SyntaxError:
        raise DslError(
            "DSL_EXPRESSION_INVALID",
            f"Cannot parse the expression {text!r}.",
            hint='Example: "$width / 2 + 5mm". Units go straight after a number.',
        ) from None
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_NODES:
        raise DslError("DSL_EXPRESSION_INVALID", "Expression is too complex.")
    return tree


def names_in(text: str) -> set[str]:
    """Parameter names an expression refers to (for dependency and cycle checks)."""
    tree = parse(text)
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and id(n) not in called}


def evaluate(value, resolve: Callable[[str], Quantity], plan_unit_m: float) -> Quantity:
    """Evaluate a plan value (number or expression string) to a :class:`Quantity`.

    Args:
        value: An ``int``/``float`` or an expression string.
        resolve: Returns the :class:`Quantity` of a parameter name; raises for
            unknown names.
        plan_unit_m: Metres per plan length unit, for bare numbers next to lengths.
    """
    if isinstance(value, bool):
        raise DslError("DSL_EXPRESSION_INVALID", f"Expected a number or an expression, got {value!r}.")
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise DslError("DSL_EXPRESSION_INVALID", f"{value!r} is not a finite number.")
        return Quantity(float(value))
    if not isinstance(value, str):
        raise DslError(
            "DSL_EXPRESSION_INVALID",
            f"Expected a number or an expression, got {type(value).__name__}.",
        )
    result = _Evaluator(resolve, plan_unit_m).visit(parse(value))
    if not math.isfinite(result.value):
        raise DslError("DSL_EXPRESSION_INVALID", f"{value!r} does not evaluate to a finite number.")
    return result


# ---------------------------------------------------------------------------
# Field conversion: Quantity -> the number an ops function expects
# ---------------------------------------------------------------------------

#: Field kinds the normalizer converts to.
KINDS = ("length", "angle", "count", "scalar")


def to_field(quantity: Quantity, kind: str, plan_unit_m: float) -> float | int:
    """Convert to metres (length), degrees (angle), an int (count) or a float (scalar)."""
    if kind == "length":
        if quantity.dim == ANGLE:
            raise DslError("DSL_UNIT_INVALID", "Expected a length, got an angle.")
        return quantity.value if quantity.dim == LENGTH else quantity.value * plan_unit_m
    if kind == "angle":
        if quantity.dim == LENGTH:
            raise DslError("DSL_UNIT_INVALID", "Expected an angle, got a length.")
        return quantity.value
    if quantity.dim is not None:
        raise DslError("DSL_UNIT_INVALID", f"Expected a plain number, got a {quantity.dim}.")
    if kind == "count":
        rounded = round(quantity.value)
        if abs(quantity.value - rounded) > 1e-9:
            raise DslError("DSL_EXPRESSION_INVALID", f"Expected a whole number, got {quantity.value}.")
        return int(rounded)
    return quantity.value
