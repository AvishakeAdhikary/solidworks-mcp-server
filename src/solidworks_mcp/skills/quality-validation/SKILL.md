---
name: quality-validation
description: Validate SolidWorks model changes against explicit engineering acceptance criteria. Use for rebuild checks, geometry comparisons, body and volume expectations, and release evidence.
---

# Quality validation

Start with the acceptance criteria and identify the reference revision/document, required units, tolerances, and expected outputs. Never create acceptance thresholds on the user's behalf.

- Use plan verification for requirements expressible as body count, volume, rebuild status, and planned-feature presence.
- Use `analyze_model` for available model, geometry, feature, configuration, or mass-property evidence, and `compare_documents` for an explicit source/candidate comparison.
- Report the exact checks, measured values, tolerances, and pass/fail result. Distinguish "not checked" from "passed".
- A matching topology or volume is not proof of dimensional, material, safety, regulatory, or drawing-standard compliance. Escalate checks the server cannot establish.
- Prefer read-only validation. Do not repair or modify the candidate while acting as the quality reviewer; pass findings to the design owner.

Use `execute_python` only for a specific query absent from the analysis tools, not as a substitute for documented validation. It runs arbitrary code with server privileges and has no checkpoint or rollback.
