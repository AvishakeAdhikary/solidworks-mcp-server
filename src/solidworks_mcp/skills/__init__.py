"""Serve bundled Agent Skills through the MCP Skills extension."""

from __future__ import annotations

import hashlib
import mimetypes
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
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


def _iter_files(directory: Path, prefix: str = "") -> Iterator[tuple[str, Path]]:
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


#: Departments, in the order a job flows through a company: the shared plan language first,
#: then engineering, documentation, manufacturing, quality and administration. Each is a
#: folder holding its role skills (``<department>/<skill>/SKILL.md``).
DEPARTMENTS: dict[str, str] = {
    "foundation": "Foundation (every role loads it)",
    "engineering": "Engineering",
    "documentation": "Documentation",
    "manufacturing": "Manufacturing",
    "quality": "Quality",
    "administration": "Administration",
}


def skill_directories(root: Path | None = None) -> list[tuple[str, Path]]:
    """``(department, skill directory)`` for every skill under ``root``, sorted by skill name.

    Skills live one level down, in a department folder; a skill directly under ``root`` is
    accepted too (department ``""``). Skill names stay flat and unique, so installed copies,
    prompts and ``skill://`` URIs do not depend on the folder layout.
    """
    root = root or Path(__file__).parent
    found: list[tuple[str, Path]] = []
    for item in sorted(p for p in root.iterdir() if p.is_dir() and p.name != "__pycache__"):
        if item.joinpath("SKILL.md").is_file():
            found.append(("", item))
            continue
        found.extend(
            (item.name, child) for child in sorted(item.iterdir()) if child.joinpath("SKILL.md").is_file()
        )
    return sorted(found, key=lambda pair: pair[1].name)


def _load_assets() -> tuple[SkillAsset, ...]:
    assets: list[SkillAsset] = []
    for department, skill_directory in skill_directories():
        skill_file = skill_directory.joinpath("SKILL.md")
        _DEPARTMENT_OF[skill_directory.name] = department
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


_DEPARTMENT_OF: dict[str, str] = {}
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


# ---------------------------------------------------------------------------
# Delivery to hosts without the Skills extension
#
# Most hosts (Claude Code, Claude Desktop, Cursor, Antigravity, Codex, Gemini CLI,
# Windsurf) do not implement skills/list. For them the same files reach the model
# three ways: the catalog is written into the server instructions, the
# ``get_skill`` tool returns any skill file on demand, and every skill is also an
# MCP prompt (a slash command such as ``/mcp__solidworks__part-design`` in
# Claude Code). None of this changes the extension or the skill:// resources.
# ---------------------------------------------------------------------------


def skill_names() -> list[str]:
    return [asset.entry.frontmatter["name"] for asset in _ASSETS]


def _asset(name: str) -> SkillAsset | None:
    return next((a for a in _ASSETS if a.entry.frontmatter["name"] == name), None)


def _relative(asset: SkillAsset, uri: str) -> str:
    return uri[len(f"{SKILL_URI_ROOT}/{asset.entry.frontmatter['name']}/") :]


def catalog() -> list[dict]:
    """Name, description and files of every bundled skill."""
    return [
        {
            "name": asset.entry.frontmatter["name"],
            "description": asset.entry.frontmatter["description"],
            "department": _DEPARTMENT_OF.get(asset.entry.frontmatter["name"], ""),
            "files": [_relative(asset, uri) for uri in asset.content_by_uri],
        }
        for asset in _ASSETS
    ]


def read_skill(name: str, file: str | None = None) -> dict:
    """One skill's SKILL.md (or one of its files) as text. Raises ``KeyError``."""
    asset = _asset(name)
    if asset is None:
        raise KeyError(f"Unknown skill '{name}'. Skills: {', '.join(skill_names())}.")
    relative = (file or "SKILL.md").replace("\\", "/").lstrip("/")
    uri = f"{SKILL_URI_ROOT}/{name}/{relative}"
    if uri not in asset.content_by_uri:
        files = ", ".join(_relative(asset, u) for u in asset.content_by_uri)
        raise KeyError(f"Skill '{name}' has no file '{relative}'. Files: {files}.")
    content, mime_type = asset.content_by_uri[uri]
    # Windows checkouts (core.autocrlf) carry CRLF; agents get plain LF text.
    text = content.decode("utf-8").replace("\r\n", "\n")
    if relative == "SKILL.md":
        match = _FRONTMATTER.match(text)
        if match:
            text = text[match.end() :].lstrip("\n")
    others = [_relative(asset, u) for u in asset.content_by_uri if u != uri]
    return {
        "skill": name,
        "file": relative,
        "uri": uri,
        "mime_type": mime_type,
        "content": text,
        "files": others,
    }


def _prompt_renderer(name: str) -> Callable[..., str]:
    def render(task: str = "") -> str:
        body = read_skill(name)["content"]
        request = f"\n\n## Task\n\n{task.strip()}\n" if task and task.strip() else ""
        return (
            f"Follow the SolidWorks '{name}' skill below for this work. Load its reference files "
            f"with get_skill(name='{name}', file=...) only when needed.\n\n{body}{request}"
        )

    return render


def register_skill_prompts(server: MCPServer) -> None:
    """Expose every skill as an MCP prompt (slash command in hosts that show prompts)."""
    for asset in _ASSETS:
        name = asset.entry.frontmatter["name"]
        server.prompt(
            name=name,
            title=f"SolidWorks: {name.replace('-', ' ')}",
            description=asset.entry.frontmatter["description"],
        )(_prompt_renderer(name))


#: Routing ladder shared by the instructions and every skill.
ROUTING = (
    "Routing (fewest round trips first): "
    "(1) execute_cad_plan for ANY multi-step creation or change -- one plan, or a project of parts, "
    "assemblies and drawings, or a .yaml path; describe_cad_ops gives the exact fields. "
    "(2) run_batch to chain reads, analysis or other typed tools in one call. "
    "(3) a single typed tool only for one isolated query. "
    "(4) execute_python only for an API gap 1-3 cannot reach; state the gap first."
)


def server_instructions() -> str:
    """The MCP ``instructions`` text: routing, conventions and the skill catalog."""
    lines = [
        "Drives SolidWorks 2018-2027 on this machine through COM.",
        "",
        ROUTING,
        "",
        "Before a multi-step CAD task, call get_skill(name) for the matching skill below and follow it "
        "(hosts with Skills over MCP also see them via skills/list; Claude Code also as "
        "/mcp__solidworks__<skill> prompts):",
    ]
    items = catalog()
    order = list(DEPARTMENTS) + sorted({i["department"] for i in items} - set(DEPARTMENTS))
    for department in order:
        members = [i for i in items if i["department"] == department]
        if members:
            lines.append(f"{DEPARTMENTS.get(department, department.title() or 'Other')}:")
            lines.extend(f"- {i['name']}: {i['description']}" for i in members)
    lines.extend(
        [
            "",
            "Conventions: lengths default to mm (every tool takes `unit`), angles are degrees. Select "
            "geometry by meaning ({of: feature, select: top}) or by index from analyze_model, never by "
            "guessed coordinates. New projects use industry layout and naming (GBX-P0001_Housing, drawing "
            "named like its model) unless the folder already has a convention, which is followed.",
            "Memory: the server closes idle, saved documents when free RAM is low and reports unsaved ones "
            "under state.memory.needs_confirmation -- ask the user before manage_memory(action='release', "
            "save=[...]).",
            "Every tool returns JSON with `ok`; failures carry error.code and error.hint "
            "naming the next action.",
        ]
    )
    return "\n".join(lines)
