"""Errors raised while reading, validating and planning a CAD plan.

Every DSL failure is a :class:`~solidworks_mcp.util.result.ToolError`, so the
server's envelope reports it with a code and a hint like any other tool error.
``path`` locates the problem in the plan (``features[2].depth``).
"""

from __future__ import annotations

from ..util.result import ToolError

#: Error codes this package raises.
CODES = frozenset(
    {
        "DSL_YAML_INVALID",
        "DSL_SCHEMA_INVALID",
        "DSL_VERSION_UNSUPPORTED",
        "DSL_UNDEFINED_REFERENCE",
        "DSL_CIRCULAR_DEPENDENCY",
        "DSL_DUPLICATE_ID",
        "DSL_UNSUPPORTED_OP",
        "DSL_UNIT_INVALID",
        "DSL_EXPRESSION_INVALID",
        "DSL_SELECTOR_INVALID",
        "DSL_REFERENCE_KIND",
        "FACE_SELECTION_AMBIGUOUS",
        "EDGE_SELECTION_AMBIGUOUS",
        "SELECTOR_NO_MATCH",
    }
)


class DslError(ToolError):
    """A plan problem, with the location it was found at."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        hint: str = "",
        path: str | None = None,
        details: dict | None = None,
    ):
        payload = dict(details or {})
        if path:
            payload["path"] = path
        super().__init__(code, message, hint, payload)
        self.path = path

    def as_problem(self) -> dict:
        """The compact form ``inspect_cad_plan`` lists."""
        problem = {"code": self.code, "message": self.message}
        if self.path:
            problem["path"] = self.path
        if self.hint:
            problem["hint"] = self.hint
        return problem


def join_path(*parts) -> str:
    """``features``, ``2``, ``depth`` -> ``features[2].depth``."""
    out = ""
    for part in parts:
        if part is None or part == "":
            continue
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else str(part)
    return out
