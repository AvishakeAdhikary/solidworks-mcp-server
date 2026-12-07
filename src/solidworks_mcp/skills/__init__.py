"""Serve bundled Agent Skills through the MCP Skills extension."""

from __future__ import annotations

import hashlib
import mimetypes
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Any

import yaml
from mcp.server.context import ServerRequestContext
from mcp.server.extension import Extension, MethodBinding
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp_types import (
    INVALID_PARAMS,
    CacheableResult,
    PaginatedRequestParams,
    PaginatedResult,
    RequestParams,
)
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

EXTENSION_ID = "io.modelcontextprotocol/skills"
SKILL_URI_ROOT = "skill://solidworks"
_PAGE_SIZE = 50
_CACHE_TTL_MS = 300_000
_SKILL_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)


class SkillResource(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    uri: str
    digest: str
    size: int = Field(ge=0)


class SkillEntry(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    uri: str
    frontmatter: dict[str, Any]
    resources: list[SkillResource]


class ListSkillsParams(PaginatedRequestParams):
    pass


class GetSkillParams(RequestParams):
    uri: str


class ListSkillsResult(PaginatedResult, CacheableResult):
    skills: list[SkillEntry]


class GetSkillResult(CacheableResult):
    skill: SkillEntry


@dataclass(frozen=True)
class SkillAsset:
    entry: SkillEntry
    content_by_uri: dict[str, tuple[bytes, str]]


def _iter_files(directory: Traversable, prefix: str = "") -> Iterator[tuple[str, Traversable]]:
    for item in sorted(directory.iterdir(), key=lambda path: path.name):
        relative_path = f"{prefix}/{item.name}" if prefix else item.name
        if item.is_file():
            yield relative_path, item
        elif item.is_dir():
            yield from _iter_files(item, relative_path)


def _parse_frontmatter(content: bytes, skill_directory: str) -> dict[str, Any]:
    text = content.decode("utf-8")
    match = _FRONTMATTER.match(text)
    if match is None:
        raise ValueError(f"{skill_directory}/SKILL.md must start with YAML frontmatter.")

    frontmatter = yaml.safe_load(match.group(1))
    if not isinstance(frontmatter, dict):
        raise ValueError(f"{skill_directory}/SKILL.md frontmatter must be a mapping.")

    name = frontmatter.get("name")
    description = frontmatter.get("description")
    if not isinstance(name, str) or not _SKILL_NAME.fullmatch(name) or len(name) > 64:
        raise ValueError(f"{skill_directory}/SKILL.md has an invalid skill name.")
    if name != skill_directory:
        raise ValueError(f"{skill_directory}/SKILL.md name must match its directory.")
    if not isinstance(description, str) or not 1 <= len(description) <= 1024:
        raise ValueError(f"{skill_directory}/SKILL.md needs a 1-1024 character description.")
    return frontmatter


def _load_assets() -> tuple[SkillAsset, ...]:
    package_root = files(__name__)
    assets: list[SkillAsset] = []
    for skill_directory in sorted(package_root.iterdir(), key=lambda path: path.name):
        if not skill_directory.is_dir():
            continue
        skill_file = skill_directory.joinpath("SKILL.md")
        if not skill_file.is_file():
            continue

        frontmatter = _parse_frontmatter(skill_file.read_bytes(), skill_directory.name)
        skill_root_uri = f"{SKILL_URI_ROOT}/{frontmatter['name']}"
        resources: list[SkillResource] = []
        content_by_uri: dict[str, tuple[bytes, str]] = {}
        for relative_path, path in _iter_files(skill_directory):
            raw_content = path.read_bytes()
            uri = f"{skill_root_uri}/{relative_path}"
            resources.append(
                SkillResource(
                    uri=uri,
                    digest=f"sha256:{hashlib.sha256(raw_content).hexdigest()}",
                    size=len(raw_content),
                )
            )
            mime_type = (
                "text/markdown"
                if path.suffix.lower() == ".md"
                else (mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            )
            content_by_uri[uri] = (raw_content, mime_type)

        skill_uri = f"{skill_root_uri}/SKILL.md"
        if skill_uri not in content_by_uri:
            raise ValueError(f"{skill_directory.name}/SKILL.md is missing from its resource manifest.")
        assets.append(
            SkillAsset(
                entry=SkillEntry(uri=skill_uri, frontmatter=frontmatter, resources=resources),
                content_by_uri=content_by_uri,
            )
        )
    if not assets:
        raise ValueError("No bundled Agent Skills were found.")
    return tuple(assets)


_ASSETS = _load_assets()
_ASSETS_BY_URI = {asset.entry.uri: asset for asset in _ASSETS}


class SkillsCatalogExtension(Extension):
    """Expose the bundled SolidWorks skill catalog via Skills over MCP."""

    identifier = EXTENSION_ID

    def methods(self) -> tuple[MethodBinding, ...]:
        return (
            MethodBinding(
                "skills/list",
                ListSkillsParams,
                self._list_skills,
                protocol_versions=frozenset({"2026-07-28"}),
            ),
            MethodBinding(
                "skills/get",
                GetSkillParams,
                self._get_skill,
                protocol_versions=frozenset({"2026-07-28"}),
            ),
        )

    async def _list_skills(
        self, _ctx: ServerRequestContext[Any, Any], params: ListSkillsParams
    ) -> ListSkillsResult:
        cursor = params.cursor
        if cursor is None:
            offset = 0
        elif cursor in {str(page_offset) for page_offset in range(0, max(1, len(_ASSETS)), _PAGE_SIZE)}:
            offset = int(cursor)
        else:
            raise MCPError(code=INVALID_PARAMS, message="Invalid skill listing cursor.")

        page = _ASSETS[offset : offset + _PAGE_SIZE]
        next_cursor = str(offset + _PAGE_SIZE) if offset + _PAGE_SIZE < len(_ASSETS) else None
        return ListSkillsResult(
            skills=[asset.entry for asset in page],
            next_cursor=next_cursor,
            ttl_ms=_CACHE_TTL_MS,
            cache_scope="public",
        )

    async def _get_skill(
        self, _ctx: ServerRequestContext[Any, Any], params: GetSkillParams
    ) -> GetSkillResult:
        asset = _ASSETS_BY_URI.get(params.uri)
        if asset is None:
            raise MCPError(code=INVALID_PARAMS, message=f"Unknown skill URI: {params.uri}")
        return GetSkillResult(skill=asset.entry, ttl_ms=_CACHE_TTL_MS, cache_scope="public")


def _resource_reader(content: bytes, mime_type: str) -> Callable[[], str | bytes]:
    if mime_type.startswith("text/"):
        text = content.decode("utf-8")

        def read_text() -> str:
            return text

        return read_text

    def read_binary() -> bytes:
        return content

    return read_binary


def register_skill_resources(server: MCPServer) -> None:
    """Register every bundled skill file as an ordinary MCP resource."""
    for asset in _ASSETS:
        for uri, (content, mime_type) in asset.content_by_uri.items():
            server.resource(
                uri,
                name=uri.rsplit("/", 1)[-1],
                description=f"Supporting file for the {asset.entry.frontmatter['name']} Agent Skill.",
                mime_type=mime_type,
            )(_resource_reader(content, mime_type))
