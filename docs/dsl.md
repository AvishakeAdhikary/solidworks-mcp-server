# CAD plans (YAML DSL)

A CAD plan describes a part, an assembly or a drawing as a list of features in YAML or JSON.
A **project** groups several plans (parts, assemblies, drawings) into one. The server validates
everything, compiles it into calls to the same functions the individual tools use, and runs it
in one tool call.

| Tool | Touches SolidWorks? | Purpose |
|---|---|---|
| `inspect_cad_plan(plan, verbose=False)` | never | Validates the plan and returns the execution order, dependencies and warnings. With `verbose`, also the normalized arguments and the compiled calls. |
| `execute_cad_plan(plan, dry_run=False, verify=True, resume_from=None, verbose=False)` | unless `dry_run` | Builds the model (or every document of a project), then verifies it. |
| `describe_cad_ops(ops=None)` | never | Every op with a summary; with names, their fields (type, unit, required, default) and an example. |

`plan` may be YAML or JSON text, a parsed object, or the **path** of a `.yaml`, `.yml` or `.json`
file. A file's relative `plan_file` entries resolve next to it.

Status:

* The language, compiler, planner, runner, generators and projects are covered by offline tests.
* The original single-document ops were live-verified on SolidWorks 2023.
* The ops added in 1.1 compile to the same live-verified ops functions as the individual tools,
  but have not yet been run as plan steps against SolidWorks (see
  [version-compatibility.md](version-compatibility.md)).

## Pipeline

```
YAML text ─ parser ─ generators ─ schema ─ normalizer ─ IR ─ planner ─ compiler ─ runner ─ verifier ─ result
            (safe     (pydantic,  (params,    (frozen  (deps,    (fixed table   (one STA call
             YAML)     extra=      units,      data)    cycles)   of existing    per step,
                       forbid)     selectors)                     ops functions) checkpoints)
```

* **parser** (`dsl/parser.py`):
  * Accepts a YAML or JSON string, or an already-parsed object.
  * Uses `yaml.SafeLoader` with **anchors and aliases rejected**, which rules out alias bombs.
  * Input is capped at 256 KB.
* **schema** (`dsl/schema.py`): Pydantic v2 models with `extra="forbid"`. A misspelt key is an
  error, never silently ignored.
* **expressions** (`dsl/expressions.py`): a small AST evaluator with no `eval`. Supports:
  * `$param` references and numbers;
  * `+ - * / ** %` and unary minus;
  * `min max abs sqrt round`;
  * unit literals such as `"10mm"`, `"0.5in"` and `"30deg"`.
* **normalizer** (`dsl/normalizer.py`):
  * Resolves parameters.
  * Converts every length to metres; angles stay in degrees.
  * Fills in defaults and parses selectors.
* **planner** (`dsl/planner.py`):
  * Builds the dependency graph from `profile`, selector `of`, mate entities and `after`, then
    orders it. Ties keep declaration order.
  * Reports duplicate ids, undefined references and cycles (with the path).
  * Reports a reference to the wrong kind of node, for example a mate whose `of` is not a
    component.
* **compiler** (`dsl/compiler.py`, `dsl/registry.py`):
  * Each op compiles to calls into a **fixed table** of existing ops functions. There is no code
    generation and no `getattr` on user strings.
  * Values are passed with `unit="m"`.
* **runner** (`execution/runner.py`):
  * Runs each step as its own call on the STA COM thread, so each step has its own timeout.
  * Resolves selectors on the live model.
  * Renames created features to their plan `id`, then writes a checkpoint.

## Plan structure

```yaml
version: 1                                  # only 1 is accepted
document: {type: part, mode: new}           # type: part | assembly | drawing; mode: new | active
units: mm                                   # length unit for every number without a suffix
parameters: {width: 80, thickness: "5mm"}
features:
  - {id: s, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: $width, y2: 60}]}
  - {id: base, op: extrude, profile: s, depth: $thickness}
verification: {rebuild: true, expect: {bodies: 1, volume: {value: 24000, tolerance: 0.01}, max_errors: 0}}
execution: {stop_on_error: true, name_features: true, rebuild_each: false}
```

* Every feature needs an `id`. It is used for references and becomes the feature's name in the
  tree when `execution.name_features` is true (the default). A name that already exists in the
  model is an error.
* `after: [id, ...]` adds explicit ordering dependencies.
* Angles are always degrees.

## Ops

`*` marks a required field. Lengths are in plan units.

| Op | Document | Fields | Compiles to |
|---|---|---|---|
| `sketch` | part | `plane` (front/top/right or a plane name) **or** `on` (face selector), `entities`* | `create_sketch` + `add_sketch_entities` |
| `extrude` / `cut` | part | `profile`*, `depth` \| `through_all` \| `mid_plane` \| `up_to` (face selector), `reverse`, `draft`, `draft_outward`, `thickness` (thin), `merge` | `extrude_feature` |
| `revolve` | part | `profile`*, `axis`* `[x1, y1, x2, y2]`, `angle`=360, `reverse` | `extrude_feature(feature_type="revolve")` |
| `fillet` | part | `edges`* (selector), `radius`* | `add_edge_feature` |
| `chamfer` | part | `edges`*, `distance`*, `angle` **or** `distance2` (default angle 45) | `add_edge_feature` |
| `shell` | part | `thickness`*, `remove` (face selector), `outward` | `create_shell` |
| `material` | part | `material`*, `library` | `set_material` |
| `appearance` | part | `color`* (`"#rrggbb"` or `[r, g, b]`), `transparency`, `feature` (a feature id) | `appearance(apply)` |
| `save` | part, assembly | `path` | `save_document` |
| `base_flange` | part | `profile`*, `thickness`*, `bend_radius`, `k_factor`=0.5, `reverse` | `sheet_metal_feature(base_flange)` |
| `edge_flange` | part | `edge`* (selector), `length`*, `angle`=90, `position` | `sheet_metal_feature(edge_flange)` |
| `hem` | part | `edges`*, `type` (open/closed/tear_drop/rolled/double), `position` (inside/outside), `length`, `gap`, `angle`, `radius`, `reverse` | `sheet_metal_feature(hem)` |
| `component` | assembly | `file`*, `position` `[x, y, z]`, `configuration`, `fixed` | `insert_component` |
| `fastener` | assembly | `standard`*, `category`*, `part`*, `size`* (words from `browse_toolbox`), `length`, `position` `[x, y, z]`, `fixed`, `target_dir` | `prepare_fastener`, then `insert_component` |
| `mate` | assembly | `type`*, `entities`*, `alignment`, `flip`, `distance`, `angle`, `options` | `add_mate` |
| `sweep` / `loft` | part | `profile`* + `path`* / `profiles`* (two or more) | `extrude_feature` |
| `rib` | part | `profile`* (open sketch), `thickness`* | `create_rib` |
| `hole` | part | `on`* (face selector), `at`* `[x, y, z]`, `diameter`*, `depth` \| `through_all` | `create_hole` |
| `pattern` | part | `type`* (linear/circular/mirror), `features`*, `count`, `spacing`, `direction`, `axis`, `angle`, `plane` | `create_pattern` |
| `plane` / `axis` / `point` | part | `base` + `offset` / `between` / `at` | `add_reference_geometry` |
| `curve` | part | `type`* (xyz_points, reference_points, helix, spiral, split_line, projected, composite), then per type: `points` `[[x, y, z], ...]` \| `through` (point ids), `sketch`, `defined_by`, `pitch`, `height`, `revolutions`, `start_angle`, `clockwise`, `taper_angle`, `kind`, `faces`, `bodies`, `second_sketch`, `segments` `[{of: <sketch id>}]`, `edges`, `closed`, `reverse` | `ops/curves.py` |
| `surface` | part | `type`* (extrude, revolve, sweep, loft, boundary, fill, planar, offset, ruled, radiate, mid, flatten, freeform, parting, from_mesh), then per type: `sketch`, `profiles`, `path`, `guides`, `axis`, `angle`, `depth`, `end`, `both_directions`, `reverse`, `faces` / `edges` / `bodies` (selectors that reach sheet bodies), `segments` `[{of: <sketch id>}]`, `distance`, `plane`, `ruled_kind`, `curvature`, `merge`, `file_path` | `ops/surfaces.py` (`create_surface`) |
| `surface_edit` | part | `type`* (trim, untrim, extend, knit, delete_face, replace_face, delete_hole, cut), then per type: `bodies`, `faces`, `edges`, `tool`, `tool_bodies`, `keep_faces`, `trim_kind`, `distance`, `extend_end`, `extend_kind`, `replacement_faces`, `try_solid`, `gap`, `fill`, `reverse` | `ops/surfaces.py` (`edit_surface`) |
| `thicken` | part | `bodies` \| `faces` (one of them), `thickness`*, `side` (side1/side2/both), `cut`, `fill_volume`, `merge` | `ops/surfaces.py` (`thicken`) |
| `dimension` | part, assembly | `name`* (`D1@Sketch1`), `length` \| `angle` (exactly one) | `modify_dimension` |
| `edit` | part, assembly | `action`* (suppress/unsuppress/delete), `feature`* | `edit_feature` |
| `configuration` | part, assembly | `name`* | `set_configuration` |
| `sheet_metal` | part | `type`* (miter_flange, swept_flange, tab_and_slot, sketched_bend, flat_pattern, fold, forming_tool), `profile`, `edges`, `options` | `sheet_metal_feature` |
| `explode` | assembly | `steps`* `[{components, direction, distance}]`, `configuration` | `exploded_view` (create, then each step) |
| `body_as_part` | part | `body_index`*, `path`* | `save_body_as_part` |
| `sheet` | drawing | `size` (A3 default, A4..A0, ANSI_A..ANSI_E, custom), `width`/`height`, `format`, `show_format`, `scale` `[num, den]`, `projection` (first/third), `new`, `name` | `ops/sheets.py` |
| `view` | drawing | `view`*, `model` (path or `@doc`), `position`, `scale`, `display_mode`, `section_line` ... | `create_drawing_view` |
| `annotate` | drawing | `action`* (model_dimensions, center_marks, hole_callout, dimension, note), ... | `annotate_drawing` |
| `table` | drawing | `type`* (general, bom, hole, revision, weldment_cut_list, weld, bend, punch, general_tolerance), `view`, `at`, `anchor`, `template`, plus per-type fields (see `describe_cad_ops`) | `ops/tables.py` |
| `properties` | all | `properties`* `{name: value}`, `configuration` | `set_custom_properties` |
| `export` | all | `formats`*, `path`* | `export_document` |
| `scene` / `decal` / `render` | part, assembly | as the tools of the same name | `ops/rendering.py` |
| `macro` | all | `file`*, `module`*, `procedure` | `run_macro` |
| `addin` | all | `name`* (title, GUID or DLL path), `load_at_startup` | `add_addin` |

`save` also applies to drawings. `sketch` additionally takes `constraints`
(`[{type, points: [[x, y], ...]}]`) and `dimensions` (`[{at: [x, y], value, angle?, label_offset?}]`).
For every field, call `describe_cad_ops(ops=[...])`; the `cad-plans` skill carries the same
reference, generated from the registry.

Sketch entities and their fields:

| Entity | Fields |
|---|---|
| line, centerline, rectangle | `x1`, `y1`, `x2`, `y2` |
| center_rectangle | `cx`, `cy`, `x1`, `y1` |
| circle | `cx`, `cy`, `radius` |
| arc | `x1`, `y1`, `x2`, `y2`, `xm`, `ym` |
| arc_center | `cx`, `cy`, `x1`, `y1`, `x2`, `y2`, `direction?` |
| ellipse | `cx`, `cy`, `x1`, `y1`, `x2`, `y2` |
| spline | `points` |
| polygon | `cx`, `cy`, `radius`, `sides`, `inscribed?` |
| slot | `x1`, `y1`, `x2`, `y2`, `radius` |
| point | `x`, `y` |
| fillet | `vx`, `vy`, `radius` |
| chamfer | `vx`, `vy`, `distance` |

When an op needs a profile that is not the open sketch, the compiler reopens it with
`edit_sketch`. An open sketch is closed before any op that is not a sketch.

## Generators

`repeat` and `for_each` blocks expand into features before validation, so one plan describes
bolt circles, rib arrays and size families without a scripting language:

```yaml
features:
  - repeat: {count: 4, as: i, start: 1, step: 1}
    features:
      - {id: "Rib_{i}_Sketch", op: sketch, plane: right, entities: [{type: line, x1: "10 * $i", y1: 0, x2: "10 * $i", y2: 20}]}
      - {id: "Rib_{i}", op: rib, profile: "Rib_{i}_Sketch", thickness: 3}
  - for_each: {as: d, values: [6, 8, 10]}
    features: [...]
  - for_each: {values: [{n: A, x: 10}, {n: B, x: 30}]}   # mapping rows bind every key
    features: [...]
```

* `{var}` is replaced in every string (ids, names, paths).
* `$var` is replaced in expressions; a string that is exactly `$var` becomes the value itself.
* Blocks nest.
* Caps: 500 iterations per block, 2000 features after expansion (the plan's own 500-feature cap
  still applies).
* A plan without blocks is passed through untouched and keeps its `plan_id`.

## Projects

A plan with a top-level `documents:` list is a project. Each document is an ordinary plan
(inline `plan:` or `plan_file:`), so every op, selector, generator and verification rule works
inside it.

```yaml
version: 1
project: {name: Gearbox, code: GBX, revision: A}
units: mm
parameters: {wall: 4}                       # inherited; a document's own parameters win
output_dir: C:/Work                         # default: next to the plan file
layout: auto                                # auto | standard | flat
documents:
  - {id: housing, name: Housing, plan_file: housing.yaml, exports: [STEP]}
  - id: shaft
    name: "Shaft {length}"
    for_each: {as: length, values: [100, 150]}   # documents shaft_100, shaft_150
    plan: {features: [...]}
  - id: gearbox
    name: Gearbox
    type: assembly
    keep_open: true
    plan: {features: [{id: Housing_1, op: component, file: "@housing", fixed: true}]}
  - {id: gearbox_drawing, drawing_of: gearbox, exports: [PDF], plan: {features: [...]}}
execution: {stop_on_error: true, close_when_done: true, properties: true}
```

| Document key | Meaning |
|---|---|
| `id`* | Reference name (`@id`). |
| `name` | Description used in the file name and the `Description` property. |
| `type` / `kind` | `part`, `assembly`, `drawing` / `part`, `sheet_metal`, `weldment`, `purchased` (picks the type code and folder). |
| `plan` / `plan_file` | Exactly one. |
| `parameters` | Override project parameters. |
| `save` | An explicit path; otherwise the layout decides. |
| `number` | Force the sequence number. |
| `drawing_of` | The model a drawing documents; views without `model` use it, and the drawing shares its number and name. |
| `sheet` | Drawings: the `sheet` op's fields; the op runs before the plan's features. |
| `properties` | Extra custom properties. |
| `exports` | Formats (`STEP`, `PDF`, `DXF`, ...) written to `05_Exports/<FMT>/` with `_Rev<X>`. |
| `keep_open` | Do not close after building. |
| `after` | Extra ordering. |
| `for_each` | A family: one document per value or row; ids get the values as suffixes. |

* `"@<document id>"` anywhere in a plan becomes that document's saved path and adds a dependency.
* Every document is validated **before anything runs**, and every problem in every document is
  reported together. Problem paths look like `documents[2].plan.features[4]`.
* For each document, the project:
  * appends `properties` (PartNo, Description, Revision), `save` and `export` ops;
  * creates the folders;
  * checks memory;
  * builds the document through the normal runner;
  * **closes it** once it is saved, unless it is `keep_open` or the last document. Later
    assemblies and drawings load it from disk.
* A copy of the project is written to `07_Plans/project.yaml`.
* **Resume:** a project run returns `execution_id: prj-...`, and
  `execute_cad_plan(plan, resume_from='prj-...')` resumes it:
  * finished documents are skipped;
  * the partial document resumes through its own execution id;
  * editing a finished document is refused with `RESUME_MISMATCH`.

## Layout and naming

Rule 1, **adapt**: if `output_dir` already holds SolidWorks files, the project follows them:

* the folder each document type lives in;
* the file-name pattern (prefix, separator, number width, description);
* the next free number for each type code.

`inspect_cad_plan` reports this as `layout.source: detected`.

Rule 2, otherwise **the standard layout**:

```
<output_dir>/<CODE>_<Name>/
  01_Parts/  02_Assemblies/  03_Drawings/  04_Sheet_Metal/
  05_Exports/<FORMAT>/  06_Renders/  07_Plans/
```

* File names are `<CODE>-<TYPE><NNNN>_<Description>`, for example `GBX-P0001_Housing.SLDPRT`.
* Type codes: `P` part, `A` assembly, `SM` sheet metal, `W` weldment, `PB` purchased. Each code
  has its own counter.
* A drawing shares its model's number and name (`GBX-A0001_Gearbox.SLDDRW`).
* The revision is a custom property; only export names carry `_Rev<X>`.
* `naming: {template, width, start}` overrides the pattern. Tokens: `{code}`, `{type}`, `{seq}`,
  `{name}`.
* `layout: flat` puts everything in `output_dir`.
* Paths longer than the Windows limit are reported before anything runs.

Feature ids become feature-tree names, so use descriptive `PascalCase_With_Underscores`
(`Base_Plate`, `Mount_Hole_Pattern`). Generic ids such as `s1` are accepted and flagged under
`advice`.

## Selectors

Selectors pick faces or edges by meaning instead of by index:

```yaml
on:    {of: plate, select: front}                         # the +Z face of feature 'plate'
edges: {of: plate, type: straight, direction: z, count: all}
edge:  {of: plate, type: straight, direction: x, near: [40, 60, 8]}
```

| Key | Values |
|---|---|
| `of` | Feature id. Only that feature's faces or edges are candidates. |
| `select` | `top` (+Y), `bottom` (−Y), `front` (+Z), `back` (−Z), `right` (+X), `left` (−X), `±X/±Y/±Z`, `largest`, `smallest` |
| `type` | faces: `planar`, `cylindrical`; edges: `straight`, `circular` |
| `normal` / `direction` | an axis: `x`, `y`, `z` (either sign) |
| `near` | `[x, y, z]`: ranks candidates by distance |
| `radius` | for cylindrical faces and circular edges |
| `index` | explicit stable index, as a fallback |
| `count` | `one` (default), `all`, or a number |

The direction words are SolidWorks world axes. For a sketch on the Front Plane extruded in +Z,
the face you would call the top of the plate is `front`.

If more candidates match than `count` allows, and they cannot be told apart within tolerance,
the step fails with `FACE_SELECTION_AMBIGUOUS` or `EDGE_SELECTION_AMBIGUOUS` and lists up to six
candidates. If nothing matches, it fails with `SELECTOR_NO_MATCH`. A selector never picks one
candidate arbitrarily.

The same selectors work outside plans: `analyze_model(analysis_type="faces", select={...})`
returns only the matching indices. Here `of` is a feature-tree name.

## Results, failure and resume

```json
{"ok": true, "status": "done", "execution_id": "...", "plan_id": "9c9e052c6e06e98f",
 "completed": ["plate_sketch", "plate", "..."], "failed": [],
 "features": {"plate": "plate", "...": "..."}, "verify": {"ok": true, "rebuild_errors": 0}}
```

* **Partial failure:**
  * The run stops at the first failing step. With `stop_on_error: false` it carries on with the
    remaining steps. These include steps that depend on the failed one, which will usually
    fail too. A timed-out step always stops the run.
  * What was built stays in place; there is **no rollback**.
  * The result has `status: "partial"`, `completed`, `failed`, `error: {code, hint}` and an
    `execution_id`.
* **Checkpoints:**
  * Stored as JSON under `%LOCALAPPDATA%\solidworks-mcp\executions\`. Override the location with
    `SOLIDWORKS_MCP_STATE_DIR`.
  * Record the plan id, the document, each node's status and SolidWorks name, a hash of each
    node, and errors.
* **Resume:** `execute_cad_plan(plan, resume_from=execution_id)`.
  * Inspects the model first. Completed steps whose feature is present are skipped.
  * A step that timed out is `unknown`, and is adopted only if its feature exists without
    errors.
  * Steps that have not completed may be edited, and steps may be added after the completed
    ones: fix the failing step, then resume with the edited plan.
  * Resume is refused (`RESUME_MISMATCH`) if the document is different, a completed node's
    definition changed or was removed, or an edited or new step comes before a completed one.
* **Verification:** rebuild, error count, every planned feature present, and `expect` (body
  count, volume within tolerance).

## Error codes

| Code | Meaning |
|---|---|
| `DSL_YAML_INVALID` | Not valid YAML/JSON, too large, or uses anchors or aliases. |
| `DSL_SCHEMA_INVALID` | Unknown key, wrong type, or missing field. The message gives the path. |
| `DSL_VERSION_UNSUPPORTED` | `version` is not 1. |
| `DSL_UNIT_INVALID` | Unknown unit. |
| `DSL_EXPRESSION_INVALID` | Unknown parameter, parameter cycle, or disallowed syntax. |
| `DSL_UNDEFINED_REFERENCE` | A reference to an id that does not exist. |
| `DSL_DUPLICATE_ID` | Two features share an id. |
| `DSL_CIRCULAR_DEPENDENCY` | The dependency cycle is named. |
| `DSL_REFERENCE_KIND` | A reference to the wrong kind of node, for example an appearance on a sketch. |
| `DSL_UNSUPPORTED_OP` | Unknown op, or an op not allowed in this document type. |
| `DSL_SELECTOR_INVALID` | A malformed selector. |
| `FACE_SELECTION_AMBIGUOUS` / `EDGE_SELECTION_AMBIGUOUS` | Too many candidates match; they are listed. |
| `SELECTOR_NO_MATCH` | Nothing matched. |
| `STEP_OUTCOME_UNKNOWN` | A step timed out; resume reconciles it. |
| `RESUME_MISMATCH` | Different document, or a completed step was edited. |
| `VERIFICATION_FAILED` | Post-run checks failed. The details say which. |

## Examples

`examples/plans/` contains:

* single plans: `bracket.yaml`, `sheet_metal_box.yaml`, `two_part_assembly.yaml` and
  `hole_pattern_plate.yaml` (holes, patterns, generators);
* projects: `project_gearbox.yaml` (parts, a family, an assembly and its drawing) and
  `drawing_package.yaml` (a part with its drawing, properties and exports).

The test suite inspects and dry-runs each of them.
