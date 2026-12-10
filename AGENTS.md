# AGENTS.md: developing the SolidWorks MCP server

This guide is for humans and coding agents changing this repository. For *using*
the server, see `README.md` and the skills in `src/solidworks_mcp/skills/`.

## What this is

A Python MCP server (`mcp` SDK 2.x, `MCPServer`) that drives SolidWorks 2018-2027
through COM, using pure `win32com` late binding. Its purpose is **fewer agent round
trips**:

* one `execute_cad_plan` call builds a part, or a whole project of parts,
  assemblies and drawings;
* one `run_batch` call chains reads;
* `execute_python` is the last resort.

## Layout

```
src/solidworks_mcp/
  server.py        every MCP tool; the @tool decorator (STA marshalling, envelope, memory check)
  cli.py           `solidworks-mcp`: no args = stdio server; install | uninstall | doctor | skills
  config.py        Config dataclass + SOLIDWORKS_* env map
  memory.py        memory guard: probes (ctypes), ledger, cross-process leases, release policy
  com/             STA thread (connection.py), compat (signature fallbacks, pm), enums, selection
  ops/             one module per domain; plain functions (session, ...) -> dict. No MCP here.
  dsl/             plan language: parser, expand (generators), schema, normalizer, planner,
                   registry + ops_extra (ops), compiler, steps (call targets), project, layout,
                   describe (describe_cad_ops)
  execution/       runner (one STA call per step, checkpoints, resume), project runner, verifier
  skills/          role skills in department folders (SKILL.md + references/), Skills-over-MCP, prompts
  installer/       client registration (clients.py) and native skill copies (skills.py)
scripts/           install.ps1 / install.sh (one-liners), gen_tool_docs.py, gen_skill_refs.py
tests/             offline suite; tests/fakes/ = fake SolidWorks COM objects
```

## Invariants (do not break)

1. **Every COM call runs on the STA thread**, through `SESSION.com.call(...)` or the
   `@tool` decorator. COM objects never cross threads.
2. **No module-level pywin32 imports** (`pythoncom`, `win32com`, `winreg`). The package
   must import on Linux and macOS, and a test enforces this.
3. **stdout is the MCP transport.** Never `print` in server code; log to the file logger.
4. **Existing tools are a contract.** Names, required arguments and output keys never
   change. Add optional arguments or new tools instead. `tests/test_tool_surface.py`
   pins the surface.
5. **The DSL only calls the fixed target table.** It has no codegen and no `getattr`
   on user strings. `dsl/steps.TARGETS` and `execution/runner.TARGETS` must list the
   same names (a parity test enforces this).
6. **`plan_id` stability.** Do not add fields to `DocumentSpec`, and do not change
   how nodes hash. Existing plans must keep their ids, or resume breaks.
7. **Never discard unsaved user work.** The memory guard and the project runner close
   only saved documents. Saving needs the user's approval, unless
   `memory_save_policy=auto` is set.
8. **Skill files are at most 200 lines** and open with the routing ladder:
   `execute_cad_plan` → `run_batch` → a single tool → `execute_python` (last resort).
9. **Installers are not run on development machines.** They are linted locally
   (`sh -n`, shellcheck, the PowerShell parser) and run end to end only in CI, against
   a throwaway home directory.

## Common changes

### Add a tool

1. Write the logic as a plain function in `ops/<domain>.py`.
2. Add the tool in `server.py`. Follow the neighbours: wrap the work in the `@tool`
   decorator (it marshals the call and returns the envelope), and give it a
   docstring with Args.
3. Add the name to `NEW_TOOLS` in `tests/test_tool_surface.py`.
4. Run `uv run python scripts/gen_tool_docs.py`.
5. Update the inventory in the `server.py` module docstring and the README tool tables.

### Add a DSL op

1. Model and compiler go in `dsl/ops_extra.py` (or `registry.py` for core ops): a
   `FeatureBase` subclass, a `_compile_*` function returning `OpCall`s, and an
   `OpSpec` in `specs()` with `doc_types`, `summary`, `fields` (length/angle kinds),
   `selectors`, `refs`/`soft_refs`.
2. Add the call target to `dsl/steps.TARGETS` **and** `execution/runner.TARGETS`.
3. Add an example to `dsl/describe.EXAMPLES` and the op to `GROUPS`.
4. Run `uv run python scripts/gen_skill_refs.py`, which updates the cad-plans
   references.
5. Write tests: compile shape in `tests/test_dsl_extra.py`; a run against the fakes
   if the op has runner-side logic.

### Change a skill

* Edit `src/solidworks_mcp/skills/<department>/<name>/SKILL.md`. Departments are
  `foundation` (cad-plans), `engineering`, `documentation`, `manufacturing`, `quality`
  and `administration` (`skills.DEPARTMENTS`). The frontmatter `name` must equal the
  directory name and stay unique: installed copies and prompts use the name alone.
* One skill per role. Plan syntax lives only in `cad-plans`; a role skill adds its
  workflow and hand-offs, and points to `cad-plans` for the rest.
* Keep complete YAML examples valid: `tests/test_skills.py` runs `inspect_cad_plan`
  on every block that starts with `version: 1`.
* Do not edit `cad-plans/references/*.md` by hand; they are generated.

### Add an MCP client to the installer

1. Add a `Client` entry in `installer/clients.py`, giving its detection, its config
   path for each scope, and the JSON key path or a custom configure function.
2. If the client loads skills from disk, add its folder to `installer/skills.SKILL_ROOTS`.
3. Write a test in `tests/test_installer.py` against an `Env` rooted in `tmp_path`.
4. Add its config file to `scripts/ci_check_install.py` if CI should assert it.

## Commands

```bash
uv sync                                    # runtime + dev group
uv run pytest                              # offline suite (no SolidWorks needed)
uv run ruff check .
uv run ruff format --check .
uv run python scripts/gen_tool_docs.py     # after changing a tool signature or docstring
uv run python scripts/gen_skill_refs.py    # after changing a DSL op
uv run solidworks-mcp doctor --offline     # environment check without COM
```

Live tests drive a real SolidWorks and need `SOLIDWORKS_MCP_LIVE=1`. Run them only
on a machine with SolidWorks:

```bash
set SOLIDWORKS_MCP_LIVE=1
uv run pytest -m live -v
```

Markers: `windows`, `solidworks`, `photoview`, `sw_license`, `live`. Each skips itself
when its environment is missing.

## Testing without SolidWorks

* `tests/fakes/` has `FakeApp`, `FakePart`, `FakeAssembly`, `FakeFeature`, faces and
  edges with real box geometry, and `make_session()`, a real `SolidWorksSession` with
  a fake application.
* Use `obj.handle("Member", func)` to add a COM member and `obj.fail("Member", ...)` to
  inject failures. Extend the fakes additively; existing tests depend on their
  defaults.
* Prefer driving the real code: the real ops functions, runner, compat and selection.
  Only SolidWorks is faked.

## Style

* Ruff configuration is in `pyproject.toml`: line length 110, complexity limit 15. New
  code stays under the limit; split helpers instead of adding `noqa: C901`.
* Errors are `ToolError(code, message, hint=...)`. Codes are stable and upper case,
  and a hint names the next action.
* Commit messages are imperative and short ("Add project runner", "Fix skills import
  on Python 3.10").
