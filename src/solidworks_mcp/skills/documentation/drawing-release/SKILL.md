---
name: drawing-release
description: Create and review SolidWorks drawings and release packages as a documentation team does - sheet size and format (A3 ISO first-angle by default), views, model dimensions, center marks, hole callouts, notes, BOM, hole, revision, cut-list and other tables, properties and PDF/DXF/STEP exports, in one project call. Use when preparing or checking drawing packages.
---

# Drawing release

## Routing (strict, in this order)

1. **`execute_cad_plan`**: one project with the model, its `drawing_of` drawing, the
   properties and the exports, in one call.
2. **`run_batch`**: review reads (`analyze_drawing`, `analyze_model`) and leftover exports.
3. **A single typed tool**: one isolated view or annotation fix.
4. **`execute_python`, last resort**: a drawing API gap no op reaches. State it first.

Project syntax is in the `cad-plans` skill. Op fields:
`describe_cad_ops(ops=["sheet", "view", "annotate", "table"])`.

## Confirm before building

Ask the user for anything that is missing. Never invent controlled drawing data:

* source model and configuration;
* views (projection: first or third angle), sheet size and scale;
* title-block data: part number, description, material, finish, drawn by;
* revision, tolerances, general notes;
* export formats and destination.

## The package in one call

```yaml
version: 1
project: {name: Bracket, code: BRK, revision: B}
units: mm
documents:
  - id: bracket
    name: Mounting Bracket
    plan_file: bracket.yaml                   # or an inline plan
    properties: {Material: "AISI 304", Finish: "Bead blast"}
    exports: [STEP]
  - id: bracket_drawing
    drawing_of: bracket                       # BRK-P0001_Mounting_Bracket.SLDDRW
    exports: [PDF, DXF]
    sheet: {size: A3, scale: [1, 2]}          # ISO first-angle; the op is added before the views
    plan:
      features:
        - {id: Front_View, op: view, view: front, position: [100, 150], scale: 1}
        - {id: Top_View, op: view, view: top, position: [100, 60], scale: 1}
        - {id: Right_View, op: view, view: right, position: [220, 150], scale: 1}
        - {id: Model_Dimensions, op: annotate, action: model_dimensions}
        - {id: Center_Marks, op: annotate, action: center_marks}
        - {id: Finish_Note, op: annotate, action: note, text: "BREAK SHARP EDGES 0.5 MAX", point: [30, 20]}
        - {id: Parts_List, op: table, type: bom, view: Front_View, bom_kind: parts_only, anchor: top_right}
```

What happens:

* Views without `model` use the `drawing_of` model. To draw an existing file, set
  `model: "C:/.../part.SLDPRT"` instead.
* The drawing shares its model's number and name (the SolidWorks/PDM convention). It is
  saved to `03_Drawings/`.
* `PartNo`, `Description` and `Revision` are written as custom properties, so the title
  block fills itself.
* Exports go to `05_Exports/<FMT>/` with `_Rev<X>`, for example
  `BRK-P0001_Mounting_Bracket_RevB.PDF`.

For a drawing of an existing model, give the project a single drawing document and set
`model` on each view. For more views:

* section views: `view: section` with `section_line` (and `section_edge_point`, `label`);
* standard and pictorial views: `front`, `top`, `right`, `left`, `back`, `bottom`, `isometric`,
  `dimetric`, `trimetric`;
* flat patterns: `view: flat_pattern` with `hide_bend_lines`.

Field details: `get_skill("cad-plans", file="references/drawing-ops.md")`.

## Sheet and tables

* `sheet` sets up the active sheet: `size` (default `A3`, ISO first-angle projection; `A4`,
  `A2`, `A1`, `A0`, `ANSI_A`..`ANSI_E`, or `custom` with `width` and `height`), `format`
  (a `.slddrt` path, a format name such as `a3 - iso`, or `none`), `show_format`, `scale`
  as `[num, den]`, `projection: third` for ANSI, and `new: true` for an extra sheet. Put it
  first. In a project, give the document entry `sheet: {...}` and the op is added for you.
* `table` takes a `type`: `general` (`rows` and `columns`, or `data`), `bom` (`view`,
  `bom_kind`: `top_level`, `parts_only`, `indented`; `configuration`), `hole` (`view`,
  `datum`, `faces`), `revision`, `weldment_cut_list`, `weld`, `bend`, `punch` (each
  with a `view`) and `general_tolerance` (`tolerance_class`: `f`, `m`, `c` or `v`,
  ISO 2768). All take `at` (position on the sheet), `anchor` and `template`. `view` is a
  `view` op's id, so the table runs after it.
* Call `list_drawing_resources` (alone or in `run_batch`) before writing a `format` or a
  `template` name: it lists the sheet formats, drawing templates, table templates and
  paper sizes. Never guess a template name.

## Review before release

In one `run_batch`:

* `analyze_drawing(include_geometry=false)` for views, dimension counts and dangling items;
* `analyze_model(analysis_type="summary")` on the model for mass and material.

Report the file paths and a checklist: views, annotations, properties and exports
completed, and the release data **not** supplied or not verified (tolerances, GD&T,
standard compliance). Tool success is not a standards review.

## Rules

* Never overwrite a released file or revision without approval. A new revision is a
  `project.revision` change: properties update, and exports get a new `_Rev` suffix.
* Keep the editable drawing and model next to the exports.

## Hand-offs

Models come from `part-design` / `assembly-integration`; a DFM check of the released package is
`manufacturing-review`; release evidence is `quality-validation`.

## Last resort

`execute_python` only for a drawing API operation no op reaches (a custom table layout); name the gap first and report exactly what
ran. It runs with server privileges and has no checkpoint, rollback or resume.
