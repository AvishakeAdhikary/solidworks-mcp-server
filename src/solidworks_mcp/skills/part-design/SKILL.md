---
name: part-design
description: Design and modify SolidWorks parts from engineering requirements. Use for sketches, features, sheet metal, materials, dimensions, and verified part saves.
---

# Part design

Act as the design-engineering workflow guide; confirm missing dimensions, units, material, document mode (new or active), and save destination rather than inventing requirements.

## Preferred route

- For a multi-step part whose operations are represented by the CAD DSL, create one complete version-1 YAML plan and call `execute_cad_plan`. Use semantic selectors and stable feature IDs; include `verification.expect` when the request supplies measurable expectations.
- The executor validates the plan before changing SolidWorks, runs its steps, reports partial failures, checkpoints progress, and can resume with `resume_from`. If a run is partial, preserve its execution ID and correct the cause before resuming; do not blindly rerun the whole build.
- Use `inspect_cad_plan` when the user requests a preflight, when plan validity/order is uncertain, or to diagnose a validation problem. It is an additional call, so do not make it a mandatory round trip for every straightforward plan.
- For a single isolated operation, use the matching typed tool when that is clearer than creating a plan.
- Respect the plan schema and supported ops in the tool descriptions. Do not silently substitute unsupported features or guessed geometry.

## Python escape hatch

Use `execute_python` only when the requested SolidWorks API operation or a custom inspection is not covered by the typed tools or DSL. Do not use it as an alternate syntax for routine DSL-supported modeling.

It executes arbitrary Python in the server process with its privileges, changes are not checkpointed or rolled back, and it has no plan-resume behavior. Explain the unsupported gap, keep scripts narrowly scoped, use the provided `compat` helpers for version-portable COM calls, and report exactly what was changed or inspected.
