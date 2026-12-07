# Appearance, scenes, decals and rendering

Four tools: `appearance`, `scene`, `decal`, `render`. All four were run on SolidWorks 2023 SP5.
What worked is noted in each section: appearance, scene and decals are live-verified apart from
the items listed; render was checked only as far as `UNSUPPORTED_CAPABILITY`, because PhotoView 360
is not installed on the test machine.

## `appearance`

| Action | What it does | API |
|---|---|---|
| `apply` with `color` | Sets an RGB colour (and `transparency`) on the target, then reads it back. | the 9-value `MaterialPropertyValues` family: `[R, G, B, ambient, diffuse, specular, shininess, transparency, emission]` |
| `apply` with `p2m` | Applies an appearance file. | `IModelDocExtension.CreateRenderMaterial(p2m)`, then `AddDisplayStateSpecificRenderMaterial` |
| `read` | Colour values and the attached render materials. | `MaterialPropertyValues`, `GetRenderMaterials2` |
| `remove` | Part colour via `RemoveMaterialProperty`. Appearance files are removed by file name (`p2m=""` removes them all). | `GetMaterialIds`, `DeleteDisplayStateSpecificRenderMaterial` |
| `copy` / `paste` | SolidWorks' own copy and paste of appearances (2013+). There is no server-side clipboard. | `ISldWorks.CopyAppearance` / `PasteAppearance(obj, swAppearanceTargetType_e)` |

* `target` is one of `face`, `feature`, `body`, `part` or `component`.
* `face` and `body` use `index`; `feature` and `component` use `name`.
* `color` takes `[r, g, b]` (0–255), `"#rrggbb"` or a JSON string.

The obsolete `AddRenderMaterial` and `DeleteRenderMaterial` are not used.

Live on 2023 SP5: colours on the part, a face, a body, a feature and a component apply and read
back (also checked through `MaterialPropertyValues` directly); a `.p2m` applies to a face and to a
component; part colour removal works; removing `.p2m` appearances (all, or by file name) works on a
part and from a component in an assembly (`RemoveMaterialProperty2` for the component's own
appearance). `copy` / `paste` work: `CopyAppearance` and `PasteAppearance` are called by dispatch id
with the entity still selected, and `paste` reads the target's colour back (`read_back`).

## `scene(element, action, ...)`

| `element` | Actions | Notes |
|---|---|---|
| `scene` | `read`, `update`, `apply_file` | `IConfiguration.GetScene()` returns an `ISwScene` (2015+). Changes are applied with `Modify()`. `apply_file` is `InsertScene(p2s)`. |
| `light` | `list`, `add`, `delete` | `AddLightSource` / `DeleteLightSource`. `settings.type` is `ambient`, `spot`, `point` or `directional`. Directional lights get `SetDirectionLightProperties`. |
| `camera` | `list`, `add`, `update` | `InsertCamera`, `GetCameraCount`, `GetCameraById`. **Field of view is read-only in the API**, so setting `field_of_view` is `UNSUPPORTED_CAPABILITY`. |
| `display_state` | `list`, `create`, `apply`, `delete`, `rename` | the display-state methods on `IConfiguration` |

Scene `settings`:

| Group | Settings |
|---|---|
| Background | `background_type` (`none`, `plain`, `graduated`, `image`, `environment`, `color`), `background_top_color`, `background_bottom_color`, `background_image` |
| Environment | `environment_image`, `environment_rotation` |
| Floor | `floor_alignment` (`view`, `xy`, `yz`, `zx`), `floor_offset`, `floor_width`, `floor_depth`, `floor_rotation`, `floor_reflections`, `floor_shadows`, `floor_auto_size` |

Colours take the same forms as `appearance`.

Live on 2023 SP5:

* `read`, `update` and `apply_file` work. `ISwScene` properties read back their old value until
  `Modify()` runs, so values are verified after it. `floor_shadows: true` reads back false after
  `Modify` (shadows can be turned off but not on through the API) and is reported as not taken.
* Lights: `AddLightSource(IdName, type, UserName)`; a light's id is its 0-based index
  (`GetLightSourceCount`), `GetLightSourceName(id)` returns the IdName passed in (the built-in
  directional lights report `UnNamed`), and `LightSourceUserName(id)` the user name. `add`, `list`
  and `delete` (by either name) work.
* Cameras: `add`, `list` and `update` work. A position is set with `PositionType` Cartesian and
  `SetPositionCartesian`, then checked through `GetPositionSpherical` (distance, longitude and
  latitude from the target), because on 2023 `GetPositionCartesian` and `GetViewVector` return
  stale values. The result carries a `position` block; a mismatch is `CAMERA_FAILED`.
  `field_of_view` is `UNSUPPORTED_CAPABILITY`.
* Display states: `list`, `create`, `rename`, `apply` and `delete` work.

## `decal`

| Action | API |
|---|---|
| `create` | `IModelDocExtension.CreateDecal()`. The image, mapping and faces are set through the decal's `IRenderMaterial`, then `AddDecal(decal, out id)`. |
| `list` / `read` | `GetDecals` / `GetDecal(id)` |
| `update` | Sets properties on `GetDecal(id)`. |
| `delete` | `DeleteDecal(id, True)` |

`settings`: `hidden`, `mask_type` (`none`, `image`, `selective_color`, `image_alpha`),
`mask_file`, `mask_invert`.

SolidWorks shares one `IDispatch` per object, so the decal's `IDispatch` knows only the `IDecal`
names and refuses `TextureFilename`. `com/vtable.py` therefore calls the `IRenderMaterial` members
(`TextureFilename`, `MappingType`, `FitWidth`, `AddEntity`) and `AddDecal` through their vtables,
with the layout read from `sldworks.tlb` next to `SLDWORKS.exe` (nothing is generated or cached).
If the vtable cannot be reached, `create` returns `UNSUPPORTED_CAPABILITY` before `AddDecal`, so
no half-made decal is left. Decals are looked up by `DecalID` (`GetDecal(id, "")` returns null on
2023). Live on 2023 SP5: `create`, `list`, `read`, `update` (`hidden` survives a save and reopen)
and `delete` all work.

## `render`

Uses PhotoView 360 through `ISldWorks.GetRayTraceRenderer(1)`.

> **PhotoView 360 was last supported in SOLIDWORKS 2023 SP5.** On 2024 and later, without the
> add-in loaded, or without a Premium/Professional licence, the renderer is null and every render
> action returns `UNSUPPORTED_CAPABILITY` with that explanation. SOLIDWORKS Visualize has no COM
> API that this server can drive.

Live on 2023 SP5 without PhotoView 360 (it is not a registered add-in on the test machine):
`get_settings`, `configure` and `final` return `UNSUPPORTED_CAPABILITY`, and `GetRayTraceRenderer(1)`
is null when it is invoked directly by dispatch id too, so this is not a late-binding artefact.
Rendering itself, and whether `RenderToFile` blocks the STA thread for the whole render, are **not
verified**.

| Action | What it does |
|---|---|
| `get_settings` / `configure` | `IRayTraceRendererOptions`. Settings: `width`, `height`, `format`, `preview_quality`, `final_quality`, `default_image_path`, `reflections`, `refractions`. |
| `preview` | `DisplayPreviewWindow()` |
| `final` with `output_path` | Starts a **job**: `RenderToFile(path, w, h)`, then `CloseRayTraceRender`, on the STA thread. Returns a `job_id` straight away. |
| `final` without a path | `InvokeFinalRender()` (the SolidWorks render window) |
| `status` | `job_id` → `running` (including queued), `done` (with the file size) or `failed`. Never touches COM. |
| `cancel` | Without `job_id`: `AbortFinalRender()`. With the `job_id` of a queued job, removes it from the queue. A job that has started cannot be stopped, because it holds the COM thread, so that case is `UNSUPPORTED_CAPABILITY`. |

Setting values:
* `format`: `targa`, `bmp`, `hdr`, `jpeg`, `png`, `tif` or `exr`.
* `preview_quality` and `final_quality`: `good`, `better`, `best` or `maximum`.

While a render job runs, other tools queue behind it on the STA thread. A job is reported as done
only if `RenderToFile` returned success **and** the output file exists. Mock runs never report an
image.
