# Assemblies: mates, mate diagnostics, exploded views

## Mates: `add_mate`

There is one tool for every mate type. Which COM route it takes depends on the type:

| Mate types | Route | Status |
|---|---|---|
| coincident, parallel, perpendicular, tangent, concentric, lock, distance, angle, symmetric, width | `IAssemblyDoc.AddMate5` (unchanged, falls back to `AddMate4`/`AddMate3`) | live-verified on 2023 (existing) |
| gear | `CreateMateData(swMateGEAR)` → `IGearMateFeatureData` → `CreateMate`. If `CreateMateData` returns null, falls back to `AddMate5` with the ratio in the gear arguments. | live-verified on 2023 |
| cam, slot, hinge, rack_pinion, screw, universal_joint | `CreateMateData(type)` → typed data → `CreateMate` | live-verified on 2023 for cam, slot, screw, rack_pinion and universal_joint (motion checked); hinge live-verified without angle options (its angle and limits are not kept on 2023: `UNSUPPORTED_CAPABILITY`); **2019+** |
| profile_center, linear_coupler | `CreateMateData(type)` → typed data → `CreateMate` | profile_center and linear_coupler live-verified on 2023 (coupler motion checked at 1:2); **2018+** |
| path | none | **unsupported**: `CreateMateData` has no path mate. The tool returns `UNSUPPORTED_CAPABILITY`. |

Arguments:

* `entity_a` and `entity_b` (required). Each is `{"component": "Gear-1", "kind": "face"|"edge", "index": N}`, with indices from
  `analyze_assembly(analysis_type="faces"|"edges", component=...)`.
* `entities`: extra references for mates that need more than two. A hinge needs four (two
  concentric, then two coincident) or six: add the angle pair, two planar faces whose angle the
  hinge sets and limits. Its angle options need that pair; without it SolidWorks drops them.
* `options`: settings for the type. An unknown key is `INVALID_PARAMETER`.
* The engine-routed types do not take `flip` or `value`, and giving one is an error. Put the
  settings in `options` instead.

| Type | `options` |
|---|---|
| gear | `ratio_numerator`, `ratio_denominator`, `reverse` |
| cam | none (entities: a cam face, then the follower. The cam face must belong to a closed chain of tangent faces, such as an extruded slot or profile; a lone cylinder is refused) |
| slot | `flip` |
| hinge | `angle`, `max_angle`, `min_angle` (need the angle pair as entities 5 and 6; on 2023 they are read back and a hinge that did not keep them is removed with `UNSUPPORTED_CAPABILITY`) |
| rack_pinion | `pitch_diameter`, `reverse` |
| screw | `revolution_value`, `reverse` |
| universal_joint | none |
| profile_center | `offset`, `flip_dimension`, `lock_rotation` |
| linear_coupler | `ratio_numerator`, `ratio_denominator`, `reverse` |

Three settings are left out on purpose, because their enum values could not be confirmed: the slot
constraint mode, the rack-pinion diameter type and the screw revolution type. SolidWorks applies
its defaults for these.

Hinge, cam and rack-and-pinion set their references through `EntitiesToMate`, which for them is
an indexed property (`swHingeMateEntityType_e`, `swCamMateEntityType_e`,
`swRackPinionMateEntityType_e`). Late-bound pywin32 cannot set an indexed property with `setattr`,
so the engine invokes the property put by dispatch id with the index
(`compat.set_indexed_property`). A hinge slot takes an array (a pair); a cam or rack slot takes
one entity. Pre-selecting the entities instead, as earlier versions did, fails on 2023.

Gear ratios are checked after every write. On 2023 SP5 `CreateMate` and `ModifyDefinition`
store a written numerator/denominator reversed (the mate's D1/D2 dimensions follow the
read-back), so the engine reads the pair back and, if it is reversed, writes it once more and
verifies. Results carry `ratio` (as read back) and `ratio_corrected`. A linear coupler's ratio
read back as written.

### What happens after `CreateMate`

1. The engine rebuilds and reads `IFeature.GetErrorCode2`.
2. If `CreateMate` returned null, the result is `MATE_FAILED` with the `swAddMateError_e` name.
3. If the mate is in error (not just a warning), the result is `MATE_ERROR` with the
   `swFeatureError_e` name, for example `MateOverdefined`. The mate is **left in place**, and
   the hint gives the `edit_feature(action="delete", ...)` call that removes it.

## Mate diagnostics

`analyze_assembly(analysis_type="mate_diagnostics")` reports, for each mate:

* status: `ok`, `warning`, `error` or `suppressed`;
* the error name;
* alignment, flipped state and the components involved.

It also reports totals per status and the rebuild error count.

No API reports a *redundant* mate as such. Redundancy shows up only as `MateOverdefined`, and the
report says so.

Existing mates are edited through `edit_feature`:

* `inspect` and `modify` use the typed adapter built from the same specs. Mates are found inside
  the MateGroup.
* `delete`, `suppress` and `rename` work as for any other feature.

## Exploded views: `exploded_view`

| Action | Route |
|---|---|
| `create` | `IAssemblyDoc.CreateExplodedView()` |
| `list` | `GetExplodedViewNames2(config)` / `GetExplodedViewCount2` |
| `inspect` | `IConfiguration.GetExplodeStep(i)`, plus the `IExplodeStep` properties |
| `add_step` | Components are selected at mark 1 and the direction entity at mark 2, then `AddExplodeStep2`. The step is verified by the step count going up. |
| `modify_step` | Sets the `IExplodeStep` properties and reads them back. A value that did not take is `EXPLODE_STEP_FAILED`. |
| `delete_step` | `DeleteExplodeStep(name)` |
| `delete` | Deletes every step. The API has **no `DeleteExplodedView`**, so the empty view remains, and the result says so (`view_remains: true`). |
| `show` / `collapse` | `ShowExploded2(True, name)` / `ViewCollapseAssembly()` |

`add_step`:

* takes `components` (instance names such as `["Lid-1"]`);
* takes `direction`, which is required: `{"component": "Base-1", "kind": "edge", "index": 4}`;
* takes `distance`, `angle` and `reverse`.

The direction always comes from the selected entity. `AddExplodeStep2` uses both the entity and
its direction index when both are set, so the index is passed as `swExplodeDirectionIndex_Unknown`
(-1, from the type library). Index 0 is the X axis: earlier versions passed it, and on 2023 the
components moved along X whatever the entity said.

Status: live-verified on 2023 SP5. A pin moved 50 mm along a Z edge; `modify_step` to 80 mm moved
it to 80 mm and the value survived save, close and reopen; `collapse` and `show` move it back and
forth; `delete_step` and `delete` work. Selection marks: components at 1 (through
`ISelectData.Mark`), the direction entity at 2. `CreateExplodedView` on 2023 adds a "Chain1" step
of its own (0 mm, every component), which `inspect` lists. Releases before 2018 are not tested.

## Known pre-existing issue

`AddMate5` documents mark 16 for width-mate references, but the existing, live-verified width path
selects with mark 1. It is unchanged, because it worked on 2023. If a width mate fails on another
release, this is the first thing to check.
