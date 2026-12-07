# Live test report: SolidWorks MCP server on SolidWorks 2023

Branch `live-fixes-2023`, based on `feature/cad-dsl-expansion` (2dfab33). Every tool was run against
a live SolidWorks 2023 SP5. A capability counts as **pass** only when its effect was seen in
SolidWorks: geometry measured, a value read back, or a file written. `ok: true` alone was never
accepted. A capability that could not be checked is marked **not verified**, with the reason.

All modelling was done in new, unsaved documents, closed with `close_document(save=False)`. Files
were saved only under `C:\sw-mcp-test\`. The registry was never written. The add-in state at the
end matched the state at the start.

## Environment

| Item | Value |
|---|---|
| OS | Windows 11 Home Single Language 10.0.26300 |
| SolidWorks | SOLIDWORKS 2023 SP5.0 (revision 31.5.0), licensed, already running; reached by `GetActiveObject` |
| Constants | 7959 read from the install's `swconst.tlb`. Nine built-in fallbacks were corrected at start-up (for example `END_THROUGH_ALL_BOTH` 2→9, `MATE_WIDTH` 14→11). |
| Python | 3.14.6 through uv 0.13.13; pywin32 312; mcp 1.30.0 |
| PhotoView 360 | not a registered add-in (its program folder exists) |
| Scratch folder | `C:\sw-mcp-test\` (scripts `s00`–`s154`, parts, assemblies, exports, GIF frames) |

## Summary

* **Phase 2, the live suite** (`tests/integration/test_existing_tools_live.py`): 8 of 8 pass. The
  suite itself needed one fix (13ec9e5).
* **Phase 3, the 41 original tools:** all were exercised and all pass live. 17 defects were
  fixed, each pinned by an offline test in `tests/test_live_fixes_2023.py`. `run_macro` ran a
  `.swb` macro that wrote a marker file.
* **Phase 4, the new capabilities:** every capability was run live.
  * Every defect in the server was fixed, among them decal creation (through the vtable),
    appearance copy/paste and component `.p2m` removal, the linear coupler, camera positions and
    `edit_feature` modify read-back.
  * The motion of the rack-and-pinion, universal-joint and linear-coupler mates was driven and
    measured.
  * Four things SolidWorks 2023 itself does not do now return `UNSUPPORTED_CAPABILITY` with the
    reason, checked live, instead of failing or claiming success: a double hem, tab and slot, a
    hinge mate's angle limits (the mate is removed) and a vent. Camera field of view is read-only
    in the API.
  * PhotoView 360 rendering could not be run: it is not installed on the test machine. `render`
    returns `UNSUPPORTED_CAPABILITY` there, checked live.
* **Phase 5, the live benchmark:** all four approaches build the bracket with no failed calls.
  The individual-calls transcript now picks its indices from the listing before each call.
* **Through MCP:** a fresh Claude Code session ran a 33-call checklist through the MCP server
  with no unexpected failure, and built the demo bracket for the README.
* **Gate:** see [the gate output](#gate-output).

## Per-tool and per-capability results

Status key: **pass** (seen working live); **fixed** (failed live, fixed, then seen working, with
the commit); **unsupported** (`UNSUPPORTED_CAPABILITY`, checked live: SolidWorks or the machine
cannot do it); **not verified** (with the reason). Nothing is left in a failing state.

### Original tools (Phase 3)

| Tool | Status | Evidence | Commit |
|---|---|---|---|
| `connect_solidworks` | pass | Attached to the running 2023 session (`GetActiveObject`) | |
| `get_solidworks_info` | pass | Version, revision, constants and add-in listing. `addins[].loaded` is null until the session is connected (by design). | |
| `set_units` | pass | Default length unit set to mm, and later calls interpreted in mm | |
| `new_document` | pass | Part, assembly and drawing created from the 2023 default templates | |
| `open_document` | pass | Parts reopened from `C:\sw-mcp-test\` through `OpenDoc6` | |
| `save_document` | pass | Save and save-as under `C:\sw-mcp-test\`; files reopened | |
| `close_document` | pass | Closed single documents and all documents, without saving | |
| `activate_document` | pass | Switched between open parts and a drawing | |
| `list_documents` | pass | Counts, types, paths, active document. Component documents preloaded by an assembly stay listed while it is open. | |
| `rebuild_document` | pass | Normal and forced rebuild; feature errors reported | |
| `export_document` | pass | STEP, STL, PDF, DXF and DWG files written to `C:\sw-mcp-test\` | |
| `set_configuration` | pass | Activated `Default` | |
| `create_sketch` | pass | Standard planes, face index, face by coordinate | |
| `edit_sketch` / `exit_sketch` | pass | Reopened a sketch with 4 segments; closed sketches | |
| `add_sketch_entities` | pass | Lines, rectangles, circles, arcs and more; 58 calls, no failures | 13ec9e5 (the suite used the wrong key) |
| `add_sketch_constraint` | fixed | Picks off the Front plane missed; constrained-status labels were one level too high | 77e33ea |
| `add_sketch_dimension` | fixed | The sketch closed after the first dimension (`EditRebuild3`); picks off the Front plane | 77e33ea |
| `extrude_feature` | pass | Boss, cut and revolve, measured by topology and volume; draft direction checked (see below) | |
| `add_edge_feature` | fixed | An equal-distance chamfer made a feature that removed nothing; edge midpoints were off the edge | 5cfce4d, 027625d |
| `create_rib` | pass | Rib1 from an open profile, 3 mm, two-sided; topology changed as expected | |
| `create_shell` | pass | Shell1 with 1 face removed; topology changed as expected | |
| `create_hole` | fixed | A simple hole landed up to 0.35 mm off the requested point (`SelectByID2` snapping) | b59eace |
| `add_reference_geometry` | fixed | A point at a vertex returned `<unnamed>` with nothing created | 12203e7 |
| `create_pattern` | fixed | A linear pattern with a second direction returned null | 724a97f |
| `set_material` | pass | AISI 1020 and AISI 304 applied; the mass followed (0.3714 kg) | |
| `modify_dimension` | pass | `D1@Boss-Extrude1` set to 12 mm and read back; geometry changed | |
| `edit_feature` | fixed | suppress, unsuppress, delete, rename and rollback pass. Error codes read as unknown until 822996f. `modify` on a mate fixed in 151cfec. | 822996f, 151cfec |
| `sheet_metal_feature` (existing types) | fixed | base_flange, edge_flange, edge_flange_sketch/finish, flat_pattern and fold pass. Sketched bend by `fixed_point` and edge midpoints fixed. | 83bb60c, 027625d |
| `create_drawing_view` | fixed | Standard projections pass. A flat-pattern view reported success with no view. | 17a32d7 |
| `annotate_drawing` | pass | model_dimensions (2 placed), center_marks (1) and hole_callout; `analyze_drawing` counted the dimensions | |
| `analyze_drawing` | pass | Views and dimensions listed (5 views, 4 dimensions) | |
| `insert_component` | fixed | `transform` was ignored (identity transform); forward-slash paths failed; `position` documented as the bounding-box centre | c19b5a2, 9a6f56a, de17608 |
| `add_mate` (standard types) | fixed | coincident, distance, angle, concentric, tangent, lock, parallel and perpendicular checked by transforms. Symmetric and width could not be made at all. | 7380c1e |
| `analyze_assembly` | fixed | components, components_flat, faces, edges and mates pass. `mate_diagnostics` called every mate "ok" (error codes). | 822996f |
| `save_body_as_part` | pass | One body saved as a new part; volume and centroid preserved | |
| `analyze_model` | pass | summary, mass_properties, geometry, bodies, faces, edges, features, sketch and configurations; filters `near`, `limit` and `axis` | |
| `get_selection` | fixed | Sketch segments and points selected outside sketch editing were labelled `code_24` / `code_25` | 0d54547 |
| `compare_documents` | pass | PASS against an unsaved rebuild; FAIL (3.38 %) against a different part | |
| `execute_python` | pass | Used throughout; the namespace offers `sw`, `doc`, `compat`, `enums` and selection helpers | |
| `run_macro` | pass | `C:\sw-mcp-test\macro\write_marker.swb` (module `write_marker`, the file name, procedure `main`) wrote "ran in SolidWorks 31.5.0" to a marker file, error code 0; again through MCP. The missing-file error path also checked. | 169d6c7 (docstring) |

### New capabilities (Phase 4)

| Capability | Status | Evidence | Commit |
|---|---|---|---|
| `inspect_cad_plan` / `execute_cad_plan` | pass | bracket plan: 37 488.6 mm³ (≈ 37 490 expected), features named by plan id. The `sheet_metal_box` example (0 errors, 26 183 mm³) and `two_part_assembly` built. Resume after a failure checked. | ffe88c1 (resume), 58d5624 (example plan), 9a6f56a (paths) |
| `analyze_model(select=...)` | pass | Cylindrical faces by radius, `of` a feature, `top` | |
| Hem: open, closed, tear_drop, rolled | fixed | Inside: y_min 0, 32 824 mm³; outside: y_min −1.55 mm, 33 289 mm³. Inside and outside were swapped (type library 0/1, Help 1/2). | f566e10 |
| Hem: double | unsupported | SolidWorks 2023 creates nothing with either position, a 2 mm or 0.1 mm gap, or 180° with a 2 mm radius, and `ModifyDefinition` refuses to turn a closed hem into a double one; the 2023 PropertyManager offers only four hem types. Now `UNSUPPORTED_CAPABILITY` before anything is made. | fbc55fb |
| Miter flange | pass | Profile on the Right plane standing up from the sheet; flange up to z = 20 mm. Marks: sketch 0, edges 1. `edit_feature` inspect, and modify of the gap 0.1→0.5 mm, read back. | 4bc1636 (label) |
| Swept flange | pass | `SweptFlange` on 2 connected edges, +8.4 cm³. `edit_feature inspect` reports `definition_supported: false` (no typed adapter; the generic fields are listed). | |
| `swFmSweptFlange` / `swFmTabAndSlot` | pass | 117 and 88 from the 2023 type library. `swFmHem` and `swFmMiterFlange` do not exist there. | |
| Tab and slot | unsupported | `ITabAndSlotGroupData.SelectionTabEdge` reads back empty for every edge tried, through `IDispatch` and through the vtable, while the slot face and `TabFace` take; `CreateFeature` returns null. Now `UNSUPPORTED_CAPABILITY` before `CreateFeature`. | fbc55fb |
| Forming tool | pass | Copies of the shipped dimple and louver tools: `FormToolInstance`, error 0, bounding box z −6.5 / −7.5 mm; the tool document is not left open | |
| Vent | unsupported | `UNSUPPORTED_CAPABILITY`; part unchanged | |
| `edit_feature` inspect / modify | fixed | Hem position, miter-flange gap, gear ratio and edge-flange length (20 → 30 mm: +3000 mm³ on a 200 mm edge of 1.5 mm sheet) read back after modify. Modifying a mate failed in `AccessSelections` (mate data has none). Every written value is now read back; one that did not take is `MODIFY_FAILED` with `not_kept`. Type tokens on 2023: `Hem`, `EdgeFlange`, `SMMiteredFlange`. | 151cfec, 811440e |
| Gear mate | fixed | Created 2:1, read back 1:2: every write stored the pair reversed. Now corrected and verified: create 2:1, modify 5:1, reverse only, 3:4. | 151cfec |
| Slot mate | pass | Pin at y = 20, x = 44.85, inside the slot's 20–60 mm | |
| Screw mate | pass | Pin on the hole axis at (30, 20) | |
| Profile center mate | pass | Second block at t = (0, 0, 20), identity rotation | |
| Hinge mate | fixed / unsupported | Null with pre-selection; now the pin is at (30, 20, 20). Angle options: 2023 keeps the angle at 30° whatever is set and stores the limits shifted by it (angle 30°, min 10°, max 50° read back MinVal 20, MaxVal −20); pre-selection with marks 1/32768/65536, `ModifyDefinition` and setting the D1 dimension all fail to change it. The angle is now read back; on a mismatch the mate is deleted and the result is `UNSUPPORTED_CAPABILITY` with the requested and read-back values. A hinge without angle options passes. | 151cfec, 811440e |
| Cam mate | fixed | Threw with pre-selection. Now, on a slot's tangent chain, the follower centre is 10.000 mm from the arc centre (tangent). A lone cylinder as the cam is refused (`MATE_FAILED`). | 151cfec |
| Rack-and-pinion mate | fixed | `setattr(EntitiesToMate)` refused; now created with error 0. Motion: moving the rack 5 mm turned the pinion −57.30°, 10 mm −114.59° (1 rad per 5 mm, the pinion radius). | 151cfec, 314f477 |
| Universal joint mate | pass | Created with error 0. Motion (collinear shafts): each 30° turn of the first shaft turned the second by 30°. | 314f477 |
| Linear coupler mate | fixed | Created, but nothing coupled: setting `ReferenceComponent1/2` gave warning 51. Now only `MateEntity1/2` are set. Motion at 1:2: the first block moved 10 mm and 15 mm, the second 20 mm and 30 mm. | 314f477 |
| Path mate | unsupported | `UNSUPPORTED_CAPABILITY` | |
| Over-defined mate | fixed | A second coincident mate returned `ok: true`. Now `MATE_ERROR` (code 51), and `mate_diagnostics` shows it as `error`. | 151cfec, 822996f |
| Exploded view: every action | fixed | `add_step` failed (`CreateSelectData` trap), and direction index 0 (the X axis) overrode the entity. Now a pin moves 50 mm along a Z edge; `modify_step` to 80 mm survives save, close and reopen; show, collapse, delete_step and delete work. | 94b5911 |
| Appearance: colour (part, face, body, feature, component) | pass | Read back through the tool and through `MaterialPropertyValues` | |
| Appearance: `.p2m` apply (face, component) | pass | Listed by `GetRenderMaterials2` | |
| Appearance: remove (part colour, face colour, `.p2m` on a part) | fixed | `.p2m` removal did nothing (`pm` trap, and ints passed in a dispatch array). Face colour removal is read back. | e28c433, c893524 |
| Appearance: copy / paste | fixed | Both returned true and nothing changed: the entity was deselected before the call, and the late-bound lookup dropped arguments. Now the entity stays selected and both go through `call_method`; a red face pasted onto another face reads back [255, 0, 0] (and [204, 34, 34] through MCP). | c893524 |
| Appearance: remove `.p2m` from a component | fixed | Reported as removed, still listed afterwards. Now removed through `RemoveMaterialProperty2`, and the listing is empty afterwards. | c893524 |
| Scene: read, update, apply_file | fixed | Values were checked before `ISwScene.Modify` committed them. `FloorShadows=True` does not take, and the result says so. | 89bbdf9 |
| Lights: add, list, delete | pass | See the answers below. The light id is its 0-based index. | 4bc1636 (label) |
| Cameras: add, list | pass | Floating camera added and listed | |
| Cameras: position update | fixed | `GetPositionCartesian` and `GetViewVector` return stale values on 2023. The camera is now set Cartesian (`swCameraPositionType_e` from the type library) and checked by `GetPositionSpherical` through the vtable; [200, 150, 100] mm read back as 228.7 mm from the target, longitude 60.45°, latitude 31.65°. The spherical value survives a save and reopen. | 4bc1636 |
| Cameras: field of view | unsupported | Read-only in the API | |
| Display states: list, create, rename, apply, delete | pass | Listed before and after each action | |
| Decal: create | fixed | The `IRenderMaterial` members are unreachable late-bound (SolidWorks shares one `IDispatch` per object). `com/vtable.py` now calls them and `AddDecal` through the vtable with the layout from `sldworks.tlb`. A `label.png` decal on a face gets id 1. | 078d62f, fbc55fb |
| Decal: list | pass | Empty on a fresh part; one entry after create; empty after delete | |
| Decal: read, update, delete | fixed | `GetDecal(id, "")` returns null on 2023; decals are now found by `DecalID`. `hidden` updated to true reads back and survives a save and reopen; delete empties the list. | fbc55fb |
| Render (PhotoView 360) | unsupported here | PhotoView 360 is not installed on this machine: `GetRayTraceRenderer(1)` is null, also when invoked by dispatch id, so every render action returns `UNSUPPORTED_CAPABILITY` (checked again through MCP). Producing an image is **not verified**: it needs PhotoView 360, which SolidWorks retired after 2023 SP5. | |
| `add_addin` by title, GUID, DLL path | fixed | `LoadAddIn` raised `RPC_E_SERVERFAULT` for Presentation Manager although it loaded. Now `GetAddInObject` decides, and the result carries a warning. | 8fe6dad |
| `remove_addin` | pass | By GUID, DLL path and title (any case); `GetAddInObject` finds nothing afterwards | |
| `add_addin(load_at_startup=…)` / `remove_addin(unregister=True)` | pass | `REQUIRES_USER_ACTION` with manual steps; the listing (startup flags and loaded state) is identical before and after | |

## Answers to the "report…" questions

**Documented, not changed**
* **Draft direction:** `draft_outward` behaves as named. A 5° draft with `draft_outward=True`
  added 4360 mm³, and with `False` 3660 mm³, against 4000 mm³ with no draft. Unchanged.
* **Constrained-status labels:** wrong on 2023, every label one level too high. 2023 uses the
  Help's values: 1 unknown, 2 under, 3 fully, 4 over. Fixed in 77e33ea; the values are now bound
  to the type library.
* **Base flange without `Initialize`:** works on 2023 (the live suite, the sheet-metal tests and
  the `sheet_metal_box` plan). Unchanged.
* **Width mate selection mark:** the old path selected only two entities, both at mark 1, so no
  width mate could be made at all. The Help's example uses mark 1 for the width faces and mark 16
  for the tab. Width and symmetric now go through `CreateMateData` (7380c1e), and a 4-face centred
  width mate was verified.

**Sheet metal**
* `swFmSweptFlange` = 117 and `swFmTabAndSlot` = 88 resolve from the 2023 type library.

**Exploded views**
* **Does `modify_step` persist?** Yes. A step changed to 80 mm kept 80 mm after save, close and
  reopen.
* **Which selection marks does `add_step` use?** Components at mark 1 (through
  `ISelectData.Mark`), the direction entity at mark 2. The direction index is passed as
  `swExplodeDirectionIndex_Unknown` (−1), because 0 means the X axis and overrides the entity.
  `CreateExplodedView` adds a "Chain1" step of its own on 2023.

**Lights**
* **Is `AddLightSource`'s id an id or a name?** The id is the light's 0-based index.
  `GetLightSourceName(id)` returns the internal IdName, which is the first argument passed to
  `AddLightSource`. `LightSourceUserName(id)` returns the user name. The built-in directional
  lights report "UnNamed".

**Decals**
* **Does the decal → `IRenderMaterial` cast work under pywin32?** Not through `IDispatch`. Setting
  `TextureFilename` on the decal fails ("can not be set"), and a `QueryInterface` with
  `IRenderMaterial`'s IID returns a pointer whose `IDispatch` still exposes only `IDecal`.
  SolidWorks shares one `IDispatch` per object. The vtable works: `com/vtable.py` calls the
  members through it with ctypes (fbc55fb).
* **Does a decal `update` persist?** Yes. `hidden=True` survives a save and reopen.

**Render**
* **Does `RenderToFile` block the COM thread?** Not verified, because PhotoView 360 is not on the
  test machine. By design, the job runs on the single STA thread, so other tools queue behind it.
  Only `status`, and `cancel` for a queued job, answer without COM. Offline tests cover the job
  queue.

**Mates**
* **Do the mechanical mates move as specified?** Yes, measured by driving one component and
  reading the other's transform: rack and pinion, universal joint and linear coupler (314f477);
  gear, slot, screw, profile centre, hinge and cam earlier by their resulting positions.

**Cameras**
* **Which camera read-back can be trusted on 2023?** `GetPositionSpherical` (through the vtable).
  `GetPositionCartesian` and `GetViewVector` return stale values after `SetPositionCartesian`.

**Add-ins**
* `add_addin` works by title, GUID and DLL path, and `remove_addin` unloads.
* `load_at_startup` (True or False) and `unregister=True` return `REQUIRES_USER_ACTION` and change
  nothing.
* No registry writes, no regsvr32 or RegAsm. Every add-in was left as found: Composer and
  Marketplace loaded; Presentation Manager, XPS Driver, CADABRA and Exchange not loaded; startup
  flags unchanged.

## What remains

Nothing is left failing. What remains are limits of SolidWorks 2023 or of the test machine, each
checked live and reported by the tool with its reason:

1. **Double hem**, **tab and slot**, a **hinge mate's angle limits** and **vents**: SolidWorks 2023
   does not do them through its API (vents have no API in any version). The tools return
   `UNSUPPORTED_CAPABILITY` and leave the model unchanged.
2. **Camera field of view** is read-only in the API (`UNSUPPORTED_CAPABILITY`).
3. **`FloorShadows=True`** does not take through `ISwScene`; the result says so.
4. **No API deletes an empty exploded view**: `delete` removes its steps and reports
   `view_remains: true`.
5. **PhotoView 360 rendering** is not verified: PhotoView 360 is not installed here, and SolidWorks
   retired it after 2023 SP5. `render` returns `UNSUPPORTED_CAPABILITY` when it is missing.

**Residual risks**
* `compat.pm(obj, name, *args)` drops the arguments when pywin32's attribute lookup has already
  invoked the member. Found and fixed for `CreateTransform`, `CreateSelectData`,
  `DeleteDisplayStateSpecificRenderMaterial`, `CopyAppearance` / `PasteAppearance`,
  `SetPositionCartesian`, `GetWhatsWrongCount` (in the benchmark script) and `LoadAddIn`'s
  exception. Other members were not audited exhaustively.
* `create_sketch` on a face may rotate the view (a user preference), so coordinate picks made
  after it depend on the view. Index-based picks are unaffected.
* `analyze_model(summary)` once returned a null volume, and one `execute_cad_plan` call through
  MCP once hung while SolidWorks was at full CPU with seven calls queued (before SolidWorks was
  restarted). Neither could be reproduced: see [Through MCP](#through-mcp-phase-5).

## Benchmarks (Phase 5)

`SOLIDWORKS_MCP_LIVE=1 uv run python benchmarks/run_live.py --out benchmarks/results/live.json`

The first run found bugs in the benchmark's own transcripts: sketch entities sent with `type`
instead of `entity_type`, and a late-bound `GetWhatsWrongCount()` call (both fixed in 863bab6).
Its individual-calls transcript also used hard-coded face and edge indices that did not match the
live part, so its cut and chamfer failed. In ded674d each index-taking call picks its index from
the `analyze_model` listing just before it, by a fixed rule (the +Z face, the listed straight
edges, the nearest edge), which `run_live.py` applies to the live listing. Final run:

| Approach | Time | Calls | Failed calls |
|---|---|---|---|
| individual_calls | 14.80 s | 14 | 0 |
| execute_python | 8.58 s | 1 | 0 |
| dsl_plan | 37.11 s | 1 | 0 |
| dsl_plan_with_inspect | 37.06 s | 2 | 0 |

`uv run --group bench python benchmarks/token_bench.py --approx --recorded benchmarks/results/live.json`
(no API credentials, so characters ÷ 4, not a Claude tokenizer). Tool definitions are 16 477
tokens in every request:

| Approach | MCP calls | Model requests | Tool-call tokens | Tool-result tokens | Final context | Billed input |
|---|---|---|---|---|---|---|
| individual_calls | 14 | 15 | 574 | 3634 | 20 744 | 279 377 |
| execute_python | 1 | 2 | 566 | 155 | 17 257 | 33 793 |
| dsl_plan | 1 | 2 | 384 | 161 | 17 081 | 33 617 |
| dsl_plan_with_inspect | 2 | 3 | 767 | 637 | 17 940 | 51 872 |

`benchmarks/results/` is git-ignored. Copies of `live.json` and `tokens_live_approx.json` are in
`C:\sw-mcp-test\`.

## Through MCP (Phase 5)

The server registered with Claude Code (`uv run --directory <repo> solidworks-mcp`) was driven by
Claude itself, so the stdio transport, the JSON envelope and the single STA thread were exercised
end to end.

* **This session's server:** `execute_cad_plan` on the bracket built 37 488.6 mm³ twice, once
  alone and once in parallel with `analyze_model` and `get_solidworks_info`. An earlier hang of
  `execute_cad_plan` (SolidWorks at full CPU, seven calls queued, before SolidWorks was restarted)
  did not recur; its cause is unknown.
* **Demo session** (a fresh `claude` process and server, recorded for the README GIF): from a
  one-line request it wrote a CAD plan, inspected it, built the bracket (37 524 mm³, matching the
  hand calculation for that plan) and applied a colour.
* **Checklist session** (a fresh headless `claude -p` with only the SolidWorks tools allowed),
  33 calls:

| Step | Calls | Result |
|---|---|---|
| connect / info | `connect_solidworks`, `get_solidworks_info` | attached to 2023 (31.5.0), constants verified |
| CAD plan | `inspect_cad_plan`, `execute_cad_plan(verify=true)` | 8 features, status done, 37 488.6 mm³, 12 faces |
| appearance | apply, copy, paste, remove on faces | paste read back [204, 34, 34]; removed true |
| camera | `scene` camera add, update [200, 150, 100] mm; light list | position read back (228.7 mm, 60.45°, 31.65°); 4 lights |
| decal | create, list, read, update `hidden`, read, delete, list | id 1; hidden read back true; list empty after delete |
| render | `render get_settings` | `UNSUPPORTED_CAPABILITY` (no PhotoView 360), as expected |
| macro | `run_macro write_marker.swb` | ran, error code 0 |
| exploded view | assembly of a block and a pin; create, add_step 50 mm along a block edge, list, inspect, delete | step made (SolidWorks adds its own "Chain1" step); delete removes both steps, `view_remains: true` |
| add-ins | `add_addin` / `remove_addin` "Presentation Manager" | loaded (with the known `RPC_E_SERVERFAULT` warning), then unloaded; registry unchanged |

The only `ok: false` was the checklist's own ordering: it asked for render settings after closing
the part (`NO_ACTIVE_DOCUMENT`); the retry with the assembly open gave the expected
`UNSUPPORTED_CAPABILITY`. Every document it made was closed without saving.

## Gate output

Run on the final tree, on Windows 11:

```text
uv lock --check                                  Resolved 60 packages
uv run ruff check .                              All checks passed!
uv run ruff format --check .                     85 files already formatted
uv run python scripts/gen_tool_docs.py --check   exit 0
uv run pytest                    (Python 3.14)   513 passed, 8 skipped
uv run --python 3.10 pytest                      513 passed, 8 skipped
uv run --python 3.12 pytest                      513 passed, 8 skipped
```

The 8 skipped tests are the live suite. Run on the final tree with `SOLIDWORKS_MCP_LIVE=1 uv run pytest tests/integration`: 8 passed in 80 s.
CI also runs on Ubuntu, which has no Linux machine here. As a stand-in, the suite was run on 3.10
and 3.12 with `pythoncom`, `win32com` and `winreg` made unimportable: 511 passed, 10 skipped (the
two extra skips need pywin32).

The gate found one CI failure: on 3.10 and 3.12, `docs/tools.md` (generated on 3.14) read as stale,
because Python 3.13+ strips docstring indentation at compile time. Fixed in 6037c64.

## Commits

`git log --oneline feature/cad-dsl-expansion..live-fixes-2023`, newest first (this report is
the commit after the first line):

* ea760e2 README: badges, demo GIFs, sheet-metal table and 2023 results
* 6037c64 Render tool descriptions the same on every Python version
* 1532d7e Apply colours with full ambient and diffuse
* ded674d Pick the individual-call benchmark's indices from the listing before each call
* 169d6c7 Document run_macro's .swb module name and the 2023 limits in tool docstrings
* 4bc1636 Set camera positions as Cartesian and verify them by the spherical read-back
* 314f477 Fix linear coupler motion; verify rack, coupler and universal-joint motion live
* 811440e Verify hinge angles and modified values by reading them back
* c893524 Make appearance copy, paste and removal take effect on 2023
* fbc55fb Create decals through IRenderMaterial's vtable; report tab and slot and double hems as unsupported on 2023
* 863bab6 Fix the live benchmark's transcripts: entity_type key, late-bound call
* acf8b1c Label live-verified capabilities on 2023 in docs and results
* 8fe6dad Fix add-in loading on 2023: LoadAddIn can raise for an add-in that loads
* 078d62f Report decal creation as unsupported under pywin32 on 2023
* 89bbdf9 Fix scene updates on 2023: read values back after ISwScene.Modify
* e28c433 Fix removing .p2m appearances on 2023
* 94b5911 Fix exploded view steps on 2023: component selection and direction index
* 151cfec Fix mechanical mates and mate editing on 2023
* f566e10 Fix hem position values on 2023: bind swHemPositionTypes_e to the type library
* 9a6f56a Fix insert_component with forward-slash paths on 2023
* 58d5624 Fix the sheet_metal_box example plan for the Top-plane orientation
* ffe88c1 Fix CAD plan resume: accept edits to steps that have not completed
* 822996f Fix feature error codes on 2023: pass GetErrorCode2's flag as a by-ref bool
* 0d54547 Fix get_selection labels for sketch entities on 2023
* de17608 Document insert_component position as the bounding-box centre
* c19b5a2 Fix insert_component transform on 2023: invoke CreateTransform with its array
* 7380c1e Fix symmetric and width mates on 2023: create them through CreateMateData
* b59eace Fix simple hole position on 2023: set the placement point exactly
* 17a32d7 Fix flat-pattern drawing view on 2023: load the part first, never report a null view
* 83bb60c Fix sketched bend by fixed_point on 2023: fall through to the exit-then-select order
* 027625d Fix edge midpoints on 2023: evaluate the edge, not its underlying curve
* 724a97f Fix two-direction linear pattern on 2023: select Direction 2 at mark 2
* 12203e7 Fix reference point at a vertex on 2023: select two edges for the intersection type
* 5cfce4d Fix equal-distance chamfer on 2023: swChamferEqualDistance makes a no-op feature
* 77e33ea Fix sketch constraints/dimensions off the Front plane and the constrained-status labels on 2023
* 13ec9e5 Fix live suite: sketch entities use entity_type, edges flag straight lines with 'line'
