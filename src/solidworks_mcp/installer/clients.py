"""Register the server with MCP clients, and remove it again.

Every client stores MCP servers a little differently. Each :class:`Client`
knows, per scope, which file to edit and under which key (or which CLI to call).
Edits are merges: other servers and settings are preserved, the previous file is
kept as ``<file>.bak``, and re-running produces the same result (idempotent).

Scopes:

* ``global`` -- the user's own configuration, for every project.
* ``project`` -- a config file inside the project, meant to be committed.
* ``local`` -- this project, this user only. Claude Code has a native local
  scope; other clients get the project file, which is then listed in
  ``.git/info/exclude`` so it is never committed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

SERVER_NAME = "solidworks"
SCOPES = ("global", "project", "local")


@dataclass
class Env:
    """Where things live. Tests point every root at a temporary directory."""

    home: Path
    appdata: Path | None
    localappdata: Path | None
    platform: str = sys.platform
    which: Callable[[str], str | None] = shutil.which
    run: Callable[..., subprocess.CompletedProcess] | None = None

    @classmethod
    def current(cls) -> Env:
        home = Path(os.environ.get("USERPROFILE") or Path.home()) if sys.platform == "win32" else Path.home()
        appdata = os.environ.get("APPDATA")
        localappdata = os.environ.get("LOCALAPPDATA")
        return cls(
            home=home,
            appdata=Path(appdata) if appdata else None,
            localappdata=Path(localappdata) if localappdata else None,
        )

    @property
    def windows(self) -> bool:
        return self.platform == "win32"

    @property
    def mac(self) -> bool:
        return self.platform == "darwin"

    def app_support(self) -> Path:
        """Per-user application data: %APPDATA%, ~/Library/Application Support, ~/.config."""
        if self.windows:
            return self.appdata or self.home / "AppData" / "Roaming"
        if self.mac:
            return self.home / "Library" / "Application Support"
        return Path(os.environ.get("XDG_CONFIG_HOME") or self.home / ".config")

    def execute(self, args: list[str]) -> subprocess.CompletedProcess:
        runner = self.run or subprocess.run
        return runner(args, capture_output=True, text=True, timeout=120)  # noqa: S603 - fixed argv


@dataclass
class Result:
    client: str
    scope: str
    action: str  # "added", "removed", "unchanged", "skipped", "failed"
    target: str
    note: str = ""

    def line(self) -> str:
        note = f" ({self.note})" if self.note else ""
        return f"  {self.client:<15} {self.action:<9} {self.target}{note}"


# ---------------------------------------------------------------------------
# file helpers
# ---------------------------------------------------------------------------


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # Some clients accept comments/trailing commas (JSONC). Strip them conservatively.
        stripped = re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE)
        stripped = re.sub(r",(\s*[}\]])", r"\1", stripped)
        data = json.loads(stripped)
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not hold a JSON object")
    return data


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    temp.replace(path)


def merge_json(path: Path, key_path: tuple[str, ...], name: str, entry: dict | None) -> str:
    """Set (or with ``entry=None`` remove) ``data[key_path...][name]``. Returns the action."""
    data = _read_json(path)
    node = data
    for key in key_path:
        child = node.get(key)
        if not isinstance(child, dict):
            if entry is None:
                return "unchanged"
            child = {}
            node[key] = child
        node = child
    if entry is None:
        if name not in node:
            return "unchanged"
        del node[name]
        _write(path, json.dumps(data, indent=2) + "\n")
        return "removed"
    if node.get(name) == entry:
        return "unchanged"
    node[name] = entry
    _write(path, json.dumps(data, indent=2) + "\n")
    return "added"


def _toml_string(value: str) -> str:
    return json.dumps(value)  # a TOML basic string is a JSON string


def merge_toml(path: Path, name: str, command: str, args: list[str] | None) -> str:
    """Add/replace (or with ``command=""`` remove) ``[mcp_servers.<name>]`` textually.

    Textual so it works without a TOML writer on Python 3.10 and keeps the user's
    comments and formatting everywhere else in the file.
    """
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    header = re.compile(rf"^\[mcp_servers\.{re.escape(name)}(?:\.[^\]]+)?\]\s*$", re.MULTILINE)
    lines = text.splitlines()
    kept: list[str] = []
    skipping = False
    for line in lines:
        if header.match(line):
            skipping = True
            continue
        if skipping and line.lstrip().startswith("["):
            skipping = False
        if not skipping:
            kept.append(line)
    removed = len(kept) != len(lines)
    body = "\n".join(kept).rstrip()
    if not command:
        if not removed:
            return "unchanged"
        _write(path, body + "\n" if body else "")
        return "removed"
    block = f"[mcp_servers.{name}]\ncommand = {_toml_string(command)}\nargs = {json.dumps(args or [])}\n"
    new = (body + "\n\n" if body else "") + block
    if new == text:
        return "unchanged"
    _write(path, new)
    return "added"


def git_exclude(project: Path, relative: str) -> None:
    """List ``relative`` in the repo's ``.git/info/exclude`` (local scope)."""
    git = project / ".git"
    if not git.is_dir():
        return
    exclude = git / "info" / "exclude"
    existing = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
    if relative in existing:
        return
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("\n".join([*existing, relative]) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# clients
# ---------------------------------------------------------------------------


@dataclass
class Client:
    key: str
    label: str
    #: scope -> (path builder, key path) for JSON clients
    detect: Callable[[Env], bool]
    configure: Callable[[Env, str, Path | None, dict, bool], list[Result]]
    scopes: tuple[str, ...] = SCOPES
    restart: str = ""


def _entry(command: str, args: list[str], vscode: bool = False) -> dict:
    entry: dict = {"command": command, "args": list(args)}
    if vscode:
        entry = {"type": "stdio", **entry}
    return entry


def _json_client(key: str, global_path, project_rel: str | None, key_path=("mcpServers",), vscode=False):
    def configure(env: Env, scope: str, project: Path | None, spec: dict, remove: bool) -> list[Result]:
        if scope == "global":
            paths = [p for p in global_path(env) if p is not None]
        else:
            if project_rel is None or project is None:
                return [Result(key, scope, "skipped", "-", "no project-level config; use global scope")]
            paths = [project / project_rel]
        results = []
        for path in paths:
            entry = None if remove else _entry(spec["command"], spec["args"], vscode)
            try:
                action = merge_json(path, key_path, spec["name"], entry)
            except (OSError, ValueError) as exc:
                results.append(Result(key, scope, "failed", str(path), str(exc)))
                continue
            if scope == "local" and project is not None and project_rel and not remove:
                git_exclude(project, project_rel)
            results.append(Result(key, scope, action, str(path)))
        return results

    return configure


def _claude_desktop_paths(env: Env) -> list[Path]:
    paths = [env.app_support() / "Claude" / "claude_desktop_config.json"]
    if env.windows and env.localappdata:
        # The Microsoft Store (MSIX) build keeps its config in a virtualised folder.
        packages = env.localappdata / "Packages"
        if packages.is_dir():
            for package in packages.glob("Claude_*"):
                paths.append(package / "LocalCache" / "Roaming" / "Claude" / "claude_desktop_config.json")
    return paths


def _antigravity_paths(env: Env) -> list[Path]:
    paths = [env.home / ".gemini" / "config" / "mcp_config.json"]
    legacy = env.home / ".gemini" / "antigravity" / "mcp_config.json"
    if legacy.exists():
        paths.append(legacy)
    return paths


def _vscode_user(env: Env) -> list[Path]:
    return [env.app_support() / "Code" / "User" / "mcp.json"]


def _claude_code(env: Env, scope: str, project: Path | None, spec: dict, remove: bool) -> list[Result]:
    native = {"global": "user", "project": "project", "local": "local"}[scope]
    cli = env.which("claude")
    if cli:

        def call(args: list[str]) -> subprocess.CompletedProcess:
            # claude mcp reads the project (local/project scopes) from the working directory.
            return _run_in(env, project, args) if project is not None else env.execute(args)

        call([cli, "mcp", "remove", spec["name"], "--scope", native])  # idempotent re-install
        if remove:
            return [Result("claude-code", scope, "removed", f"claude mcp (scope {native})")]
        completed = call(
            [cli, "mcp", "add", "--scope", native, spec["name"], "--", spec["command"], *spec["args"]]
        )
        if completed.returncode == 0:
            return [Result("claude-code", scope, "added", f"claude mcp (scope {native})")]
        note = (completed.stderr or completed.stdout or "").strip().splitlines()[-1:] or ["failed"]
        return [Result("claude-code", scope, "failed", "claude mcp add", note[0])]
    # No CLI: write the files Claude Code reads.
    if scope == "project":
        if project is None:
            return [Result("claude-code", scope, "skipped", "-", "project scope needs a project directory")]
        path = project / ".mcp.json"
        entry = None if remove else {"type": "stdio", **_entry(spec["command"], spec["args"])}
        return [
            Result("claude-code", scope, merge_json(path, ("mcpServers",), spec["name"], entry), str(path))
        ]
    path = env.home / ".claude.json"
    entry = None if remove else {"type": "stdio", **_entry(spec["command"], spec["args"])}
    key_path: tuple[str, ...] = ("mcpServers",)
    if scope == "local":
        if project is None:
            return [Result("claude-code", scope, "skipped", "-", "local scope needs a project directory")]
        key_path = ("projects", str(project.resolve()).replace("\\", "/"), "mcpServers")
    return [Result("claude-code", scope, merge_json(path, key_path, spec["name"], entry), str(path))]


def _run_in(env: Env, cwd: Path, args: list[str]) -> subprocess.CompletedProcess:
    runner = env.run or subprocess.run
    return runner(args, capture_output=True, text=True, timeout=120, cwd=str(cwd))  # noqa: S603


def _codex(env: Env, scope: str, project: Path | None, spec: dict, remove: bool) -> list[Result]:
    if scope == "global":
        path = env.home / ".codex" / "config.toml"
    else:
        if project is None:
            return [Result("codex", scope, "skipped", "-", "project scope needs a project directory")]
        path = project / ".codex" / "config.toml"
    try:
        action = merge_toml(path, spec["name"], "" if remove else spec["command"], spec["args"])
    except OSError as exc:
        return [Result("codex", scope, "failed", str(path), str(exc))]
    if scope == "local" and project is not None and not remove:
        git_exclude(project, ".codex/config.toml")
    return [Result("codex", scope, action, str(path))]


def _exists(*parts: Callable[[Env], Path]) -> Callable[[Env], bool]:
    return lambda env: any(p(env).exists() for p in parts)


CLIENTS: dict[str, Client] = {
    "claude-code": Client(
        "claude-code",
        "Claude Code",
        detect=lambda env: bool(env.which("claude")) or (env.home / ".claude").exists(),
        configure=_claude_code,
        restart="run /mcp or start a new session",
    ),
    "claude-desktop": Client(
        "claude-desktop",
        "Claude Desktop",
        detect=lambda env: any(p.parent.exists() for p in _claude_desktop_paths(env)),
        configure=_json_client("claude-desktop", _claude_desktop_paths, None),
        scopes=("global",),
        restart="quit it from the tray/menu bar and reopen",
    ),
    "cursor": Client(
        "cursor",
        "Cursor",
        detect=lambda env: bool(env.which("cursor")) or (env.home / ".cursor").exists(),
        configure=_json_client("cursor", lambda env: [env.home / ".cursor" / "mcp.json"], ".cursor/mcp.json"),
        restart="reload the window",
    ),
    "vscode": Client(
        "vscode",
        "VS Code (Copilot)",
        detect=lambda env: bool(env.which("code")) or (env.app_support() / "Code" / "User").exists(),
        configure=_json_client(
            "vscode", _vscode_user, ".vscode/mcp.json", key_path=("servers",), vscode=True
        ),
        restart="run 'Developer: Reload Window'",
    ),
    "antigravity": Client(
        "antigravity",
        "Antigravity",
        detect=lambda env: (
            bool(env.which("antigravity"))
            or (env.home / ".gemini" / "antigravity").exists()
            or (env.home / ".gemini" / "config").exists()
        ),
        configure=_json_client("antigravity", _antigravity_paths, ".agents/mcp_config.json"),
        restart="refresh MCP servers in Manage MCP Servers, or restart it",
    ),
    "gemini-cli": Client(
        "gemini-cli",
        "Gemini CLI",
        detect=lambda env: bool(env.which("gemini")) or (env.home / ".gemini" / "settings.json").exists(),
        configure=_json_client(
            "gemini-cli", lambda env: [env.home / ".gemini" / "settings.json"], ".gemini/settings.json"
        ),
        restart="start a new session",
    ),
    "codex": Client(
        "codex",
        "Codex",
        detect=lambda env: bool(env.which("codex")) or (env.home / ".codex").exists(),
        configure=_codex,
        restart="start a new session",
    ),
    "windsurf": Client(
        "windsurf",
        "Windsurf",
        detect=lambda env: (env.home / ".codeium" / "windsurf").exists(),
        configure=_json_client(
            "windsurf", lambda env: [env.home / ".codeium" / "windsurf" / "mcp_config.json"], None
        ),
        scopes=("global",),
        restart="refresh MCP servers in its settings",
    ),
}


def detect(env: Env) -> list[str]:
    found = []
    for key, client in CLIENTS.items():
        try:
            if client.detect(env):
                found.append(key)
        except OSError:
            continue
    return found


def configure(
    env: Env, clients: list[str], scope: str, project: Path | None, spec: dict, remove: bool = False
) -> list[Result]:
    results: list[Result] = []
    for key in clients:
        client = CLIENTS[key]
        effective = scope if scope in client.scopes else "global"
        if effective != scope and not remove:
            results.append(
                Result(
                    key, scope, "skipped", "-", f"{client.label} only has a global configuration; using it"
                )
            )
        try:
            results.extend(client.configure(env, effective, project, spec, remove))
        except Exception as exc:  # noqa: BLE001 - one client must not stop the others
            results.append(Result(key, effective, "failed", "-", str(exc)))
    return results


def registered(env: Env, project: Path | None, name: str = SERVER_NAME) -> dict[str, list[str]]:
    """Where the server is currently registered (for doctor). File-based check only."""
    found: dict[str, list[str]] = {}
    checks: list[tuple[str, Path, tuple[str, ...]]] = [
        ("claude-code", env.home / ".claude.json", ("mcpServers",)),
        ("cursor", env.home / ".cursor" / "mcp.json", ("mcpServers",)),
        ("vscode", _vscode_user(env)[0], ("servers",)),
        ("gemini-cli", env.home / ".gemini" / "settings.json", ("mcpServers",)),
        ("windsurf", env.home / ".codeium" / "windsurf" / "mcp_config.json", ("mcpServers",)),
    ]
    checks += [("claude-desktop", p, ("mcpServers",)) for p in _claude_desktop_paths(env)]
    checks += [("antigravity", p, ("mcpServers",)) for p in _antigravity_paths(env)]
    if project is not None:
        checks += [
            ("claude-code", project / ".mcp.json", ("mcpServers",)),
            ("cursor", project / ".cursor" / "mcp.json", ("mcpServers",)),
            ("vscode", project / ".vscode" / "mcp.json", ("servers",)),
            ("gemini-cli", project / ".gemini" / "settings.json", ("mcpServers",)),
            ("antigravity", project / ".agents" / "mcp_config.json", ("mcpServers",)),
        ]
    for client, path, key_path in checks:
        try:
            node = _read_json(path)
        except (OSError, ValueError):
            continue
        for key in key_path:
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, dict) and name in node:
            found.setdefault(client, []).append(str(path))
    codex = env.home / ".codex" / "config.toml"
    if codex.exists() and f"[mcp_servers.{name}]" in codex.read_text(encoding="utf-8", errors="replace"):
        found.setdefault("codex", []).append(str(codex))
    return found
