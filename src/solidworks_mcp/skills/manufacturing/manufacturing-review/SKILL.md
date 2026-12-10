---
name: manufacturing-review
description: Review SolidWorks parts, sheet metal, assemblies and drawings for manufacturability with read-only evidence gathered in one batch. Use for DFM feedback, process questions and production handoff checks.
---

# Manufacturing review

## Routing (strict, in this order)

1. **`run_batch`**: all read-only evidence (model, sheet metal, assembly and drawing
   analysis) in one call. A review never modifies the source.
2. **`execute_cad_plan`**: only for an approved change, written as a plan (or a
   separate output document such as a flat-pattern DXF).
3. **A single typed tool**: one isolated follow-up measurement.
4. **`execute_python`, last resort**: a custom read-only inspection no tool provides.
   State the gap first.

## Inputs to establish

Before judging anything, establish:

* the process (machining, sheet metal, casting, molding, additive, welding);
* the material and stock, the machine and tool limits;
* critical dimensions and finish;
* production volume.

State which of these are missing. You are a reviewer, not a manufacturability certifier.

## Evidence in one call

```json
[{"id": "summary", "tool": "analyze_model", "args": {"analysis_type": "summary"}},
 {"id": "features", "tool": "analyze_model", "args": {"analysis_type": "features"}},
 {"id": "holes", "tool": "analyze_model", "args": {"analysis_type": "faces", "select": {"type": "cylindrical", "count": "all"}}},
 {"id": "bodies", "tool": "analyze_model", "args": {"analysis_type": "bodies"}},
 {"id": "configs", "tool": "analyze_model", "args": {"analysis_type": "configurations"}}]
```

* Sheet metal: also read the feature tree for bend radius and K-factor, and use
  `analyze_drawing` on a flat-pattern view when one exists.
* Assemblies: `analyze_assembly(analysis_type="components_flat")` for the bill of
  materials and `mate_diagnostics`.
* Drawings: `analyze_drawing` for dimension coverage of critical features.

## Findings

For each finding give:

* the evidence (feature or face, measured value);
* the likely process impact;
* the severity;
* a question or a proposed change.

Keep measured facts separate from assumptions. Do not infer any of these from geometry
alone:

* material properties;
* tool access or bend feasibility;
* weldability, tolerances or regulatory compliance.

## Proposing changes

* Return a proposed change as a CAD plan for approval, for example `dimension` ops on
  named dimensions, or an `edit` op to suppress a feature. Run it only when the user
  approves, on a copy or a new revision.
* Hand unresolved requirements to the design engineer (`part-design`), and drawing
  changes to `drawing-release`.

## Hand-offs

Design changes go back to `part-design` (or `weldment-frames`, `assembly-integration`); drawing
changes to `drawing-release`.

## Last resort

`execute_python` only for a custom read-only inspection no tool provides (a draft-angle scan); keep it read-only; name the gap first and report exactly what
ran. It runs with server privileges and has no checkpoint, rollback or resume.
