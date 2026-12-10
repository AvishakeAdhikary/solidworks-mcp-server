@AGENTS.md

## Claude Code notes

- Run everything through `uv run` (Python, pytest, ruff, the CLI). The venv is `.venv`.
- This machine may not have SolidWorks. Verify changes offline: `uv run pytest`, the fakes
  in `tests/fakes/`, `inspect_cad_plan` and `execute_cad_plan(..., dry_run=True)`.
- Do not run `scripts/install.ps1` or `scripts/install.sh` locally. Lint them, and let CI
  run them.
- To try the server in this session, register it for this project only, then use `/mcp`
  to check that it shows 58 tools and 8 prompts:
  `claude mcp add --scope local solidworks -- uv run --directory . solidworks-mcp`.
  Skills appear as `/mcp__solidworks__<skill>`.
- After editing a tool docstring or a DSL op, regenerate `docs/tools.md` and the
  cad-plans references (see AGENTS.md), or the suite fails.
