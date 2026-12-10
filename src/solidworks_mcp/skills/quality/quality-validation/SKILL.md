---
name: quality-validation
description: Validate SolidWorks model changes against explicit acceptance criteria. Use for rebuild checks, plan verification (bodies, volume, features), geometry and mass comparisons between revisions, and release evidence.
---

# Quality validation

## Routing (strict, in this order)

1. **`execute_cad_plan`** with `verification`, when the change is being built: the
   checks run in the same call as the build.
2. **`run_batch`** for read-only evidence: `analyze_model`, `compare_documents`,
   `analyze_assembly`, `analyze_drawing`, all in one call.
3. **A single typed tool**: one isolated measurement.
4. **`execute_python`, last resort**: a specific query no analysis tool provides. State
   the gap first.

## Start from the criteria

Identify these before measuring anything:

* the reference revision or document;
* the units and tolerances;
* the outputs expected.

**Never create acceptance thresholds on the user's behalf.** If a criterion is missing,
ask for it, or report the item as "not checked".

## Verification inside the build

```yaml
verification:
  rebuild: true                                   # force-rebuild, count errors
  expect:
    bodies: 1
    volume: {value: 24000, tolerance: 0.01}       # plan units^3, relative tolerance
    max_errors: 0
```

Every planned feature is also checked as present. A failure returns
`VERIFICATION_FAILED` with the measured values. Report them; don't rerun hoping for a pass.

## Evidence in one round trip

```json
[{"id": "rev_a", "tool": "analyze_model", "args": {"analysis_type": "mass_properties"}},
 {"id": "diff", "tool": "compare_documents",
  "args": {"document_a": "C:/Released/BRK-P0001_Bracket.SLDPRT", "document_b": "BRK-P0001_Bracket.SLDPRT",
           "volume_tolerance_percent": 0.5, "area_tolerance_percent": 0.5}},
 {"id": "tree", "tool": "analyze_model", "args": {"analysis_type": "features"}},
 {"id": "rebuild", "tool": "rebuild_document", "args": {"force": true}}]
```

* `compare_documents` takes file paths or titles of open documents. It closes any
  document it had to open, so validation never piles up memory.
* For assemblies, add `analyze_assembly(analysis_type="mate_diagnostics")`. For drawings,
  add `analyze_drawing`.
* Use `include_data: false` for a pass/fail-only summary.

## Report

For each criterion give:

* the exact check, the measured value, the tolerance and **pass / fail / not checked**;
* the tool call that produced it.

Keep the distinctions:

* "not checked" is different from "passed";
* matching topology or volume does not prove dimensional, material, safety, regulatory
  or drawing-standard compliance. Name what the server cannot establish.

## Rules

* Stay read-only while reviewing. Never repair the candidate. Hand findings to the
  design owner, or propose a fix as a plan for approval.
* Validation reads are cheap. If memory is low, the server closes idle saved documents
  itself. Documents with unsaved changes need the user's approval
  (`state.memory.needs_confirmation`).

## Hand-offs

Failures go back to the design owner (`part-design`, `assembly-integration`, `weldment-frames`) or
to `drawing-release`, with the measured evidence.

## Last resort

`execute_python` only for a measurement no analysis tool provides; keep it read-only; name the gap first and report exactly what
ran. It runs with server privileges and has no checkpoint, rollback or resume.
