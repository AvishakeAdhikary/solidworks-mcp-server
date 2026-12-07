"""Exploded views of the active assembly: create, list, inspect, steps, show, collapse.

API routes (SolidWorks 2025 API Help):

* ``IAssemblyDoc.CreateExplodedView()`` (2013), ``ShowExploded2(show, name)`` (2013),
  ``GetExplodedViewNames2(config)`` / ``GetExplodedViewCount2(config)`` (2017),
  ``ViewCollapseAssembly()``.
* ``IConfiguration.AddExplodeStep2(dist, dirIndex, reverseDir, angle, rotAxisIndex,
  reverseAngle, rotateAboutOrigin, autoSpace, out error)`` (2018) acts on the shown
  exploded view. Components are pre-selected with mark 1, a direction entity
  with mark 2 and an optional rotation axis with mark 32. It clears the selection.
* ``DeleteExplodeStep(name)``, ``GetExplodeStep(index)``,
  ``GetNumberOfExplodeSteps()``; ``IExplodeStep`` properties (ExplodeDistance,
  RotationAngle, ReverseTranslationDirection, ...).

Limits, stated rather than papered over:

* There is **no DeleteExplodedView**. ``delete`` removes every step and reports
  that the empty view remains.
* ``add_step`` takes its direction from a selected entity (mark 2) and passes
  ``swExplodeDirectionIndex_Unknown`` (-1), so the index does not compete with the
  entity: the 2023 type library has 0 = X axis, and passing 0 moved components
  along X whatever the entity said.
* ``modify_step`` sets the ``IExplodeStep`` properties and reads every value back.
  Live on 2023 a new distance moved the component and survived save and reopen.
* ``CreateExplodedView`` on 2023 adds a "Chain1" step of its own (0 mm, every
  component); ``inspect`` lists it like any other step.
"""

from __future__ import annotations

from ..com import compat, enums, selection
from ..com.compat import byref_int, nothing, pm
from ..com.connection import SolidWorksError, SolidWorksSession
from ..util import units
from ..util.result import ToolError, one_of, require

ACTIONS = {
    "create",
    "list",
    "inspect",
    "add_step",
    "modify_step",
    "delete_step",
    "delete",
    "show",
    "collapse",
}


def exploded_view(
    session: SolidWorksSession,
    action: str,
    *,
    name: str | None = None,
    configuration: str | None = None,
    components: list | None = None,
    direction: dict | None = None,
    distance: float | None = None,
    angle: float = 0.0,
    reverse: bool = False,
    step: str | None = None,
    parameters: dict | None = None,
    unit: str | None = None,
    converter: units.UnitConverter | None = None,
) -> dict:
    """Create, read, update and delete exploded views and their steps.

    Args:
        action: ``create``, ``list``, ``inspect`` (the steps of view ``name``),
            ``add_step``, ``modify_step``, ``delete_step``, ``delete`` (every step of
            ``name``), ``show`` or ``collapse``.
        name: Exploded view name (``list`` reports them). Needed by every action
            except ``create`` and ``list``.
        configuration: Configuration whose views to use; defaults to the active one.
        components: ``add_step``: component instance names to move.
        direction: ``add_step``: the entity giving the direction,
            ``{"component": "Base-1", "kind": "edge"|"face", "index": 4}``.
        distance: ``add_step``: explode distance in ``unit``.
        angle: ``add_step``: rotation angle in degrees (0 = no rotation).
        reverse: ``add_step``: reverse the translation direction.
        step: Step name for ``modify_step`` and ``delete_step``.
        parameters: ``modify_step``: any of distance, angle,
            reverse_direction, reverse_rotation.
        unit: Unit for lengths.
    """
    from .assemblies import _assembly

    assembly = _assembly(session)
    converter = converter or units.UnitConverter(session.config.default_unit)
    verb = one_of(action, "action", ACTIONS)
    config_name, config = _configuration(assembly, configuration)

    if verb == "list":
        return {"action": verb, "configuration": config_name, "views": _view_names(assembly, config_name)}
    if verb == "create":
        return _create(assembly, config_name)

    require(name, "name", hint="exploded_view(action='list') names the views.")
    views = _view_names(assembly, config_name)
    if name not in views:
        raise ToolError(
            "EXPLODED_VIEW_NOT_FOUND",
            f"No exploded view '{name}' in configuration '{config_name}'.",
            details={"views": views},
        )

    if verb == "collapse":
        report = compat.invoke_bool(assembly, [("ShowExploded2", (False, name))])
        if not report.ok:
            report = compat.invoke_any(assembly, [("ViewCollapseAssembly", ())])
        return {"action": verb, "view": name, "api": report.signature}

    _show(assembly, name)
    if verb == "show":
        return {"action": verb, "view": name, "steps": len(_steps(config))}
    if verb == "inspect":
        return {
            "action": verb,
            "view": name,
            "configuration": config_name,
            "steps": [_describe(item, converter, unit) for item in _steps(config)],
        }
    if verb == "add_step":
        return _add_step(
            assembly, config, name, components, direction, distance, angle, reverse, converter, unit
        )
    if verb == "modify_step":
        return _modify_step(assembly, config, name, step, parameters, converter, unit)
    if verb == "delete_step":
        require(step, "step", hint="exploded_view(action='inspect') names the steps.")
        _delete_step(config, step)
        return {"action": verb, "view": name, "deleted": step, "steps": len(_steps(config))}

    # delete: no API removes the view itself, so remove every step.
    names = [pm(item, "Name", default=None) for item in _steps(config)]
    for step_name in names:
        _delete_step(config, step_name)
    return {
        "action": verb,
        "view": name,
        "deleted_steps": names,
        "view_remains": True,
        "note": "The SolidWorks API has no DeleteExplodedView: the view is now empty but still "
        "listed. Delete it in the ConfigurationManager to remove it.",
    }


# ---------------------------------------------------------------------------


def _configuration(assembly, wanted: str | None):
    if wanted:
        config = pm(assembly, "GetConfigurationByName", wanted, default=None)
        if config is None:
            raise ToolError("CONFIGURATION_NOT_FOUND", f"No configuration named '{wanted}'.")
        return wanted, config
    manager = pm(assembly, "ConfigurationManager", default=None)
    config = pm(manager, "ActiveConfiguration", default=None) if manager is not None else None
    if config is None:
        raise SolidWorksError("CONFIGURATION_NOT_FOUND", "The active configuration could not be read.")
    return pm(config, "Name", default=""), config


def _view_names(assembly, config_name: str) -> list[str]:
    report = compat.invoke_any(assembly, [("GetExplodedViewNames2", (config_name,))])
    if not report.ok:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "GetExplodedViewNames2 is not available (it needs SOLIDWORKS 2017 or later).",
            details={"attempts": report.diagnostic()},
        )
    return [str(item) for item in compat.as_list(report.value)]


def _create(assembly, config_name: str) -> dict:
    before = set(_view_names(assembly, config_name))
    report = compat.invoke_bool(assembly, [("CreateExplodedView", ())])
    created = [view for view in _view_names(assembly, config_name) if view not in before]
    if not report.ok or not created:
        raise SolidWorksError(
            "EXPLODED_VIEW_FAILED",
            "CreateExplodedView did not add a view.",
            {"attempts": report.diagnostic()},
        )
    return {"action": "create", "view": created[0], "configuration": config_name}


def _show(assembly, name: str) -> None:
    report = compat.invoke_bool(assembly, [("ShowExploded2", (True, name))])
    if not report.ok:
        raise SolidWorksError(
            "EXPLODED_VIEW_FAILED",
            f"ShowExploded2 could not show '{name}'.",
            {"attempts": report.diagnostic()},
        )


def _steps(config) -> list:
    count = pm(config, "GetNumberOfExplodeSteps", default=0)
    try:
        total = int(count or 0)
    except (TypeError, ValueError):
        total = 0
    return [step for step in (pm(config, "GetExplodeStep", i, default=None) for i in range(total)) if step]


def _find_step(config, name: str):
    for item in _steps(config):
        if pm(item, "Name", default=None) == name:
            return item
    return None


def _describe(item, converter, unit) -> dict:
    distance = pm(item, "ExplodeDistance", default=None)
    angle = pm(item, "RotationAngle", default=None)
    count = pm(item, "GetNumOfComponents", default=None)
    return {
        "name": pm(item, "Name", default=None),
        "type": pm(item, "ExplodeStepType", default=None),
        "distance": converter.describe(float(distance), unit) if distance is not None else None,
        "angle_deg": round(units.rad_to_deg(float(angle)), 6) if angle is not None else None,
        "reverse_direction": pm(item, "ReverseTranslationDirection", default=None),
        "reverse_rotation": pm(item, "ReverseRotationDirection", default=None),
        "component_count": count if isinstance(count, int) else None,
    }


def _add_step(assembly, config, view, components, direction, distance, angle, reverse, converter, unit):
    from .assemblies import _component_entity, _component_names, _find_component

    if not components:
        raise ToolError("MISSING_PARAMETER", "add_step needs components (instance names to move).")
    if distance is None:
        raise ToolError("MISSING_PARAMETER", "add_step needs distance.")
    if not isinstance(direction, dict):
        raise ToolError(
            "MISSING_PARAMETER",
            'add_step needs direction, e.g. {"component": "Base-1", "kind": "edge", "index": 4}.',
            hint="The direction always comes from a selected entity: the direction-index enum "
            "values are not confirmed, so none is guessed.",
        )
    targets = []
    for component_name in components:
        component = _find_component(assembly, str(component_name))
        if component is None:
            raise ToolError(
                "COMPONENT_NOT_FOUND",
                f"No component named '{component_name}'.",
                details={"components": _component_names(assembly)},
            )
        targets.append(component)
    entity_kind = one_of(direction.get("kind", "edge"), "direction.kind", {"face", "edge"})
    entity, error = _component_entity(
        assembly,
        require(direction.get("component"), "direction.component"),
        entity_kind,
        int(direction.get("index", -1)),
    )
    if entity is None:
        raise ToolError("ENTITY_NOT_FOUND", f"direction: {error}")

    selection.clear(assembly)
    for offset, component in enumerate(targets):
        if not _select_component(component, assembly, append=offset > 0):
            selection.clear(assembly)
            raise SolidWorksError("SELECTION_FAILED", "A component could not be selected.")
    if not selection.select_entity(entity, append=True, mark=2, doc=assembly):
        selection.clear(assembly)
        raise SolidWorksError("SELECTION_FAILED", "The direction entity could not be selected.")

    before = len(_steps(config))
    error_code = byref_int()
    report = compat.invoke_first(
        config,
        [
            (
                "AddExplodeStep2",
                (
                    converter.to_meters(distance, unit),
                    # Unset, so the direction comes from the mark-2 entity alone.
                    # Index 0 is the X axis and overrode the entity on 2023.
                    enums.EXPLODE_DIRECTION_UNSET,
                    reverse,
                    units.deg_to_rad(angle),
                    enums.EXPLODE_ROTATION_XY_RING,  # RotAxisIndex: the documented default
                    False,
                    False,
                    False,
                    error_code,
                ),
            ),
        ],
    )
    selection.clear(assembly)
    if not report.ok or len(_steps(config)) <= before:
        raise SolidWorksError(
            "EXPLODE_STEP_FAILED",
            f"AddExplodeStep2 added no step (error code {error_code.value}).",
            {"attempts": report.diagnostic(), "error_code": error_code.value},
        )
    return {
        "action": "add_step",
        "view": view,
        "step": pm(report.value, "Name", default=None),
        "steps": len(_steps(config)),
        "api": report.signature,
        "verification": "live-verified on 2023",
    }


def _select_component(component, assembly, append: bool) -> bool:
    """Select ``component`` with mark 1.

    ``CreateSelectData`` takes no arguments, so late-bound pywin32 has already
    invoked it during the attribute lookup: calling the result raised "Member not
    found" on 2023, the select data fell back to None, and ``Select4`` refused it,
    so every ``add_step`` failed with SELECTION_FAILED. ``pm`` handles both bindings.
    """
    manager = pm(assembly, "SelectionManager", default=None)
    data = pm(manager, "CreateSelectData", default=None) if manager is not None else None
    if data is not None:
        try:
            data.Mark = 1
        except Exception:
            data = None
    report = compat.invoke_first(
        component, [("Select4", (append, data if data is not None else nothing(), False))]
    )
    return report.ok and bool(report.value)


_STEP_FIELDS = {
    "distance": ("ExplodeDistance", "length"),
    "angle": ("RotationAngle", "angle"),
    "reverse_direction": ("ReverseTranslationDirection", "bool"),
    "reverse_rotation": ("ReverseRotationDirection", "bool"),
}


def _modify_step(assembly, config, view, step, parameters, converter, unit) -> dict:
    require(step, "step", hint="exploded_view(action='inspect') names the steps.")
    if not isinstance(parameters, dict) or not parameters:
        raise ToolError("MISSING_PARAMETER", "modify_step needs parameters.", hint=", ".join(_STEP_FIELDS))
    unknown = sorted(set(parameters) - set(_STEP_FIELDS))
    if unknown:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown step parameter(s): {', '.join(unknown)}.",
            hint=f"Allowed: {', '.join(_STEP_FIELDS)}.",
        )
    item = _find_step(config, step)
    if item is None:
        raise ToolError("EXPLODE_STEP_NOT_FOUND", f"No step named '{step}' in '{view}'.")

    wanted = {}
    for key, value in parameters.items():
        prop, kind = _STEP_FIELDS[key]
        if kind == "length":
            wanted[prop] = converter.to_meters(float(value), unit)
        elif kind == "angle":
            wanted[prop] = units.deg_to_rad(float(value))
        else:
            if not isinstance(value, bool):
                raise ToolError("INVALID_PARAMETER", f"parameters.{key} must be true or false.")
            wanted[prop] = value
    failed = {}
    for prop, value in wanted.items():
        try:
            setattr(item, prop, value)
        except Exception as exc:
            failed[prop] = compat._short(exc)
    compat.invoke_any(assembly, [("EditRebuild3", ())])
    applied = sorted(
        key
        for key, (prop, _kind) in _STEP_FIELDS.items()
        if prop in wanted and _same(pm(item, prop, default=None), wanted[prop])
    )
    if failed or len(applied) != len(wanted):
        raise SolidWorksError(
            "EXPLODE_STEP_FAILED",
            "Not every step property took effect.",
            {"applied": applied, "failed": failed},
        )
    return {
        "action": "modify_step",
        "view": view,
        "step": step,
        "applied": applied,
        "verification": "live-verified on 2023",
    }


def _same(actual, wanted) -> bool:
    if isinstance(wanted, bool):
        return actual is not None and bool(actual) == wanted
    try:
        return abs(float(actual) - float(wanted)) < 1e-9
    except (TypeError, ValueError):
        return False


def _delete_step(config, step_name: str) -> None:
    report = compat.invoke_bool(config, [("DeleteExplodeStep", (step_name,))])
    if not report.ok:
        raise SolidWorksError(
            "EXPLODE_STEP_FAILED",
            f"DeleteExplodeStep('{step_name}') failed.",
            {"attempts": report.diagnostic()},
        )
