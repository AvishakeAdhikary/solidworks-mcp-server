"""docs/tools.md is generated from the registered tools and must not go stale."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import gen_tool_docs  # noqa: E402


def test_tools_md_is_current():
    assert gen_tool_docs.main(["--check"]) == 0, "run: uv run python scripts/gen_tool_docs.py"


def test_every_tool_is_documented():
    text = (ROOT / "docs" / "tools.md").read_text(encoding="utf-8")
    import asyncio

    from solidworks_mcp.server import mcp

    for tool in asyncio.run(mcp.list_tools()):
        assert f"## `{tool.name}`" in text


def test_descriptions_render_the_same_with_or_without_docstring_indentation():
    # Python 3.13+ strips docstring indentation at compile time; 3.10 and 3.12 keep it.
    from types import SimpleNamespace

    def tool(description):
        return SimpleNamespace(name="t", description=description, input_schema={})

    indented = "Summary line.\n\n    Details.\n\n    Args:\n        x: thing.\n    "
    dedented = "Summary line.\n\nDetails.\n\nArgs:\n    x: thing.\n"
    assert gen_tool_docs.render([tool(indented)]) == gen_tool_docs.render([tool(dedented)])
    assert "\nDetails.\n" in gen_tool_docs.render([tool(indented)])
