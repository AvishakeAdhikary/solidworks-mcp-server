# SolidWorks company workflows with role-based agents

The Skills extension gives an MCP host reusable instructions for selecting and
running workflows. The bundled skills describe role-specific ways to use the
same SolidWorks MCP server; they do **not** create agents, grant permissions, or
enforce company approval policy. Configure separate agents in the host if you
want role-specific system prompts, credentials, or approval gates.

## Suggested roles

| Agent / company role | Typical work | Main tools and handoff |
|---|---|---|
| Design engineer | Turn requirements into a part or sheet-metal model; revise dimensions, features, materials, and appearance. | One `execute_cad_plan` call per part or per project. Hand off the saved model, plan, assumptions, and verification result. |
| Assembly engineer | Integrate part files, ground one component and locate every other one (Toolbox fasteners included) by mates, diagnose constraints, and prepare exploded views. | A project that builds the parts and places the components; face indices in one `run_batch`; the mates as a second plan; diagnostics in one `run_batch`. Hand off the assembly and unresolved mate/clearance issues. |
| Manufacturing engineer | Review the design for a specified process, stock, material, machine envelope, and production intent. | Read-only evidence in one `run_batch` of `analyze_*` calls. Send proposed changes back to design as a plan; do not certify manufacturability from geometry alone. |
| Drafting / release engineer | Create drawing views and supported annotations, review the drawing, and export the requested package. | One project with a `drawing_of` drawing, properties and exports; review with `run_batch`. Hand off drawing files plus missing title-block, revision, tolerance, or approval data. |
| Quality / validation engineer | Compare a candidate with a controlled reference and verify explicit dimensional or model acceptance criteria. | Plan verification, plus `analyze_model` and `compare_documents` in one `run_batch`. Report each criterion as pass, fail, or not checked, with measured evidence and tolerance. |
| CAD administrator / automation engineer | Check version, add-ins and memory, maintain approved macros, and handle an API gap. | `run_batch` for status, `manage_memory`, `solidworks-mcp doctor`; `run_macro` or `execute_python` only when approved and needed. Record the target, provenance, side effects, and result. |
| Workflow coordinator | Gather requirements, route tasks, serialize document changes, and assemble evidence from specialist agents. | Keep one authoritative model and explicit file/revision handoffs. Ask for human approval at release or other company-controlled gates. |

These roles map to the bundled skills: `part-design`,
`assembly-integration`, `manufacturing-review`, `drawing-release`,
`quality-validation`, and `cad-administration`. `weldment-frames` covers welded
frames (structural members, trims, end caps, gussets, weld beads, cut lists). `cad-plans`
is the shared authoring guide for plans, projects, generators, naming and `run_batch`.

Every skill opens with the same routing ladder:

1. `execute_cad_plan`, as a plan or a project, for any creation or change;
2. `run_batch` for reads and chained calls a plan cannot express;
3. a single typed tool for one isolated query;
4. `execute_python` only for an API gap the others cannot reach, after naming the gap.

## Example gated handoff

1. **Coordinator / requester intake** records the source files, units, required
   geometry, materials, tolerances, output paths, and approval owner. It does
   not fill gaps with invented values.
2. **Design agent** builds supported features using the CAD DSL. The plan
   validates before execution and can checkpoint/resume after a partial failure.
   The design agent records the plan, execution ID when relevant, saved-file
   path, and verification results.
3. **Manufacturing agent** reviews the specified process against read-only
   geometry and drawing evidence. Findings are phrased as risks or questions,
   not certification. Changes go back to the design owner.
4. **Assembly agent**, if needed, integrates released part files, inspects
   mates, and records unresolved fit or motion checks.
5. **Drafting agent** creates and reviews the requested drawing package. It
   flags missing controlled information rather than inventing revisions,
   tolerances, or title-block values.
6. **Quality agent** compares the candidate against the designated reference
   and reports each acceptance criterion with its evidence and result.
7. **Human approver** accepts the controlled release. The coordinator records
   the approved revision and deliverables.

## Operating rules for multi-agent use

- MCP Skills are discovered and loaded only by hosts that implement the
  extension. They provide workflow context, not multi-agent orchestration.
- This server controls one SolidWorks session and active-document context.
  Plans and projects run one at a time per server process. Agents must still
  not mutate the session concurrently through individual tools: serialize
  modeling, configuration changes, saves, macro execution and any Python COM
  calls.
- The memory guard keeps a shared session alive:
  - it closes idle, saved documents when RAM or commit runs low;
  - each server process records the documents it used, and no other server
    closes them while that record is recent, so subagents on separate server
    processes do not close each other's work;
  - unsaved documents are reported in `state.memory.needs_confirmation`, and
    only the user can approve saving them (`manage_memory`).
- Keep review agents read-only by convention and, where required, by host-side
  tool policy. A skill is not a security boundary.
- Use `execute_cad_plan` as the default for every multi-step operation, and a
  project when several documents are involved. `inspect_cad_plan` is a useful
  preflight or diagnostic, not a mandatory extra call for every plan.
- Keep `execute_python` as an explicit escape hatch for an uncovered API call
  or custom query. It runs arbitrary code with server-process privileges and
  does not inherit plan checkpoints, rollback, or resume behavior.
- Preserve artifact provenance: source revision, candidate path, plan or tool
  results, units, and checks performed. A tool reporting success is not a
  substitute for engineering approval or external standards validation.

## Host setup: how skills reach the model

Few hosts implement Skills over MCP yet, so the server delivers the same skills
four ways. Each client uses whichever it supports:

| Route | Clients | What happens |
|---|---|---|
| Skills over MCP (`io.modelcontextprotocol/skills`: `skills/list`, `skills/get`, `skill://solidworks/<name>/...`) | VS Code Copilot, fast-agent, MCP Inspector | The host discovers and loads skills itself. |
| Native skill folders, written by `solidworks-mcp install` | Claude Code (`~/.claude/skills` or `.claude/skills`), Codex (`~/.codex/skills` or `.agents/skills`) | Installed as `solidworks-<name>`; the client triggers them from their descriptions, with no slash command. A re-run updates them and never overwrites a file you edited. |
| MCP prompts, one per skill, with an optional `task` argument | Claude Code and any host that shows prompts | Claude Code lists them as `/mcp__solidworks__<skill>`. |
| Server `instructions` and the `get_skill` tool | Every client (Claude Desktop, Cursor, Antigravity, Windsurf, Gemini CLI, ...) | The instructions carry the routing ladder and the skill catalog. The model calls `get_skill(name)` for a skill and `get_skill(name, file)` for a reference file. |

The extension, resources and digests are unchanged from 1.0, so hosts that
already loaded the skills keep working. See [tools.md](tools.md),
[dsl.md](dsl.md), and the
[MCP Skills extension specification](https://modelcontextprotocol.io/extensions/skills/overview.md).
