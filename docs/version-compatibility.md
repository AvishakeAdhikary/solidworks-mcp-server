# Version compatibility: SolidWorks 2018–2027

| Level | Years | Meaning |
|---|---|---|
| `verified` | 2023 | Every existing tool was exercised against a live install. |
| `compatible` | 2018–2022, 2024–2027 | Same code path. Constants are re-read from that install's `swconst.tlb` at connect time. Not tested live. |

* Revision 35 maps to 2027 (`enums.REVISION_TO_YEAR`).
* Installation discovery enumerates the `SOLIDWORKS*` registry keys newest first, so it does not
  depend on the year.
* `VERIFIED_VERSIONS` stays `{2023}` until another year is tested with the live suite.

## How the range was audited

The API usage of every existing tool was checked against the SOLIDWORKS 2025 and 2027 API Help:
argument counts and order, members flagged Obsolete or "Not supported", the What's New notes for
2024–2027, and the fallback values in `enums.py`.

* The 2027 notes list additions only: `IsFrozen` / `SaveAndFreeze`, `UpgradeLegacySheetMetal`,
  `GetComponentByName2` and `IView.ShowExploded2`.
* Nothing used here was removed between 2019 and 2027. Some members became obsolete but still
  work.

## Fixes made (Phase 1b)

The rule was to keep the 2023-verified call as the primary or as a fallback, so behaviour on 2023
does not change. Each fix is pinned by an offline test in `tests/test_compat_fixes.py`, using a
strict fake that raises on the wrong argument count, as late-bound COM does.

| Area | Problem | Fix |
|---|---|---|
| Save As | `SaveAs3` was passed 6 arguments (it takes 7) and `SaveAs2` 7 (it takes 8), so Save As only worked through the obsolete `SaveAs4`. | Correct `SaveAs3` vector; `SaveAs`, then `SaveAs4` fallbacks. |
| Thin extrusion | `FeatureExtrusionThin2` was passed 29 arguments in the wrong order, so it always failed. | 30 arguments, with the thickness group right after `Merge`. |
| Fillet | The `FeatureFillet2` fallback vector had an extra R2 slot. | 11-parameter vector. |
| Patterns | `FeatureLinearPattern4` (needs 20 arguments, got 13) and `FeatureCircularPattern5` (needs 14, got 8) always failed. | Dropped. The correct `…Pattern3`/`…Pattern4` forms run. |
| Sketch chamfer | Wrong `swSketchChamferType_e` value for equal distance. | `CreateChamfer(2, d, 0)`. |
| Splines | Only the older spline call was used. | `CreateSpline3` (2018+) first. |
| Dimension values | Only the `SystemValue` property setter was used. | `SetSystemValue3(value, 1, nothing)` first, then the property. |
| Drawing dimensions | Only the obsolete walk was used. | `IView.GetFirstDisplayDimension6/5` and `IDisplayDimension.GetNext5` on views. Features keep the 2023 walk. |
| Topology | `IVertex.Point` does not exist; curve evaluation used an obsolete member. | `IVertex.GetPoint`; `ICurve.Evaluate2(p, 0)` with fallback. |
| `get_selection` | Wrong `swSelectType_e` literals. | Sketch segment 10, reference curve 23, solid body 76, body feature 22. |
| Insert component | The configuration argument was ignored. | `AddComponent5` passes `UseConfigForPartReferences=True` when a configuration is given. |
| Drawing display | A broken 5-argument `SetDisplayMode2`. | `SetDisplayMode4` (2021+) first, then the live-verified `SetDisplayMode3`. |
| Model annotations | A broken `InsertModelAnnotations2` vector. | `InsertModelAnnotations4` (2024+, 8 arguments) first, then the 2023 form. |
| Section views | `CreateSectionViewAt3/At2` fallbacks had wrong signatures. | Removed. `CreateSectionViewAt5` exists in every supported release. |
| Hole callouts | `AddHoleCallout2` needs the hole edge selected, but the code cleared the selection. | Select first, keeping the live-verified `AddHoleCallout()` route. |
| Annotations | `SetPosition` is obsolete. | `SetPosition2` (2020+) first. |
| Save body as part | `IBody2.Copy` only. | `Copy2(False)` (2019+), then `Copy`. |
| Sheet metal | `InsertSheetMetalBaseFlange` (16 arguments) and `InsertSheetMetalEdgeFlange` (13) were called with the wrong counts. | Dropped. The `…2` forms and `CreateDefinition` run. |
| Enum fallbacks | Values differed from the API Help. These matter only when the type library cannot be read. | `INSERT_DIMS_NOT_MARKED_FOR_DRAWING` 524288; `END_THROUGH_ALL_BOTH` 9; `END_UP_TO_SELECTION` 10; `END_UP_TO_NEXT` 11; `OPEN_VIEWONLY` 4, `OPEN_RAPIDDRAFT` 8, `OPEN_LOADMODEL` 16; `SAVE_UPDATE_INACTIVE_VIEWS` 16; reference-plane and edge-flange option flags; mates `SYMMETRIC` 8, `CAMFOLLOWER` 9, `GEAR` 10, `WIDTH` 11, `LOCK` 16; plus the remaining `swMateType_e` members added to `_ENUM_BINDINGS`. |

## Documented, not changed

These need a live check before changing anything. The code is left as verified on 2023.

* **`Ddir1` (draft direction)** in `FeatureExtrusion3`/`FeatureCut4` receives `draft_outward`.
  The audit flagged that the Help's wording may describe the opposite sense. It is not inverted
  without a live check, because inverting it would silently flip every drafted extrude.
* **`GetConstrainedStatus`:** *resolved by the 2023 live run, see below.*
* **`IBaseFlangeFeatureData.Initialize`:** the Help is unclear whether it must be called before
  `CreateFeature`. It is not called, and the base flange tool works on 2023.
* **`BEND_3D_POS_BY_NAME`** (sketched-bend position names) keeps its 2023-verified values.
* **`GetWhatsWrongCount`** counts errors **and** warnings, so a rebuild "error count" built on it
  can include warnings.
* **Why `CreateMassProperty2` is not used:** on a part it measures the *pre-selected* bodies, so
  a stray selection would silently change the mass. `GetMassProperties2` is still present in
  2027.
* **`AddMate5` width marks:** *resolved by the 2023 live run.* The old path selected only two
  entities, both at mark 1, so no width mate could be made (the Help's width example selects
  the width faces at mark 1 and the tab faces at mark 16). Width and symmetric now use
  `CreateMateData`, see below.
* **Obsolete members still used as primaries:**
  * `AddMate5` is obsolete from 2019, and the mate engine adds the `CreateMate` route alongside
    it.
  * `InsertSheetMetalEdgeFlange2` (2021+), `FeatureFillet3` (2020+) and
    `InsertProtrusionSwept4` (2018+) are also obsolete.
  * All of these work through 2027.

## Fixes from the live run on 2023 SP5

Found by exercising every tool against SOLIDWORKS 2023 SP5. Pinned offline in
`tests/test_live_fixes_2023.py`. Details in [live-test-report.md](live-test-report.md).

| Area | Observed on 2023 | Fix |
|---|---|---|
| Sketch constrained status | A free circle reports 2, the same circle with a Fix relation 3: `swConstrainedStatus_e` is 1 unknown, 2 under, 3 fully, 4 over, as the Help says. The server mapped 1 under, 2 fully, 3 over, so every label was one level too high. | Values bound to the type library (`CONSTRAINED_*` in `enums`, `_ENUM_BINDINGS`), one shared label map. |
| Sketch picks off the Front plane | `add_sketch_constraint` and `add_sketch_dimension` passed sketch (x, y) to `SelectByID2` as model (x, y, 0). On the Top plane every pick missed or hit the wrong line. | The point is mapped through the sketch's `ModelToSketchTransform` frame. Identity on the Front plane; drawings unchanged. |
| Sketch closed after a dimension | `EditRebuild3` exits sketch mode, so a second dimension, or a revolve after one, failed with `SKETCH_NOT_ACTIVE`. | The sketch is reselected by name and `EditSketch` reopens it; the result reports `sketch_open`. |
| Equal-distance chamfer | `InsertFeatureChamfer` with `swChamferEqualDistance` (16) creates a Chamfer feature that removes nothing (its definition reads type 0). | Distance-distance with both setbacks equal: the same geometry. |
| Reference point at a vertex | `InsertReferencePoint` with only the vertex selected returns an empty array for every type, and the tool reported success with `<unnamed>`. | Two edges meeting at the vertex are selected for `swRefPointIntersection`; an empty result is an error. |
| Linear pattern, second direction | With `count2 > 1` both `FeatureLinearPattern3` and `2` returned null: no Direction 2 reference at mark 2. | The next in-plane axis's plane is selected at mark 2 (X→Y, Y/Z→X). A negative spacing sets the flip for that direction. |
| Edge midpoints | For an edge whose `GetCurveParams2` range is negative (t in [-0.1, 0]), `ICurve.Evaluate2` at the mid parameter lands off the edge: x = 150 mm on a 100 mm base flange. Every index-based pick that uses `mid` was affected. | `IEdge.Evaluate2` first, `ICurve.Evaluate2` as the fallback. |
| Sketched bend by `fixed_point` | A FACE pick by coordinate on the face the bend sketch lies on selects nothing while the sketch is open, and the tool raised `FACE_NOT_FOUND` before trying its second selection order. | A miss on the in-sketch order falls through to the exit-then-select order. |
| Flat-pattern drawing view | `CreateFlatPatternViewFromModelView3` returns null unless the part is open. The `…2` fallback then returned `True` (not a view) without adding one, and the tool reported success with `view: null`. | The part is opened silently first (and left open) when it is not loaded; a non-view result is resolved to the view actually added, or is an error. |
| Insert component from a forward-slash path | `C:/parts/a.sldprt`, as CAD plans write paths, made `AddComponent5` and `AddComponent4` return null. The legacy `AddComponent` then returned a non-component, so the `two_part_assembly` plan failed on its first step with nothing inserted. | The path is normalised (`os.path.normpath`) before use, and only an object counts as an inserted component. |
| Resuming a CAD plan after fixing it | The example `sheet_metal_box` plan stopped on an ambiguous hem edge selector (a 1.5 mm flange has an inner and an outer top edge). Resuming with the selector fixed was refused: `plan_id` hashes every node, the failed one included, although `docs/dsl.md` promises a refusal only when a completed step changed. | A resume adopts edits to steps that have not completed, and steps added after the completed ones. It still refuses a changed or removed completed (or timed-out) step, and an edited or new step that would come before a completed one. Not specific to 2023. |
| Feature and mate error codes | `IFeature.GetErrorCode2(ByRef IsWarning As Boolean)` raised "Type mismatch" for the `VT_BYREF \| VT_VARIANT` flag and "Parameter not optional" without it, so every feature and mate read as unknown. Mates in error were never reported as `MATE_ERROR`, and `mate_diagnostics` called every mate "ok". | The flag is passed as `VT_BYREF \| VT_BOOL` (`compat.byref_bool`), with the previous forms kept as fallbacks. A sheet-metal edge flange in error now reads `(51, False)`: swSketchErrorExtRefFail, an error, not a warning. |
| Hem position | `position="inside"` built an outside hem and `"outside"` failed with "created no feature". The table used the API Help's Inside=1 / Outside=2; the 2023 type library has 0 / 1 (raw 0 inside, 1 outside, 2 nothing, measured on the part's bounding box). | Hem types and positions are bound to the type library and the name tables are rebuilt in place, so `edit_feature` decodes `BendPosition` with the synced values. |
| Hinge, cam and rack-and-pinion mates | `setattr(EntitiesToMate)` was refused for rack and pinion ("Property can not be set"), and the mark-1 pre-selection used for hinge and cam made `CreateMate` return null (hinge) or throw (cam). `EntitiesToMate` is an indexed property for these three. | `compat.set_indexed_property` puts each slot by dispatch id with its `sw*MateEntityType_e` index, bound to the type library. Hinge angle options need the angle pair (6 entities); without it SolidWorks dropped them. Even with it, 2023 keeps the angle at 30° and stores the limits shifted by it (MinVal = max − angle); `ModifyDefinition`, pre-selection and setting the D1 dimension all fail to change that. A hinge with angle options is read back, and on a mismatch the mate is removed and the result is `UNSUPPORTED_CAPABILITY`. |
| Gear mate ratio | A gear mate created with 2:1 read back 1:2 (D1 = 1, D2 = 2). Every `ModifyDefinition` reversed the pair again, even one that only set `reverse`. The data object itself round-trips. | After `CreateMate` and after `edit_feature` modify the ratio is read back; a reversed pair is written once more and verified. Linear coupler ratios read back as written. |
| Modifying a mate | `edit_feature(action="modify")` on any mate failed: mate feature data (`IGearMateFeatureData`...) has no `AccessSelections`. | Mates skip `AccessSelections`/`ReleaseSelectionAccess`. |
| Over-defined standard mate | A second, contradictory coincident mate (`AddMate5`) came back with no error status and `ok: true`; its feature error was 51 (not in `swFeatureError_e`). | The `AddMate5` route reads the mate feature's error after the rebuild, as the `CreateMateData` route does, and returns `MATE_ERROR`. |
| Exploded view steps | Every `add_step` failed with `SELECTION_FAILED`: `CreateSelectData` takes no arguments, so pywin32's attribute lookup had already invoked it; calling the result raised, the select data fell back to None, and `Select4` refused it. Once selected, components moved along X whatever the direction entity: `ExplDirIndex` 0 is `swExplodeDirectionIndex_XAxis`, and the API uses the index and the entity together. | `CreateSelectData` is read through `compat.pm` and `Select4` goes through `invoke_first`. The direction index is `swExplodeDirectionIndex_Unknown` (-1), bound to the type library, so the mark-2 entity alone sets the direction. |
| Removing .p2m appearances | `appearance(action="remove", p2m=...)` returned `removed_render_materials: []` and the material stayed. `DeleteDisplayStateSpecificRenderMaterial` takes two VARIANTs, so pywin32's attribute lookup invoked it with none and `pm` returned that `False`; the ids also went as a `VT_DISPATCH` array, which pywin32 could not even convert. | The call goes through `compat.call_method` with `VT_ARRAY \| VT_I4` id arrays (`compat.int_array`). Verified on a part: remove-all and remove-by-name empty the list. |
| Scene settings | `scene(update)` with `floor_offset`, `floor_rotation` or `environment_rotation` returned `SCENE_FAILED` "did not take", although the values had taken: `ISwScene` properties read back their old value until `Modify` is called, and the check ran before `Modify`. | All values are set, `Modify` is called, then each is read back. `FloorShadows=True` still reads back False after `Modify` (it can be turned off but not on through the API); the error says so. |
| Decal creation | `decal(create)` failed with `DECAL_FAILED` "Property TextureFilename can not be set". The image, mapping and faces live on `IRenderMaterial`, which the Help reaches with a cast; a `QueryInterface` for its IID returns a pointer whose `IDispatch` still knows only `IDecal`. | SolidWorks shares one `IDispatch` per object. `com/vtable.py` calls the `IRenderMaterial` members and `AddDecal` through their vtables with ctypes, using the layout in `sldworks.tlb`. Decals are found by `DecalID`, since `GetDecal(id, "")` returns null. Create, list, read, update and delete verified. |
| Appearance copy and paste | `CopyAppearance` / `PasteAppearance` returned true but nothing changed on the target: the entity was deselected before the call, and pywin32's attribute lookup can drop arguments. | The entity stays selected, both calls go through `compat.call_method`, and `paste` reads the target's colour back. |
| Linear coupler | Created without error but nothing coupled: setting `ReferenceComponent1/2` gave warning 51. | Only `MateEntity1/2` are set. Measured: a 1:2 coupler moves the second block 20 mm for 10 mm of the first. |
| Camera position | `scene(update)` of a camera position returned ok, but the position could not be confirmed: `GetPositionCartesian` and `GetViewVector` return stale values on 2023. | The camera is switched to Cartesian positioning (`swCameraPositionType_e`, from the type library), set with `SetPositionCartesian`, and checked through `GetPositionSpherical` (read through the vtable), which persists across a save and reopen. |
| Double hem, tab and slot | A double hem creates nothing in any variant, and the 2023 PropertyManager offers only four hem types. `ITabAndSlotGroupData.SelectionTabEdge` reads back empty for every edge tried, so `CreateFeature` returns null. | SolidWorks limits: both return `UNSUPPORTED_CAPABILITY` with the reason before anything is created. |
| Loading an add-in | `add_addin` returned `ADDIN_LOAD_FAILED` "LoadAddIn returned code_None" for Presentation Manager, which had loaded: `LoadAddIn` raised `RPC_E_SERVERFAULT`, and a second call returned AddinAlreadyLoaded. | When `LoadAddIn` raises or returns no code, `GetAddInObject` decides; a running add-in is a success with `result: "Exception"` and a `warning`. |
| `get_selection` sketch entities | A sketch line or point selected outside sketch editing (a click in the graphics area) reports `swSelEXTSKETCHSEGS` (24) or `swSelEXTSKETCHPOINTS` (25), and was labelled `code_24` / `code_25`. Faces, edges, features and bodies (76) were labelled correctly. | 24 and 25 map to `sketch_segment` and `sketch_point`. |
| Insert component with `transform` | The component landed unrotated at the origin while the tool reported `transform_applied: true`. pywin32 has no type information for `IMathUtility`, so its attribute lookup invoked `CreateTransform` with no arguments, and SolidWorks returned an identity transform; calling that result raised "Member not found". | `compat.call_method` invokes by dispatch id with `DISPATCH_METHOD` and the array, and `Transform2` is read back: a placement that did not take raises `TRANSFORM_FAILED`. |
| Symmetric and width mates | `AddMate5` returned null for both: the standard route selects two entities, but a symmetric mate needs its symmetry plane and a width mate two width faces plus the tab. | Both go through `CreateMateData` (2018+). Symmetric: `EntitiesToMate` plus `SymmetryPlane` from `options.plane`, an assembly plane (a component face as the plane returned null). Width: `WidthSelection` and `TabSelection`, with `ConstraintType` from the type library. A one-face tab returned null on 2023 (planar or cylindrical). |
| Simple hole position | `SimpleHole2` has no position argument: the hole goes where the face was picked, and `SelectByID2` snaps the pick to the screen. (30, 20) mm became (29.933, 20.053) mm in the default view, up to 0.35 mm off in isometric. | The hole's one sketch point is set exactly with `ISketchPoint.SetCoords` (it returns False unless the sketch is open). `EditSketch` turns the view normal to the sketch, so the view is saved and restored, or later coordinate picks miss. The result reports `centre` and `position_corrected`. |

## Verifying another release

```
set SOLIDWORKS_MCP_LIVE=1
uv run pytest -m live -v
```

`tests/integration/test_existing_tools_live.py` exercises the main existing tools and the bracket
plan in a new, unsaved part, and prints the `version_support` the server reports. If every test
passes on a year, add that year to `enums.VERIFIED_VERSIONS`.

API routes by release for the new capabilities:

| Capability | Minimum | Below the minimum |
|---|---|---|
| `CreateMateData` (mechanical mates) | 2019 (2018 for profile center, linear coupler, symmetric, width) | `UNSUPPORTED_CAPABILITY`. Gear falls back to `AddMate5`. |
| Swept flange | 2021 | `UNSUPPORTED_CAPABILITY` |
| Tab and slot | 2019 | `UNSUPPORTED_CAPABILITY` |
| `AddExplodeStep2` | 2018 | n/a |
| `ISwScene` | 2015 | n/a |
| `CopyAppearance` / `PasteAppearance` | 2013 | n/a |
| PhotoView 360 rendering | up to **2023 SP5** | `UNSUPPORTED_CAPABILITY` on 2024+ |

The runtime checks whether `CreateMateData` or `CreateDefinition` returns null. It does not gate
on the year.

## Arsenal extension: what 2023 SP5 showed

The reference-geometry, Hole Wizard, drawing-sheet and table, weldment, Toolbox, curve and
surface ops were probed and run live on SolidWorks 2023 SP5 only. Each call tries the newest
API form first and falls back to older ones (`SetupSheet6` → `5` → `4`, `InsertBomTable4` → `3`,
`InsertStructuralWeldment5` → `4`, `InsertGussetFeature3` → `2` → `1`), and enum values are read
from the installed type library. Other releases are `compatible`, not `verified`.

| Area | Observed on 2023 | Handling |
|---|---|---|
| Selection marks | `Select4` with a `SelectData` mark of 1 selected with mark 0. | `selection.ensure_last_mark` re-marks through `SetSelectedObjectMark`. |
| Zero-argument members | `InsertCurveFileBegin`, `CreateStructuralMemberGroup`, `InsertDeleteHoleForSurface` and others run on attribute access under late binding. | Called through `compat.pm` / `invoke_first`. |
| Hole Wizard values | `HoleWizard5` with zero values cuts 50.8 mm counterbores and taps. | `InitializeHole` loads the table values; the tap depth is written back through `ModifyDefinition`. |
| Weldment trim | Mitre and butt trims without a boundary fail with error 51. | Plans require a boundary for every trim type. |
| Weld bead options | `ModifyDefinition` on a bead returns False. | Sides and intermittent come back as a warning. |
| Mid surface | `InsertMidSurfaceExt` makes an empty feature. | `InsertMidSurface(body, doc, 0.5, True)`; it mid-surfaces the whole body. |
| Boundary surface | No boundary-surface call; `InsertNetBlend2` type 2 is the Boundary Surface. | Used for `surface type: boundary`. |
| Not creatable through the API | Advanced Hole, gusset, intersection split line, ruled surface, surface trim and untrim. | Implemented to the documented API; they raise a clear error and their live tests skip with the reason. |

