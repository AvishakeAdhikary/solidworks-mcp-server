---
name: assembly-integration
description: Build, inspect and validate SolidWorks assemblies from component files or from parts built in the same project. Use for component placement, mates, exploded views, interference and mate diagnostics, and saving bodies as parts.
---

# Assembly integration

## Routing (strict, in this order)

1. **`execute_cad_plan`**: components, mates and exploded views in one plan. With parts
   still to model, use one **project** that builds the parts and then the assembly.
2. **`run_batch`**: face indices for mates, `analyze_assembly` diagnostics and
   transforms, all in one call.
3. **A single typed tool**: one isolated query only.
4. **`execute_python`, last resort**: an assembly API gap no tool reaches. State it first.

Plan and project syntax are in the `cad-plans` skill. Op fields: `describe_cad_ops(ops=["component", "mate", "explode"])`.

## Inputs to confirm

* Component list: files or project documents, configurations, quantities.
* Which component is fixed, and the coordinate convention.
* The required relationships (concentric, coincident, distance, angle, gear, slot ...).
* Motion intent, if any. Ask instead of guessing an interface.

## One project: parts and assembly together

```yaml
version: 1
project: {name: Pin Joint, code: PJ}
units: mm
documents:
  - {id: plate, name: Base Plate, plan_file: plate.yaml}
  - {id: pin, name: Pin, plan_file: pin.yaml}
  - id: pin_joint
    name: Pin Joint
    type: assembly
    keep_open: true
    plan:
      features:
        - {id: Base_Plate_1, op: component, file: "@plate", fixed: true}
        - {id: Pin_1, op: component, file: "@pin", position: [40, 30, 20]}
```

`"@plate"` resolves to the plate's saved file (for example
`PJ_Pin_Joint/01_Parts/PJ-P0001_Base_Plate.SLDPRT`) and builds it first. Parts are
saved and closed before the assembly loads them.

## Mates in two moves (not twenty)

1. After the components exist, get every face list in **one** `run_batch`. Component
   names are the SolidWorks instance names from the plan result's `features` map
   (plan id -> name):

   ```json
   [{"id": "pin", "tool": "analyze_assembly", "args": {"analysis_type": "faces", "component": "<features.Pin_1>"}},
    {"id": "plate", "tool": "analyze_assembly", "args": {"analysis_type": "faces", "component": "<features.Base_Plate_1>"}}]
   ```

2. Add every mate to the plan and resume, or run the mates as a second plan with
   `document: {mode: active}`:

   ```yaml
   - {id: Pin_Concentric, op: mate, type: concentric, entities: [{of: Pin_1, kind: face, index: 0}, {of: Base_Plate_1, kind: face, index: 6}]}
   - {id: Pin_Seated, op: mate, type: coincident, alignment: anti_aligned, entities: [{of: Pin_1, kind: face, index: 1}, {of: Base_Plate_1, kind: face, index: 1}]}
   ```

`of` names a component id from the plan. For a component that already exists, use
`component: "Pin-1"` (the instance name) instead.

## Toolbox fasteners (never model a bolt)

1. `browse_toolbox()` for the standards, then `standard`, `category`, `part` and `size` one
   level at a time (all in one `run_batch`). The last call returns a ready-to-paste `fastener`
   op.
2. Add the op to the assembly plan. It inserts the sized Toolbox file as a component, so a
   `mate` can name its id like any `component`; give `length` for screws and bolts:

   ```yaml
   - {id: Bolt_1, op: fastener, standard: ISO, category: "Bolts and Screws/Hex Bolts and Screws", part: "Hex Bolt Grade AB (4014)", size: M8, length: 40, position: [20, 20, 40]}
   - {id: Bolt_1_Seat, op: mate, type: coincident, entities: [{of: Bolt_1, kind: face, index: 0}, {of: Base_Plate_1, kind: face, index: 1}]}
   ```

   Face indices come from `analyze_assembly(analysis_type="faces")`, as for any mate.
3. A size missing from the Toolbox master is made in a copy next to the assembly
   (`target_dir`), never in the shared Toolbox library. The `TOOLBOX_SIZE_UNAVAILABLE` error
   lists the sizes that exist.

## Validate

In one `run_batch`:

* `analyze_assembly(analysis_type="mate_diagnostics")` for each mate's status and
  `MateOverdefined`;
* `analyze_assembly(analysis_type="components")` for paths, fixed state and transforms.

A solved mate proves only that the constraint was accepted. It is not evidence of fit,
clearance or strength.

## Presentation and derived parts

* `explode` op, with steps `{components, direction (selector), distance}`, only when a
  presentation or service sequence is requested. It is kept out of the functional
  definition.
* `body_as_part` saves a multibody part's body as its own part.

## Rules

* Never overwrite source component files without explicit approval.
* Several agents may share one SolidWorks. Plans run one at a time per server, and the
  memory guard never closes documents another agent used recently. Use
  `manage_memory(action="pin")` for an assembly you will come back to.
* Assemblies are numbered `<CODE>-A0001_<Name>.SLDASM` in `02_Assemblies/`, or in the
  existing folder's convention.

## Last resort: execute_python

Only for an assembly API query or operation that no tool or op reaches. Name the gap
first. It runs arbitrary code with no checkpoint, rollback or resume.
