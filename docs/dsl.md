# CAD plans (YAML DSL)

A CAD plan describes a part or an assembly as a list of features in YAML or JSON. The server
validates the whole plan, compiles it into calls to the same functions the individual tools use,
and runs it in one tool call.

| Tool | Touches SolidWorks? | Purpose |
|---|---|---|
| `inspect_cad_plan(plan, verbose=False)` | never | Validates the plan and returns the execution order, dependencies and warnings. With `verbose`, also the normalized arguments and the compiled calls. |
| `execute_cad_plan(plan, dry_run=False, verify=True, resume_from=None, verbose=False)` | unless `dry_run` | Builds the model, then verifies it. |

Status: the language, compiler, planner and runner are covered by offline tests. Running plans
against SolidWorks has not been live-verified on this branch yet (see
[version-compatibility.md](version-compatibility.md)).

## Pipeline

```
YAML text ─ parser ─ schema ─ normalizer ─ IR ─ planner ─ compiler ─ runner ─ verifier ─ result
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
document: {type: part, mode: new}           # type: part | assembly; mode: new | active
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
| `mate` | assembly | `type`*, `entities`*, `alignment`, `flip`, `distance`, `angle`, `options` | `add_mate` |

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

Ops in the plan but **not yet** in the DSL: hole, pattern, reference plane. Use the individual
tools for these.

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

`examples/plans/` contains `bracket.yaml`, `sheet_metal_box.yaml` and `two_part_assembly.yaml`.
The test suite inspects and dry-runs each of them.
