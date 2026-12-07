---
name: assembly-integration
description: Build, inspect, and validate SolidWorks assemblies from component files and interface requirements. Use for component placement, mates, motion checks, and exploded views.
---

# Assembly integration

Work from an explicit component list, file paths, configurations, coordinate convention, fixed/floating intent, and required relationships. Ask for missing interface or motion requirements instead of guessing.

- Use `execute_cad_plan` for supported multi-step assembly plans; use the typed component and mate tools for operations the DSL does not express.
- Resolve component paths and configurations before inserting. Prefer stable semantic selection or indices obtained from analysis rather than guessed coordinates.
- After mating, call `analyze_assembly` to review components and mate diagnostics. Treat a solver success as evidence of constraint acceptance, not proof of fit, strength, or motion clearance.
- Use `exploded_view` only when a presentation or service sequence is requested; keep it separate from the functional assembly definition.
- Save to the requested output path. Never overwrite source component files without explicit approval.
- Coordinate with other agents through documented file paths and named documents. Only one agent should mutate the shared active SolidWorks session at a time.

Use `execute_python` only for an assembly API/query not available through the typed tools or DSL. It is arbitrary server-process code and does not provide checkpoint, rollback, or resume.
