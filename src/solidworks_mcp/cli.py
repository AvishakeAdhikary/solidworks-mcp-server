"""``solidworks-mcp`` command line.

With no arguments it runs the MCP server over stdio, exactly as before, so every
existing client configuration keeps working. Subcommands set the machine up::

    solidworks-mcp install   [--scope global|project|local] [--project DIR]
                             [--clients all|detected|claude-code,cursor,...] [--yes]
    solidworks-mcp uninstall [same options]
    solidworks-mcp doctor    [--offline] [--project DIR]
    solidworks-mcp skills install|uninstall --clients ... [--scope ...] [--project DIR]

Options fall back to environment variables (for the one-line installers and CI):
``SOLIDWORKS_MCP_SCOPE``, ``SOLIDWORKS_MCP_CLIENTS``, ``SOLIDWORKS_MCP_PROJECT_DIR``,
``SOLIDWORKS_MCP_COMMAND``, ``SOLIDWORKS_MCP_YES``.
"""

from __future__ import annotations

import argparse
import os
import platform
import sys
from pathlib import Path

SUBCOMMANDS = {"install", "uninstall", "doctor", "skills"}


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if args and (args[0] in SUBCOMMANDS or args[0] in ("-h", "--help", "--version")):
        raise SystemExit(run_cli(args))
    from .server import main as serve

    serve()


# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    from . import __version__

    parser = argparse.ArgumentParser(
        prog="solidworks-mcp", description="SolidWorks MCP server and setup tool."
    )
    parser.add_argument("--version", action="version", version=f"solidworks-mcp {__version__}")
    sub = parser.add_subparsers(dest="command")

    def scoped(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--scope", choices=("global", "project", "local"), default=os.environ.get("SOLIDWORKS_MCP_SCOPE")
        )
        p.add_argument(
            "--project", default=os.environ.get("SOLIDWORKS_MCP_PROJECT_DIR"), help="project directory"
        )
        p.add_argument(
            "--clients",
            default=os.environ.get("SOLIDWORKS_MCP_CLIENTS"),
            help="all, detected, or a comma list: " + ", ".join(_client_keys()),
        )
        p.add_argument("--name", default=os.environ.get("SOLIDWORKS_MCP_NAME", "solidworks"))
        p.add_argument(
            "-y", "--yes", action="store_true", default=_truthy(os.environ.get("SOLIDWORKS_MCP_YES"))
        )

    install = sub.add_parser("install", help="register the server with MCP clients")
    scoped(install)
    install.add_argument("--command", dest="server_command", default=os.environ.get("SOLIDWORKS_MCP_COMMAND"))
    install.add_argument("--no-skills", action="store_true", help="do not install skills natively")
    uninstall = sub.add_parser("uninstall", help="remove the server from MCP clients")
    scoped(uninstall)
    doctor = sub.add_parser("doctor", help="check the installation")
    doctor.add_argument("--offline", action="store_true", help="skip SolidWorks/COM checks")
    doctor.add_argument("--project", default=os.environ.get("SOLIDWORKS_MCP_PROJECT_DIR"))
    skills = sub.add_parser("skills", help="install the skills where clients load them from disk")
    skills.add_argument("action", choices=("install", "uninstall"))
    scoped(skills)
    return parser


def _client_keys() -> list[str]:
    from .installer.clients import CLIENTS

    return list(CLIENTS)


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on", "y"}


def run_cli(argv: list[str]) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "doctor":
        return doctor(offline=args.offline, project=Path(args.project) if args.project else None)
    return _setup(args)


# ---------------------------------------------------------------------------
# install / uninstall / skills
# ---------------------------------------------------------------------------


def _ask(prompt: str, default: str, interactive: bool) -> str:
    if not interactive:
        return default
    try:
        answer = input(f"{prompt} [{default}]: ").strip()
    except EOFError:
        return default
    return answer or default


def _interactive(args) -> bool:
    return not args.yes and sys.stdin is not None and sys.stdin.isatty()


def default_command() -> list[str]:
    """The absolute command clients should launch: the venv's console script."""
    scripts = Path(sys.executable).parent
    exe = scripts / ("solidworks-mcp.exe" if os.name == "nt" else "solidworks-mcp")
    if exe.exists():
        return [str(exe)]
    return [sys.executable, "-m", "solidworks_mcp"]


def _resolve_clients(text: str | None, env, interactive: bool) -> list[str]:
    from .installer.clients import CLIENTS, detect

    detected = detect(env)
    if not text:
        default = ",".join(detected) or "claude-code"
        if interactive:
            print("MCP clients found on this machine: " + (", ".join(detected) or "none"))
            print("Available: " + ", ".join(CLIENTS))
        text = _ask("Register with which clients (comma list, 'all' or 'detected')", default, interactive)
    text = text.strip().lower()
    if text == "all":
        return list(CLIENTS)
    if text == "detected":
        return detected
    chosen = [c.strip() for c in text.split(",") if c.strip()]
    unknown = [c for c in chosen if c not in CLIENTS]
    if unknown:
        raise SystemExit(f"Unknown client(s): {', '.join(unknown)}. Choose from: {', '.join(CLIENTS)}.")
    return chosen


def _setup(args) -> int:
    from .installer import clients as clients_mod

    env = clients_mod.Env.current()
    interactive = _interactive(args)
    scope = args.scope or _ask(
        "Scope: global (all projects), project (shared .mcp files) or local (this project, just you)",
        "global",
        interactive,
    )
    if scope not in clients_mod.SCOPES:
        print(f"Unknown scope '{scope}'. Use global, project or local.", file=sys.stderr)
        return 2
    project = None
    if scope != "global":
        project = (
            Path(args.project or _ask("Project directory", os.getcwd(), interactive)).expanduser().resolve()
        )
        if not project.is_dir():
            print(f"Project directory '{project}' does not exist.", file=sys.stderr)
            return 2
    selected = _resolve_clients(args.clients, env, interactive)
    if not selected:
        print("No MCP clients selected or detected; nothing to do.", file=sys.stderr)
        return 1

    if args.command == "skills":
        return _skills(args.action, env, selected, scope, project)

    remove = args.command == "uninstall"
    command = (getattr(args, "server_command", None) or "").strip()
    argv = [command] if command else default_command()
    spec = {"name": args.name, "command": argv[0], "args": argv[1:]}
    verb = "Removing" if remove else "Registering"
    print(f"{verb} '{args.name}' ({scope} scope) -> {spec['command']} {' '.join(spec['args'])}".rstrip())
    results = clients_mod.configure(env, selected, scope, project, spec, remove=remove)
    for result in results:
        print(result.line())

    if remove or not getattr(args, "no_skills", False):
        _skills("uninstall" if remove else "install", env, selected, scope, project)

    failed = [r for r in results if r.action == "failed"]
    if not remove:
        print()
        print("Done. Restart your MCP client(s) to load the SolidWorks server:")
        for key in dict.fromkeys(r.client for r in results if r.action in ("added", "unchanged")):
            client = clients_mod.CLIENTS[key]
            print(f"  - {client.label}: {client.restart}")
        print("Then check it with:  solidworks-mcp doctor")
    return 1 if failed else 0


def _skills(action: str, env, selected: list[str], scope: str, project: Path | None) -> int:
    from .installer import skills as skills_mod

    for root in skills_mod.roots(env, selected, scope, project):
        result = (
            skills_mod.install(root, project, local=scope == "local")
            if action == "install"
            else skills_mod.uninstall(root)
        )
        print(result.line())
    return 0


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


def doctor(offline: bool = False, project: Path | None = None) -> int:
    from .installer import clients as clients_mod
    from .memory import probe_system

    problems = 0

    def check(label: str, ok: bool, detail: str = "", warn: bool = False) -> None:
        nonlocal problems
        mark = "ok  " if ok else ("warn" if warn else "FAIL")
        if not ok and not warn:
            problems += 1
        print(f"[{mark}] {label}{': ' + detail if detail else ''}")

    from . import __version__

    print(
        f"solidworks-mcp {__version__} on {platform.system()} {platform.release()}, "
        f"Python {platform.python_version()}"
    )
    check("Python >= 3.10", sys.version_info >= (3, 10), sys.version.split()[0])
    command = default_command()
    check("Server command", Path(command[0]).exists(), " ".join(command))
    try:
        from .server import mcp  # noqa: F401 - import check

        check("Server imports", True)
    except Exception as exc:  # noqa: BLE001
        check("Server imports", False, str(exc))

    windows = sys.platform == "win32"
    check(
        "Windows (needed to drive SolidWorks)",
        windows,
        "offline plan authoring only" if not windows else "",
        warn=True,
    )
    if windows and not offline:
        try:
            import pythoncom  # noqa: F401
            import win32com.client  # noqa: F401

            check("pywin32", True)
        except ImportError as exc:
            check("pywin32", False, f"{exc} -- run `uv sync`")
        try:
            from .com.finder import find_solidworks_exe, installed_versions

            versions = installed_versions()
            exe = find_solidworks_exe()
            label = ", ".join(str(v.get("version") or v) for v in versions) or "none found"
            check(
                "SolidWorks installation", bool(exe), f"{label}; {exe or 'SLDWORKS.exe not found'}", warn=True
            )
        except Exception as exc:  # noqa: BLE001
            check("SolidWorks installation", False, str(exc), warn=True)

    snap = probe_system()
    check(
        "Free memory",
        snap.free_mb > 1024,
        f"{round(snap.free_mb)} MB free of {round(snap.total_mb)} MB",
        warn=True,
    )

    env = clients_mod.Env.current()
    found = clients_mod.registered(env, project)
    detected = clients_mod.detect(env)
    check("MCP clients detected", bool(detected), ", ".join(detected) or "none", warn=True)
    if found:
        for client, paths in found.items():
            check(f"Registered with {client}", True, "; ".join(paths))
    else:
        check("Registered with a client", False, "run `solidworks-mcp install`", warn=True)
    print("All required checks passed." if not problems else f"{problems} required check(s) failed.")
    return 1 if problems else 0


if __name__ == "__main__":
    main()
