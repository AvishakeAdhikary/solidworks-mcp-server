# Sheet metal

All sheet-metal features are created through one tool, `sheet_metal_feature(feature_type, ...)`.
Existing features are read, changed, suppressed or deleted with `edit_feature`. When a part
already has a Flat-Pattern, the tool rolls back above it before inserting the new feature and
rolls forward afterwards.

| `feature_type` | Status | API route |
|---|---|---|
| `base_flange`, `edge_flange`, `edge_flange_sketch` / `edge_flange_finish`, `sketched_bend`, `flat_pattern`, `fold` | live-verified on 2023 (existing) | unchanged |
| `hem` | live-verified on 2023 (open, closed, tear_drop, rolled); double is `UNSUPPORTED_CAPABILITY` on 2023 | `IFeatureManager.InsertSheetMetalHem2` (16 args), on pre-selected edges |
| `miter_flange` | live-verified on 2023 | `InsertSheetMetalMiterFlange` (14 args): profile sketch, then edges |
| `swept_flange` | live-verified on 2023, **2021+** | `CreateDefinition(swFmSweptFlange)` → `ISweptFlangeFeatureData` → `CreateFeature` |
| `tab_and_slot` | `UNSUPPORTED_CAPABILITY` on 2023, **2019+** | `CreateDefinition(swFmTabAndSlot)` → `SelectionAddNewGroup` → `CreateFeature` |
| `forming_tool` | live-verified on 2023 | `InsertFormToolFeature` (obsolete but present), on a selected face |
| `vent` | **unsupported** | The API has no way to create a vent. The tool returns `UNSUPPORTED_CAPABILITY`. |

On 2023 SP5: a `double` hem created nothing with either position, a 2 mm or 0.1 mm gap, or a
180° angle with a 2 mm radius (the 2023 PropertyManager offers only four hem types).
`tab_and_slot` fails because `ITabAndSlotFeatureData.SelectionTabEdge` reads back None after being
set (property put, put-by-reference, a selected edge, before or after `TabFace`, on solid and
sheet-metal bodies, through `IDispatch` and through the vtable) while `SelectionSlotFace` is
accepted; `CreateFeature` then returns null. Both are SolidWorks limits, so on 2023 the tool
returns `UNSUPPORTED_CAPABILITY` before creating anything, with the reason.

## New arguments

* `edge_indices: list[int]`: edges, by the stable indices from `analyze_model(analysis_type="edges")`.
  The existing `edge_index` and `edge_point` still work.
* `options: dict`: settings for the specific type. An unknown key is `INVALID_PARAMETER`. Lengths
  are in `unit` and angles in degrees.

| Type | `options` |
|---|---|
| `hem` | `type`: `open` / `closed` / `tear_drop` / `rolled` / `double`; `position`: `inside` / `outside`; `reverse`; `length`, `gap`, `angle`, `radius`, `miter_gap` |
| `miter_flange` | `sketch` (profile sketch name; default is the active sketch); `gap`; `trim_side_bends`; `start_offset`; `end_offset` |
| `swept_flange` | `sketch` (profile); `reverse`; `material_inside`; `flatten_along_path`. The path is `edge_indices`. |
| `tab_and_slot` | `slot_face_index` (required); `tab_length`; `tab_height`; `instances`; `slot_clearance`; `start_offset`; `end_offset`; `reverse`. Takes exactly one tab edge. |
| `forming_tool` | `path` (required, the forming-tool part file); `face_index`; `rotation`; `configuration`; `link_to_part` |

Required hem values by type:
* `open` and `double` need `length` and `gap`.
* `closed` needs `length`.
* `tear_drop` and `rolled` need `angle` and `radius`.

## Version gating and constants

`swFmSweptFlange` and `swFmTabAndSlot` have no documented numeric value, so the server never
guesses one:

* Each value is read from the installed type library (`swconst.verified`).
* If it cannot be read, the result is `CONSTANT_UNVERIFIED`.
* If `CreateDefinition` returns null, as it does on releases older than the minimum, the result
  is `UNSUPPORTED_CAPABILITY` and names the minimum version.

The hem type and position values are bound to the type library (`swHemTypeOpen` …
`swHemTypeDouble` 0–4, `swHemPositionTypeInside` 0, `swHemPositionTypeOutside` 1). The API Help
page for `swHemPositionTypes_e` lists 1–2, which is wrong: on 2023 SP5, 1 builds an outside hem and
2 builds nothing.

## Reading and editing existing features

* `edit_feature(action="inspect", feature="Hem1")` returns the feature-data values.
* `edit_feature(action="modify", feature="Hem1", parameters={"length": 4}, unit="mm")` writes
  them with `AccessSelections`, then the setters, then `ModifyDefinition`. If anything fails it
  calls `ReleaseSelectionAccess`.

Typed adapters exist for hem (`IHemFeatureData`), miter flange and edge flange (`flange_length`
maps to `OffsetDistance`). Other types report generic information with
`definition_supported: false`.

The feature type tokens the adapters key on were checked live on 2023: a hem is `Hem`, an edge
flange `EdgeFlange` and a miter flange `SMMiteredFlange` (`MiterFlange` is kept for other
versions). Inspect and modify were run on all three (hem position, edge flange length 20 → 30 mm
adds 3000 mm³ on a 200 mm edge of 1.5 mm sheet, miter flange gap).

## Checked live on 2023

* Miter flange selection marks: the profile sketch at mark 0 and the edges at mark 1 work on 2023
  (a retry at mark 0 is kept for other versions). The result reports which marks worked.
* Swept flange creates on 2023 (2021+). Tab and slot (2019+) was run on 2023 and is a SolidWorks
  limit there, as described above.
* Vent: no creation API exists anywhere in 2018–2027; checked on 2023, the part is unchanged.
