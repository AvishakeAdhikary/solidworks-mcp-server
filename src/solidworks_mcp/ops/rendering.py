"""Appearances, scenes (scene, lights, cameras, display states), decals and renders.

API routes are from the SolidWorks 2024/2025 API Help:

* **Appearance**: ``IModelDocExtension.CreateRenderMaterial(p2m)`` ->
  ``IRenderMaterial.AddEntity`` -> ``AddDisplayStateSpecificRenderMaterial`` (2011+).
  The colour route uses the 9-double ``MaterialPropertyValues`` arrays
  ``[R, G, B, Ambient, Diffuse, Specular, Shininess, Transparency, Emission]``
  (0-1; diffuse, specular and shininess must be above 0). Copy and paste are the
  real ``ISldWorks.CopyAppearance`` / ``PasteAppearance`` (2013+).
* **Scene**: ``IConfiguration.GetScene()`` -> ``ISwScene`` properties ->
  ``Modify()`` (2015+); ``IModelDocExtension.InsertScene(p2s)``.
* **Lights**: ``IModelDoc2.AddLightSource(id, type, user_name)`` with types 1
  ambient, 2 spot, 3 point, 4 directional; ``GetLightSourceCount`` /
  ``GetLightSourceName`` / ``DeleteLightSource``.
* **Cameras**: ``IModelDocExtension.InsertCamera`` / ``GetCameraCount`` /
  ``GetCameraById``. **Field of view is read-only in the API** ("Set is not
  implemented"), so it cannot be changed here.
* **Display states**: ``IConfiguration.CreateDisplayState`` / ``ApplyDisplayState`` /
  ``GetDisplayStates`` / ``DeleteDisplayState`` / ``RenameDisplayState``.
* **Decals**: ``IModelDocExtension.CreateDecal`` -> image, mapping and faces set on
  the decal through its ``IRenderMaterial`` members -> ``AddDecal(decal, out id)``;
  ``GetDecals``, ``GetDecal(id, config)``, ``DeleteDecal(id, True)``.
* **Render**: ``ISldWorks.GetRayTraceRenderer(swPhotoView=1)`` (2011+). PhotoView
  360's last supported release is SOLIDWORKS 2023 SP5, and the renderer is null
  without the add-in or a Premium licence, so a null renderer returns
  ``UNSUPPORTED_CAPABILITY``. ``RenderToFile`` runs as a background job on the STA
  thread; ``status`` checks it without touching COM.

Appearance and scene routes are live-verified on 2023 SP5; what was not verified is flagged
in the results (``verification``) and in docs/rendering.md.
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import threading
import time
import uuid

from ..com import compat, enums, selection, vtable
from ..com.compat import byref_int, nothing, pm
from ..com.connection import SolidWorksError, SolidWorksSession
from ..util import units
from ..util.result import ToolError, one_of, require

THIS_DISPLAY_STATE = 1  # swDisplayStateOpts_e.swThisDisplayState
APPEARANCE_TARGETS = {
    "face": 0,
    "feature": 1,
    "body": 2,
    "part": 3,
    "component": 4,
}  # swAppearanceTargetType_e


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _rgb(color, label: str = "color") -> tuple[int, int, int]:
    """``[r, g, b]`` (0-255) or ``"#rrggbb"`` -> a tuple."""
    if isinstance(color, str) and color.strip().startswith("["):
        try:
            color = json.loads(color)
        except ValueError:
            pass
    if isinstance(color, str) and color.startswith("#") and len(color) == 7:
        try:
            return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
        except ValueError:
            pass
    if isinstance(color, (list, tuple)) and len(color) == 3:
        try:
            values = tuple(int(c) for c in color)
        except (TypeError, ValueError):
            values = ()
        if len(values) == 3 and all(0 <= c <= 255 for c in values):
            return values
    raise ToolError("INVALID_PARAMETER", f"{label} must be [r, g, b] with 0-255 values or '#rrggbb'.")


def _colorref(color, label: str) -> int:
    r, g, b = _rgb(color, label)
    return r | (g << 8) | (b << 16)


def _color_from_ref(value) -> list[int] | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number < 0:
        return None
    return [number & 0xFF, (number >> 8) & 0xFF, (number >> 16) & 0xFF]


def _settings(settings: dict | None, table: dict[str, str], what: str) -> dict:
    settings = settings or {}
    if not isinstance(settings, dict):
        raise ToolError("INVALID_PARAMETER", "settings must be an object.")
    unknown = sorted(set(settings) - set(table))
    if unknown:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown {what} setting(s): {', '.join(unknown)}.",
            hint=f"Allowed: {', '.join(sorted(table))}.",
        )
    return settings


def _set_and_check(target, values: dict, what: str, commit=None) -> list[str]:
    """Set COM properties, read each back, and return the names that did not stick.

    ``commit`` (a callable) runs after every value is set and before any is read
    back. ``ISwScene`` needs it: on 2023 its properties read back unchanged until
    ``Modify`` is called, so checking first reported correct values as failed.
    If ``commit`` returns false, ``what`` + ".Modify" is reported as failed.
    """
    failed = []
    for prop, value in values.items():
        try:
            setattr(target, prop, value)
        except Exception:
            failed.append(prop)
    if commit is not None and not commit():
        return [*failed, f"{what}.Modify"]
    for prop, value in values.items():
        if prop in failed:
            continue
        actual = pm(target, prop, default=None)
        if isinstance(value, float):
            try:
                ok = abs(float(actual) - value) < 1e-9
            except (TypeError, ValueError):
                ok = False
        else:
            ok = actual == value
        if not ok:
            failed.append(prop)
    return failed


def _active_configuration(doc):
    manager = pm(doc, "ConfigurationManager", default=None)
    config = pm(manager, "ActiveConfiguration", default=None) if manager is not None else None
    if config is None:
        raise SolidWorksError("CONFIGURATION_NOT_FOUND", "The active configuration could not be read.")
    return config


# ---------------------------------------------------------------------------
# Appearance
# ---------------------------------------------------------------------------

APPEARANCE_ACTIONS = {"apply", "read", "remove", "copy", "paste"}


def appearance(
    session: SolidWorksSession,
    action: str,
    *,
    target: str = "part",
    index: int | None = None,
    name: str | None = None,
    color=None,
    transparency: float = 0.0,
    p2m: str | None = None,
) -> dict:
    """Apply, read, remove, copy or paste appearances.

    Args:
        action: ``apply`` (``color`` or ``p2m``), ``read``, ``remove``, ``copy`` (put
            the target's appearance on the SolidWorks clipboard) or ``paste``.
        target: ``part``, ``face``, ``body``, ``feature`` or ``component``.
        index: Face or body index (``analyze_model``).
        name: Feature or component name.
        color: ``[r, g, b]`` 0-255 or ``"#rrggbb"`` (colour route).
        transparency: 0-1 (colour route).
        p2m: Appearance file (``.p2m``) for the render-material route.
    """
    doc = session.require_doc("PART", "ASSEMBLY")
    verb = one_of(action, "action", APPEARANCE_ACTIONS)
    kind = one_of(target, "target", set(APPEARANCE_TARGETS))
    entity = _appearance_entity(session, doc, kind, index, name)

    if verb == "read":
        return {"action": verb, "target": kind, **_read_appearance(doc, kind, entity)}
    if verb in {"copy", "paste"}:
        return _copy_paste(session, doc, verb, kind, entity)
    if verb == "remove":
        return _remove_appearance(doc, kind, entity, p2m)
    if p2m:
        return _apply_render_material(doc, kind, entity, p2m)
    if color is None:
        raise ToolError("MISSING_PARAMETER", "apply needs color or p2m.")
    return _apply_color(doc, kind, entity, color, transparency)


def _appearance_entity(session, doc, kind: str, index, name):
    is_part = session.doc_type(doc) == "PART"
    if kind == "part":
        return doc
    if kind in {"face", "body"}:
        if not is_part:
            raise ToolError("WRONG_DOCUMENT_TYPE", f"target='{kind}' works on a part document.")
        if index is None:
            raise ToolError("MISSING_PARAMETER", f"target='{kind}' needs index.")
        items = selection.flatten_faces(doc) if kind == "face" else selection.solid_bodies(doc)
        if not isinstance(index, int) or not 0 <= index < len(items):
            raise ToolError("INVALID_PARAMETER", f"{kind} index {index!r} is out of range ({len(items)}).")
        return items[index]
    require(name, "name", hint=f"target='{kind}' needs the {kind} name.")
    if kind == "feature":
        feature = compat.find_feature(doc, name)
        if feature is None:
            raise ToolError("FEATURE_NOT_FOUND", f"No feature named '{name}'.")
        return feature
    if is_part:
        raise ToolError("WRONG_DOCUMENT_TYPE", "target='component' works on an assembly.")
    from .assemblies import _find_component

    component = _find_component(doc, name)
    if component is None:
        raise ToolError("COMPONENT_NOT_FOUND", f"No component named '{name}'.")
    return component


def _color_values(color, transparency: float) -> list[float]:
    if not 0.0 <= float(transparency) <= 1.0:
        raise ToolError("INVALID_PARAMETER", "transparency must be between 0 and 1.")
    r, g, b = _rgb(color)
    # Full ambient and diffuse: live on 2023, 0.5 and 0.8 made #3a6ea5 show as near
    # black in the shaded view. The API only requires diffuse, specular and
    # shininess to be above 0.
    return [r / 255, g / 255, b / 255, 1.0, 1.0, 0.5, 0.4, float(transparency), 0.0]


def _apply_color(doc, kind: str, entity, color, transparency: float) -> dict:
    values = _color_values(color, transparency)
    array = compat.double_array(values)
    config = (enums.THIS_CONFIGURATION, nothing())
    try:
        if kind == "part":
            extension = pm(doc, "Extension")
            extension.SetMaterialPropertyValues(array, *config)
            api = "IModelDocExtension.SetMaterialPropertyValues"
        elif kind in {"component", "feature"}:
            entity.SetMaterialPropertyValues2(array, *config)
            api = f"I{'Component2' if kind == 'component' else 'Feature'}.SetMaterialPropertyValues2"
        elif kind == "face":
            entity.MaterialPropertyValues = array
            api = "IFace2.MaterialPropertyValues"
        else:
            entity.MaterialPropertyValues2 = array
            api = "IBody2.MaterialPropertyValues2"
    except Exception as exc:
        raise SolidWorksError(
            "APPEARANCE_FAILED", f"Setting the colour failed: {compat._short(exc)}"
        ) from None
    compat.invoke_any(doc, [("GraphicsRedraw2", ())])
    read_back = _read_color(doc, kind, entity)
    if read_back is None or [round(v, 3) for v in read_back[:3]] != [round(v, 3) for v in values[:3]]:
        raise SolidWorksError(
            "APPEARANCE_FAILED",
            "The colour call returned but reading it back does not show the new colour.",
            {"read_back": read_back, "api": api},
        )
    return {
        "action": "apply",
        "target": kind,
        "color": list(_rgb(color)),
        "transparency": float(transparency),
        "api": api,
        "verification": "live-verified on 2023",
    }


def _read_color(doc, kind: str, entity) -> list[float] | None:
    config = (enums.THIS_CONFIGURATION, nothing())
    if kind == "part":
        value = pm(pm(doc, "Extension", default=None), "GetMaterialPropertyValues", *config, default=None)
    elif kind in {"component", "feature"}:
        value = pm(entity, "GetMaterialPropertyValues2", *config, default=None)
    elif kind == "face":
        value = pm(entity, "MaterialPropertyValues", default=None)
    else:
        value = pm(entity, "MaterialPropertyValues2", default=None)
    floats = compat.as_floats(value)
    if len(floats) < 3 or all(v == -1 for v in floats):
        return None
    return floats


def _render_materials(doc) -> list:
    extension = pm(doc, "Extension", default=None)
    return compat.as_list(
        pm(extension, "GetRenderMaterials2", THIS_DISPLAY_STATE, nothing(), default=None)
        if extension
        else None
    )


def _read_appearance(doc, kind: str, entity) -> dict:
    color = _read_color(doc, kind, entity)
    materials = []
    for material in _render_materials(doc):
        materials.append(
            {
                "file": pm(material, "FileName", default=None),
                "primary_color": _color_from_ref(pm(material, "PrimaryColor", default=None)),
                "mapping_type": pm(material, "MappingType", default=None),
                "entities": pm(material, "GetEntitiesCount", default=None),
            }
        )
    return {
        "color": [round(c * 255) for c in color[:3]] if color else None,
        "transparency": round(color[7], 4) if color and len(color) > 7 else None,
        "render_materials": materials,
    }


def _apply_render_material(doc, kind: str, entity, p2m: str) -> dict:
    if not os.path.isfile(p2m):
        raise ToolError("FILE_NOT_FOUND", f"Appearance file not found: {p2m}")
    if kind == "part":
        raise ToolError(
            "INVALID_PARAMETER",
            "A .p2m appearance needs entities: use target face, body, feature or component.",
            hint="For a whole-part colour use color= instead.",
        )
    extension = pm(doc, "Extension")
    material = pm(extension, "CreateRenderMaterial", p2m, default=None)
    if material is None:
        raise SolidWorksError("APPEARANCE_FAILED", f"CreateRenderMaterial returned null for {p2m}.")
    if not pm(material, "AddEntity", entity, default=False):
        raise SolidWorksError("APPEARANCE_FAILED", "IRenderMaterial.AddEntity refused the target.")
    id1, id2 = byref_int(), byref_int()
    report = compat.invoke_bool(
        extension,
        [("AddDisplayStateSpecificRenderMaterial", (material, THIS_DISPLAY_STATE, nothing(), id1, id2))],
    )
    if not report.ok:
        raise SolidWorksError(
            "APPEARANCE_FAILED",
            "AddDisplayStateSpecificRenderMaterial failed.",
            {"attempts": report.diagnostic()},
        )
    compat.invoke_any(doc, [("GraphicsRedraw2", ())])
    return {
        "action": "apply",
        "target": kind,
        "p2m": p2m,
        "material_ids": [id1.value, id2.value],
        "api": report.signature,
        "verification": "live-verified on 2023",
    }


def _material_files(doc) -> list[str]:
    return [str(pm(m, "FileName", default="") or "") for m in _render_materials(doc)]


def _matches(file_name: str, p2m: str) -> bool:
    return not p2m or os.path.basename(file_name).lower() == os.path.basename(p2m).lower()


def _remove_appearance(doc, kind: str, entity, p2m: str | None) -> dict:
    extension = pm(doc, "Extension")
    if p2m is not None:
        wanted = [f for f in _material_files(doc) if _matches(f, p2m)]
        for material in _render_materials(doc):
            if not _matches(str(pm(material, "FileName", default="") or ""), p2m):
                continue
            id1, id2 = byref_int(), byref_int()
            compat.invoke_any(material, [("GetMaterialIds", (id1, id2))])
            # Both parameters are VARIANTs, so pywin32's attribute lookup invokes the
            # member with none and pm would return that False (2023). The ids are
            # integer arrays: a VT_DISPATCH array could not even be converted.
            try:
                compat.call_method(
                    extension,
                    "DeleteDisplayStateSpecificRenderMaterial",
                    compat.int_array([id1.value]),
                    compat.int_array([id2.value]),
                )
            except Exception:  # noqa: BLE001 - verified by reading the list back
                pass
        note = None
        left = [f for f in _material_files(doc) if _matches(f, p2m)]
        if left and kind == "component":
            # Live on 2023 DeleteDisplayStateSpecificRenderMaterial returned true for a
            # component's .p2m and left it in place (also after rebuild and reopen).
            # IComponent2.RemoveMaterialProperty2 removes it, with the component colour.
            pm(entity, "RemoveMaterialProperty2", enums.THIS_CONFIGURATION, nothing(), default=False)
            note = "RemoveMaterialProperty2 removed every appearance of the component, its colour included."
            left = [f for f in _material_files(doc) if _matches(f, p2m)]
        removed = [f for f in wanted if f not in left]
        if left:
            raise SolidWorksError(
                "APPEARANCE_FAILED",
                "Some appearances are still listed after removal.",
                {"removed": removed, "still_listed": left},
            )
        result = {
            "action": "remove",
            "removed_render_materials": removed,
            "verification": "live-verified on 2023",
        }
        if note:
            result["note"] = note
        return result
    if kind == "part":
        ok = pm(extension, "RemoveMaterialProperty", enums.THIS_CONFIGURATION, nothing(), default=False)
        api = "IModelDocExtension.RemoveMaterialProperty"
    else:
        if not _read_color(doc, kind, entity):
            return {"action": "remove", "target": kind, "removed": False, "note": "No colour was set."}
        # IFace2/IFeature/IComponent2.RemoveMaterialProperty2, IBody2.RemoveMaterialProperty.
        member = "RemoveMaterialProperty" if kind == "body" else "RemoveMaterialProperty2"
        try:
            ok = compat.call_method(entity, member, enums.THIS_CONFIGURATION, nothing())
        except Exception:  # noqa: BLE001 - reported below
            ok = False
        api = f"{member} on the {kind}"
    if not ok:
        raise SolidWorksError("APPEARANCE_FAILED", f"{api} returned false.")
    compat.invoke_any(doc, [("GraphicsRedraw2", ())])
    color = _read_color(doc, kind, entity)
    if kind != "part" and color:
        raise SolidWorksError(
            "APPEARANCE_FAILED", f"{api} returned true, but the colour is still set.", {"color": color[:3]}
        )
    return {
        "action": "remove",
        "target": kind,
        "removed": True,
        "api": api,
        "verification": "live-verified on 2023",
    }


def _as_selected(doc, entity):
    """Select ``entity`` and return it as the selection manager does; the caller clears.

    Live on 2023 CopyAppearance/PasteAppearance returned true but changed nothing
    unless the entity was selected while they ran, and taken from
    ``GetSelectedObject6`` (as in the API Help's example).
    """
    if entity is doc or not compat.is_com_object(entity):
        return entity
    compat.invoke_any(doc, [("ClearSelection2", (True,))])
    report = compat.invoke_bool(
        entity,
        [("Select4", (False, nothing())), ("Select2", (False, 0)), ("Select", (False,))],
    )
    if not report.ok:
        return entity
    manager = pm(doc, "SelectionManager", default=None)
    selected = pm(manager, "GetSelectedObject6", 1, -1, default=None) if manager is not None else None
    # Left selected: the copy or paste only took while the entity was still selected.
    return selected if selected is not None else entity


def _copy_paste(session, doc, verb: str, kind: str, entity) -> dict:
    app = session.app
    original = entity
    entity = _as_selected(doc, entity)
    # Invoked by dispatch id: the entity parameter is a VARIANT, so pywin32's attribute
    # lookup would call the member with no arguments, and pm would return that result
    # (live on 2023: true, with nothing copied or pasted).
    args = "CopyAppearance" if verb == "copy" else "PasteAppearance"
    call_args = (entity,) if verb == "copy" else (entity, APPEARANCE_TARGETS[kind])
    try:
        ok = compat.call_method(app, args, *call_args)
    except Exception:  # noqa: BLE001 - reported below
        ok = False
    finally:
        compat.invoke_any(doc, [("ClearSelection2", (True,))])
    if not ok:
        raise SolidWorksError(
            "APPEARANCE_FAILED",
            f"ISldWorks.{args} returned false.",
            {"hint": "Copy an appearance first; CopyAppearance and PasteAppearance need SOLIDWORKS 2013+."},
        )
    result = {
        "action": verb,
        "target": kind,
        "api": f"ISldWorks.{args}",
        "verification": "live-verified on 2023",
    }
    if verb == "paste":
        compat.invoke_any(doc, [("GraphicsRedraw2", ())])
        result["read_back"] = _read_appearance(doc, kind, original)
    return result


# ---------------------------------------------------------------------------
# Scene, lights, cameras, display states
# ---------------------------------------------------------------------------

SCENE_ELEMENTS = {
    "scene": {"read", "update", "apply_file"},
    "light": {"list", "add", "delete"},
    "camera": {"list", "add", "update"},
    "display_state": {"list", "create", "apply", "delete", "rename"},
}

_BACKGROUNDS = {"none": 0, "plain": 1, "graduated": 2, "image": 3, "environment": 4, "color": 5}
_FLOOR_ALIGN = {"view": 0, "xy": 1, "yz": 2, "zx": 3}
_SCENE_FIELDS = {
    "background_type": ("BackgroundType", "choice", _BACKGROUNDS),
    "background_top_color": ("BackgroundTopGradientColor", "color", None),
    "background_bottom_color": ("BackgroundBottomGradientColor", "color", None),
    "background_image": ("BackgroundImage", "str", None),
    "environment_image": ("BackgroundEnvImage", "str", None),
    "environment_rotation": ("EnvironmentRotation", "number", None),
    "floor_alignment": ("FloorAlignment", "choice", _FLOOR_ALIGN),
    "floor_offset": ("FloorOffset", "number", None),
    "floor_width": ("FloorWidth", "number", None),
    "floor_depth": ("FloorDepth", "number", None),
    "floor_rotation": ("FloorRotation", "number", None),
    "floor_reflections": ("FloorReflections", "bool", None),
    "floor_shadows": ("FloorShadows", "bool", None),
    "floor_auto_size": ("FloorAutoSize", "bool", None),
}
_LIGHT_TYPES = {"ambient": 1, "spot": 2, "point": 3, "directional": 4}


def scene(
    session: SolidWorksSession,
    element: str,
    action: str,
    *,
    name: str | None = None,
    new_name: str | None = None,
    settings: dict | None = None,
    file_path: str | None = None,
    unit: str | None = None,
    converter: units.UnitConverter | None = None,
) -> dict:
    """Read and change the scene, lights, cameras and display states."""
    doc = session.require_doc("PART", "ASSEMBLY")
    converter = converter or units.UnitConverter(session.config.default_unit)
    kind = one_of(element, "element", set(SCENE_ELEMENTS))
    verb = one_of(action, "action", SCENE_ELEMENTS[kind])
    if kind == "scene":
        return _scene(doc, verb, settings, file_path)
    if kind == "light":
        return _light(doc, verb, name, settings)
    if kind == "camera":
        return _camera(doc, verb, name, settings, converter, unit)
    return _display_state(doc, verb, name, new_name)


def _scene_object(doc):
    swscene = pm(_active_configuration(doc), "GetScene", default=None)
    if swscene is None:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "IConfiguration.GetScene returned null (ISwScene needs SOLIDWORKS 2015+).",
        )
    return swscene


def _scene_value(field, value):
    _prop, kind, choices = field
    if value is None:
        return None
    if kind == "choice":
        names = {v: k for k, v in choices.items()}
        return names.get(value, value)
    if kind == "color":
        return _color_from_ref(value)
    return value


def _scene(doc, verb: str, settings, file_path) -> dict:
    if verb == "apply_file":
        require(file_path, "file_path", hint="A .p2s scene file.")
        if not os.path.isfile(file_path):
            raise ToolError("FILE_NOT_FOUND", f"Scene file not found: {file_path}")
        ok = pm(pm(doc, "Extension"), "InsertScene", file_path, default=False)
        if not ok:
            raise SolidWorksError("SCENE_FAILED", "InsertScene returned false (RealView must be on).")
        return {
            "element": "scene",
            "action": verb,
            "file": file_path,
            "verification": "live-verified on 2023",
        }

    swscene = _scene_object(doc)
    if verb == "read":
        return {
            "element": "scene",
            "action": verb,
            "settings": {
                key: _scene_value(field, pm(swscene, field[0], default=None))
                for key, field in _SCENE_FIELDS.items()
            },
        }
    given = _settings(settings, _SCENE_FIELDS, "scene")
    if not given:
        raise ToolError("MISSING_PARAMETER", "update needs settings.", hint=", ".join(sorted(_SCENE_FIELDS)))
    values = {}
    for key, value in given.items():
        prop, kind, choices = _SCENE_FIELDS[key]
        if kind == "choice":
            values[prop] = choices[one_of(value, f"settings.{key}", set(choices))]
        elif kind == "color":
            values[prop] = _colorref(value, f"settings.{key}")
        elif kind == "bool":
            if not isinstance(value, bool):
                raise ToolError("INVALID_PARAMETER", f"settings.{key} must be true or false.")
            values[prop] = value
        elif kind == "number":
            values[prop] = float(value)
        else:
            values[prop] = str(value)
    failed = _set_and_check(
        swscene, values, "ISwScene", commit=lambda: bool(pm(swscene, "Modify", default=False))
    )
    if "ISwScene.Modify" in failed:
        raise SolidWorksError("SCENE_FAILED", "ISwScene.Modify returned false; the changes were not applied.")
    if failed:
        raise SolidWorksError(
            "SCENE_FAILED",
            "Some scene settings did not take.",
            {
                "failed": failed,
                "note": "On 2023 FloorShadows=True reads back False after Modify; it can be turned off, "
                "not on, through the API.",
            }
            if "FloorShadows" in failed
            else {"failed": failed},
        )
    return {
        "element": "scene",
        "action": verb,
        "updated": sorted(given),
        "verification": "live-verified on 2023",
    }


def _lights(doc) -> list[dict]:
    count = pm(doc, "GetLightSourceCount", default=0) or 0
    lights = []
    for light_id in range(int(count)):
        lights.append(
            {
                "id": light_id,
                "name": pm(doc, "GetLightSourceName", light_id, default=None),
                "user_name": pm(doc, "LightSourceUserName", light_id, default=None),
            }
        )
    return lights


def _light(doc, verb: str, name, settings) -> dict:
    if verb == "list":
        return {"element": "light", "action": verb, "lights": _lights(doc)}
    require(name, "name")
    if verb == "delete":
        match = [light for light in _lights(doc) if name in (light["name"], light["user_name"])]
        if not match:
            raise ToolError("LIGHT_NOT_FOUND", f"No light named '{name}'.", details={"lights": _lights(doc)})
        before = len(_lights(doc))
        compat.invoke_any(doc, [("DeleteLightSource", (match[0]["id"],))])
        if len(_lights(doc)) >= before:
            raise SolidWorksError("LIGHT_FAILED", f"DeleteLightSource did not remove '{name}'.")
        return {"element": "light", "action": verb, "deleted": name, "verification": "live-verified on 2023"}

    table = {"type": "", "color": "", "x": "", "y": "", "z": "", "ambient": "", "diffuse": "", "specular": ""}
    given = _settings(settings, table, "light")
    light_type = one_of(given.get("type", "directional"), "settings.type", set(_LIGHT_TYPES))
    before = len(_lights(doc))
    if (
        not pm(doc, "AddLightSource", name, _LIGHT_TYPES[light_type], name, default=False)
        or len(_lights(doc)) <= before
    ):
        raise SolidWorksError("LIGHT_FAILED", "AddLightSource did not add a light.")
    applied = False
    if light_type == "directional" and any(k in given for k in ("x", "y", "z", "color")):
        applied = bool(
            pm(
                doc,
                "SetDirectionLightProperties",
                name,
                float(given.get("ambient", 0.0)),
                float(given.get("diffuse", 0.7)),
                float(given.get("specular", 0.3)),
                _colorref(given.get("color", [255, 255, 255]), "settings.color"),
                True,
                False,
                float(given.get("x", 0.0)),
                float(given.get("y", 0.0)),
                float(given.get("z", 1.0)),
                default=False,
            )
        )
    return {
        "element": "light",
        "action": verb,
        "name": name,
        "type": light_type,
        "properties_applied": applied,
        "verification": "live-verified on 2023 (the id is the light's 0-based index)",
    }


def _cameras(doc) -> list:
    extension = pm(doc, "Extension")
    count = pm(extension, "GetCameraCount", default=0) or 0
    return [pm(extension, "GetCameraById", i, default=None) for i in range(int(count))]


def _camera(doc, verb: str, name, settings, converter, unit) -> dict:
    if verb == "list":
        return {
            "element": "camera",
            "action": verb,
            "cameras": [
                {
                    "id": i,
                    "type": pm(cam, "Type", default=None),
                    "field_of_view_deg": _deg(pm(cam, "FieldOfViewAngle", default=None)),
                }
                for i, cam in enumerate(_cameras(doc))
                if cam is not None
            ],
        }
    table = {"type": "", "position": "", "id": "", "field_of_view": ""}
    given = _settings(settings, table, "camera")
    if "field_of_view" in given:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "ICamera.FieldOfViewAngle is read-only in the SolidWorks API (Set is not implemented).",
            hint="Change the field of view in the camera PropertyManager.",
        )
    extension = pm(doc, "Extension")
    if verb == "add":
        camera = pm(extension, "InsertCamera", default=None)
        if camera is None:
            raise SolidWorksError("CAMERA_FAILED", "InsertCamera returned null.")
    else:
        cameras = _cameras(doc)
        camera_id = given.get("id")
        if not isinstance(camera_id, int) or not 0 <= camera_id < len(cameras):
            raise ToolError("INVALID_PARAMETER", f"settings.id must be a camera id 0-{len(cameras) - 1}.")
        camera = cameras[camera_id]
    if "type" in given:
        camera_types = {"aimed": enums.CAMERA_TYPE_AIMED, "floating": enums.CAMERA_TYPE_FLOATING}
        camera.Type = camera_types[one_of(given["type"], "settings.type", set(camera_types))]
    if "position" in given:
        position = given["position"]
        if not isinstance(position, (list, tuple)) or len(position) != 3:
            raise ToolError("INVALID_PARAMETER", "settings.position must be [x, y, z].")
        point = converter.points_to_meters(position, unit)
        camera.PositionType = enums.CAMERA_POSITION_CARTESIAN
        compat.call_method(camera, "SetPositionCartesian", *point)
        result_position = _check_camera_position(camera, point)
    result = {
        "element": "camera",
        "action": verb,
        "count": len(_cameras(doc)),
        "verification": "live-verified on 2023",
    }
    if "position" in given:
        result["position"] = result_position
    return result


def _camera_spherical(camera) -> list[float] | None:
    """``ICamera.GetPositionSpherical`` (three ByRef doubles): distance, longitude, latitude."""
    if vtable.is_com(camera):
        if not vtable.available():
            return None
        refs = vtable.call_with_refs(camera, "ICamera", "GetPositionSpherical", vtable.METHOD, 0.0, 0.0, 0.0)[
            1
        ]
    else:
        refs = camera.GetPositionSpherical()
    return [float(v) for v in refs] if refs and len(refs) == 3 else None


def _check_camera_position(camera, point) -> dict:
    """Compare the camera's spherical read-back with the position asked for.

    Live on 2023 GetPositionCartesian and GetViewVector kept returning the camera's
    first position after SetPositionCartesian, while GetPositionSpherical changed to
    the new point relative to the target (and kept it through save and reopen):
    distance L, longitude atan2(dx, dz) and latitude asin(dy / L).
    """
    target = compat.as_floats(pm(pm(camera, "TargetPointPosition", default=None), "ArrayData", default=None))
    spherical = _camera_spherical(camera)
    if len(target) != 3 or spherical is None:
        return {
            "set": [round(v, 9) for v in point],
            "read_back": None,
            "note": "The position could not be read back.",
        }
    dx, dy, dz = (p - t for p, t in zip(point, target, strict=True))
    distance = math.sqrt(dx * dx + dy * dy + dz * dz)
    expected = [distance, math.atan2(dx, dz), math.asin(dy / distance) if distance else 0.0]
    if any(abs(a - b) > 1e-6 for a, b in zip(spherical, expected, strict=True)):
        raise SolidWorksError(
            "CAMERA_FAILED",
            "SetPositionCartesian did not move the camera to the requested point.",
            {
                "requested_spherical": [round(v, 9) for v in expected],
                "read_back_spherical": [round(v, 9) for v in spherical],
            },
        )
    return {
        "set": [round(v, 9) for v in point],
        "target": [round(v, 9) for v in target],
        "distance_from_target": round(distance, 9),
        "longitude_deg": round(math.degrees(spherical[1]), 6),
        "latitude_deg": round(math.degrees(spherical[2]), 6),
    }


def _deg(value):
    try:
        return round(units.rad_to_deg(float(value)), 4)
    except (TypeError, ValueError):
        return None


def _display_state(doc, verb: str, name, new_name) -> dict:
    config = _active_configuration(doc)
    states = [str(s) for s in compat.as_list(pm(config, "GetDisplayStates", default=None))]
    if verb == "list":
        return {
            "element": "display_state",
            "action": verb,
            "active": states[0] if states else None,
            "states": states,
        }
    require(name, "name")
    if verb != "create" and name not in states:
        raise ToolError("DISPLAY_STATE_NOT_FOUND", f"No display state '{name}'.", details={"states": states})
    if verb == "create":
        report = compat.invoke_bool(config, [("CreateDisplayState", (name,))])
    elif verb == "apply":
        report = compat.invoke_bool(config, [("ApplyDisplayState", (name,))])
    elif verb == "delete":
        report = compat.invoke_bool(config, [("DeleteDisplayState", (name,))])
    else:
        require(new_name, "new_name")
        report = compat.invoke_bool(config, [("RenameDisplayState", (name, new_name))])
    if not report.ok:
        raise SolidWorksError(
            "DISPLAY_STATE_FAILED", f"{verb} '{name}' failed.", {"attempts": report.diagnostic()}
        )
    return {
        "element": "display_state",
        "action": verb,
        "name": new_name if verb == "rename" else name,
        "states": [str(s) for s in compat.as_list(pm(config, "GetDisplayStates", default=None))],
        "verification": "live-verified on 2023",
    }


# ---------------------------------------------------------------------------
# Decals
# ---------------------------------------------------------------------------

DECAL_ACTIONS = {"create", "list", "read", "update", "delete"}
_MASKS = {"none": 0, "image": 1, "selective_color": 2, "image_alpha": 3}


def decal(
    session: SolidWorksSession,
    action: str,
    *,
    decal_id: int | None = None,
    image: str | None = None,
    face_indices: list | None = None,
    settings: dict | None = None,
) -> dict:
    """Create, list, read, update and delete decals on the active part."""
    doc = session.require_doc("PART", "ASSEMBLY")
    verb = one_of(action, "action", DECAL_ACTIONS)
    extension = pm(doc, "Extension")
    if verb == "list":
        return {
            "action": verb,
            "decals": [_describe_decal(d) for d in compat.as_list(pm(extension, "GetDecals", default=None))],
        }
    if verb == "create":
        return _create_decal(doc, extension, image, face_indices, settings)

    if not isinstance(decal_id, int):
        raise ToolError(
            "MISSING_PARAMETER", "decal_id is required.", hint="decal(action='list') lists the ids."
        )
    item = _find_decal(doc, extension, decal_id)
    if item is None:
        raise ToolError("DECAL_NOT_FOUND", f"No decal with id {decal_id}.")
    if verb == "read":
        return {"action": verb, **_describe_decal(item)}
    if verb == "delete":
        if not pm(extension, "DeleteDecal", decal_id, True, default=False):
            raise SolidWorksError("DECAL_FAILED", f"DeleteDecal({decal_id}) returned false.")
        return {"action": verb, "deleted": decal_id, "verification": "live-verified on 2023"}
    values = _decal_values(settings)
    if not values:
        raise ToolError("MISSING_PARAMETER", "update needs settings.")
    failed = _set_and_check(item, values, "IDecal")
    compat.invoke_any(doc, [("GraphicsRedraw2", ())])
    if failed:
        raise SolidWorksError("DECAL_FAILED", "Some decal settings did not take.", {"failed": failed})
    return {
        "action": verb,
        "decal_id": decal_id,
        "updated": sorted(settings),
        "verification": "live-verified on 2023 (persists across save and reopen)",
    }


_DECAL_FIELDS = {
    "hidden": "Hidden",
    "mask_type": "MaskType",
    "mask_file": "MaskFilename",
    "mask_invert": "MaskInvert",
}


def _decal_values(settings) -> dict:
    given = _settings(settings, _DECAL_FIELDS, "decal")
    values = {}
    for key, value in given.items():
        if key == "mask_type":
            values["MaskType"] = _MASKS[one_of(value, "settings.mask_type", set(_MASKS))]
        elif key == "mask_file":
            values["MaskFilename"] = str(value)
        else:
            if not isinstance(value, bool):
                raise ToolError("INVALID_PARAMETER", f"settings.{key} must be true or false.")
            values[_DECAL_FIELDS[key]] = value
    return values


def _find_decal(doc, extension, decal_id: int):
    """The decal with ``decal_id``. ``GetDecal(id, "")`` returned null on 2023: it needs a
    configuration name, so the decals are searched by ``DecalID`` first."""
    for item in compat.as_list(pm(extension, "GetDecals", default=None)):
        if pm(item, "DecalID", default=None) == decal_id:
            return item
    config = pm(pm(doc, "ConfigurationManager", default=None), "ActiveConfiguration", default=None)
    name = pm(config, "Name", default="") if config is not None else ""
    return pm(extension, "GetDecal", decal_id, name, default=None)


def _decal_image(item):
    """The decal's image, from IRenderMaterial.TextureFilename (vtable; see _create_decal)."""
    try:
        return vtable.call(item, "IRenderMaterial", "TextureFilename", vtable.GET)
    except Exception:  # noqa: BLE001 - informational
        return pm(item, "TextureFilename", default=None)


def _describe_decal(item) -> dict:
    masks = {v: k for k, v in _MASKS.items()}
    mask = pm(item, "MaskType", default=None)
    return {
        "decal_id": pm(item, "DecalID", default=None),
        "image": _decal_image(item),
        "hidden": pm(item, "Hidden", default=None),
        "mask_type": masks.get(mask, mask),
    }


def _create_decal(doc, extension, image, face_indices, settings) -> dict:
    require(image, "image", hint="The decal image file.")
    if not os.path.isfile(image):
        raise ToolError("FILE_NOT_FOUND", f"Decal image not found: {image}")
    faces = selection.flatten_faces(doc)
    indices = list(face_indices or [])
    if not indices or any(not isinstance(i, int) or not 0 <= i < len(faces) for i in indices):
        raise ToolError("INVALID_PARAMETER", f"face_indices must be face indices 0-{len(faces) - 1}.")
    if vtable.is_com(extension) and not vtable.available():
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "A decal's image and faces are set through IRenderMaterial, which needs vtable calls, "
            "and raw interface pointers could not be read from this pywin32 build. No decal was added.",
            hint="decal(list|read|update|delete) still act on existing decals.",
        )
    item = pm(extension, "CreateDecal", default=None)
    if item is None:
        raise SolidWorksError("DECAL_FAILED", "CreateDecal returned null.")
    # The decal is also an IRenderMaterial; the official example sets the image,
    # mapping and faces through those members after a cast. Through IDispatch the
    # decal knows only the IDecal names (SolidWorks shares one IDispatch per
    # object), so these go through the dual interface's vtable (com/vtable.py).
    try:
        render_material = vtable.query(item, "IRenderMaterial")
        vtable.call(render_material, "IRenderMaterial", "TextureFilename", vtable.PUT, image)
        read_back = vtable.call(render_material, "IRenderMaterial", "TextureFilename", vtable.GET)
        if os.path.normcase(str(read_back or "")) != os.path.normcase(image):
            raise SolidWorksError(
                "DECAL_FAILED", "The decal image did not take.", {"image": image, "read_back": read_back}
            )
        vtable.call(render_material, "IRenderMaterial", "MappingType", vtable.PUT, 0)
        vtable.call(render_material, "IRenderMaterial", "FitWidth", vtable.PUT, True)
        for index in indices:
            if not vtable.call(render_material, "IRenderMaterial", "AddEntity", vtable.METHOD, faces[index]):
                raise SolidWorksError("DECAL_FAILED", f"AddEntity refused face {index}.")
    except vtable.VTableError as exc:
        raise SolidWorksError("DECAL_FAILED", f"Setting the decal's image or faces failed: {exc}.") from None
    for prop, value in _decal_values(settings).items():
        setattr(item, prop, value)
    added, refs = vtable.call_with_refs(extension, "IModelDocExtension", "AddDecal", vtable.METHOD, item, 0)
    if not added:
        raise SolidWorksError("DECAL_FAILED", "AddDecal returned false.")
    compat.invoke_any(doc, [("GraphicsRedraw2", ())])
    new_id = refs[0] if refs else pm(item, "DecalID", default=None)
    return {
        "action": "create",
        "decal_id": new_id,
        "image": image,
        "faces": indices,
        "decals": len(compat.as_list(pm(extension, "GetDecals", default=None))),
        "api": "CreateDecal + IRenderMaterial (vtable) + AddDecal (vtable)",
        "verification": "live-verified on 2023",
    }


# ---------------------------------------------------------------------------
# Render (PhotoView 360)
# ---------------------------------------------------------------------------

RENDER_ACTIONS = {"get_settings", "configure", "preview", "final", "status", "cancel"}
_FORMATS = {"targa": 1, "bmp": 2, "hdr": 3, "jpeg": 7, "png": 8, "tif": 11, "exr": 14}
_QUALITY = {"good": 0, "better": 1, "best": 2, "maximum": 3}
_RENDER_FIELDS = {
    "width": ("ImageWidth", "int", None),
    "height": ("ImageHeight", "int", None),
    "format": ("ImageFormat", "choice", _FORMATS),
    "preview_quality": ("PreviewRenderQuality", "choice", _QUALITY),
    "final_quality": ("FinalRenderQuality", "choice", _QUALITY),
    "default_image_path": ("DefaultImagePath", "str", None),
    "reflections": ("NumberOfReflections", "int", None),
    "refractions": ("NumberOfRefractions", "int", None),
}

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def renderer(session):
    """The PhotoView 360 renderer, or a coded error saying why it is missing."""
    value = pm(session.app, "GetRayTraceRenderer", 1, default=None)  # swPhotoView
    if value is None:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "No PhotoView 360 renderer. PhotoView 360's last supported release is SOLIDWORKS 2023 SP5; "
            "on 2018-2023 the PhotoView 360 add-in must be loaded and a Premium licence is required.",
            hint="On 2024+ use SOLIDWORKS Visualize, which has no COM API here. On 2018-2023, load "
            "the add-in (add_addin) and retry.",
        )
    return value


def render(
    session: SolidWorksSession,
    action: str,
    *,
    settings: dict | None = None,
    output_path: str | None = None,
    width: int = 0,
    height: int = 0,
) -> dict:
    """Run on the STA thread. ``status`` and file-job ``cancel`` go through
    :func:`job_status` / :func:`cancel_job` instead, which never touch COM."""
    verb = one_of(action, "action", RENDER_ACTIONS - {"status"})
    session.require_doc("PART", "ASSEMBLY")
    ray = renderer(session)
    options = pm(ray, "RayTraceRendererOptions", default=None)

    if verb == "get_settings":
        return {"action": verb, "settings": _render_settings(options)}
    if verb == "configure":
        values = _render_values(settings)
        failed = _set_and_check(options, values, "IRayTraceRendererOptions")
        if failed:
            raise SolidWorksError("RENDER_FAILED", "Some render settings did not take.", {"failed": failed})
        return {"action": verb, "settings": _render_settings(options), "verification": "mock-tested"}
    if verb == "preview":
        if not pm(ray, "DisplayPreviewWindow", default=False):
            raise SolidWorksError("RENDER_FAILED", "DisplayPreviewWindow returned false.")
        return {"action": verb, "verification": "mock-tested"}
    if verb == "cancel":
        if not pm(ray, "AbortFinalRender", default=False):
            raise SolidWorksError(
                "RENDER_FAILED", "AbortFinalRender returned false (no UI final render running?)."
            )
        return {"action": verb, "verification": "mock-tested"}
    if not output_path:
        if not pm(ray, "InvokeFinalRender", default=False):
            raise SolidWorksError("RENDER_FAILED", "InvokeFinalRender returned false.")
        return {"action": verb, "mode": "ui_window", "verification": "mock-tested"}
    return _start_job(session, output_path, int(width), int(height))


def _render_values(settings) -> dict:
    given = _settings(settings, _RENDER_FIELDS, "render")
    if not given:
        raise ToolError(
            "MISSING_PARAMETER", "configure needs settings.", hint=", ".join(sorted(_RENDER_FIELDS))
        )
    values = {}
    for key, value in given.items():
        prop, kind, choices = _RENDER_FIELDS[key]
        if kind == "choice":
            values[prop] = choices[one_of(value, f"settings.{key}", set(choices))]
        elif kind == "int":
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ToolError("INVALID_PARAMETER", f"settings.{key} must be a non-negative whole number.")
            values[prop] = value
        else:
            values[prop] = str(value)
    return values


def _render_settings(options) -> dict:
    out = {}
    for key, (prop, kind, choices) in _RENDER_FIELDS.items():
        value = pm(options, prop, default=None) if options is not None else None
        if kind == "choice" and value is not None:
            value = {v: k for k, v in choices.items()}.get(value, value)
        out[key] = value
    return out


def _render_to_file(session, path: str, width: int, height: int) -> bool:
    ray = renderer(session)
    try:
        return bool(ray.RenderToFile(path, width, height))
    finally:
        compat.invoke_any(ray, [("CloseRayTraceRender", ())])


def _start_job(session, output_path: str, width: int, height: int) -> dict:
    folder = os.path.dirname(os.path.abspath(output_path))
    if not os.path.isdir(folder):
        raise ToolError("INVALID_PARAMETER", f"The output folder does not exist: {folder}")
    job_id = uuid.uuid4().hex[:12]
    future = session.com.submit(_render_to_file, session, output_path, width, height)
    with _jobs_lock:
        _jobs[job_id] = {"future": future, "path": output_path, "started": time.time()}
    return {
        "action": "final",
        "mode": "file",
        "job_id": job_id,
        "output_path": output_path,
        "status": "running",
        "hint": f"render(action='status', job_id='{job_id}'). Other SolidWorks tools wait until it finishes.",
    }


def job_status(job_id: str | None) -> dict:
    """A render job's state, from its future and the output file. Never touches COM."""
    with _jobs_lock:
        job = _jobs.get(job_id or "")
    if job is None:
        raise ToolError("JOB_NOT_FOUND", f"No render job '{job_id}'.", details={"jobs": sorted(_jobs)})
    future: concurrent.futures.Future = job["future"]
    path = job["path"]
    exists = os.path.isfile(path)
    result: dict = {
        "action": "status",
        "job_id": job_id,
        "output_path": path,
        "elapsed_s": round(time.time() - job["started"], 1),
    }
    if not future.done():
        result["status"] = "running"
        return result
    error = future.exception()
    if error is not None:
        result.update(status="failed", error=f"{type(error).__name__}: {error}")
    elif future.result() and exists:
        result.update(status="done", bytes=os.path.getsize(path))
    else:
        result.update(status="failed", error="RenderToFile returned false or wrote no file.")
    return result


def cancel_job(job_id: str) -> dict:
    with _jobs_lock:
        job = _jobs.get(job_id)
    if job is None:
        raise ToolError("JOB_NOT_FOUND", f"No render job '{job_id}'.")
    if job["future"].cancel():
        return {"action": "cancel", "job_id": job_id, "status": "cancelled_before_start"}
    raise ToolError(
        "UNSUPPORTED_CAPABILITY",
        "A RenderToFile job cannot be aborted once it has started: it occupies the SolidWorks STA "
        "thread, and AbortFinalRender only stops renders started in the UI window.",
        hint="Wait for render(action='status') to report done, or stop it in SolidWorks.",
    )
