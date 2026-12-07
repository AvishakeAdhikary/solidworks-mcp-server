# SolidWorks company workflows with role-based agents

The Skills extension gives an MCP host reusable instructions for selecting and
running workflows. The bundled skills describe role-specific ways to use the
same SolidWorks MCP server; they do **not** create agents, grant permissions, or
enforce company approval policy. Configure separate agents in the host if you
want role-specific system prompts, credentials, or approval gates.

## Suggested roles

| Agent / company role | Typical work | Main tools and handoff |
|---|---|---|
| Design engineer | Turn requirements into a part or sheet-metal model; revise dimensions, features, materials, and appearance. | Prefer one `execute_cad_plan` call for a supported multi-step model. Hand off the saved model, plan, assumptions, and verification result. |
| Assembly engineer | Integrate part files, place components, define mates, diagnose constraints, and prepare exploded views. | Use component/mate tools or a supported assembly plan, then `analyze_assembly`. Hand off the assembly and unresolved mate/clearance issues. |
| Manufacturing engineer | Review the design for a specified process, stock, material, machine envelope, and production intent. | Prefer read-only `analyze_model`, `analyze_assembly`, and `analyze_drawing` evidence. Send proposed changes back to design; do not certify manufacturability from geometry alone. |
| Drafting / release engineer | Create drawing views and supported annotations, review the drawing, and export the requested package. | Use `create_drawing_view`, `annotate_drawing`, `analyze_drawing`, and export tools. Hand off drawing files plus missing title-block, revision, tolerance, or approval data. |
| Quality / validation engineer | Compare a candidate with a controlled reference and verify explicit dimensional or model acceptance criteria. | Use plan verification, `analyze_model`, and `compare_documents`. Report each criterion as pass, fail, or not checked, with measured evidence and tolerance. |
| CAD administrator / automation engineer | Check version and add-in capability, maintain approved macros, and handle an API gap. | Prefer typed tools; use `run_macro` or `execute_python` only when approved and needed. Record the target, provenance, side effects, and result. |
| Workflow coordinator | Gather requirements, route tasks, serialize document changes, and assemble evidence from specialist agents. | Keep one authoritative model and explicit file/revision handoffs. Ask for human approval at release or other company-controlled gates. |

These roles map to the bundled skills: `part-design`,
`assembly-integration`, `manufacturing-review`, `drawing-release`,
`quality-validation`, and `cad-administration`.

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
  Agents must not concurrently mutate that session; serialize modeling,
  configuration changes, saves, macro execution, and any Python COM calls.
- Keep review agents read-only by convention and, where required, by host-side
  tool policy. A skill is not a security boundary.
- Use `execute_cad_plan` as the default for multi-step operations supported by
  the DSL. `inspect_cad_plan` is a useful preflight or diagnostic, not a
  mandatory extra call for every uncomplicated plan.
- Keep `execute_python` as an explicit escape hatch for an uncovered API call
  or custom query. It runs arbitrary code with server-process privileges and
  does not inherit plan checkpoints, rollback, or resume behavior.
- Preserve artifact provenance: source revision, candidate path, plan or tool
  results, units, and checks performed. A tool reporting success is not a
  substitute for engineering approval or external standards validation.

## Host setup

The server advertises the Skills extension and exposes each bundled skill
through `skills/list`, `skills/get`, and `resources/read`. An MCP host must
implement Skills over MCP to discover and load these skills; other hosts can
still use the server's tools and its `instructions` field. See
[tools.md](tools.md), [dsl.md](dsl.md), and the
[MCP Skills extension specification](https://modelcontextprotocol.io/extensions/skills/overview.md).
