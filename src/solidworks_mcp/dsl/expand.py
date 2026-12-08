"""Generators: ``repeat`` and ``for_each`` blocks in a feature list.

They let one plan describe many similar features (bolt circles, rib arrays,
families of holes) without a scripting language::

    features:
      - repeat: {count: 4, as: i}
        features:
          - {id: "hole_{i}", op: hole, on: {of: plate, select: front},
             at: ["10 + $i * 20", 15, 5], diameter: 6, through_all: true}
      - for_each: {as: d, values: [8, 10, 12]}
        features:
          - {id: "boss_{d}", op: extrude, profile: "s_{d}", depth: $d}
      - for_each: {values: [{n: a, x: 10}, {n: b, x: 30}]}   # mapping rows bind each key
        features: [...]

Inside a block, ``{var}`` is replaced in every string (ids, names, paths) and
``$var`` is replaced in expression strings; a string that is exactly ``$var``
becomes the value itself. Blocks nest. Expansion runs on the parsed plan
before validation, so a plan without blocks is passed through untouched (and
keeps its ``plan_id``).
"""

from __future__ import annotations

import re
from typing import Any

from .errors import DslError

#: Total features a plan may expand to (the schema's own cap is 500).
MAX_EXPANDED = 2000
#: Iterations a single block may run.
MAX_ITERATIONS = 500
_VAR = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")
_BLOCK_KEYS = {"repeat", "for_each"}


def has_generators(features) -> bool:
    return isinstance(features, list) and any(
        isinstance(item, dict) and _BLOCK_KEYS & set(item) for item in features
    )


def expand_plan(raw: dict) -> dict:
    """Return ``raw`` with every generator block in ``features`` expanded."""
    features = raw.get("features")
    if not has_generators(features):
        return raw
    out = dict(raw)
    out["features"] = expand_features(features, {}, "features")
    return out


def expand_features(items: list, bindings: dict, path: str) -> list:
    out: list = []
    for index, item in enumerate(items):
        where = f"{path}[{index}]"
        if isinstance(item, dict) and _BLOCK_KEYS & set(item):
            out.extend(_expand_block(item, bindings, where))
        else:
            out.append(substitute(item, bindings) if bindings else item)
        if len(out) > MAX_EXPANDED:
            raise DslError(
                "DSL_SCHEMA_INVALID",
                f"Generators expand to more than {MAX_EXPANDED} features.",
                hint="Split the work into several plans, or a project with several documents.",
                path=where,
            )
    return out


def _expand_block(block: dict, bindings: dict, where: str) -> list:
    kinds = _BLOCK_KEYS & set(block)
    if len(kinds) != 1:
        raise DslError("DSL_SCHEMA_INVALID", "A block is either repeat or for_each, not both.", path=where)
    kind = kinds.pop()
    unknown = sorted(set(block) - {kind, "features"})
    if unknown:
        raise DslError(
            "DSL_SCHEMA_INVALID",
            f"Unknown field(s) {', '.join(unknown)} in a {kind} block.",
            hint=f"A {kind} block has exactly two keys: {kind} and features.",
            path=where,
        )
    body = block.get("features")
    if not isinstance(body, list) or not body:
        raise DslError("DSL_SCHEMA_INVALID", f"A {kind} block needs a non-empty features list.", path=where)

    rows = _rows(kind, block[kind], bindings, f"{where}.{kind}")
    out: list = []
    for row in rows:
        out.extend(expand_features(body, {**bindings, **row}, f"{where}.features"))
    return out


def _rows(kind: str, spec, bindings: dict, where: str) -> list[dict]:
    if not isinstance(spec, dict):
        raise DslError("DSL_SCHEMA_INVALID", f"{kind} must be a mapping.", path=where)
    if kind == "repeat":
        unknown = sorted(set(spec) - {"count", "as", "start", "step"})
        if unknown:
            raise DslError("DSL_SCHEMA_INVALID", f"Unknown field(s) {', '.join(unknown)}.", path=where)
        count = substitute(spec.get("count"), bindings)
        if isinstance(count, str) and count.lstrip("-").isdigit():
            count = int(count)
        if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MAX_ITERATIONS:
            raise DslError(
                "DSL_SCHEMA_INVALID",
                f"repeat.count must be a whole number from 0 to {MAX_ITERATIONS}.",
                path=f"{where}.count",
            )
        name = _var(spec.get("as", "i"), f"{where}.as")
        start, step = spec.get("start", 0), spec.get("step", 1)
        for key, value in (("start", start), ("step", step)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise DslError("DSL_SCHEMA_INVALID", f"repeat.{key} must be a number.", path=f"{where}.{key}")
        return [{name: _tidy(start + n * step)} for n in range(count)]

    unknown = sorted(set(spec) - {"values", "as"})
    if unknown:
        raise DslError("DSL_SCHEMA_INVALID", f"Unknown field(s) {', '.join(unknown)}.", path=where)
    values = spec.get("values")
    if not isinstance(values, list) or not values or len(values) > MAX_ITERATIONS:
        raise DslError(
            "DSL_SCHEMA_INVALID",
            f"for_each.values must be a list of 1 to {MAX_ITERATIONS} values.",
            path=f"{where}.values",
        )
    if "as" in spec:
        name = _var(spec["as"], f"{where}.as")
        return [{name: substitute(value, bindings)} for value in values]
    rows = []
    for i, value in enumerate(values):
        if not isinstance(value, dict) or not value:
            raise DslError(
                "DSL_SCHEMA_INVALID",
                "Without 'as', every value must be a mapping whose keys become variables.",
                path=f"{where}.values[{i}]",
            )
        rows.append({_var(k, f"{where}.values[{i}]"): substitute(v, bindings) for k, v in value.items()})
    return rows


def _var(name, where: str) -> str:
    if not isinstance(name, str) or not _VAR.match(name):
        raise DslError("DSL_SCHEMA_INVALID", f"{name!r} is not a valid loop variable name.", path=where)
    return name


def _tidy(value):
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _text(value) -> str:
    if isinstance(value, float):
        return repr(_tidy(value)) if not value.is_integer() else str(int(value))
    return str(value)


def substitute(value: Any, bindings: dict) -> Any:
    """Replace ``{var}`` and ``$var`` in strings, recursively."""
    if not bindings:
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("$") and stripped[1:] in bindings:
            return bindings[stripped[1:]]
        for name, bound in bindings.items():
            if isinstance(bound, (dict, list)):
                continue
            text = _text(bound)
            value = value.replace("{" + name + "}", text)
            value = re.sub(r"\$" + re.escape(name) + r"\b", lambda _m, t=text: t, value)
        return value
    if isinstance(value, list):
        return [substitute(v, bindings) for v in value]
    if isinstance(value, dict):
        return {k: substitute(v, bindings) for k, v in value.items()}
    return value
