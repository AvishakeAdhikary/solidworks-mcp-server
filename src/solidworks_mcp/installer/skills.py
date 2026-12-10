"""Install the bundled skills where clients load Agent Skills from disk.

Claude Code, Codex, Cursor and Gemini CLI discover ``<root>/<skill>/SKILL.md``
by themselves and trigger a skill from its description -- no slash command, no
tool call. Copies are named ``solidworks-<skill>`` so they never collide with
the user's own skills, and a manifest records what this installer wrote: a
re-install updates only files that are still exactly as written, and uninstall
removes only those. A skill the user edited is left alone (and reported).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .clients import Env, git_exclude

PREFIX = "solidworks-"
MANIFEST = ".solidworks-mcp-skills.json"
_NAME_LINE = re.compile(r"^name:\s*.*$", re.MULTILINE)

#: client -> (global root, project root relative to the project)
SKILL_ROOTS: dict[str, tuple[str, str]] = {
    "claude-code": ("~/.claude/skills", ".claude/skills"),
    "codex": ("~/.codex/skills", ".agents/skills"),
    "cursor": ("~/.cursor/skills", ".cursor/skills"),
    "gemini-cli": ("~/.gemini/skills", ".gemini/skills"),
}
#: Cursor also reads .claude/skills and .agents/skills: skip it when those are written.
_COVERED_BY = {"cursor": ("claude-code", "codex")}


@dataclass
class SkillResult:
    root: str
    written: int = 0
    unchanged: int = 0
    removed: int = 0
    kept: list[str] | None = None

    def line(self) -> str:
        parts = [f"{self.written} written", f"{self.unchanged} unchanged"]
        if self.removed:
            parts.append(f"{self.removed} removed")
        if self.kept:
            parts.append(f"kept your edits to {', '.join(self.kept)}")
        return f"  skills -> {self.root}: {', '.join(parts)}"


def bundled() -> dict[str, dict[str, bytes]]:
    """``{skill name: {relative path: bytes}}`` from the package."""
    from ..skills import skill_directories

    root = Path(__file__).resolve().parent.parent / "skills"
    out: dict[str, dict[str, bytes]] = {}
    for _department, skill_dir in skill_directories(root):
        files = {}
        for path in sorted(skill_dir.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                files[path.relative_to(skill_dir).as_posix()] = path.read_bytes()
        out[skill_dir.name] = files
    return out


def _renamed(name: str, relative: str, content: bytes) -> bytes:
    if relative != "SKILL.md":
        return content
    text = content.decode("utf-8")
    return _NAME_LINE.sub(f"name: {PREFIX}{name}", text, count=1).encode("utf-8")


def roots(env: Env, clients: list[str], scope: str, project: Path | None) -> list[Path]:
    selected = [c for c in clients if c in SKILL_ROOTS]
    out: list[Path] = []
    for client in selected:
        if any(other in selected for other in _COVERED_BY.get(client, ())):
            continue
        global_root, project_root = SKILL_ROOTS[client]
        if scope == "global":
            path = env.home / global_root.removeprefix("~/")
        elif project is not None:
            path = project / project_root
        else:
            continue
        if path not in out:
            out.append(path)
    return out


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _manifest(root: Path) -> dict[str, str]:
    try:
        data = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
        return dict(data.get("files", {}))
    except (OSError, ValueError):
        return {}


def _save_manifest(root: Path, files: dict[str, str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / MANIFEST).write_text(
        json.dumps({"files": files}, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )


def install(root: Path, project: Path | None = None, local: bool = False) -> SkillResult:
    manifest = _manifest(root)
    result = SkillResult(str(root), kept=[])
    for name, files in bundled().items():
        for relative, content in files.items():
            data = _renamed(name, relative, content)
            key = f"{PREFIX}{name}/{relative}"
            target = root / key
            if target.exists():
                current = _digest(target.read_bytes())
                if current == _digest(data):
                    manifest[key] = current
                    result.unchanged += 1
                    continue
                if manifest.get(key) != current:
                    result.kept.append(key)  # edited (or not ours): never overwrite
                    continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            manifest[key] = _digest(data)
            result.written += 1
    _save_manifest(root, manifest)
    if local and project is not None:
        try:
            git_exclude(project, root.relative_to(project).as_posix() + "/" + PREFIX + "*")
        except ValueError:
            pass
    return result


def uninstall(root: Path) -> SkillResult:
    manifest = _manifest(root)
    result = SkillResult(str(root), kept=[])
    for key, digest in sorted(manifest.items()):
        target = root / key
        if not target.exists():
            continue
        if _digest(target.read_bytes()) != digest:
            result.kept.append(key)
            continue
        target.unlink()
        result.removed += 1
    for skill_dir in sorted(root.glob(f"{PREFIX}*"), reverse=True):
        for folder in sorted((p for p in skill_dir.rglob("*") if p.is_dir()), reverse=True):
            if not any(folder.iterdir()):
                folder.rmdir()
        if skill_dir.is_dir() and not any(skill_dir.iterdir()):
            skill_dir.rmdir()
    remaining = {k: v for k, v in manifest.items() if (root / k).exists()}
    if remaining:
        _save_manifest(root, remaining)
    elif (root / MANIFEST).exists():
        (root / MANIFEST).unlink()
    return result
