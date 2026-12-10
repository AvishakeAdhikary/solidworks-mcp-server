---
name: cad-plans
description: Build or change SolidWorks parts, assemblies and drawings in one call with YAML CAD plans and multi-document projects (generators, @doc references, industry naming, resume, run_batch, memory). Use first for any SolidWorks modeling or multi-step CAD task.
---

# CAD plans

One `execute_cad_plan` call replaces dozens of tool calls: it validates the whole job
before touching SolidWorks, runs it on the CAD thread, names and saves files to an
industry layout, checkpoints every step and resumes after a failure.

## Routing (strict, in this order)

1. **`execute_cad_plan`** for every creation or modification: one plan for one
   document, one *project* for several parts, assemblies and drawings.
2. **`run_batch`** for reads, analysis or chained typed calls a plan cannot express
   (mate face indices, comparisons, add-ins). One round trip for the whole chain.
3. **A single typed tool** only for one isolated query or tweak.
4. **`execute_python`, last resort.** Only for a SolidWorks API gap that 1-3 cannot reach.
   Name the gap to the user first. Never use it for modeling the DSL covers.

## Workflow

1. Get missing requirements from the user (dimensions, units, material, output folder,
   revision); never invent them. Put the values in `parameters`.
2. Unsure of an op's fields? Call `describe_cad_ops(ops=[...])` **once** for every op you
   need, or read `references/<group>-ops.md` via `get_skill("cad-plans", file=...)`.
3. Write the **whole** job as one plan or project. If the user has a workspace, save
   it as a `.yaml` file and pass the path, so it can be reviewed, versioned and reused.
4. Call `execute_cad_plan(plan)` directly. Use `inspect_cad_plan` only to preflight
   something uncertain; `dry_run=true` compiles without SolidWorks.
5. On `status: partial`, fix the failing step (only steps not yet completed), then
   `execute_cad_plan(plan, resume_from=<execution_id or prj-... id>)`. Never rerun from
   scratch: completed steps are already in the model.

## A plan (one document)

```yaml
version: 1
document: {type: part, mode: new}        # part | assembly | drawing; mode new | active
units: mm                                # every unsuffixed number; angles are degrees
parameters: {width: 80, depth: 60, t: 8}
features:
  - id: Base_Sketch
    op: sketch
    plane: front
    entities: [{type: rectangle, x1: 0, y1: 0, x2: $width, y2: $depth}]
  - {id: Base_Plate, op: extrude, profile: Base_Sketch, depth: $t}
  - {id: Mount_Hole, op: hole, on: {of: Base_Plate, select: front}, at: [10, 10, $t], diameter: 6.6, through_all: true}
  - {id: Mount_Hole_Pattern, op: pattern, type: linear, features: [Mount_Hole], count: 3, spacing: 30}
  - {id: Edge_Fillets, op: fillet, radius: 3, edges: {of: Base_Plate, type: straight, direction: z, count: all}}
verification: {rebuild: true, expect: {bodies: 1}}
```

* Expressions: `$width / 2 + 1`, unit suffixes `"5in"`. `after: [ids]` forces order.

## Op index

Fields come from `describe_cad_ops(ops=[...])` (one call for all the ops you need) or the
reference file, read with `get_skill("cad-plans", file="references/<file>")`.

| Job | Ops | Reference | Look names up first |
|---|---|---|---|
| Solid features | sketch, extrude, cut, revolve, sweep, loft, rib, hole, fillet, chamfer, shell, pattern, dimension, edit, configuration, material, appearance, body_as_part | part-ops.md | |
| Standard holes | hole_wizard, advanced_hole | hole-ops.md | `browse_hole_wizard` |
| Reference geometry, 3D paths | plane, axis, point, coordinate_system, sketch3d | reference-ops.md | |
| Curves (helix, split line, composite path ...) | curve | curve-ops.md | |
| Surfaces | surface, surface_edit, thicken | surface-ops.md | |
| Sheet metal | base_flange, edge_flange, hem, sheet_metal | sheet-metal-ops.md | |
| Welded frames | structural_member, weldment_trim, end_cap, gusset, weld_bead | weldment-ops.md | `browse_weldment_profiles` |
| Assemblies | component, fastener, mate, explode | assembly-ops.md | `browse_toolbox` |
| Drawings | sheet, view, annotate, table | drawing-ops.md | `list_drawing_resources` |
| Properties, output, automation | properties, save, export, render, scene, decal, macro, addin | output-ops.md | |

* **Never model a standard part.** Bolts, screws, nuts, washers and pins are `fastener` ops
  from the Toolbox; standard holes are `hole_wizard`; frame members are weldment profiles.
* **Never guess a catalog string.** `standard`, `size`, `profile_type`, `format` and
  `template` values come from the `browse_*` / `list_*` tools above, all levels in one
  `run_batch`.
* Add-ins (Toolbox, Weldments) load on demand; `addin` loads one explicitly.
* Each role skill (part-design, assembly-integration, weldment-frames, drawing-release ...)
  adds that job's workflow on top of this language.

## A project (several documents, one call)

```yaml
version: 1
project: {name: Gearbox, code: GBX, revision: A}
units: mm
parameters: {wall: 4}                        # inherited; a document's own parameters win
output_dir: C:/Work/Gearbox                  # omit: next to the plan file
documents:
  - {id: housing, name: Housing, plan_file: housing.yaml, exports: [STEP]}
  - id: shaft
    name: "Shaft {length}"
    for_each: {as: length, values: [100, 150]}   # a family: shaft_100, shaft_150
    plan: {features: [...uses $length...]}
  - id: gearbox
    type: assembly
    name: Gearbox
    keep_open: true
    plan: {features: [{id: Housing_1, op: component, file: "@housing", fixed: true}]}
  - id: gearbox_drawing
    drawing_of: gearbox                        # same number and name as its model
    exports: [PDF]
    plan: {features: [{id: Front_View, op: view, view: front, position: [120, 150]}]}
```

* `"@<doc id>"` becomes that document's saved path and orders the documents.
* Every document is validated before anything runs; all problems come back together.
* Each document is saved, gets `PartNo`/`Description`/`Revision` properties, is exported,
  then **closed** (unless `keep_open` or last) to keep memory free.
* Document entry keys: `id`, `name`, `type`, `kind` (part/sheet_metal/weldment/purchased),
  `plan` or `plan_file`, `parameters`, `save` (explicit path), `number`, `drawing_of`,
  `sheet` (a drawing's `sheet` op fields), `properties`, `exports`, `keep_open`, `after`, `for_each`.

## Generators (no copy-paste features)

```yaml
- repeat: {count: 4, as: i, start: 1}           # or for_each: {as: d, values: [6, 8]}
  features:
    - {id: "Rib_{i}_Sketch", op: sketch, plane: right, entities: [...uses $i...]}
    - {id: "Rib_{i}", op: rib, profile: "Rib_{i}_Sketch", thickness: 3}
```

Prefer a `pattern` op when the copies are geometric repeats; use generators when each
copy differs (sizes, positions computed from `$i`).

## Naming and folders (default, industry practice)

* **Feature ids are descriptive PascalCase_With_Underscores** (`Base_Plate`,
  `Mount_Hole_Pattern`, `Front_View`); they become feature-tree names. Generic ids such
  as `s1` or `f2` are accepted but flagged.
* **Adapt first.** If `output_dir` already holds SolidWorks files, the project follows
  their folders, file-name pattern and next free number (`layout.source: detected`).
* **Otherwise a standard tree:** `<CODE>_<Name>/01_Parts, 02_Assemblies, 03_Drawings,
  04_Sheet_Metal, 05_Exports/<FMT>, 06_Renders, 07_Plans`. Files are named
  `<CODE>-<TYPE><NNNN>_<Description>` (P part, A assembly, SM sheet metal, W weldment,
  PB purchased), and each type has its own counter. A drawing shares its model's name.
  The revision is a property, and exports add `_Rev<X>`.
* Only pass `save:` paths or `layout: flat` when the user asks for them.

## Selectors, mates and other details

* Faces and edges are chosen by meaning: `{of: Base_Plate, select: front}`,
  `{of: Base_Plate, type: circular, radius: 3, count: all}`. Full table:
  `get_skill("cad-plans", file="references/selectors.md")`.
* Mates take face indices: one `run_batch` of `analyze_assembly(analysis_type="faces")` per
  component, then the mates as a second plan (`assembly-integration` skill).
* A selector or verification failure returns `error.hint`; follow it, don't guess.

## run_batch (reads and leftovers)

```json
[{"id": "mass", "tool": "analyze_model", "args": {"analysis_type": "mass_properties"}},
 {"tool": "export_document", "args": {"formats": ["STEP"], "output_path": "C:/Out/GBX-P0001_Housing_RevA.STEP"}},
 {"tool": "compare_documents", "args": {"document_a": "C:/RevA/Housing.SLDPRT", "document_b": "Housing.SLDPRT"}}]
```

An argument written as `{"$ref": "mass.data.<key>"}` takes the value from an earlier call's result. `stop_on_error` defaults to true.

## Memory and shared sessions

* The server closes idle, **saved** documents when RAM is low. Unsaved ones come back
  in `state.memory.needs_confirmation`: ask the user, then call
  `manage_memory(action="release", save=[approved titles])`.
* `manage_memory(action="pin", documents=[...])` protects a document you still need.
* Plans and projects run one at a time per server. Other agents' recently used
  documents are never closed.

## Last resort

`execute_python` only for an API call no op or tool reaches; state the gap first. It runs
arbitrary code with no validation, checkpoint, rollback or resume. Keep it to the gap, use
the `compat` helpers, and report exactly what it changed.
