---
name: part-design
description: Design and modify SolidWorks parts from engineering requirements in one CAD plan, as a design engineer does - sketches, features, Hole Wizard holes, patterns, reference geometry, curves, surfaces, sheet metal, materials, configurations and verified saves. Use for any part modeling or part change.
---

# Part design

## Routing (strict, in this order)

1. **`execute_cad_plan`**: the whole part (or a family of parts) in one plan.
2. **`run_batch`**: reads such as `analyze_model` feature or dimension listings, chained in one call.
3. **A single typed tool**: one isolated query or tweak only.
4. **`execute_python`, last resort**: an API gap no op reaches. State the gap first.

Plan syntax, projects and generators are covered by the `cad-plans` skill
(`get_skill("cad-plans")`). Op fields: `describe_cad_ops(ops=[...])`.

## Before writing the plan

Confirm what the request leaves open, and never invent it:

* governing dimensions and units, material, and any tolerance that drives geometry;
* new part or the active one (`document.mode`);
* where files go: an existing project folder (its naming is followed) or a new one.

Put every driving value in `parameters`, so a revision is a one-line change.

## Build order that rebuilds reliably

1. Base sketch on a standard plane (`front`, `top`, `right`), fully defined with
   `constraints` and `dimensions` when the design intent matters.
2. Base feature: `extrude`, `revolve`, `sweep` or `loft`.
3. Secondary features on faces chosen by selectors: `{of: Base_Plate, select: front}`.
   Never use guessed indices.
4. Holes: `hole_wizard` for anything that takes a fastener or a tap (clearance, counterbore,
   countersink, tapped, slots; every position in one op's `at`), with standard, fastener
   type and size from `browse_hole_wizard`. Plain `hole` only for a non-standard bore.
   `pattern` (linear, circular or mirror) for repeated features.
5. Fillets and chamfers last, so edge selections stay stable.
6. `shell`, `material`, `appearance`, `properties`.

## Example: a bracket in one call

```yaml
version: 1
document: {type: part, mode: new, name: Motor_Bracket}
units: mm
parameters: {width: 100, depth: 60, t: 6}
features:
  - id: Bracket_Sketch
    op: sketch
    plane: front
    entities: [{type: rectangle, x1: 0, y1: 0, x2: $width, y2: $depth}]
  - {id: Bracket_Plate, op: extrude, profile: Bracket_Sketch, depth: $t}
  - {id: Mount_Holes, op: hole_wizard, type: hole, on: {of: Bracket_Plate, select: front}, at: [[10, 10, $t], [50, 10, $t], [90, 10, $t]], standard: ISO, fastener: ScrewClearances, size: M6, fit: normal, end: through_all}
  - {id: Bracket_Fillets, op: fillet, radius: 4, edges: {of: Bracket_Plate, type: straight, direction: z, count: all}}
  - {id: Bracket_Material, op: material, material: "6061 Alloy"}
  - {id: Bracket_Properties, op: properties, properties: {Description: Motor bracket, Material: "6061 Alloy"}}
verification: {rebuild: true, expect: {bodies: 1}}
```

For several related parts, or a part with its drawing, write a **project**
(`documents:`) instead. Files are then saved as `<CODE>-P0001_<Name>.SLDPRT` in
`01_Parts/`, or in the existing folder's convention.

## Editing an existing part

* Read first, in one `run_batch`: `analyze_model(analysis_type="features")` (tree and
  driving dimensions) plus `analyze_model(analysis_type="summary")`.
* Then one plan with `document: {mode: active}` and the changes as ops:
  * `dimension` (e.g. `name: "D1@Base_Sketch"`) to change a size;
  * `edit` to suppress, unsuppress or delete a feature;
  * `configuration` to switch configurations;
  * new features that reference existing ones by their tree names in selectors.

## Sheet metal

Start with `base_flange` (thickness, bend radius, K-factor), then `edge_flange`, `hem` and
`sheet_metal` (miter flange, tab and slot, sketched bend, fold, flat pattern). See
`get_skill("cad-plans", file="references/sheet-metal-ops.md")`. In a project, set
`kind: sheet_metal` so the file goes to `04_Sheet_Metal/` with the `SM` code.

## Curves

One op, `curve`, with a `type` (fields: `references/curve-ops.md` of `cad-plans`):

* **Springs and threads:** `type: helix` from a circle `sketch` plus two of `pitch`,
  `height`, `revolutions`, then a `sweep` of a small circle along it (`path: <curve id>`).
* **Splitting a face** (for a paint boundary or a draft): `split_line` (`kind: projection`
  with a `sketch` and `faces`).
* **A sweep path from several sketch segments or edges:** `composite` with
  `segments: [{of: Path_Sketch}]`.

```yaml
version: 1
document: {type: part, mode: new, name: Spring}
units: mm
features:
  - {id: Coil_Base, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 20}]}
  - {id: Coil_Helix, op: curve, type: helix, sketch: Coil_Base, pitch: 8, revolutions: 10}
  - {id: Wire_Sketch, op: sketch, plane: front, entities: [{type: circle, cx: 20, cy: 0, radius: 1.5}]}
  - {id: Coil, op: sweep, profile: Wire_Sketch, path: Coil_Helix}
```

## Surfaces

For shapes a solid feature cannot make (a skin, a blend, a trimmed patch), model surfaces, then
turn them into a solid. Fields: `references/surface-ops.md` of `cad-plans`.

* `surface` with a `type`: `extrude`, `revolve`, `sweep`, `loft`, `boundary`, `fill`, `planar`,
  `offset`, `ruled`, `radiate`, `mid`, `flatten`. A sweep `path` or a boundary profile may be a
  `curve` id. `freeform`, `parting` and `from_mesh` work only where SolidWorks exposes an API and
  may fail with `UNSUPPORTED_CAPABILITY`.
* `surface_edit` with a `type`: `knit` (sew sheet `bodies`), `extend`, `delete_face`,
  `replace_face`, `delete_hole`, `cut` (cut a solid with a surface), `trim`, `untrim`.
* On SolidWorks 2023, `trim`, `untrim` and `ruled` failed in testing (`SURFACE_FAILED`): shape a
  patch with `delete_face`, `cut` or a smaller profile instead, and put any `trim` last.
* `thicken` makes the sheet body a solid (`side`, or `cut: true`), or use `fill_volume` on a closed
  knit body. Pick sheet bodies with `bodies: {type: sheet, count: all}`.
* A surface fillet is the existing `fillet` op with face selections.

```yaml
version: 1
document: {type: part, mode: new, name: Skin_Panel}
units: mm
features:
  - {id: Skin_Profile, op: sketch, plane: front, entities: [{type: circle, cx: 0, cy: 0, radius: 30}]}
  - {id: Skin, op: surface, type: extrude, sketch: Skin_Profile, depth: 40}
  - {id: Skin_Solid, op: thicken, bodies: {of: Skin, type: sheet}, thickness: 2, side: side1}
```

## Welded frames

For frames from tube, pipe, angle or channel, use the weldment ops (`structural_member`,
`weldment_trim`, `end_cap`, `gusset`, `weld_bead`) on a `sketch3d` path. Follow
`get_skill("weldment-frames")`; `browse_weldment_profiles` lists the profile sizes. In a
project, set `kind: weldment` so the file gets the `W` code.

## Feature names

Descriptive PascalCase ids become tree names: `Base_Plate`, `Shaft_Bore`,
`Mount_Hole_Pattern`, `Front_Plane_Sketch`. Never `s1`, `f2`.

## After the run

* `status: done` comes with `verify`; report it with the saved path.
* `status: partial`: fix the failed step, then resume with `resume_from=<execution_id>`.
* Selector errors list the candidates. Narrow with `near`, `type` or `radius`; don't
  fall back to indices or Python.

## Hand-offs

Assemblies of the part: `assembly-integration`. Its drawing: `drawing-release`. A DFM check:
`manufacturing-review`. Acceptance against criteria: `quality-validation`.

## Last resort

`execute_python` only for an API operation no op or tool reaches; name the gap, keep the
script to it, use the `compat` helpers and report what changed. No checkpoint or rollback.
