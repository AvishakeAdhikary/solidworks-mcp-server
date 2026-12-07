"""
Sheet-metal features.

This is the module that most needs the STA thread. The reliable modern pattern for
base flange and edge flange is ``CreateDefinition`` -> populate the feature-data
object -> ``CreateFeature``, and feature-data objects do not survive COM
marshalling from an MTA caller: they come back null with no error. That is why the
pure-Python reference project had no sheet-metal support at all, and why this one
does.

The legacy one-shot APIs (``InsertSheetMetalBaseFlange2``) are kept as fallbacks
for older builds, since ``CreateDefinition(swFmBaseFlange)`` is not available
everywhere.
"""

from __future__ import annotations

import logging
import os

from ..com import compat, enums, selection, vtable
from ..com import constants as swconst
from ..com.compat import dispatch_array, nothing, pm
from ..com.connection import SolidWorksError, SolidWorksSession
from ..util import units
from ..util.result import ToolError, one_of, require_positive
from .options import parse_options
from .sketches import read_sketch_plane

logger = logging.getLogger(__name__)

FEATURE_TYPES = {
    "base_flange",
    "edge_flange",
    "edge_flange_sketch",
    "edge_flange_finish",
    "sketched_bend",
    "flat_pattern",
    "fold",
    "hem",
    "miter_flange",
    "swept_flange",
    "tab_and_slot",
    "forming_tool",
    "vent",
}


def sheet_metal_feature(
    session: SolidWorksSession,
    feature_type: str,
    *,
    thickness: float | None = None,
    bend_radius: float | None = None,
    k_factor: float = 0.5,
    reverse_thickness: bool = False,
    symmetric_thickness: bool = False,
    edge_index: int | None = None,
    edge_point: list | None = None,
    flange_length: float | None = None,
    angle: float = 90.0,
    bend_position: str = "material_inside",
    use_default_radius: bool = False,
    flip: bool = False,
    fixed_face_index: int | None = None,
    fixed_point: list | None = None,
    clear_profile: bool = True,
    edge_indices: list | None = None,
    options: dict | None = None,
    unit: str | None = None,
    converter: units.UnitConverter | None = None,
) -> dict:
    """Create or modify sheet-metal geometry on the active part.

    Args:
        feature_type:
            * ``base_flange`` -- convert the active sketch profile into the
              sheet-metal base. Needs ``thickness``.
            * ``edge_flange`` -- add a default-profile flange to an edge. Select it
              with ``edge_index`` (preferred) or ``edge_point``.
            * ``edge_flange_sketch`` -- step 1 of a **custom-profile** flange:
              generate the edge-linked profile sketch, optionally wipe the default
              rectangle, and leave it open for drawing. Returns the sketch's
              measured frame, because SolidWorks chooses that frame and the caller
              must place its 2D coordinates into it.
            * ``edge_flange_finish`` -- step 2: create the flange from the active
              custom profile sketch on the same edge.
            * ``sketched_bend`` -- bend the sheet about the bend line(s) in the
              active sketch. The pre-selected fixed face stays put; pick it with
              ``fixed_face_index`` (preferred) or ``fixed_point``.
            * ``flat_pattern`` -- unfold all bends.
            * ``fold`` -- re-fold (the inverse of ``flat_pattern``).
            * ``hem`` -- hem the edges in ``edge_indices``. ``options``: type
              (open|closed|tear_drop|rolled|double), position (inside|outside),
              reverse, length, gap, angle, radius, miter_gap.
            * ``miter_flange`` -- flange from an open profile sketch along
              ``edge_indices``. ``options``: sketch, gap, trim_side_bends,
              start_offset, end_offset.
            * ``swept_flange`` -- sweep a profile sketch along the path edges in
              ``edge_indices`` (SOLIDWORKS 2021+). ``options``: sketch, reverse,
              material_inside, flatten_along_path.
            * ``tab_and_slot`` -- tabs on one edge, slots in
              ``options.slot_face_index`` (SOLIDWORKS 2019+). ``options``:
              tab_length, tab_height, instances, slot_clearance, start_offset,
              end_offset, reverse.
            * ``forming_tool`` -- place ``options.path`` on ``options.face_index``.
              ``options``: rotation, configuration, link_to_part. Uses ``flip``.
            * ``vent`` -- always ``UNSUPPORTED_CAPABILITY``: the API has no vent
              creation method.
        thickness: Base flange sheet thickness in ``unit``.
        bend_radius: Bend radius in ``unit``. Defaults to the sheet thickness.
        k_factor: Bend-allowance K-factor for the base flange.
        reverse_thickness: Thicken to the opposite side of the sketch plane.
            This also sets the sheet's intrinsic orientation, which downstream
            bend directions fold against -- so when reproducing an existing part,
            match its flag rather than deriving it from face positions.
        symmetric_thickness: Thicken both ways (+/- t/2), mid-plane style.
        edge_index: Attach edge index from ``analyze_model(analysis_type="edges")``.
        edge_point: ``[x, y, z]`` on the attach edge (fallback selection).
        flange_length: Edge flange length in ``unit``.
        angle: Bend angle in degrees.
        bend_position: ``material_inside`` (default), ``material_outside``,
            ``bend_outside``, ``centerline``, or ``bend_sharp``.
        use_default_radius: Use the sheet's default bend radius.
        flip: Reverse the bend direction.
        fixed_face_index: Sketched bend -- the face that must not move.
        fixed_point: ``[x, y, z]`` on the fixed face (fallback selection).
        clear_profile: ``edge_flange_sketch`` only -- wipe the generated default
            rectangle so the caller can draw a custom outline.
        edge_indices: Edge indices for hem, miter flange, swept flange (path) and
            tab and slot (one tab edge).
        options: Per-type settings (see ``feature_type``). Unknown keys are errors.
        unit: Unit for all lengths in this call.
    """
    doc = session.require_doc("PART")
    converter = converter or units.UnitConverter(session.config.default_unit)
    kind = one_of(feature_type, "feature_type", FEATURE_TYPES)
    manager = pm(doc, "FeatureManager", default=None)
    sketch_manager = pm(doc, "SketchManager", default=None)

    if kind == "base_flange":
        return _base_flange(
            session,
            doc,
            manager,
            sketch_manager,
            converter,
            unit,
            thickness,
            bend_radius,
            k_factor,
            reverse_thickness,
            symmetric_thickness,
        )
    if kind == "edge_flange":
        return _edge_flange(
            session,
            doc,
            manager,
            converter,
            unit,
            edge_index,
            edge_point,
            flange_length,
            angle,
            bend_position,
            use_default_radius,
            bend_radius,
        )
    if kind == "edge_flange_sketch":
        return _edge_flange_sketch(
            session,
            doc,
            sketch_manager,
            converter,
            unit,
            edge_index,
            edge_point,
            angle,
            flip,
            clear_profile,
        )
    if kind == "edge_flange_finish":
        return _edge_flange_finish(
            session,
            doc,
            manager,
            sketch_manager,
            converter,
            unit,
            edge_index,
            edge_point,
            angle,
            bend_position,
            use_default_radius,
            bend_radius,
        )
    if kind == "sketched_bend":
        return _sketched_bend(
            session,
            doc,
            manager,
            sketch_manager,
            converter,
            unit,
            angle,
            bend_radius,
            use_default_radius,
            flip,
            bend_position,
            fixed_face_index,
            fixed_point,
        )
    if kind in {"flat_pattern", "fold"}:
        return _set_flat_state(session, doc, flatten=(kind == "flat_pattern"))
    return _new_feature(
        kind,
        doc,
        manager,
        sketch_manager,
        converter,
        unit,
        edge_index,
        edge_indices,
        options,
        thickness,
        bend_radius,
        bend_position,
        use_default_radius,
        flip,
    )


def _new_feature(
    kind,
    doc,
    manager,
    sketch_manager,
    converter,
    unit,
    edge_index,
    edge_indices,
    options,
    thickness,
    bend_radius,
    bend_position,
    use_default_radius,
    flip,
) -> dict:
    """Dispatch the feature types added for SolidWorks 2018-2027 API coverage."""
    if kind == "hem":
        return _hem(doc, manager, converter, unit, edge_indices, edge_index, options)
    if kind == "miter_flange":
        return _miter_flange(
            doc,
            manager,
            sketch_manager,
            converter,
            unit,
            edge_indices,
            edge_index,
            bend_position,
            use_default_radius,
            bend_radius,
            options,
        )
    if kind == "swept_flange":
        return _swept_flange(
            doc,
            manager,
            sketch_manager,
            converter,
            unit,
            edge_indices,
            edge_index,
            thickness,
            bend_radius,
            options,
        )
    if kind == "tab_and_slot":
        return _tab_and_slot(doc, manager, converter, unit, edge_indices, edge_index, options)
    if kind == "forming_tool":
        return _forming_tool(doc, manager, converter, unit, flip, options)
    return _vent()


# ---------------------------------------------------------------------------


def _base_flange(
    session,
    doc,
    manager,
    sketch_manager,
    converter,
    unit,
    thickness,
    bend_radius,
    k_factor,
    reverse_thickness,
    symmetric,
):
    require_positive(thickness, "thickness", hint="The sheet thickness, e.g. thickness=2.")
    thickness_m = converter.to_meters(thickness, unit)
    radius_m = converter.to_meters(bend_radius, unit) if bend_radius else thickness_m

    sketch = pm(sketch_manager, "ActiveSketch", default=None) if sketch_manager else None
    if sketch is None:
        raise ToolError(
            "SKETCH_NOT_ACTIVE",
            "base_flange consumes the active sketch as the blank profile, but no sketch is open.",
            hint="Call create_sketch, draw the closed blank outline, then base_flange.",
        )
    profile_name = compat.feature_name(sketch, default=None)

    # A closed-profile base flange needs the WHOLE contour selected, not one
    # segment: selecting a single segment makes SolidWorks treat it as an open
    # profile, which then requires a non-zero extrude distance and otherwise
    # returns null. Selecting the sketch feature by name selects the contour.
    compat.invoke_any(sketch_manager, [("InsertSketch", (True,))])
    selection.clear(doc)
    if profile_name:
        selection.select_by_id(doc, profile_name, enums.SEL_STRING_SKETCH)

    feature = None
    route = None

    # Preferred: CreateDefinition gives a pre-populated IBaseFlangeFeatureData.
    # This path needs the STA thread; see the module docstring.
    definition = pm(manager, "CreateDefinition", enums.FEATURE_ID_BASE_FLANGE, default=None)
    if definition is not None:
        try:
            definition.OverrideThickness = True
            definition.Thickness = thickness_m
            # Set both flags: on a CLOSED profile the blank is an extrusion and
            # ReverseDirection is what flips its side, while ReverseThickness
            # alone has no effect. Setting both makes open profiles follow too.
            definition.ReverseThickness = reverse_thickness
            definition.ReverseDirection = reverse_thickness
            if symmetric:
                definition.SymmetricThickness = True
            definition.OverrideRadius = True
            definition.BendRadius = radius_m
            definition.OverrideKFactor = True
            definition.KFactor = k_factor
            feature = pm(manager, "CreateFeature", definition, default=None)
            route = "CreateDefinition + CreateFeature"
        except Exception as exc:
            logger.debug("base flange via CreateDefinition failed: %s", exc)

    if feature is None:
        report = compat.invoke_first(
            manager,
            [
                (
                    "InsertSheetMetalBaseFlange2",
                    (
                        thickness_m,
                        reverse_thickness,
                        radius_m,
                        0.0,
                        0.0,
                        False,
                        enums.END_BLIND,
                        enums.END_BLIND,
                        0,
                        # PCBA is an ICustomBendAllowance object, not a K-factor; a
                        # float here is a type mismatch. Nothing = document default.
                        # The K-factor is applied by the CreateDefinition route above.
                        nothing(),
                        True,
                        enums.RELIEF_RECTANGULAR,
                        0.001,
                        0.001,
                        0.5,
                        True,
                        True,
                        True,
                        True,
                    ),
                ),
                # InsertSheetMetalBaseFlange (16 documented args) was called with 10.
            ],
        )
        feature = report.value
        route = report.signature or report.diagnostic()

    if feature is None:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            "The base flange returned null. Check the sketch is a single closed contour, and "
            "that the SolidWorks Sheet Metal capability is available on this install.",
            {"profile_sketch": profile_name, "route": route},
        )

    compat.invoke_any(doc, [("EditRebuild3", ())])
    return {
        "feature": compat.feature_name(feature),
        "feature_type": "base_flange",
        "profile_sketch": profile_name,
        "thickness": converter.describe(thickness_m, unit),
        "bend_radius": converter.describe(radius_m, unit),
        "k_factor": k_factor,
        "reverse_thickness": reverse_thickness,
        "symmetric_thickness": symmetric,
        "api": route,
        "body": selection.body_summary(doc),
    }


def _select_flange_edge(doc, converter, unit, edge_index, edge_point):
    """Resolve the attach edge, index-first. Returns the edge object."""
    if edge_index is not None:
        edge = selection.edge_at_index(doc, int(edge_index))
        if edge is None:
            edges = selection.flatten_edges(doc)
            raise ToolError(
                "EDGE_NOT_FOUND",
                f"edge_index {edge_index} is out of range (the part has {len(edges)} edges).",
                hint="Call analyze_model(analysis_type='edges') for valid indices.",
            )
        selection.clear(doc)
        selection.select_entity(edge, doc=doc)
        return edge

    if not edge_point or len(edge_point) < 3:
        raise ToolError(
            "MISSING_PARAMETER",
            "Provide edge_index (preferred) or edge_point=[x, y, z] for the attach edge.",
            hint="Run analyze_model(analysis_type='edges') and pass the index of the long "
            "boundary edge of a sheet face -- not a thickness edge.",
        )

    x, y, z = converter.points_to_meters(edge_point[:3], unit)
    selection.clear(doc)
    if not selection.select_by_id(doc, "", enums.SEL_STRING_EDGE, x, y, z):
        raise ToolError(
            "EDGE_NOT_FOUND",
            f"No edge found at or near {list(edge_point)}.",
            hint="Prefer edge_index from analyze_model(edges).",
        )
    manager = pm(doc, "SelectionManager", default=None)
    return pm(manager, "GetSelectedObject6", 1, -1, default=None) if manager else None


def _edge_flange(
    session,
    doc,
    manager,
    converter,
    unit,
    edge_index,
    edge_point,
    flange_length,
    angle,
    bend_position,
    use_default_radius,
    bend_radius,
):
    length_m = converter.to_meters(flange_length if flange_length else 20.0, unit)
    angle_rad = units.deg_to_rad(angle)
    position = enums.FLANGE_POS_BY_NAME[one_of(bend_position, "bend_position", set(enums.FLANGE_POS_BY_NAME))]

    edge = _select_flange_edge(doc, converter, unit, edge_index, edge_point)
    if edge is None:
        raise ToolError("EDGE_NOT_FOUND", "The attach edge could not be resolved.")

    # Edge flange is a genuinely two-step API: InsertSketchForEdgeFlange generates
    # the default profile sketch on the edge, then InsertSheetMetalEdgeFlange2
    # consumes the edge plus that sketch. Every one-shot variant returns null or
    # 'SketchNotSpecified' precisely because no profile sketch existed -- the API
    # does not generate one itself.
    profile = pm(doc, "InsertSketchForEdgeFlange", edge, angle_rad, False, default=None)
    if profile is None:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            "InsertSketchForEdgeFlange returned null. The edge must be a straight boundary edge "
            "of a sheet face (a long edge, not a thickness edge).",
        )

    sketch_manager = pm(doc, "SketchManager", default=None)
    if pm(sketch_manager, "ActiveSketch", default=None) is not None:
        compat.invoke_any(sketch_manager, [("InsertSketch", (True,))])

    # Creating and exiting the sketch can clear the selection list; re-select via
    # the entity object so index and coordinate callers behave identically.
    selection.clear(doc)
    selection.select_entity(edge, doc=doc)

    options = (
        enums.EDGE_FLANGE_USE_RELIEF_RATIO
        | enums.EDGE_FLANGE_USE_DEFAULT_RELIEF
        | (enums.EDGE_FLANGE_USE_DEFAULT_RADIUS if use_default_radius else 0)
    )
    radius_m = converter.to_meters(bend_radius, unit) if bend_radius else 0.001

    report = compat.invoke_first(
        manager,
        [
            (
                "InsertSheetMetalEdgeFlange2",
                (
                    dispatch_array([edge]),
                    dispatch_array([profile]),
                    options,
                    angle_rad,
                    radius_m,
                    position,
                    length_m,
                    enums.RELIEF_RECTANGULAR,
                    0.5,
                    0.001,
                    0.001,
                    0,
                    nothing(),
                ),
            ),
            # InsertSheetMetalEdgeFlange (13 documented args) was called with 9.
        ],
    )

    if not report.ok:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            "InsertSheetMetalEdgeFlange2 returned null. Check the edge belongs to a sheet-metal "
            "body and the flange length and angle are achievable.",
            {"attempts": report.diagnostic()},
        )

    feature = report.value
    length_applied = None
    # The flange length comes from the auto-generated profile sketch (a small
    # default), NOT from the length argument, whenever a sketch is supplied. Force
    # the requested length by editing the created feature's definition --
    # AccessSelections works on an existing feature, unlike a fresh
    # CreateDefinition.
    definition = pm(feature, "GetDefinition", default=None)
    if definition is not None:
        try:
            definition.AccessSelections(doc, nothing())
            definition.OffsetDistance = length_m
            if feature.ModifyDefinition(definition, doc, nothing()):
                length_applied = length_m
        except Exception as exc:
            logger.debug("edge flange length override failed: %s", exc)
            try:
                definition.ReleaseSelectionAccess()
            except Exception:
                pass

    compat.invoke_any(doc, [("EditRebuild3", ())])
    return {
        "feature": compat.feature_name(feature),
        "feature_type": "edge_flange",
        "flange_length": converter.describe(length_applied or length_m, unit),
        "length_override_applied": length_applied is not None,
        "angle_degrees": angle,
        "bend_position": bend_position,
        "api": report.signature,
        "body": selection.body_summary(doc),
    }


def _edge_flange_sketch(
    session, doc, sketch_manager, converter, unit, edge_index, edge_point, angle, flip, clear_profile
):
    edge = _select_flange_edge(doc, converter, unit, edge_index, edge_point)
    if edge is None:
        raise ToolError("EDGE_NOT_FOUND", "The attach edge could not be resolved.")

    profile = pm(doc, "InsertSketchForEdgeFlange", edge, units.deg_to_rad(angle), flip, default=None)
    if profile is None:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            "InsertSketchForEdgeFlange returned null. The edge must be a straight boundary edge "
            "of a sheet face.",
        )
    sketch_name = compat.feature_name(profile, default="Sketch")

    active = pm(sketch_manager, "ActiveSketch", default=None)
    if active is None:
        # InsertSketchForEdgeFlange creates the sketch but does not always leave
        # it in edit mode -- open it explicitly so the caller can draw.
        selection.clear(doc)
        selection.select_by_id(doc, sketch_name, enums.SEL_STRING_SKETCH)
        compat.invoke_any(doc, [("EditSketch", ())])
        active = pm(sketch_manager, "ActiveSketch", default=None)

    if active is None:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            f"The generated profile sketch '{sketch_name}' could not be opened for editing.",
        )

    cleared = 0
    if clear_profile:
        segments = compat.as_list(pm(active, "GetSketchSegments", default=None))
        selection.clear(doc)
        for segment in segments:
            if selection.select_entity(segment, append=True, doc=doc):
                cleared += 1
        if cleared:
            compat.invoke_any(doc, [("EditDelete", ())])

    return {
        "feature_type": "edge_flange_sketch",
        "sketch": sketch_name,
        "cleared_default_segments": cleared,
        "plane": read_sketch_plane(active, session.config.precision),
        "next_step": "Draw the custom outline with add_sketch_entities using the returned "
        "sketch frame, then call sheet_metal_feature("
        "feature_type='edge_flange_finish') with the SAME edge_index.",
    }


def _edge_flange_finish(
    session,
    doc,
    manager,
    sketch_manager,
    converter,
    unit,
    edge_index,
    edge_point,
    angle,
    bend_position,
    use_default_radius,
    bend_radius,
):
    profile = pm(sketch_manager, "ActiveSketch", default=None) if sketch_manager else None
    if profile is None:
        raise ToolError(
            "SKETCH_NOT_ACTIVE",
            "edge_flange_finish needs the generated profile sketch to be open.",
            hint="Run sheet_metal_feature(feature_type='edge_flange_sketch') first, then draw "
            "the profile, then finish.",
        )
    profile_name = compat.feature_name(profile, default="Sketch")
    compat.invoke_any(sketch_manager, [("InsertSketch", (True,))])

    edge = _select_flange_edge(doc, converter, unit, edge_index, edge_point)
    if edge is None:
        raise ToolError("EDGE_NOT_FOUND", "The attach edge could not be resolved.")

    position = enums.FLANGE_POS_BY_NAME[one_of(bend_position, "bend_position", set(enums.FLANGE_POS_BY_NAME))]
    options = enums.EDGE_FLANGE_USE_RELIEF_RATIO | enums.EDGE_FLANGE_USE_DEFAULT_RELIEF
    if use_default_radius:
        options |= enums.EDGE_FLANGE_USE_DEFAULT_RADIUS
    radius_m = converter.to_meters(bend_radius, unit) if bend_radius else 0.001

    # The custom profile defines the flange outline and its length, so unlike the
    # default-profile path there is no length override afterwards.
    profile_feature = compat.find_feature(doc, profile_name) or profile
    report = compat.invoke_first(
        manager,
        [
            (
                "InsertSheetMetalEdgeFlange2",
                (
                    dispatch_array([edge]),
                    dispatch_array([profile_feature]),
                    options,
                    units.deg_to_rad(angle),
                    radius_m,
                    position,
                    0.0,
                    enums.RELIEF_RECTANGULAR,
                    0.5,
                    0.001,
                    0.001,
                    0,
                    nothing(),
                ),
            ),
        ],
    )

    if not report.ok:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            "InsertSheetMetalEdgeFlange2 returned null for the custom profile. The profile must "
            "be a valid open outline in the generated sketch's own frame.",
            {"profile_sketch": profile_name, "attempts": report.diagnostic()},
        )

    compat.invoke_any(doc, [("EditRebuild3", ())])
    return {
        "feature": compat.feature_name(report.value),
        "feature_type": "edge_flange_finish",
        "profile_sketch": profile_name,
        "angle_degrees": angle,
        "bend_position": bend_position,
        "body": selection.body_summary(doc),
    }


def _select_fixed_face(doc, converter, unit, fixed_face_index, fixed_point, append) -> str | None:
    """Select a sketched bend's fixed face; the error text on a miss, else ``None``."""
    if fixed_face_index is not None:
        ok, error = selection.select_faces_by_index(doc, [int(fixed_face_index)], append=append)
        return None if ok else error
    if fixed_point and len(fixed_point) >= 3:
        x, y, z = converter.points_to_meters(fixed_point[:3], unit)
        if selection.select_by_id(doc, "", enums.SEL_STRING_FACE, x, y, z, append=append):
            return None
        return f"No face found at or near {list(fixed_point)} for the fixed face."
    raise ToolError(
        "MISSING_PARAMETER",
        "sketched_bend needs the FIXED face -- the side that stays put.",
        hint="Pass fixed_face_index from analyze_model(faces), or fixed_point=[x, y, z].",
    )


def _sketched_bend(
    session,
    doc,
    manager,
    sketch_manager,
    converter,
    unit,
    angle,
    bend_radius,
    use_default_radius,
    flip,
    bend_position,
    fixed_face_index,
    fixed_point,
):
    sketch = pm(sketch_manager, "ActiveSketch", default=None) if sketch_manager else None
    if sketch is None:
        raise ToolError(
            "SKETCH_NOT_ACTIVE",
            "sketched_bend needs the bend-line sketch to be open.",
            hint="Create a sketch on the sheet face, draw the bend line(s), then bend. "
            "One feature is created with one bend per line.",
        )
    sketch_name = compat.feature_name(sketch, default="Sketch")

    angle_rad = units.deg_to_rad(angle)
    radius_m = converter.to_meters(bend_radius, unit) if bend_radius else 0.001
    position = enums.BEND_3D_POS_BY_NAME.get(str(bend_position).lower(), 0)

    feature = None
    # Two selection orders are tried: the UI flow selects the fixed face while
    # still inside the sketch; the recorded-macro flow exits first and selects the
    # sketch plus the face. Builds differ in which they accept.
    for attempt in range(2):
        if feature is not None:
            break
        append = attempt == 1
        if attempt == 1:
            if pm(sketch_manager, "ActiveSketch", default=None) is not None:
                compat.invoke_any(sketch_manager, [("InsertSketch", (True,))])
            selection.clear(doc)
            selection.select_by_id(doc, sketch_name, enums.SEL_STRING_SKETCH)

        # A miss on the first (in-sketch) order falls through to the second.
        # Verified on 2023: a FACE pick by coordinate on the face the sketch lies
        # on selects nothing while the sketch is open, but works once it is closed.
        error = _select_fixed_face(doc, converter, unit, fixed_face_index, fixed_point, append)
        if error:
            if attempt == 0:
                continue
            raise ToolError("FACE_NOT_FOUND", error)

        report = compat.invoke_first(
            manager,
            [
                (
                    "InsertSheetMetal3dBend",
                    (
                        angle_rad,
                        use_default_radius,
                        radius_m,
                        flip,
                        position,
                        nothing(),
                    ),
                ),
            ],
        )
        feature = report.value

    if feature is None:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            "InsertSheetMetal3dBend returned null. Check the bend line lies on a sheet face and "
            "spans it, and that the fixed face is on the sheet.",
            {"sketch": sketch_name, "fixed_face_index": fixed_face_index},
        )

    # InsertSheetMetal3dBend IGNORES its Flip argument: both values produce the
    # same fold and the created feature reads back ReverseDirection=false either
    # way. Enforce the requested direction through the feature definition.
    flip_enforced = False
    definition = pm(feature, "GetDefinition", default=None)
    if definition is not None and bool(pm(definition, "ReverseDirection", default=False)) != flip:
        accessed = False
        modified = False
        try:
            accessed = bool(definition.AccessSelections(doc, nothing()))
            definition.ReverseDirection = flip
            modified = bool(feature.ModifyDefinition(definition, doc, nothing()))
            flip_enforced = modified
        except Exception as exc:
            logger.debug("sketched bend flip enforcement failed: %s", exc)
        finally:
            # ModifyDefinition consumes the selection access; release it only if
            # ModifyDefinition never ran.
            if accessed and not modified:
                try:
                    definition.ReleaseSelectionAccess()
                except Exception:
                    pass

    compat.invoke_any(doc, [("EditRebuild3", ())])
    return {
        "feature": compat.feature_name(feature),
        "feature_type": "sketched_bend",
        "bend_line_sketch": sketch_name,
        "angle_degrees": angle,
        "bend_position": bend_position,
        "flip_requested": flip,
        "flip_enforced_via_definition": flip_enforced,
        "body": selection.body_summary(doc),
    }


def _set_flat_state(session, doc, flatten: bool) -> dict:
    """Flatten or fold by (un)suppressing the Flat-Pattern feature.

    ``SetBendState`` only flips a state flag -- the displayed body re-folds on the
    next rebuild, so the centre of gravity comes back unchanged from the bent
    state. Unsuppressing Flat-Pattern is what the UI's Flatten button actually
    does, and it produces a genuinely unfolded body.
    """
    flat = compat.find_feature_by_type(doc, "FlatPattern")
    if flat is None:
        raise ToolError(
            "NOT_SHEET_METAL",
            "This part has no Flat-Pattern feature, so it is not sheet metal.",
            hint="Create a sheet-metal base first: "
            "sheet_metal_feature(feature_type='base_flange', thickness=...).",
        )

    action = enums.UNSUPPRESS_FEATURE if flatten else enums.SUPPRESS_FEATURE
    report = compat.invoke_bool(
        flat,
        [
            ("SetSuppression2", (action, enums.THIS_CONFIGURATION, nothing())),
            ("SetSuppression", (action,)),
        ],
    )
    if not report.ok:
        raise SolidWorksError(
            "FLAT_PATTERN_FAILED",
            f"Could not {'unsuppress' if flatten else 'suppress'} the Flat-Pattern feature.",
            {"attempts": report.diagnostic()},
        )

    compat.invoke_any(doc, [("EditRebuild3", ())])
    return {
        "feature": compat.feature_name(flat),
        "feature_type": "flat_pattern" if flatten else "fold",
        "state": "flattened" if flatten else "folded",
        "bend_state": pm(doc, "GetBendState", default=None),
        "body": selection.body_summary(doc),
    }


# ---------------------------------------------------------------------------
# Hem, miter flange, swept flange, tab and slot, forming tool, vent
#
# Signatures are from the SolidWorks 2025 API Help. Live on 2023 SP5: hem (not
# double), miter flange, swept flange and forming tool work; tab and slot fails.
# ---------------------------------------------------------------------------


def _resolve_edges(doc, edge_indices, edge_index, *, required: bool, feature_type: str) -> list:
    """Edge objects for ``edge_indices`` (or the single ``edge_index``)."""
    indices = list(edge_indices) if edge_indices else ([] if edge_index is None else [edge_index])
    if not indices:
        if required:
            raise ToolError(
                "MISSING_PARAMETER",
                f"{feature_type} needs edge_indices (or edge_index).",
                hint="Call analyze_model(analysis_type='edges') for valid indices.",
            )
        return []
    edges = selection.flatten_edges(doc)
    resolved = []
    for index in indices:
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(edges):
            raise ToolError(
                "EDGE_NOT_FOUND",
                f"edge index {index!r} is out of range (the part has {len(edges)} edges).",
                hint="Call analyze_model(analysis_type='edges') for valid indices.",
            )
        resolved.append(edges[index])
    return resolved


def _face(doc, index, label: str):
    face = (
        selection.face_at_index(doc, index)
        if isinstance(index, int) and not isinstance(index, bool)
        else None
    )
    if face is None:
        raise ToolError(
            "FACE_NOT_FOUND",
            f"{label}={index!r} is not a valid face index.",
            hint="Call analyze_model(analysis_type='faces') for valid indices.",
        )
    return face


def _select_all(doc, entities, mark: int = 0) -> None:
    for offset, entity in enumerate(entities):
        if not selection.select_entity(entity, append=offset > 0, mark=mark, doc=doc):
            selection.clear(doc)
            raise SolidWorksError("SELECTION_FAILED", "A resolved entity could not be selected.")


def _created_feature(doc, report, before: str | None):
    """The feature an insert call created, or ``None``.

    Several of these APIs are documented to return the feature, but a void or null
    return is treated the same way ``InsertRib`` is: the tree is checked for a new
    last feature, so success is never assumed.
    """
    if report.ok and report.value is not None and not isinstance(report.value, (bool, int, float, str)):
        return report.value
    after = compat.last_feature_name(doc)
    if after and after != before:
        return compat.find_feature(doc, after)
    return None


def _feature_constant(member: str, minimum: str) -> int:
    """A ``swFeatureNameID_e`` value read from the type library, never guessed."""
    value, confirmed = swconst.verified(member, -1)
    if not confirmed:
        raise ToolError(
            "CONSTANT_UNVERIFIED",
            f"{member} has no documented numeric value and could not be read from this "
            "install's swconst type library, so CreateDefinition is not called with a guess.",
            hint=f"get_solidworks_info shows why the constants are unverified. Requires {minimum}.",
        )
    return value


def _sketch_feature(doc, sketch_manager, name: str | None, feature_type: str):
    """The named sketch, or the active one (closed first). Returns the feature."""
    if name:
        feature = compat.find_feature(doc, name)
        if feature is None:
            raise ToolError("FEATURE_NOT_FOUND", f"No sketch named '{name}'.")
        return feature
    active = pm(sketch_manager, "ActiveSketch", default=None) if sketch_manager else None
    if active is None:
        raise ToolError(
            "SKETCH_NOT_ACTIVE",
            f"{feature_type} needs a profile sketch: name it with options.sketch or leave it open.",
        )
    sketch_name = compat.feature_name(active, default=None)
    compat.invoke_any(sketch_manager, [("InsertSketch", (True,))])
    feature = compat.find_feature(doc, sketch_name) if sketch_name else None
    if feature is None:
        raise ToolError("FEATURE_NOT_FOUND", "The active sketch could not be found after closing it.")
    return feature


def _finish(doc, feature, data: dict) -> dict:
    compat.invoke_any(doc, [("EditRebuild3", ())])
    return {"feature": compat.feature_name(feature), **data, "body": selection.body_summary(doc)}


def _hem(doc, manager, converter, unit, edge_indices, edge_index, options) -> dict:
    opts = parse_options(
        options,
        {
            "type": "str",
            "position": "str",
            "reverse": "bool",
            "length": "length",
            "gap": "length",
            "angle": "angle",
            "radius": "length",
            "miter_gap": "length",
        },
        "hem",
        converter,
        unit,
    )
    hem_type = one_of(opts.get("type", "closed"), "options.type", set(enums.HEM_TYPE_BY_NAME))
    position = one_of(opts.get("position", "inside"), "options.position", set(enums.HEM_POSITION_BY_NAME))
    needed = {
        "open": ("length", "gap"),
        "closed": ("length",),
        "double": ("length", "gap"),
        "tear_drop": ("angle", "radius"),
        "rolled": ("angle", "radius"),
    }[hem_type]
    missing = [key for key in needed if key not in opts]
    if missing:
        raise ToolError(
            "MISSING_PARAMETER",
            f"A {hem_type} hem needs options {', '.join(missing)}.",
            hint="Lengths are in unit; angles in degrees.",
        )
    edges = _resolve_edges(doc, edge_indices, edge_index, required=True, feature_type="hem")

    from .features import _FlatPatternRollback

    with _FlatPatternRollback(doc):
        selection.clear(doc)
        _select_all(doc, edges)
        before = compat.last_feature_name(doc)
        report = compat.invoke_any(
            manager,
            [
                (
                    "InsertSheetMetalHem2",
                    (
                        enums.HEM_TYPE_BY_NAME[hem_type],
                        enums.HEM_POSITION_BY_NAME[position],
                        opts.get("reverse", False),
                        opts.get("length", 0.0),
                        opts.get("gap", 0.0),
                        opts.get("angle", 0.0),
                        opts.get("radius", 0.0),
                        opts.get("miter_gap", 0.0),
                        nothing(),  # PCBA: null uses the part's bend allowance
                        True,  # UseDefaultRelief
                        enums.RELIEF_RECTANGULAR,
                        0,
                        True,  # UseReliefRatio
                        0.5,
                        0.001,
                        0.001,
                    ),
                ),
            ],
        )
        feature = _created_feature(doc, report, before)
    selection.clear(doc)
    if feature is None and hem_type == "double":
        # Live on 2023 SP5: swHemTypeDouble (4) created nothing with either position,
        # any gap, or a 180-degree angle and radius, and ModifyDefinition refused to turn
        # a working closed hem into a double one (IHemFeatureData.Type = 4 -> false).
        # The 2023 Hem PropertyManager offers only open, closed, tear drop and rolled.
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "This SolidWorks does not build double hems: InsertSheetMetalHem2 with "
            "swHemTypeDouble created nothing. No feature was added.",
            hint="Use type 'closed' or 'open' (or two hems in sequence) instead.",
            details={"attempts": report.diagnostic()},
        )
    if feature is None:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            "InsertSheetMetalHem2 created no feature. Hems need straight boundary edges of a "
            "sheet-metal face (not thickness edges).",
            {"attempts": report.diagnostic()},
        )
    return _finish(
        doc,
        feature,
        {
            "feature_type": "hem",
            "hem_type": hem_type,
            "position": position,
            "edge_count": len(edges),
            "api": report.signature,
            "verification": "live-verified on 2023",
        },
    )


def _miter_flange(
    doc,
    manager,
    sketch_manager,
    converter,
    unit,
    edge_indices,
    edge_index,
    bend_position,
    use_default_radius,
    bend_radius,
    options,
) -> dict:
    opts = parse_options(
        options,
        {
            "sketch": "str",
            "gap": "length",
            "trim_side_bends": "bool",
            "start_offset": "length",
            "end_offset": "length",
        },
        "miter_flange",
        converter,
        unit,
    )
    position = enums.FLANGE_POS_BY_NAME[one_of(bend_position, "bend_position", set(enums.FLANGE_POS_BY_NAME))]
    edges = _resolve_edges(doc, edge_indices, edge_index, required=False, feature_type="miter_flange")
    sketch = _sketch_feature(doc, sketch_manager, opts.get("sketch"), "miter_flange")
    radius_m = converter.to_meters(bend_radius, unit) if bend_radius else 0.001
    args = (
        use_default_radius,
        radius_m,
        opts.get("gap", 0.0001),
        True,  # UseDefaultRelief
        True,  # UseReliefRatio
        0.5,
        0.001,
        0.001,
        enums.RELIEF_RECTANGULAR,
        opts.get("trim_side_bends", False),
        position,
        opts.get("start_offset", 0.0),
        opts.get("end_offset", 0.0),
        nothing(),
    )

    from .features import _FlatPatternRollback

    # The selection marks InsertSheetMetalMiterFlange expects are not documented.
    # Try the profile with mark 0 and the edges with mark 1 (the convention of the
    # other two-reference sheet-metal APIs), then everything with mark 0.
    feature = report = marks = None
    with _FlatPatternRollback(doc):
        for edge_mark in (1, 0):
            selection.clear(doc)
            if not selection.select_feature(sketch, append=False, mark=0):
                raise SolidWorksError("SELECTION_FAILED", "The profile sketch could not be selected.")
            for edge in edges:
                selection.select_entity(edge, append=True, mark=edge_mark, doc=doc)
            before = compat.last_feature_name(doc)
            report = compat.invoke_any(manager, [("InsertSheetMetalMiterFlange", args)])
            feature = _created_feature(doc, report, before)
            if feature is not None:
                marks = f"sketch 0, edges {edge_mark}"
                break
            if not edges:
                break
    selection.clear(doc)
    if feature is None:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            "InsertSheetMetalMiterFlange created no feature. The profile must be an open sketch "
            "on a plane normal to a boundary edge of the sheet.",
            {"attempts": report.diagnostic() if report else ""},
        )
    return _finish(
        doc,
        feature,
        {
            "feature_type": "miter_flange",
            "profile": compat.feature_name(sketch),
            "edge_count": len(edges),
            "selection_marks": marks,
            "api": report.signature,
            "verification": "live-verified on 2023 (sketch at mark 0, edges at mark 1)",
        },
    )


def _set_properties(target, values: dict, what: str) -> None:
    for name, value in values.items():
        try:
            setattr(target, name, value)
        except Exception as exc:
            raise SolidWorksError(
                "SHEET_METAL_FAILED", f"Could not set {what}.{name}: {compat._short(exc)}"
            ) from None


def _swept_flange(
    doc, manager, sketch_manager, converter, unit, edge_indices, edge_index, thickness, bend_radius, options
) -> dict:
    opts = parse_options(
        options,
        {"sketch": "str", "reverse": "bool", "material_inside": "bool", "flatten_along_path": "bool"},
        "swept_flange",
        converter,
        unit,
    )
    feature_id = _feature_constant("swFmSweptFlange", "SOLIDWORKS 2021")
    edges = _resolve_edges(doc, edge_indices, edge_index, required=True, feature_type="swept_flange")
    sketch = _sketch_feature(doc, sketch_manager, opts.get("sketch"), "swept_flange")

    data = pm(manager, "CreateDefinition", feature_id, default=None)
    if data is None:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "CreateDefinition(swFmSweptFlange) returned null: this SolidWorks build has no "
            "swept-flange API (added in SOLIDWORKS 2021).",
        )
    values = {
        "Profile": sketch,
        "Path": dispatch_array(edges),
        "FlattenAlongPath": opts.get("flatten_along_path", False),
        "UseGaugeTable": False,
    }
    if bend_radius:
        values["BendRadius"] = converter.to_meters(bend_radius, unit)
    if thickness:
        values["Thickness"] = converter.to_meters(thickness, unit)
    if "reverse" in opts:
        values["ReverseDirection"] = opts["reverse"]
    if "material_inside" in opts:
        values["MaterialInside"] = opts["material_inside"]
    _set_properties(data, values, "ISweptFlangeFeatureData")

    from .features import _FlatPatternRollback

    with _FlatPatternRollback(doc):
        feature = pm(manager, "CreateFeature", data, default=None)
    if feature is None:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            "CreateFeature returned null for the swept flange. The path edges must be connected "
            "and the profile an open sketch at one end of the path.",
        )
    return _finish(
        doc,
        feature,
        {
            "feature_type": "swept_flange",
            "profile": compat.feature_name(sketch),
            "path_edges": len(edges),
            "api": "CreateDefinition(swFmSweptFlange)/CreateFeature",
            "verification": "live-verified on 2023",
        },
    )


_TAB_AND_SLOT_PROPERTIES = {
    "tab_length": ("TabLength", "length"),
    "tab_height": ("TabHeightValue", "length"),
    "instances": ("SpacingNumberOfInstances", "int"),
    "slot_clearance": ("SlotClearance", "length"),
    "start_offset": ("D1OffsetFromStart", "length"),
    "end_offset": ("D2OffsetFromEnd", "length"),
    "reverse": ("TabReverseDirection", "bool"),
}


def _tab_and_slot(doc, manager, converter, unit, edge_indices, edge_index, options) -> dict:
    allowed = {key: kind for key, (_prop, kind) in _TAB_AND_SLOT_PROPERTIES.items()}
    allowed["slot_face_index"] = "int"
    opts = parse_options(options, allowed, "tab_and_slot", converter, unit)
    edges = _resolve_edges(doc, edge_indices, edge_index, required=True, feature_type="tab_and_slot")
    if len(edges) != 1:
        raise ToolError("INVALID_PARAMETER", "tab_and_slot takes exactly one tab edge per call.")
    if "slot_face_index" not in opts:
        raise ToolError(
            "MISSING_PARAMETER",
            "tab_and_slot needs options.slot_face_index (the face that receives the slots).",
        )
    face = _face(doc, opts["slot_face_index"], "options.slot_face_index")
    feature_id = _feature_constant("swFmTabAndSlot", "SOLIDWORKS 2019")

    data = pm(manager, "CreateDefinition", feature_id, default=None)
    group = pm(data, "SelectionAddNewGroup", default=None) if data is not None else None
    if group is None:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "CreateDefinition(swFmTabAndSlot) returned null: this SolidWorks build has no "
            "tab-and-slot API (added in SOLIDWORKS 2019).",
        )
    _set_tab_and_slot_references(group, edges[0], face)
    values = {}
    for key, (prop, _kind) in _TAB_AND_SLOT_PROPERTIES.items():
        if key in opts:
            values[prop] = opts[key]
    _set_properties(group, values, "ITabAndSlotGroupData")

    from .features import _FlatPatternRollback

    with _FlatPatternRollback(doc):
        feature = pm(manager, "CreateFeature", data, default=None)
    if feature is None:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            "CreateFeature returned null for tab and slot. The tab edge and the slot face must "
            "touch, in the same part.",
        )
    return _finish(
        doc,
        feature,
        {
            "feature_type": "tab_and_slot",
            "api": "CreateDefinition(swFmTabAndSlot)/SelectionAddNewGroup/CreateFeature",
            "verification": "mock-tested",
        },
    )


def _set_tab_and_slot_references(group, edge, face) -> None:
    """Set the tab edge and slot face, and check they took.

    Live on 2023 SP5, ``ITabAndSlotGroupData.SelectionTabEdge`` read back None after
    every edge tried (24 edges of a two-body part, solid and sheet-metal bodies, edges
    taken from the body or from the selection manager, set through IDispatch or through
    the dual interface's vtable, before or after ``Offset``/``TabFace``), while
    ``SelectionSlotFace`` and ``TabFace`` took every face. ``CreateFeature`` then
    returns null. The API has no other tab-and-slot route, so a tab edge that does
    not take is ``UNSUPPORTED_CAPABILITY``.
    """
    iface = "ITabAndSlotGroupData"
    try:
        vtable.call(group, iface, "SelectionTabEdge", vtable.PUT, edge)
        vtable.call(group, iface, "SelectionSlotFace", vtable.PUT, face)
        tab_edge = vtable.call(group, iface, "SelectionTabEdge", vtable.GET)
        slot_face = vtable.call(group, iface, "SelectionSlotFace", vtable.GET)
    except vtable.VTableError as exc:
        raise SolidWorksError(
            "SHEET_METAL_FAILED", f"Setting the tab edge or slot face failed: {exc}."
        ) from None
    if slot_face is None:
        raise SolidWorksError("SHEET_METAL_FAILED", "The slot face did not take (it reads back empty).")
    if tab_edge is None:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "This SolidWorks ignores the tab edge (ITabAndSlotGroupData.SelectionTabEdge reads back "
            "empty after being set), so the API cannot create a tab-and-slot feature. Nothing was "
            "added.",
            hint="Create the tab and slot in the SolidWorks UI (Insert > Sheet Metal > Tab and Slot); "
            "edit_feature can then rename, suppress or delete it.",
        )


def _forming_tool(doc, manager, converter, unit, flip, options) -> dict:
    opts = parse_options(
        options,
        {
            "path": "str",
            "face_index": "int",
            "rotation": "angle",
            "configuration": "str",
            "link_to_part": "bool",
        },
        "forming_tool",
        converter,
        unit,
    )
    path = opts.get("path")
    if not path:
        raise ToolError("MISSING_PARAMETER", "forming_tool needs options.path (the forming tool part).")
    if not os.path.isfile(path):
        raise ToolError("FILE_NOT_FOUND", f"Forming tool not found: {path}")
    if "face_index" not in opts:
        raise ToolError("MISSING_PARAMETER", "forming_tool needs options.face_index (the placement face).")
    face = _face(doc, opts["face_index"], "options.face_index")

    from .features import _FlatPatternRollback

    with _FlatPatternRollback(doc):
        selection.clear(doc)
        _select_all(doc, [face])
        before = compat.last_feature_name(doc)
        # InsertFormToolFeature is marked obsolete but is the only documented route
        # before 2025 SP02 and the only one with flip. Its args: Path, Flip,
        # RotAngle, Config, OverrideDoc, ShowPunch, ShowProfile, ShowCenter,
        # LinkToPart.
        report = compat.invoke_any(
            manager,
            [
                (
                    "InsertFormToolFeature",
                    (
                        path,
                        flip,
                        opts.get("rotation", 0.0),
                        opts.get("configuration", ""),
                        False,
                        False,
                        False,
                        False,
                        opts.get("link_to_part", True),
                    ),
                ),
            ],
        )
        feature = _created_feature(doc, report, before)
    selection.clear(doc)
    if feature is None:
        raise SolidWorksError(
            "SHEET_METAL_FAILED",
            "InsertFormToolFeature created no feature. The face must be a flat face of the sheet "
            "and the tool a valid forming tool part.",
            {"attempts": report.diagnostic()},
        )
    return _finish(
        doc,
        feature,
        {
            "feature_type": "forming_tool",
            "tool": path,
            "api": report.signature,
            "verification": "live-verified on 2023",
        },
    )


def _vent() -> dict:
    raise ToolError(
        "UNSUPPORTED_CAPABILITY",
        "The SolidWorks API has no method that creates a vent feature (no InsertVent, "
        "IVentFeatureData or swFmVent in the 2018-2027 API Help).",
        hint="Create vents in the SolidWorks UI. Existing vents can be suppressed, renamed or "
        "deleted with edit_feature and listed with analyze_model(features).",
    )
