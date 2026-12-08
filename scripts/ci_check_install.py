"""Check what the one-line installer wrote, for the CI installer job.

    python scripts/ci_check_install.py --home <HOME> present
    python scripts/ci_check_install.py --home <HOME> absent

``present``: every global client config names the server with an absolute command
that exists, and the native skills are installed. ``absent``: after
``solidworks-mcp uninstall`` none of that remains. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

NAME = "solidworks"
JSON_CONFIGS = {
    "cursor": (".cursor/mcp.json", ("mcpServers",)),
    "gemini-cli": (".gemini/settings.json", ("mcpServers",)),
    "windsurf": (".codeium/windsurf/mcp_config.json", ("mcpServers",)),
    "claude-code": (".claude.json", ("mcpServers",)),
}
SKILL = ".claude/skills/solidworks-cad-plans/SKILL.md"


def _entry(path: Path, keys: tuple[str, ...]) -> dict | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    for key in keys:
        data = data.get(key) or {}
    return data.get(NAME)


def _codex_command(path: Path) -> str | None:
    if not path.exists():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    inside = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            inside = stripped == f"[mcp_servers.{NAME}]"
        elif inside and stripped.startswith("command"):
            return json.loads(stripped.split("=", 1)[1].strip())
    return None


def check(home: Path, expect: str) -> list[str]:
    problems: list[str] = []
    commands: dict[str, str | None] = {}
    for client, (rel, keys) in JSON_CONFIGS.items():
        entry = _entry(home / rel, keys)
        commands[client] = entry.get("command") if entry else None
    commands["codex"] = _codex_command(home / ".codex" / "config.toml")

    for client, command in commands.items():
        if expect == "present":
            if not command:
                problems.append(f"{client}: no '{NAME}' entry")
            elif not Path(command).is_absolute() or not Path(command).exists():
                problems.append(f"{client}: command {command!r} is not an existing absolute path")
        elif command:
            problems.append(f"{client}: '{NAME}' entry still present after uninstall")

    skill = home / SKILL
    if expect == "present" and not skill.exists():
        problems.append(f"skills: {skill} missing")
    if expect == "absent" and skill.exists():
        problems.append(f"skills: {skill} still present after uninstall")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("expect", choices=("present", "absent"))
    args = parser.parse_args()
    problems = check(args.home, args.expect)
    for problem in problems:
        print(f"FAIL {problem}")
    if not problems:
        print(f"OK   installer output is {args.expect} under {args.home}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
