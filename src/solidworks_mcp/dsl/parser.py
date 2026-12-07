"""Read a plan from YAML (or JSON, or an already-parsed mapping), safely.

Safety rules, all enforced here before any validation runs:

* ``yaml.SafeLoader`` only: no Python object tags, so YAML cannot construct
  objects or run code.
* **Anchors and aliases are rejected.** They are the vehicle for "billion laughs"
  expansion bombs, and a CAD plan has no need for them.
* **Duplicate keys are rejected** instead of silently keeping the last one.
* Size is capped at :data:`MAX_PLAN_BYTES`.
* Only ``true``/``false`` are booleans. YAML 1.1 would also read ``on``, ``off``,
  ``yes`` and ``no`` as booleans, which turns the selector key ``on:`` into
  ``True:``.
"""

from __future__ import annotations

import copy
import json
import re

import yaml

from .errors import DslError

MAX_PLAN_BYTES = 256 * 1024

_BOOL_TAG = "tag:yaml.org,2002:bool"


class _PlanLoader(yaml.SafeLoader):
    """SafeLoader without aliases, anchors, duplicate keys or YAML 1.1 booleans."""

    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
            mark = event.start_mark
            raise DslError(
                "DSL_YAML_INVALID",
                f"YAML anchors and aliases are not allowed (line {mark.line + 1}).",
                hint="Write the value out, or use a parameter and reference it as $name.",
            )
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        seen: set = set()
        for key_node, _value in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise DslError(
                    "DSL_YAML_INVALID",
                    f"Duplicate key {key!r} (line {key_node.start_mark.line + 1}).",
                    hint="Each key may appear once per mapping.",
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


_PlanLoader.yaml_implicit_resolvers = {
    first: [(tag, regex) for tag, regex in resolvers if tag != _BOOL_TAG]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_PlanLoader.add_implicit_resolver(
    _BOOL_TAG, re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)


def load_plan(plan) -> dict:
    """Return the plan as a plain ``dict``.

    Args:
        plan: A YAML or JSON string, or a mapping (MCP clients sometimes send the
            argument as an object rather than a string).

    Raises:
        DslError: ``DSL_YAML_INVALID`` for anything that is not a safe, bounded
            mapping.
    """
    if isinstance(plan, dict):
        try:
            size = len(json.dumps(plan, default=str))
        except (TypeError, ValueError) as exc:
            raise DslError("DSL_YAML_INVALID", f"The plan object is not plain data: {exc}") from None
        _check_size(size)
        return copy.deepcopy(plan)

    if not isinstance(plan, str):
        raise DslError(
            "DSL_YAML_INVALID",
            f"A plan must be a YAML string or a mapping, got {type(plan).__name__}.",
        )
    _check_size(len(plan.encode("utf-8")))
    if not plan.strip():
        raise DslError("DSL_YAML_INVALID", "The plan is empty.")

    try:
        data = yaml.load(plan, Loader=_PlanLoader)
    except DslError:
        raise
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(exc, "problem", None) or str(exc).splitlines()[0]
        raise DslError(
            "DSL_YAML_INVALID",
            f"The plan is not valid YAML{where}: {problem}.",
            hint="Check indentation and quoting; expressions with ':' or '#' need quotes.",
        ) from None

    if not isinstance(data, dict):
        raise DslError(
            "DSL_YAML_INVALID",
            "The plan's top level must be a mapping with version, document and features.",
        )
    return data


def _check_size(size: int) -> None:
    if size > MAX_PLAN_BYTES:
        raise DslError(
            "DSL_YAML_INVALID",
            f"The plan is {size} bytes; the limit is {MAX_PLAN_BYTES}.",
            hint="Split the work into several plans run one after another (document.mode: active).",
        )
