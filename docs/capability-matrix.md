# Capability matrix

What each capability uses, how it is tested, and how far it is verified. API routes are from the
SOLIDWORKS 2025 API Help (`help.solidworks.com/2025/English/api/...`), and were checked against
2027.

Status key:
* **live-verified**: run against SolidWorks 2023.
* **mock-tested**: offline tests against fake COM objects pass; never run live.
* **fails on 2023**: run live and does not work; the reason is recorded.
* **unsupported**: no API exists, so the tool returns `UNSUPPORTED_CAPABILITY`.

## New capabilities

| Capability | Tool (existing or new) | Change | API route | Tests | Status |
|---|---|---|---|---|---|
| CAD plans | `inspect_cad_plan`, `execute_cad_plan` (new) | new `dsl/` and `execution/` packages | the existing ops functions | `test_dsl.py`, `test_dsl_ops.py`, `test_execution.py` | live-verified on 2023 (bracket, sheet-metal box and two-part assembly plans; resume after a failure) |
| Semantic selection | `analyze_model(select=...)` | new optional argument | `IFeature.GetFaces/GetEdges` + `com/selection.py` | `test_dsl.py`, `test_dsl_ops.py` | live-verified on 2023 (cylindrical by radius, `of` a feature, `top`) |
| Hem | `sheet_metal_feature` | `feature_type="hem"`, `edge_indices`, `options` | `InsertSheetMetalHem2` (16 args) | `test_sheetmetal_ext.py`, `test_live_fixes_2023.py` | live-verified on 2023 for open, closed, tear_drop and rolled, inside and outside; double: `UNSUPPORTED_CAPABILITY` on 2023 (checked live: SolidWorks creates nothing in every variant, and its PropertyManager offers only four hem types) |
| Miter flange | `sheet_metal_feature` | `miter_flange` | `InsertSheetMetalMiterFlange` (14 args) | `test_sheetmetal_ext.py` | live-verified on 2023 (marks: profile sketch 0, edges 1; the profile must stand up from the sheet) |
| Swept flange | `sheet_metal_feature` | `swept_flange` | `CreateDefinition(swFmSweptFlange)` → `ISweptFlangeFeatureData` (2021+) | `test_sheetmetal_ext.py` | live-verified on 2023 (create; `edit_feature inspect` has no adapter for it) |
| Tab and slot | `sheet_metal_feature` | `tab_and_slot` | `CreateDefinition(swFmTabAndSlot)` → `SelectionAddNewGroup` (2019+) | `test_sheetmetal_ext.py` | `UNSUPPORTED_CAPABILITY` on 2023 (checked live: `SelectionTabEdge` reads back empty through IDispatch and the vtable, and `CreateFeature` returns null) |
| Forming tool | `sheet_metal_feature` | `forming_tool` | `InsertFormToolFeature` (9 args) | `test_sheetmetal_ext.py` | live-verified on 2023 (shipped dimple and louver tools) |
| Vent | `sheet_metal_feature` | `vent` | none in 2018–2027 | `test_sheetmetal_ext.py` | unsupported (checked live on 2023: part unchanged) |
| Read/modify a feature definition | `edit_feature` | actions `inspect`, `modify` + `parameters` | `GetDefinition` → `AccessSelections` (features only; mate data has none) → set → `ModifyDefinition` | `test_mates.py`, `test_sheetmetal_ext.py`, `test_live_fixes_2023.py` | live-verified on 2023 (hem position, miter flange gap, gear ratio) |
| Mechanical mates | `add_mate` | gear, cam, slot, hinge, rack_pinion, screw, universal_joint, profile_center, linear_coupler; `entities`, `options` | `CreateMateData` → typed data → `CreateMate` (2019+; 2018 for profile center and linear coupler); gear falls back to `AddMate5` | `test_mates.py`, `test_live_fixes_2023.py` | live-verified on 2023 by the resulting positions for gear, slot, screw, profile_center, hinge and cam, and by driven motion for universal_joint, rack_pinion and linear_coupler; a hinge with an angle limit returns `UNSUPPORTED_CAPABILITY` (2023 keeps a 30° angle whatever is set; the mate is removed) |
| Path mate | `add_mate` | `path` | `CreateMateData` has no path mate | `test_mates.py` | unsupported (checked live on 2023) |
| Mate diagnostics | `analyze_assembly` | `mate_diagnostics` | `IFeature.GetErrorCode2`, `IMate2` | `test_mates.py`, `test_live_fixes_2023.py` | live-verified on 2023 (an over-defining coincident mate is `MATE_ERROR` and shows as `error`) |
| Exploded views | `exploded_view` (new) | create, list, inspect, add/modify/delete step, delete, show, collapse | `CreateExplodedView`, `ShowExploded2`, `GetExplodedViewNames2`, `IConfiguration.AddExplodeStep2`, `DeleteExplodeStep`, `IExplodeStep` | `test_exploded.py` | live-verified on 2023; no API to delete the empty view |
| Appearance | `appearance` (new) | apply, read, remove, copy, paste | `MaterialPropertyValues`, `CreateRenderMaterial`, `AddDisplayStateSpecificRenderMaterial`, `GetRenderMaterials2`, `CopyAppearance` / `PasteAppearance` | `test_rendering.py`, `test_live_fixes_2023.py` | live-verified on 2023 (apply, read, remove on faces, parts and components, including a component `.p2m`; copy/paste read back on the target) |
| Scene, lights, cameras, display states | `scene` (new) | element + action | `ISwScene` + `Modify`, `InsertScene`, `AddLightSource`, `InsertCamera`, `IConfiguration` display states | `test_rendering.py`, `test_live_fixes_2023.py` | live-verified on 2023 (scene read/update/apply_file, lights, camera add/list/update with the position read back, display states); `FloorShadows` does not take; camera FOV is read-only |
| Decals | `decal` (new) | create, list, read, update, delete | `CreateDecal`, `AddDecal`, `GetDecals`, `GetDecal`, `DeleteDecal` | `test_rendering.py` | live-verified on 2023 (create, list, read, update, delete; `IRenderMaterial` members are called through the vtable) |
| Render | `render` (new) | settings, preview, final (job), status, cancel | `GetRayTraceRenderer(1)`, `IRayTraceRendererOptions`, `RenderToFile`, `InvokeFinalRender`, `AbortFinalRender` | `test_rendering.py` | `UNSUPPORTED_CAPABILITY` live-verified on 2023 without PhotoView 360 (`GetRayTraceRenderer(1)` is null); rendering itself not run (PhotoView 360 is not installed on the test machine); PhotoView 360 ends at 2023 SP5 |
| Add-ins | `add_addin`, `remove_addin` (new), `get_solidworks_info` | load, unload, read-only listing | `LoadAddIn`, `UnloadAddIn`, `GetAddInObject`; registry read only | `test_addins.py`, `test_live_fixes_2023.py` | live-verified on 2023 (load by title, GUID and DLL path; unload; `REQUIRES_USER_ACTION` refusals change nothing) |

## Arsenal extension (CAD-plan ops)

All are DSL ops (`execute_cad_plan`); catalogs are read-only tools usable in `run_batch`. Every
row ran live on SolidWorks 2023 SP5 through `tests/integration/test_arsenal_live.py`, most through
a whole plan.

| Capability | Ops / tools | API route | Status on 2023 SP5 |
|---|---|---|---|
| Reference planes | `plane` with `type` (offset, angle, parallel, perpendicular, midplane, three_point, normal_to_curve, tangent, live_section) | `InsertRefPlane` constraint bits, marks 0/1/2 (`ensure_last_mark` works around a `Select4` mark bug); `InsertLiveSectionPlane` | live-verified, every type |
| Axes, points, coordinate systems | `axis`, `point`, `coordinate_system` | `InsertAxis2`, `InsertReferencePoint`, `InsertCoordinateSystem`, `CreateCoordinateSystemUsingNumericalValues` | live-verified |
| 3D sketches | `sketch3d` (line, centerline, point, 3-point arc, spline, polyline, fillet) | `Insert3DSketch`, `CreateLine`/`Create3PointArc`/`CreateSpline3`/`CreateFillet` with z | live-verified |
| Hole Wizard | `hole_wizard` (all 9 types, several positions), `browse_hole_wizard` | `CreateDefinition(swFmHoleWzd)` → `InitializeHole` → `CreateFeature`; slots via `HoleWizard5`; positions set in the hole sketch | live-verified (fit applies to clearance holes only; `thread_class` does not stick) |
| Advanced Hole | `advanced_hole` | `CreateAdvancedHoleElementData` → `AdvancedHole2` | fails on 2023: elements accepted, no feature created; `ADVANCED_HOLE_FAILED` |
| Drawing sheets | `sheet` (A3 ISO first-angle default, A4–A0, ANSI A–E, custom), `list_drawing_resources` | `SetupSheet6` → `5` → `4`, `NewSheet4`, `SheetFormatVisible` | live-verified |
| Drawing tables | `table` (general, hole, BOM, revision, weldment cut list, weld, bend, punch, general tolerance) | `InsertTableAnnotation2`, `InsertBomTable4`, `InsertHoleTable2`, `InsertRevisionTable2`, `InsertWeldmentTable`, `InsertWeldTable`, `InsertBendTable`, `InsertPunchTable` | live-verified for general, BOM, revision, hole, bend; weld, punch and cut list checked on their failure paths only; general tolerance is an ISO 2768 general table (the native table needs Excel) |
| Weldments | `structural_member`, `weldment_trim`, `end_cap`, `weld_bead`, `browse_weldment_profiles` | `InsertWeldmentFeature`, `CreateStructuralMemberGroup` → `InsertStructuralWeldment5`, `InsertWeldmentTrimFeature2`, `InsertEndCapFeature3`, `InsertCosmeticWeldBead` | live-verified; every trim needs a boundary; bead `sides: both` and `intermittent` are not applied (warning) |
| Gusset | `gusset` | `InsertGussetFeature3` → `2` → `1` | fails on 2023: no feature; `WELDMENT_FAILED` |
| Toolbox fasteners | `fastener`, `browse_toolbox`, `addin` | `swbrowser.sldedb` (read-only) → master part → sized configuration in a copy next to the assembly → `AddComponent5` | live-verified (ISO M8 bolt, nut, washer through a plan); the shared library is never written; the Toolbox add-in exposes no sizing API |
| Curves | `curve` (xyz_points, reference_points, helix, spiral, split_line, projected, composite) | `InsertCurveFile*`, `InsertHelix`, `InsertSplitLineProject`/`Sil`, `InsertProjectedSketch2`, `InsertCompositeCurve`; sweeps accept a curve path | live-verified except the intersection split line (no feature on 2023); reference_points is an XYZ curve through the points' coordinates (no API for the linked feature) |
| Surfaces | `surface` (15 types), `surface_edit` (8 edits), `thicken` | `FeatureExtruRefSurface3`, `FeatureRevolve2`, `InsertSweepSurface3`, `InsertLoftRefSurface2`, `InsertNetBlend2`, `InsertFillSurface2`, `InsertPlanarRefSurface`, `InsertOffsetSurface`, `InsertRadiateSurface`, `InsertMidSurface`, `InsertFlattenSurface2`, `InsertExtendSurface`, `InsertSewRefSurface`, `InsertDeleteFace2`, `InsertFeatureReplaceFace`, `InsertDeleteHoleForSurface`, `InsertCutSurface`, `FeatureBossThicken`/`FeatureCutThicken` | live-verified except ruled, trim and untrim (no feature on 2023, `SURFACE_FAILED`); freeform and parting are untested; from_mesh is unsupported |

Every new op checks the created feature with `IFeature.GetErrorCode2` and deletes a feature in
error instead of reporting success.

## Existing functionality reused, not duplicated

| Need | Reused |
|---|---|
| Delete, suppress or rename any new feature or mate | `edit_feature`, which now also searches sub-features such as mates in the MateGroup |
| Rebuild and error count | `documents.rebuild_document`, `compat.error_count` |
| Body summary after an operation | `selection.body_summary` |
| Face and edge enumeration, stable indices | `com/selection.py`, which also feeds the DSL selectors |
| Rolling back before a Flat-Pattern | `features._FlatPatternRollback` |
| The ten standard mates | the existing `AddMate5` path in `assemblies.add_mate`, unchanged |
| Every DSL op | the existing ops functions (`sketches`, `features`, `sheetmetal`, `assemblies`, `rendering`) |
| Tool envelope, STA thread, version-tolerant calls | `util/result.py`, `ComThread`, `compat.invoke_first` |

## Gaps

* Slot constraint mode, rack-pinion diameter type and screw revolution type are not exposed,
  because their enum values are unconfirmed.
* Hem type tokens and the feature-type tokens used by the definition adapters are not confirmed
  against a type library.
