---
name: drawing-release
description: Create and review SolidWorks drawing views and annotations for design documentation. Use when preparing drawing packages, model dimensions, hole callouts, notes, or drawing exports.
---

# Drawing release

Confirm the source model, configuration, projection/view requirements, sheet size, units, title-block data, tolerances, revision, and export destination. Do not invent controlled drawing information.

- Use `create_drawing_view` for requested views and `annotate_drawing` for supported model dimensions, center marks, hole callouts, dimensions, and notes.
- Use `analyze_drawing` to inspect views, dimensions, and optionally projected geometry before release.
- Export only the requested formats and destination. Preserve the editable drawing and model; do not overwrite a released artifact without approval.
- Return the file paths and a concise checklist of completed views, annotations, and any missing release data.
- Distinguish tool/API success from a standards-compliance review. Flag any tolerances, GD&T, title-block fields, or checks that were not supplied or are not verified by the server.

Use `execute_python` only for a drawing API operation or read-only query missing from the typed tools. Treat it as privileged arbitrary code with no transaction rollback or plan resume.
