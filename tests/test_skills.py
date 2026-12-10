"""Skills are exposed with complete, readable resource manifests."""

from __future__ import annotations

import asyncio
import hashlib

import pytest
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS

from solidworks_mcp.server import mcp
from solidworks_mcp.skills import (
    GetSkillParams,
    ListSkillsParams,
    SkillsCatalogExtension,
)


def test_catalog_lists_multiple_role_skills():
    extension = SkillsCatalogExtension()
    result = asyncio.run(extension._list_skills(None, ListSkillsParams()))

    names = {skill.frontmatter["name"] for skill in result.skills}
    assert {
        "part-design",
        "assembly-integration",
        "drawing-release",
        "manufacturing-review",
        "quality-validation",
        "cad-administration",
    } <= names
    assert len({skill.uri for skill in result.skills}) == len(result.skills)


def test_extension_registers_skills_methods_for_the_supported_protocol_revision():
    methods = SkillsCatalogExtension().methods()

    assert {method.method for method in methods} == {"skills/list", "skills/get"}
    assert all(method.protocol_versions == frozenset({"2026-07-28"}) for method in methods)


def test_listed_skill_manifest_matches_resource_bytes():
    extension = SkillsCatalogExtension()
    catalog = asyncio.run(extension._list_skills(None, ListSkillsParams()))
    resource_uris = {resource.uri for resource in asyncio.run(mcp.list_resources())}

    for skill in catalog.skills:
        assert skill.uri in resource_uris
        assert skill.frontmatter["name"] == skill.uri.split("/")[-2]
        assert skill.uri in {resource.uri for resource in skill.resources}
        for manifest_entry in skill.resources:
            assert manifest_entry.uri in resource_uris
            contents = asyncio.run(mcp.read_resource(manifest_entry.uri))
            content = next(iter(contents)).content
            raw_content = content if isinstance(content, bytes) else content.encode("utf-8")
            assert len(raw_content) == manifest_entry.size
            assert f"sha256:{hashlib.sha256(raw_content).hexdigest()}" == manifest_entry.digest


def test_get_skill_returns_catalog_entry_and_rejects_unknown_uri():
    extension = SkillsCatalogExtension()
    listed = asyncio.run(extension._list_skills(None, ListSkillsParams()))
    uri = listed.skills[0].uri

    result = asyncio.run(extension._get_skill(None, GetSkillParams(uri=uri)))
    assert result.skill.uri == uri

    with pytest.raises(MCPError) as error:
        asyncio.run(extension._get_skill(None, GetSkillParams(uri="skill://solidworks/unknown/SKILL.md")))
    assert error.value.code == INVALID_PARAMS


def test_list_skills_rejects_a_cursor_not_issued_by_the_catalog():
    extension = SkillsCatalogExtension()

    with pytest.raises(MCPError) as error:
        asyncio.run(extension._list_skills(None, ListSkillsParams(cursor="999999")))
    assert error.value.code == INVALID_PARAMS


# ---------------------------------------------------------------------------
# Delivery to every client: get_skill tool, prompts, instructions
# ---------------------------------------------------------------------------

import json  # noqa: E402
import re  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

from solidworks_mcp import server as srv  # noqa: E402
from solidworks_mcp import skills as skill_catalog  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = ROOT / "src" / "solidworks_mcp" / "skills"
EIGHT = {
    "cad-plans",
    "part-design",
    "assembly-integration",
    "drawing-release",
    "manufacturing-review",
    "quality-validation",
    "cad-administration",
    "weldment-frames",
}


def _skill_files():
    return sorted(SKILLS_DIR.glob("*/*/SKILL.md")) + sorted(SKILLS_DIR.glob("*/*/references/*.md"))


def test_catalog_has_the_eight_skills():
    assert set(skill_catalog.skill_names()) == EIGHT


@pytest.mark.parametrize("path", _skill_files(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_skill_file_is_at_most_200_lines(path):
    assert len(path.read_text(encoding="utf-8").splitlines()) <= 200


@pytest.mark.parametrize("name", sorted(EIGHT))
def test_skills_route_dsl_first_and_python_last(name):
    text = next(SKILLS_DIR.glob(f"*/{name}/SKILL.md")).read_text(encoding="utf-8")
    routing = text[text.index("## Routing") :]
    routing = routing[: routing.index("\n## ", 1)]
    steps = re.findall(r"^\d\. (.+)$", routing, flags=re.MULTILINE)
    assert len(steps) == 4
    assert "execute_python" in steps[3]
    assert "last resort" in steps[3].lower()
    assert all("execute_python" not in step for step in steps[:3])
    first_plan = min(i for i in (text.find("execute_cad_plan"), text.find("run_batch")) if i >= 0)
    assert first_plan < text.index("execute_python")
    # Every other mention lives under the closing "Last resort" section.
    tail = text.index("## Last resort")
    body = text[: text.index("## Routing")] + text[text.index("## Routing") + len(routing) : tail]
    assert "execute_python" not in body


def test_get_skill_tool_lists_reads_and_rejects():
    listing = json.loads(srv.get_skill())
    assert listing["ok"]
    assert {s["name"] for s in listing["data"]["skills"]} == EIGHT

    body = json.loads(srv.get_skill("cad-plans"))["data"]
    assert body["content"].startswith("# CAD plans")  # frontmatter stripped
    assert "references/part-ops.md" in body["files"]

    reference = json.loads(srv.get_skill("cad-plans", "references/selectors.md"))["data"]
    assert "| `of` |" in reference["content"]

    missing = json.loads(srv.get_skill("no-such-skill"))
    assert not missing["ok"]
    assert missing["error"]["code"] == "SKILL_NOT_FOUND"


def test_every_skill_is_a_prompt_with_an_optional_task():
    prompts = {p.name: p for p in asyncio.run(mcp.list_prompts())}
    assert set(prompts) >= EIGHT
    assert [a.name for a in prompts["part-design"].arguments or []] == ["task"]
    assert not any(a.required for a in prompts["part-design"].arguments or [])

    result = asyncio.run(mcp.get_prompt("part-design", {"task": "Make a 40 mm cube"}))
    text = result.messages[0].content.text
    assert "# Part design" in text
    assert "Make a 40 mm cube" in text


def test_instructions_route_and_list_every_skill():
    text = mcp.instructions
    assert text.index("execute_cad_plan") < text.index("execute_python")
    for name in EIGHT:
        assert name in text
    assert "get_skill" in text


def test_skill_references_are_generated_from_the_registry():
    sys.path.insert(0, str(ROOT / "scripts"))
    import gen_skill_refs

    assert gen_skill_refs.main(["--check"]) == 0, "run: uv run python scripts/gen_skill_refs.py"


def _yaml_blocks():
    for path in sorted(SKILLS_DIR.glob("*/*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        for index, block in enumerate(re.findall(r"```yaml\n(.*?)```", text, flags=re.DOTALL)):
            if block.startswith("version: 1") and "..." not in block and "plan_file" not in block:
                yield pytest.param(block, id=f"{path.parent.name}-{index}")


@pytest.mark.parametrize("block", list(_yaml_blocks()))
def test_complete_skill_examples_are_valid_plans(block):
    result = json.loads(srv.inspect_cad_plan(block))
    assert result["ok"], result
    assert result["data"].get("valid", True), result["data"]
    assert not result["data"].get("problems"), result["data"]
