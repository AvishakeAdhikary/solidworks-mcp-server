"""Client registration and native skill install, against a throwaway home.

Nothing here touches the real machine: every path comes from an ``Env`` rooted
in ``tmp_path``, and client CLIs (claude, codex) are replaced by a recorder.
The one-line installer scripts themselves are exercised in CI, not here.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from solidworks_mcp import cli
from solidworks_mcp.installer import clients, skills
from solidworks_mcp.installer.clients import CLIENTS, Env, configure, merge_json, merge_toml

SPEC = {"name": "solidworks", "command": "C:/sw/.venv/Scripts/solidworks-mcp.exe", "args": []}


def env_for(tmp_path, platform="win32", which=None, run=None) -> Env:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    return Env(
        home=home,
        appdata=home / "AppData" / "Roaming",
        localappdata=home / "AppData" / "Local",
        platform=platform,
        which=which or (lambda _name: None),
        run=run,
    )


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class TestMerge:
    def test_json_merge_keeps_other_servers_and_backs_up(self, tmp_path):
        path = tmp_path / "mcp.json"
        path.write_text(
            json.dumps({"mcpServers": {"other": {"command": "x"}}, "theme": "dark"}), encoding="utf-8"
        )
        assert merge_json(path, ("mcpServers",), "solidworks", {"command": "a", "args": []}) == "added"
        data = read(path)
        assert data["theme"] == "dark"
        assert set(data["mcpServers"]) == {"other", "solidworks"}
        assert (tmp_path / "mcp.json.bak").exists()
        assert merge_json(path, ("mcpServers",), "solidworks", {"command": "a", "args": []}) == "unchanged"
        assert merge_json(path, ("mcpServers",), "solidworks", None) == "removed"
        assert set(read(path)["mcpServers"]) == {"other"}

    def test_json_merge_reads_jsonc(self, tmp_path):
        path = tmp_path / "mcp.json"
        path.write_text('{\n  // my servers\n  "servers": {"a": {"command": "x"},},\n}\n', encoding="utf-8")
        assert merge_json(path, ("servers",), "solidworks", {"command": "b"}) == "added"
        assert set(read(path)["servers"]) == {"a", "solidworks"}

    def test_toml_merge_is_idempotent_and_keeps_the_rest(self, tmp_path):
        path = tmp_path / "config.toml"
        path.write_text('model = "o4"\n\n[mcp_servers.other]\ncommand = "x"\n', encoding="utf-8")
        assert merge_toml(path, "solidworks", "C:\\sw\\solidworks-mcp.exe", []) == "added"
        text = path.read_text(encoding="utf-8")
        assert 'model = "o4"' in text
        assert "[mcp_servers.other]" in text
        assert 'command = "C:\\\\sw\\\\solidworks-mcp.exe"' in text  # a valid TOML basic string
        assert merge_toml(path, "solidworks", "C:\\sw\\solidworks-mcp.exe", []) == "unchanged"
        assert merge_toml(path, "solidworks", "", None) == "removed"
        assert "[mcp_servers.solidworks]" not in path.read_text(encoding="utf-8")


class TestClients:
    def test_global_scope_writes_each_client_where_it_reads(self, tmp_path):
        env = env_for(tmp_path)
        results = configure(env, list(CLIENTS), "global", None, SPEC)
        assert not [r for r in results if r.action == "failed"], results
        home = env.home
        appdata = env.appdata
        assert read(home / ".cursor" / "mcp.json")["mcpServers"]["solidworks"]["command"] == SPEC["command"]
        assert read(appdata / "Code" / "User" / "mcp.json")["servers"]["solidworks"]["type"] == "stdio"
        assert "solidworks" in read(appdata / "Claude" / "claude_desktop_config.json")["mcpServers"]
        assert "solidworks" in read(home / ".gemini" / "settings.json")["mcpServers"]
        assert "solidworks" in read(home / ".gemini" / "config" / "mcp_config.json")["mcpServers"]
        assert "solidworks" in read(home / ".codeium" / "windsurf" / "mcp_config.json")["mcpServers"]
        assert "[mcp_servers.solidworks]" in (home / ".codex" / "config.toml").read_text(encoding="utf-8")
        # No claude CLI: Claude Code's own user config file.
        assert read(home / ".claude.json")["mcpServers"]["solidworks"]["type"] == "stdio"

    def test_rerun_is_unchanged_and_uninstall_removes_everything(self, tmp_path):
        env = env_for(tmp_path)
        configure(env, list(CLIENTS), "global", None, SPEC)
        again = configure(env, list(CLIENTS), "global", None, SPEC)
        assert {r.action for r in again if r.action != "skipped"} == {"unchanged"}
        configure(env, list(CLIENTS), "global", None, SPEC, remove=True)
        assert clients.registered(env, None) == {}

    def test_project_scope_writes_shared_project_files(self, tmp_path):
        env = env_for(tmp_path)
        project = tmp_path / "proj"
        project.mkdir()
        configure(env, ["claude-code", "cursor", "vscode", "gemini-cli", "codex"], "project", project, SPEC)
        assert "solidworks" in read(project / ".mcp.json")["mcpServers"]
        assert "solidworks" in read(project / ".cursor" / "mcp.json")["mcpServers"]
        assert "solidworks" in read(project / ".vscode" / "mcp.json")["servers"]
        assert "solidworks" in read(project / ".gemini" / "settings.json")["mcpServers"]
        assert (project / ".codex" / "config.toml").exists()

    def test_local_scope_keeps_files_out_of_git(self, tmp_path):
        env = env_for(tmp_path)
        project = tmp_path / "proj"
        (project / ".git" / "info").mkdir(parents=True)
        configure(env, ["cursor", "claude-code"], "local", project, SPEC)
        exclude = (project / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        assert ".cursor/mcp.json" in exclude
        # Claude Code local scope: per-project entry in ~/.claude.json, not a repo file.
        projects = read(env.home / ".claude.json")["projects"]
        assert any("solidworks" in v["mcpServers"] for v in projects.values())
        assert not (project / ".mcp.json").exists()

    def test_global_only_clients_say_so_for_project_scope(self, tmp_path):
        env = env_for(tmp_path)
        project = tmp_path / "proj"
        project.mkdir()
        results = configure(env, ["windsurf"], "project", project, SPEC)
        assert results[0].action == "skipped"
        assert "global" in results[0].note
        assert "solidworks" in read(env.home / ".codeium" / "windsurf" / "mcp_config.json")["mcpServers"]

    def test_claude_cli_is_used_when_present(self, tmp_path):
        seen: list[list[str]] = []

        def run(args, **_kwargs):
            seen.append(list(args))
            return subprocess.CompletedProcess(args, 0, "", "")

        env = env_for(tmp_path, which=lambda name: f"/bin/{name}" if name == "claude" else None, run=run)
        results = configure(env, ["claude-code"], "global", None, SPEC)
        assert results[0].action == "added"
        assert seen[-1][:6] == ["/bin/claude", "mcp", "add", "--scope", "user", "solidworks"]
        assert seen[-1][-1] == SPEC["command"]

    def test_one_failing_client_does_not_stop_the_others(self, tmp_path):
        env = env_for(tmp_path)
        (env.home / ".cursor").mkdir()
        (env.home / ".cursor" / "mcp.json").write_text("[not an object]", encoding="utf-8")
        results = {r.client: r.action for r in configure(env, ["cursor", "gemini-cli"], "global", None, SPEC)}
        assert results == {"cursor": "failed", "gemini-cli": "added"}

    def test_mac_and_linux_paths(self, tmp_path):
        mac = env_for(tmp_path / "m", platform="darwin")
        configure(mac, ["claude-desktop", "vscode"], "global", None, SPEC)
        support = mac.home / "Library" / "Application Support"
        assert (support / "Claude" / "claude_desktop_config.json").exists()
        assert (support / "Code" / "User" / "mcp.json").exists()


class TestSkills:
    def test_install_prefixes_names_and_never_overwrites_edits(self, tmp_path):
        root = tmp_path / "skills"
        first = skills.install(root)
        assert first.written > 0
        skill = root / "solidworks-cad-plans" / "SKILL.md"
        assert "name: solidworks-cad-plans" in skill.read_text(encoding="utf-8")
        assert (root / "solidworks-cad-plans" / "references" / "part-ops.md").exists()

        assert skills.install(root).written == 0  # idempotent

        edited = root / "solidworks-part-design" / "SKILL.md"
        edited.write_text("my own version", encoding="utf-8")
        result = skills.install(root)
        assert "solidworks-part-design/SKILL.md" in result.kept
        assert edited.read_text(encoding="utf-8") == "my own version"

        removed = skills.uninstall(root)
        assert removed.removed > 0
        assert not skill.exists()
        assert edited.exists()  # the user's edit survives uninstall too

    def test_user_skills_without_the_prefix_are_untouched(self, tmp_path):
        root = tmp_path / "skills"
        mine = root / "cad-plans" / "SKILL.md"
        mine.parent.mkdir(parents=True)
        mine.write_text("---\nname: cad-plans\n---\nmine", encoding="utf-8")
        skills.install(root)
        skills.uninstall(root)
        assert mine.read_text(encoding="utf-8").endswith("mine")

    def test_roots_per_client_and_scope(self, tmp_path):
        env = env_for(tmp_path)
        project = tmp_path / "proj"
        user = skills.roots(env, ["claude-code", "codex", "cursor"], "global", None)
        assert env.home / ".claude" / "skills" in user
        assert env.home / ".codex" / "skills" in user
        assert env.home / ".cursor" / "skills" not in user  # Cursor reads .claude/skills too
        assert project / ".claude" / "skills" in skills.roots(env, ["claude-code"], "project", project)


class TestCli:
    def test_no_arguments_still_runs_the_server(self, monkeypatch):
        called = []
        monkeypatch.setattr("solidworks_mcp.server.main", lambda: called.append(True))
        cli.main([])
        assert called == [True]

    def test_version_and_help(self, capsys):
        with pytest.raises(SystemExit) as stop:
            cli.main(["--version"])
        assert stop.value.code == 0
        assert "solidworks-mcp" in capsys.readouterr().out

    def test_install_non_interactive_into_a_temp_home(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(clients.Env, "current", classmethod(lambda cls: env_for(tmp_path)))
        code = cli.run_cli(["install", "--scope", "global", "--clients", "cursor,claude-code", "--yes",
                            "--command", "C:/x/solidworks-mcp.exe"])  # fmt: skip
        assert code == 0
        assert (
            read(home / ".cursor" / "mcp.json")["mcpServers"]["solidworks"]["command"]
            == "C:/x/solidworks-mcp.exe"
        )
        assert (home / ".claude" / "skills" / "solidworks-cad-plans" / "SKILL.md").exists()

        assert (
            cli.run_cli(["uninstall", "--scope", "global", "--clients", "cursor,claude-code", "--yes"]) == 0
        )
        assert "solidworks" not in read(home / ".cursor" / "mcp.json")["mcpServers"]
        assert not (home / ".claude" / "skills" / "solidworks-cad-plans").exists()

    def test_unknown_client_is_an_error(self, tmp_path, monkeypatch):
        monkeypatch.setattr(clients.Env, "current", classmethod(lambda cls: env_for(tmp_path)))
        with pytest.raises(SystemExit):
            cli.run_cli(["install", "--scope", "global", "--clients", "notepad", "--yes"])
