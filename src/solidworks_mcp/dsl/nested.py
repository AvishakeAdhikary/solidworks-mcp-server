"""Selectors nested inside structured fields.

Most ops take selectors as top-level fields (``on:``, ``edges:``). A few need one
selector per list item -- a structural member's ``groups``, each with its own
``segments`` -- so the op's ``normalize`` function builds them here and returns a
:class:`WithSelectors`. The normalizer merges the selectors into the node under
dotted names (``groups.0.segments``); the compiler refers to them with
``SelectorArg("groups.0.segments")`` placed inside the group dict, and the runner
resolves placeholders at any depth.

Only new ops use this, so existing nodes hash exactly as before.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import ValidationError

from .errors import DslError, join_path
from .schema import SelectorSpec
from .selectors import Selector, build


@dataclass
class WithSelectors:
    """A normalized value plus the selectors found inside it."""

    value: object
    selectors: dict[str, Selector] = field(default_factory=dict)


def selector(kind: str, raw, convert: Callable, path: str) -> Selector:
    """Validate a raw selector mapping and build it, converting lengths."""
    if not isinstance(raw, dict):
        raise DslError(
            "DSL_SELECTOR_INVALID", "A selector is a mapping such as {of: Base, select: top}.", path=path
        )
    try:
        spec = SelectorSpec.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        message = first.get("msg", "invalid selector")
        raise DslError("DSL_SELECTOR_INVALID", message, path=join_path(path, where)) from None
    near = None
    if spec.near is not None:
        near = [convert(v, "length", join_path(path, "near", i)) for i, v in enumerate(spec.near)]
    radius = convert(spec.radius, "length", join_path(path, "radius")) if spec.radius is not None else None
    return build(kind, spec.model_dump(), near=near, radius=radius, path=path)


__all__ = ["WithSelectors", "selector"]
