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
