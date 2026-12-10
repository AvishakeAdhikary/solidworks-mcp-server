---
name: assembly-integration
description: Assemble SolidWorks parts the way a design team does - one grounded component, every other part positioned by mates (concentric, coincident, distance, angle, gear, slot ...), Toolbox fasteners mated into their holes, then mate diagnostics and an exploded view. Use for assemblies, sub-assemblies, fastening, mate fixes and saving bodies as parts.
---

# Assembly integration

## Routing (strict, in this order)

1. **`execute_cad_plan`**: components, fasteners, mates and the explode in one plan. With
   parts still to model, one **project** builds the parts, then the assembly.
2. **`run_batch`**: every component's mate faces, `browse_toolbox` and the diagnostics,
   each in one call.
3. **A single typed tool**: one isolated query or fix.
4. **`execute_python`, last resort**: an assembly API gap no tool reaches. State it first.

Plan and project syntax: `cad-plans` skill. Fields:
`describe_cad_ops(ops=["component", "fastener", "mate", "explode"])`.

## Principle: mates define the assembly, not coordinates

* **Ground exactly one component** (`fixed: true`), the base the others build on: frame,
  housing, base plate. Never fix a second one to "hold it in place".
* **Every other component floats** (`fixed: false`). Its `position` is only a drop point
  near its seat, so it does not land inside another part; mates then locate it.
* **Fully define each rigid part with mates**, usually three: a `concentric` (shaft or pin
  in bore), a `coincident` (seating face on face, `alignment: anti_aligned` for opposed
  faces) and one rotation lock (`coincident` or `parallel` of two flat faces, or `angle`).
  List the seating `coincident` before the `concentric`: mates solve in order, and a
  concentric solved first can fix the axis the wrong way round (error 51 on the seat).
  Leave a degree of freedom free only where the user wants motion (a hinge, a slide).
* Spacing comes from `distance` / `angle` mates, never from moving a component.
* Mechanisms use mechanical mates (`gear`, `rack_pinion`, `screw`, `cam`, `slot`, `hinge`)
  and limit mates through `options`; `describe_cad_ops(ops=["mate"])` lists the types.

## Inputs to confirm

* The parts (files or project documents), configurations and quantities.
* Which component is the base, and which interfaces are fixed or must move.
* The design intent of each interface (bore on shaft, face on face, offset, angle).
  Ask instead of guessing an interface.

## Workflow: two plans, one batch

1. **Place** (plan 1, or the assembly document of a project): the grounded base, the floating
   components and any `fastener` ops, each with a drop `position`.

   ```yaml
   version: 1
   document: {type: assembly, mode: new, name: Pin_Joint}
   units: mm
   features:
     - {id: Base_Plate_1, op: component, file: "C:/Work/PJ/PJ-P0001_Base_Plate.SLDPRT", fixed: true}
     - {id: Pin_1, op: component, file: "C:/Work/PJ/PJ-P0002_Pin.SLDPRT", position: [40, 30, 60], fixed: false}
   ```

2. **Read the mate faces** in **one** `run_batch`, one `analyze_assembly` per component
   (instance names come from the plan result's `features` map, plan id -> name):

   ```json
   [{"id": "plate", "tool": "analyze_assembly", "args": {"analysis_type": "faces", "component": "Base_Plate-1"}},
    {"id": "pin", "tool": "analyze_assembly", "args": {"analysis_type": "faces", "component": "Pin-1"}}]
   ```

   Pick faces by their reported type, normal, radius and position: the bore is the
   cylinder whose radius matches the pin, the seat is the plane whose normal faces it.

3. **Mate** (plan 2, `document: {mode: active}`), every interface in one plan:

   ```yaml
   version: 1
   document: {type: assembly, mode: active}
   units: mm
   features:
     - {id: Pin_Seated, op: mate, type: coincident, alignment: anti_aligned, entities: [{component: "Pin-1", index: 1}, {component: "Base_Plate-1", index: 1}]}
     - {id: Pin_In_Bore, op: mate, type: concentric, entities: [{component: "Pin-1", index: 0}, {component: "Base_Plate-1", index: 6}]}
     - {id: Pin_Clocked, op: mate, type: parallel, entities: [{component: "Pin-1", index: 3}, {component: "Base_Plate-1", index: 2}]}
   ```

   Inside the plan that placed them, use `of: <component id>` instead of `component`.

## Fasteners: Toolbox, mated like any part

Never model a bolt, nut, washer or pin. `browse_toolbox` (standard -> category -> part -> size,
all levels in one `run_batch`) returns a ready `fastener` op. Drop it floating near its hole,
then mate it: `concentric` shank to hole, `coincident` underside of the head (or washer, nut)
to the clamped face. A washer and a nut stack the same way on the same hole axis.

```yaml
- {id: Bolt_1, op: fastener, standard: ISO, category: "Bolts and Screws/Hex Bolts and Screws", part: "Hex Bolt Grade AB (4014)", size: M8, length: 40, position: [20, 20, 40]}
```

A size the Toolbox master lacks is made in a copy next to the assembly (`target_dir`), never
in the shared library. `TOOLBOX_SIZE_UNAVAILABLE` lists the sizes that exist.

## Validate (one run_batch)

* `analyze_assembly(analysis_type="mate_diagnostics")`: every mate `ok`, no
  `MateOverdefined`, zero rebuild errors. An over-defined mate is a redundant constraint:
  delete or suppress it (`edit` op), do not add more.
* `analyze_assembly(analysis_type="components")`: exactly one component `fixed`; every other
  one located by mates.

A solved mate proves the constraint was accepted, not fit, clearance or strength. The server
has no interference check: report interference and clearance as "not checked" unless the user
supplies criteria for `quality-validation` to measure (transforms, mass and geometry reads).

## Presentation and derived parts

* `explode` (steps of `{components, direction, distance}`) only for a presentation or
  service sequence; it never replaces mates.
* `body_as_part` saves a multibody part's body as its own part.

## Rules

* Never overwrite source component files without approval.
* Assemblies are numbered `<CODE>-A0001_<Name>.SLDASM` in `02_Assemblies/`, or follow the
  existing folder's convention. Drawings of the assembly go to `drawing-release`.
* Several agents may share one SolidWorks: `manage_memory(action="pin")` an assembly you
  will come back to.

## Last resort

`execute_python` only for an assembly API gap no tool or op reaches; name the gap first. It has
no checkpoint, rollback or resume.
