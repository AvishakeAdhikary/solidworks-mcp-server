---
name: drawing-release
description: Create and review SolidWorks drawings and release packages (views, model dimensions, center marks, hole callouts, notes, properties, PDF/DXF/STEP exports) in one project call. Use when preparing or checking drawing packages.
---

# Drawing release

## Routing (strict, in this order)

1. **`execute_cad_plan`**: one project with the model, its `drawing_of` drawing, the
   properties and the exports, in one call.
2. **`run_batch`**: review reads (`analyze_drawing`, `analyze_model`) and leftover exports.
3. **A single typed tool**: one isolated view or annotation fix.
4. **`execute_python`, last resort**: a drawing API gap no op reaches. State it first.

Project syntax is in the `cad-plans` skill. Op fields: `describe_cad_ops(ops=["view", "annotate"])`.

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
    plan:
      features:
        - {id: Front_View, op: view, view: front, position: [100, 150], scale: 1}
        - {id: Top_View, op: view, view: top, position: [100, 60], scale: 1}
        - {id: Right_View, op: view, view: right, position: [220, 150], scale: 1}
        - {id: Model_Dimensions, op: annotate, action: model_dimensions}
        - {id: Center_Marks, op: annotate, action: center_marks}
        - {id: Finish_Note, op: annotate, action: note, text: "BREAK SHARP EDGES 0.5 MAX", point: [30, 20]}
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

## Last resort: execute_python

Only for a drawing API operation that no op or tool reaches (e.g. a special table type).
Name the gap first. It has no validation, checkpoint, rollback or resume.
