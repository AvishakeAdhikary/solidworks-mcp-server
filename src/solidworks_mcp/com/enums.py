"""
SolidWorks API enumeration constants.

Inlined as plain ints so nothing here depends on the version-locked
``SolidWorks.Interop.swconst`` assembly. Every value below is stable across
SolidWorks 2018-2027; the few that are version-sensitive are noted.
"""

# --- swDocumentTypes_e -------------------------------------------------------
DOC_NONE = 0
DOC_PART = 1
DOC_ASSEMBLY = 2
DOC_DRAWING = 3

DOC_TYPE_BY_EXT = {
    ".sldprt": DOC_PART,
    ".prtdot": DOC_PART,
    ".sldasm": DOC_ASSEMBLY,
    ".asmdot": DOC_ASSEMBLY,
    ".slddrw": DOC_DRAWING,
    ".drwdot": DOC_DRAWING,
}

# --- swOpenDocOptions_e ------------------------------------------------------
OPEN_SILENT = 1
OPEN_READONLY = 2
# Values per the 2018 and 2027 API Help (identical). The earlier 8/16/32/32768
# literals were off by one bit position; none were in use.
OPEN_VIEWONLY = 4
OPEN_RAPIDDRAFT = 8
OPEN_LOADMODEL = 16
OPEN_AUTOMISSING = 32  # swOpenDocOptions_AutoMissingConfig -- documented obsolete

# --- swSaveAsVersion_e / swSaveAsOptions_e ----------------------------------
SAVE_AS_CURRENT_VERSION = 0
SAVE_SILENT = 1
SAVE_COPY = 2
SAVE_UPDATE_INACTIVE_VIEWS = 16  # 4 is swSaveAsOptions_SaveReferenced
SAVE_AVOID_REBUILD = 8

# --- swCloseSaveOptions ------------------------------------------------------
# swDontRebuildActiveDoc for ActivateDoc3
ACTIVATE_DONT_REBUILD = 1

# --- swEndConditions_e -------------------------------------------------------
END_BLIND = 0
END_THROUGH_ALL = 1
END_THROUGH_ALL_BOTH = 9  # 2 is swEndCondThroughNext
END_UP_TO_VERTEX = 3
END_UP_TO_SURFACE = 4
END_OFFSET_FROM_SURFACE = 5
END_MID_PLANE = 6
END_UP_TO_BODY = 7
END_UP_TO_NEXT = 11
# The API Help marks UpToVertex/UpToSurface "do not use" in favour of this one.
END_UP_TO_SELECTION = 10

# --- swStartConditions_e -----------------------------------------------------
START_SKETCH_PLANE = 0
START_SURFACE = 1
START_VERTEX = 2
START_OFFSET = 3

# --- swBodyType_e ------------------------------------------------------------
BODY_SOLID = 0
BODY_SHEET = 1
BODY_WIRE = 2
BODY_GENERAL = 3

# --- swSelectType_e (subset used for typed selection strings) ----------------
SEL_STRING_FACE = "FACE"
SEL_STRING_EDGE = "EDGE"
SEL_STRING_VERTEX = "VERTEX"
SEL_STRING_PLANE = "PLANE"
SEL_STRING_SKETCH = "SKETCH"
SEL_STRING_SKETCHSEGMENT = "SKETCHSEGMENT"
SEL_STRING_SKETCHPOINT = "SKETCHPOINT"
SEL_STRING_BODYFEATURE = "BODYFEATURE"
SEL_STRING_AXIS = "AXIS"
SEL_STRING_REFERENCE_CURVE = "REFERENCECURVES"
SEL_STRING_COMPONENT = "COMPONENT"
SEL_STRING_SOLIDBODY = "SOLIDBODY"

# --- swFeatureFilletOptions_e / swFeatureFilletType_e -----------------------
FILLET_PROPAGATE = 1
FILLET_UNIFORM_RADIUS = 2
FILLET_ATTACHED_TO_ALL = 4
FILLET_TYPE_SIMPLE = 0
FILLET_TYPE_VARIABLE = 1
FILLET_TYPE_FACE = 2
FILLET_TYPE_FULLROUND = 3

# --- swChamferType_e / swFeatureChamferOption_e -----------------------------
CHAMFER_ANGLE_DISTANCE = 1
CHAMFER_DISTANCE_DISTANCE = 2
CHAMFER_VERTEX = 3
CHAMFER_EQUAL_DISTANCE = 16
CHAMFER_FLIP_DIRECTION = 1

# --- swRefPlaneReferenceConstraints_e --------------------------------------
REFPLANE_DISTANCE = 8
REFPLANE_OPTION_FLIP = 256  # verified against a 2023 type library (not 65536)
REFPLANE_ANGLE = 16
REFPLANE_PARALLEL = 1
REFPLANE_PERPENDICULAR = 2
REFPLANE_COINCIDENT = 4
REFPLANE_MIDPLANE = 128

# --- swRefPointType_e --------------------------------------------------------
# Only the member this server uses. 4 is swRefPointFaceCenter, not Intersection.
REFPOINT_INTERSECTION = 6

# --- swFeatureSuppressionAction_e / swInConfigurationOpts_e -----------------
SUPPRESS_FEATURE = 0
UNSUPPRESS_FEATURE = 1
UNSUPPRESS_DEPENDENT = 2
THIS_CONFIGURATION = 1
ALL_CONFIGURATION = 2
SPECIFY_CONFIGURATION = 3

# --- swMoveRollbackBarTo_e ---------------------------------------------------
# Verified against a SolidWorks 2023 type library: this enum is 1-based, not
# 0-based. Reading it as 0-based rolled the bar to the wrong position.
ROLLBACK_TO_END = 1
ROLLBACK_TO_PREVIOUS = 2
ROLLBACK_TO_BEFORE_FEATURE = 3
ROLLBACK_TO_AFTER_FEATURE = 4

# --- swFeatureNameID_e (CreateDefinition ids) --------------------------------
FEATURE_ID_BASE_FLANGE = 34  # swFmBaseFlange
FEATURE_ID_EDGE_FLANGE = 37  # swFmEdgeFlange
FEATURE_ID_SHELL = 8  # swFmShell

# --- swFlangePositionTypes_e -------------------------------------------------
FLANGE_POS_MATERIAL_INSIDE = 1
FLANGE_POS_MATERIAL_OUTSIDE = 2
FLANGE_POS_BEND_OUTSIDE = 3
FLANGE_POS_BEND_CENTERLINE = 4
FLANGE_POS_BEND_SHARP = 5
FLANGE_POS_BEND_TANGENT = 6

FLANGE_POS_BY_NAME = {
    "material_inside": FLANGE_POS_MATERIAL_INSIDE,
    "material_outside": FLANGE_POS_MATERIAL_OUTSIDE,
    "bend_outside": FLANGE_POS_BEND_OUTSIDE,
    "centerline": FLANGE_POS_BEND_CENTERLINE,
    "bend_sharp": FLANGE_POS_BEND_SHARP,
    "bend_tangent": FLANGE_POS_BEND_TANGENT,
}

# InsertSheetMetal3dBend uses a DIFFERENT position encoding than
# ISketchedBendFeatureData.PositionType (which uses swFlangePositionTypes_e).
BEND_3D_POS_BY_NAME = {
    "centerline": 0,
    "material_inside": 1,
    "material_outside": 2,
    "bend_outside": 3,
}

# --- swSheetMetalReliefTypes_e / swInsertEdgeFlangeOptions_e ----------------
RELIEF_RECTANGULAR = 1
RELIEF_TEAR = 2
RELIEF_OBROUND = 3
# swInsertEdgeFlangeOptions_e (identical in the 2018 and 2027 API Help). The old
# fallbacks 2/4 are FlipDir/DoOffset -- wrong whenever swconst.tlb is unreadable.
EDGE_FLANGE_USE_DEFAULT_RADIUS = 1
EDGE_FLANGE_FLIP_DIR = 2
EDGE_FLANGE_DO_OFFSET = 4
EDGE_FLANGE_REVERSE_OFFSET_DIR = 8
EDGE_FLANGE_TEAR_CLIP = 16
EDGE_FLANGE_TRIM_SIDE_BEND = 32
EDGE_FLANGE_USE_RELIEF_RATIO = 64
EDGE_FLANGE_USE_DEFAULT_RELIEF = 128

# --- swHemTypes_e / swHemPositionTypes_e (InsertSheetMetalHem2) -------------
# Values from the 2023 type library, bound in _ENUM_BINDINGS. The API Help page
# for swHemPositionTypes_e lists Inside=1 / Outside=2, but the type library says
# 0 / 1, and live on 2023 SP5 raw 0 kept the hem inside the part boundary, raw 1
# put it outside, and raw 2 created nothing.
HEM_TYPE_OPEN = 0
HEM_TYPE_CLOSED = 1
HEM_TYPE_TEAR_DROP = 2
HEM_TYPE_ROLLED = 3
HEM_TYPE_DOUBLE = 4
HEM_POSITION_INSIDE = 0
HEM_POSITION_OUTSIDE = 1

HEM_TYPE_BY_NAME = {
    "open": HEM_TYPE_OPEN,
    "closed": HEM_TYPE_CLOSED,
    "tear_drop": HEM_TYPE_TEAR_DROP,
    "rolled": HEM_TYPE_ROLLED,
    "double": HEM_TYPE_DOUBLE,
}
HEM_POSITION_BY_NAME = {"inside": HEM_POSITION_INSIDE, "outside": HEM_POSITION_OUTSIDE}

# --- swCameraType_e / swCameraPositionType_e ----------------------------------
# Values read from the 2023 swconst.tlb.
CAMERA_TYPE_AIMED = 1  # swCameraType_AimedAtTarget
CAMERA_TYPE_FLOATING = 2  # swCameraType_Floating
CAMERA_POSITION_CARTESIAN = 1  # swCameraPosition_Cartesian
CAMERA_POSITION_SPHERICAL = 2  # swCameraPosition_Spherical

# --- swMateType_e ------------------------------------------------------------
MATE_COINCIDENT = 0
MATE_CONCENTRIC = 1
MATE_PERPENDICULAR = 2
MATE_PARALLEL = 3
MATE_TANGENT = 4
MATE_DISTANCE = 5
MATE_ANGLE = 6
# swMateType_e per the 2025 API Help. The previous fallbacks for SYMMETRIC (9),
# CAMFOLLOWER (11), GEAR (12) and WIDTH (14) were wrong; the type-library sync
# masked that, but a degraded install would have sent the wrong mate type.
MATE_UNKNOWN = 7
MATE_SYMMETRIC = 8
MATE_CAMFOLLOWER = 9
MATE_GEAR = 10
MATE_WIDTH = 11
MATE_LOCKTOSKETCH = 12
MATE_RACKPINION = 13
MATE_MAXMATES = 14
MATE_PATH = 15
MATE_LOCK = 16  # verified live on 2023 and in the 2025 API Help (not 15)
MATE_SCREW = 17
MATE_LINEARCOUPLER = 18
MATE_UNIVERSALJOINT = 19
MATE_COORDINATE = 20
MATE_SLOT = 21
MATE_HINGE = 22
MATE_SLIDER = 23
MATE_PROFILECENTER = 24
MATE_MAGNETIC = 25

# swMateWidthOptions_e (IWidthMateFeatureData.ConstraintType), read from the 2023
# type library.
MATE_WIDTH_CENTERED = 0
MATE_WIDTH_FREE = 1
MATE_WIDTH_DIMENSION = 2
MATE_WIDTH_PERCENT = 3

# --- swExplodeDirectionIndex_e / swRotationAxisIndex_e (2023 type library) ----
# AddExplodeStep2 uses both an index and a mark-2 direction entity when both are
# set; Unknown (-1) leaves the direction to the entity. 0 is the X axis, which
# overrode the entity on 2023.
EXPLODE_DIRECTION_UNSET = -1
EXPLODE_ROTATION_XY_RING = 0

# --- Indexes of the parameterised EntitiesToMate property ----------------------
# swHingeMateEntityType_e, swCamMateEntityType_e, swRackPinionMateEntityType_e
# (2023 type library; bound in _ENUM_BINDINGS).
HINGE_ENTITY_CONCENTRIC = 0
HINGE_ENTITY_COINCIDENT = 1
HINGE_ENTITY_ANGLE = 2
CAM_ENTITY_PATH = 0
CAM_ENTITY_FOLLOWER = 1
RACK_ENTITY_RACK = 0
RACK_ENTITY_PINION = 1

MATE_TYPE_BY_NAME = {
    "coincident": MATE_COINCIDENT,
    "concentric": MATE_CONCENTRIC,
    "perpendicular": MATE_PERPENDICULAR,
    "parallel": MATE_PARALLEL,
    "tangent": MATE_TANGENT,
    "distance": MATE_DISTANCE,
    "angle": MATE_ANGLE,
    "symmetric": MATE_SYMMETRIC,
    "lock": MATE_LOCK,
    "width": MATE_WIDTH,
}
MATE_NAME_BY_TYPE = {v: k for k, v in MATE_TYPE_BY_NAME.items()}

# --- swFeatureError_e (mate codes) and swAddMateError_e, 2025 API Help --------
# Names only, for reporting; nothing is sent to SolidWorks with these values.
FEATURE_ERROR_NAMES = {
    0: "None",
    38: "MateInvalidEdge",
    39: "MateInvalidFace",
    40: "MateFailedCreatingSurface",
    41: "MateInvalidEntity",
    42: "MateUnknownTangent",
    43: "MateDanglingGeometry",
    44: "MateEntityNotLinear",
    45: "MateEntityFailed",
    46: "MateOverdefined",
    47: "MateIlldefined",
    48: "MateBroken",
    49: "FeatureDeprecated",
}
ADD_MATE_ERROR_NAMES = {
    0: "ErrorUnknown",
    1: "NoError",
    2: "IncorrectMateType",
    3: "IncorrectAlignment",
    4: "IncorrectSelections",
    5: "OverDefinedAssembly",
    6: "IncorrectGearRatios",
}

# --- swMateAlign_e -----------------------------------------------------------
ALIGN_ALIGNED = 0
ALIGN_ANTI_ALIGNED = 1
ALIGN_CLOSEST = 2

ALIGN_BY_NAME = {
    "aligned": ALIGN_ALIGNED,
    "anti_aligned": ALIGN_ANTI_ALIGNED,
    "closest": ALIGN_CLOSEST,
}

# --- swAddComponentConfigOptions_e ------------------------------------------
ADD_COMPONENT_CURRENT_SELECTED_CONFIG = 0
# The real member names (values unchanged): ..._NewConfigWithAllReferenceModels
# and ..._NewConfigWithAsmStructure.
ADD_COMPONENT_NEW_CONFIG_ALL_REFERENCES = 1
ADD_COMPONENT_NEW_CONFIG_ASM_STRUCTURE = 2

# --- swDisplayMode_e ---------------------------------------------------------
DISPLAY_MODE_BY_NAME = {
    "wireframe": 0,
    "hlv": 1,  # hidden lines visible (greyed)
    "hlr": 2,  # hidden lines removed
    "shaded": 3,
    "shaded_edges": 7,
}

# --- Standard drawing view names (SolidWorks reserved, locale-independent) ---
VIEW_NAME_BY_TYPE = {
    "front": "*Front",
    "back": "*Back",
    "left": "*Left",
    "right": "*Right",
    "top": "*Top",
    "bottom": "*Bottom",
    "isometric": "*Isometric",
    "trimetric": "*Trimetric",
    "dimetric": "*Dimetric",
    "current": "*Current",
}

# --- swInsertAnnotation_e (InsertModelAnnotations3 Types bitmask) ------------
# Verified against a SolidWorks 2023 type library. These are high bits in a wide
# bitmask, not 1 and 2 -- passing 1 selects an unrelated annotation class, which is
# why a model-dimension insert would report zero dimensions placed.
INSERT_DIMS_MARKED_FOR_DRAWING = 32768
INSERT_DIMS_NOT_MARKED_FOR_DRAWING = 524288  # swInsertDimensionsNotMarkedForDrawing (0x80000)

# --- swCreateSectionViewAtOptions_e -----------------------------------------
# Verified against a SolidWorks 2023 type library. There is no "auto hatch" member:
# hatching is the default, and bit 1 actually means NotAligned -- so passing 1 as a
# harmless default silently un-aligned every section view. Pass 0 for defaults.
SECTION_VIEW_DEFAULT = 0
SECTION_VIEW_NOT_ALIGNED = 1
SECTION_VIEW_OFFSET_SECTION = 2
SECTION_VIEW_CHANGE_DIRECTION = 4
SECTION_VIEW_SCALE_WITH_MODEL = 8
SECTION_VIEW_PARTIAL = 16
SECTION_VIEW_DISPLAY_SURFACE_CUT = 32
SECTION_VIEW_EXCLUDE_FASTENERS = 64
SECTION_VIEW_CUT_SURFACE_BODIES = 128

# --- swAutoInsertCenterMarkType_e (AutoInsertCenterMarks2 InsertType bitmask) --
# Verified against a SolidWorks 2023 type library. 0 is not a member of this enum
# and silently matches nothing -- AutoInsertCenterMarks2 returns False for every
# view regardless of whether it has holes, which reads as "no holes in the model"
# rather than "wrong flag value".
CENTER_MARK_TYPE_HOLE = 1
CENTER_MARK_TYPE_FILLETS = 2
CENTER_MARK_TYPE_SLOTS = 4

# --- swUserPreferenceToggle_e (subset) --------------------------------------
PREF_INPUT_DIM_VAL_ON_CREATE = 10
PREF_MULTICAD_ENABLE_3D_INTERCONNECT = 691
PREF_MULTICAD_APPLY_ONLY_TO_PARTS = 758

# --- swUserPreferenceStringValue_e ------------------------------------------
PREF_DEFAULT_TEMPLATE_PART = 8
PREF_DEFAULT_TEMPLATE_ASSEMBLY = 9
PREF_DEFAULT_TEMPLATE_DRAWING = 10

# --- swExportDataFileType_e -------------------------------------------------
EXPORT_PDF_DATA = 1
EXPORT_DXF_DATA = 2

# --- swConstrainedStatus_e (ISketch.GetConstrainedStatus) ---------------------
# Verified live on 2023 SP5 and in its type library: a free circle reports 2, the
# same circle with a Fix relation reports 3. The server previously mapped
# 1 under / 2 fully / 3 over, one level too high.
CONSTRAINED_UNKNOWN = 1
CONSTRAINED_UNDER = 2
CONSTRAINED_FULLY = 3
CONSTRAINED_OVER = 4
CONSTRAINED_NO_SOLUTION = 5
CONSTRAINED_INVALID_SOLUTION = 6
CONSTRAINED_AUTOSOLVE_OFF = 7


def constrained_status_name(value) -> str | None:
    """Label for a ``GetConstrainedStatus`` value, using the synced constants."""
    try:
        value = int(value)
    except (TypeError, ValueError):
        return None
    return {
        CONSTRAINED_UNKNOWN: "unknown",
        CONSTRAINED_UNDER: "under_defined",
        CONSTRAINED_FULLY: "fully_defined",
        CONSTRAINED_OVER: "over_defined",
        CONSTRAINED_NO_SOLUTION: "no_solution",
        CONSTRAINED_INVALID_SOLUTION: "invalid_solution",
        CONSTRAINED_AUTOSOLVE_OFF: "autosolve_off",
    }.get(value)


# --- swSketchConstraint ids (SketchAddConstraints tokens) -------------------
SKETCH_CONSTRAINT_BY_NAME = {
    "horizontal": ("sgHORIZONTAL", 1),
    "vertical": ("sgVERTICAL", 1),
    "coincident": ("sgCOINCIDENT", 2),
    "parallel": ("sgPARALLEL", 2),
    "perpendicular": ("sgPERPENDICULAR", 2),
    "tangent": ("sgTANGENT", 2),
    "equal": ("sgSAMELENGTH", 2),
    "concentric": ("sgCONCENTRIC", 2),
    "midpoint": ("sgATMIDDLE", 2),
    "collinear": ("sgCOLINEAR", 2),
    "symmetric": ("sgSYMMETRIC", 3),
    "fix": ("sgFIXED", 1),
}

# --- Default reference plane names, in tree ordinal order -------------------
# SolidWorks localises these; the ordinal fallback in selection.py resolves
# them language-independently.
DEFAULT_PLANE_ORDINALS = {"front": 0, "top": 1, "right": 2}

PLANE_ALIASES = {
    "front": "Front Plane",
    "front plane": "Front Plane",
    "xy": "Front Plane",
    "top": "Top Plane",
    "top plane": "Top Plane",
    "xz": "Top Plane",
    "right": "Right Plane",
    "right plane": "Right Plane",
    "yz": "Right Plane",
}

# --- SolidWorks major revision -> marketing year ----------------------------
# IModelDoc2/ISldWorks.RevisionNumber major component.
REVISION_TO_YEAR = {
    22: 2014,
    23: 2015,
    24: 2016,
    25: 2017,
    26: 2018,
    27: 2019,
    28: 2020,
    29: 2021,
    30: 2022,
    31: 2023,
    32: 2024,
    33: 2025,
    34: 2026,
    35: 2027,
}


def year_for_revision(revision: str):
    """Map a RevisionNumber string like '33.2.0' to the marketing year (2025)."""
    try:
        major = int(str(revision).split(".")[0])
    except (ValueError, AttributeError, IndexError):
        return None
    return REVISION_TO_YEAR.get(major)


# --- Directly tested versions -------------------------------------------------
# Years this server's tools have actually been exercised against a live
# SolidWorks instance, feature by feature, not merely "the revision number maps
# to a known year". Every other year in REVISION_TO_YEAR is *unverified but
# structurally supported*: the COM interfaces this server calls have been stable
# across SolidWorks releases for a decade, and constants.sync_enums() re-reads
# every bound enum from that install's own swconst.tlb at connect time, so a
# version with different underlying integer values still gets the *correct*
# ones for itself rather than this server's hardcoded fallbacks. See
# SolidWorksSession.version_support() for how this is combined into one verdict.
VERIFIED_VERSIONS = {2023}


def version_support(year: int | None, revision: str | None, constants_verified: bool) -> dict:
    """Collapse version/constant knowledge into one verdict a caller can act on.

    Pure function (no COM access) so it is unit-testable without a live
    SolidWorks connection -- see :meth:`SolidWorksSession.version_support` for
    the live wrapper that supplies the three inputs.

    Args:
        year: Marketing year from :func:`year_for_revision`, or ``None`` if the
            revision was not recognized.
        revision: Raw ``RevisionNumber`` string, used only in the unsupported
            message.
        constants_verified: Whether ``swconst.tlb`` was read successfully for
            this install (``constants.table()`` returned entries).

    Returns:
        A dict with ``level`` (``"verified"``, ``"compatible"``, ``"degraded"``,
        or ``"unsupported"``), the three booleans that produced it, an overall
        ``supported`` flag, and a human-readable ``message``.
    """
    recognized = year is not None
    tested_live = year in VERIFIED_VERSIONS if recognized else False

    if tested_live:
        level = "verified"
        message = f"SolidWorks {year} has been directly tested against this server's tools."
    elif recognized and constants_verified:
        level = "compatible"
        message = (
            f"SolidWorks {year} has not been directly tested, but its enum constants "
            "were read successfully from this install's own type library, so the "
            "values this server uses match what this version actually expects. "
            "Behaviour should match tested versions."
        )
    elif recognized:
        level = "degraded"
        message = (
            f"SolidWorks {year} is a recognized version, but its enum constants could "
            "not be read from swconst.tlb, so this server is falling back to values "
            "verified on a different version. Preference toggles and some feature "
            "calls may use the wrong constant and either fail or silently do the "
            "wrong thing."
        )
    else:
        level = "unsupported"
        message = (
            f"Revision '{revision}' was not recognized (no known marketing year). "
            "This server has not been validated against this SolidWorks release at all. "
            "It may still work if the COM interfaces are unchanged, but tool use might "
            "cause errors."
        )

    return {
        "level": level,
        "recognized_version": recognized,
        "constants_verified": constants_verified,
        "tested_live": tested_live,
        "supported": recognized and constants_verified,
        "message": message,
    }


def rebuild_derived_tables() -> None:
    """Recompute the name-to-value lookup tables from the current scalars.

    The tables above are built at import time, so they capture whatever the
    hand-maintained literals said. Once
    :func:`solidworks_mcp.com.constants.sync_enums` replaces those literals with the
    values the install actually reports, the tables are stale and must be rebuilt --
    otherwise a corrected constant (``MATE_LOCK`` 15 -> 16, say) would be right
    everywhere except in the lookup callers actually go through.
    """
    global MATE_TYPE_BY_NAME, MATE_NAME_BY_TYPE, ALIGN_BY_NAME, FLANGE_POS_BY_NAME

    MATE_TYPE_BY_NAME = {
        "coincident": MATE_COINCIDENT,
        "concentric": MATE_CONCENTRIC,
        "perpendicular": MATE_PERPENDICULAR,
        "parallel": MATE_PARALLEL,
        "tangent": MATE_TANGENT,
        "distance": MATE_DISTANCE,
        "angle": MATE_ANGLE,
        "symmetric": MATE_SYMMETRIC,
        "lock": MATE_LOCK,
        "width": MATE_WIDTH,
    }
    MATE_NAME_BY_TYPE = {v: k for k, v in MATE_TYPE_BY_NAME.items()}

    ALIGN_BY_NAME = {
        "aligned": ALIGN_ALIGNED,
        "anti_aligned": ALIGN_ANTI_ALIGNED,
        "closest": ALIGN_CLOSEST,
    }

    FLANGE_POS_BY_NAME = {
        "material_inside": FLANGE_POS_MATERIAL_INSIDE,
        "material_outside": FLANGE_POS_MATERIAL_OUTSIDE,
        "bend_outside": FLANGE_POS_BEND_OUTSIDE,
        "centerline": FLANGE_POS_BEND_CENTERLINE,
        "bend_sharp": FLANGE_POS_BEND_SHARP,
        "bend_tangent": FLANGE_POS_BEND_TANGENT,
    }

    # Updated in place: the feature-definition adapters hold these dict objects.
    HEM_TYPE_BY_NAME.clear()
    HEM_TYPE_BY_NAME.update(
        {
            "open": HEM_TYPE_OPEN,
            "closed": HEM_TYPE_CLOSED,
            "tear_drop": HEM_TYPE_TEAR_DROP,
            "rolled": HEM_TYPE_ROLLED,
            "double": HEM_TYPE_DOUBLE,
        }
    )
    HEM_POSITION_BY_NAME.clear()
    HEM_POSITION_BY_NAME.update({"inside": HEM_POSITION_INSIDE, "outside": HEM_POSITION_OUTSIDE})
