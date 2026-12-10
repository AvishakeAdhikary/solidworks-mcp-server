"""Fake SolidWorks application, documents, managers, features and mates.

Faithful to the pywin32 late-binding shapes the production code is written
against:

* COM members are capitalised. A member the build does not expose raises
  ``AttributeError`` -- exactly what ``compat.has_member``/``invoke_first`` key on.
* Methods are callables; object-valued properties are plain (non-callable) values.
* Any member can be made to fail: return null, raise a COM error, or vanish.
* Every capitalised member call is recorded in ``obj.calls`` for assertions.
"""

from __future__ import annotations

from itertools import count

from .geometry import FakeBody, FakeVertex

_UNSET = object()
_feature_ids = count(1)


class FakeComError(Exception):
    """Shaped like ``pywintypes.com_error``: (hresult, text, excepinfo, argerr)."""

    def __init__(self, text: str = "Exception occurred.", hresult: int = -2147352567):
        super().__init__(hresult, text, None, None)


class FakeVariant:
    """Stand-in for ``win32com.client.VARIANT``; by-ref out-params write ``.value``."""

    def __init__(self, kind: str, value):
        self.kind = kind
        self.value = value

    def __repr__(self):
        return f"FakeVariant({self.kind}, {self.value!r})"


class FakeVariants:
    """VARIANT backend for ``compat.set_variant_backend`` when pywin32 is absent."""

    def null_dispatch(self):
        return FakeVariant("dispatch", None)

    def dispatch_array(self, items):
        return FakeVariant("dispatch_array", list(items))

    def double_array(self, values):
        return FakeVariant("double_array", list(values))

    def int_array(self, values):
        return FakeVariant("int_array", list(values))

    def byref_int(self, initial):
        return FakeVariant("byref_int", initial)

    def byref_str(self, initial):
        return FakeVariant("byref_str", initial)

    def byref_variant(self):
        return FakeVariant("byref_variant", None)

    def byref_bool(self, initial):
        return FakeVariant("byref_bool", initial)

    def is_dispatch(self, value):
        return False

    def call_method(self, obj, name, args):
        return getattr(obj, name)(*args)

    def set_indexed_property(self, obj, name, index, value):
        store = getattr(obj, name, None)
        if not isinstance(store, dict):
            store = {}
            setattr(obj, name, store)
        store[index] = value


def unwrap(value):
    """The Python value inside a VARIANT (pywin32 or fake), else the value itself."""
    inner = getattr(value, "value", _UNSET)
    if inner is not _UNSET and type(value).__name__ in {"FakeVariant", "VARIANT"}:
        return inner
    return value


def set_out(variant, value) -> None:
    """Write a by-reference out-parameter, the way SolidWorks fills ``ref`` args."""
    if variant is not None and hasattr(variant, "value"):
        variant.value = value


class FakeComObject:
    """Base class: call recording, per-member failure injection, dynamic members."""

    def __init__(self):
        object.__setattr__(self, "calls", [])
        object.__setattr__(self, "_overrides", {})
        object.__setattr__(self, "_missing", set())
        object.__setattr__(self, "_handlers", {})

    # -- test controls -----------------------------------------------------

    def fail(self, name: str, *, returns=None, raises: Exception | None = None, missing: bool = False):
        """Make ``name`` return ``returns`` (default null), raise, or not exist."""
        if missing:
            self._missing.add(name)
        elif raises is not None:
            self._overrides[name] = ("raise", raises)
        else:
            self._overrides[name] = ("return", returns)
        return self

    def restore(self, name: str):
        self._overrides.pop(name, None)
        self._missing.discard(name)
        return self

    def handle(self, name: str, func):
        """Expose ``name`` as a method implemented by ``func(*args)``."""
        self._handlers[name] = func
        return self

    def called(self, name: str) -> list[tuple]:
        """Argument tuples of every call to ``name``."""
        return [args for member, args in self.calls if member == name]

    # -- attribute protocol ------------------------------------------------

    def __getattribute__(self, name):
        get = object.__getattribute__
        if not name[:1].isupper():
            return get(self, name)

        if name in get(self, "_missing"):
            raise AttributeError(f"<fake COM>.{name}")
        calls = get(self, "calls")

        overrides = get(self, "_overrides")
        if name in overrides:
            mode, payload = overrides[name]

            def stub(*args):
                calls.append((name, args))
                if mode == "raise":
                    raise payload
                return payload

            return stub

        handlers = get(self, "_handlers")
        if name in handlers:
            func = handlers[name]

            def handled(*args):
                calls.append((name, args))
                return func(*args)

            return handled

        value = get(self, name)
        if callable(value) and hasattr(value, "__self__"):

            def recorded(*args):
                calls.append((name, args))
                return value(*args)

            return recorded
        return value


# ---------------------------------------------------------------------------
# Features and feature data
# ---------------------------------------------------------------------------


class FakeDefinition(FakeComObject):
    """A feature-data object (``IHemFeatureData``, ``IGearMateFeatureData``...).

    Arbitrary properties are passed as keyword arguments and stay settable.
    """

    def __init__(self, type_name: str = "FeatureData", **properties):
        super().__init__()
        self.TypeName = type_name
        self.accessed = False
        self.released = False
        for key, value in properties.items():
            setattr(self, key, value)

    def AccessSelections(self, top_doc, component):
        self.accessed = True
        return True

    def ReleaseSelectionAccess(self):
        self.released = True
        self.accessed = False


class FakeFeature(FakeComObject):
    """An ``IFeature`` node in a document's tree."""

    def __init__(
        self,
        name: str,
        type_name: str = "Extrusion",
        *,
        faces=None,
        edges=None,
        definition=None,
        specific=None,
        error_code: int = 0,
        is_warning: bool = False,
    ):
        super().__init__()
        self.Name = name
        self.type_name = type_name
        self.faces = list(faces or [])
        self.edges = list(edges or [])
        self.definition = definition
        self.specific = specific
        self.error_code = error_code
        self.is_warning = is_warning
        self.suppressed = False
        self.sub_features: list[FakeFeature] = []
        self.parent: FakeFeature | None = None
        self.doc: FakeDoc | None = None
        self.uid = next(_feature_ids)
        for entity in self.faces + self.edges:
            entity.feature = self

    # tree links
    def GetTypeName2(self):
        return self.type_name

    def GetTypeName(self):
        return self.type_name

    def GetNextFeature(self):
        if self.doc is None or self not in self.doc.features:
            return None
        index = self.doc.features.index(self)
        return self.doc.features[index + 1] if index + 1 < len(self.doc.features) else None

    def GetFirstSubFeature(self):
        return self.sub_features[0] if self.sub_features else None

    def GetNextSubFeature(self):
        if self.parent is None:
            return None
        siblings = self.parent.sub_features
        index = siblings.index(self)
        return siblings[index + 1] if index + 1 < len(siblings) else None

    def add_sub_feature(self, feature: FakeFeature) -> FakeFeature:
        feature.parent = self
        feature.doc = self.doc
        self.sub_features.append(feature)
        return feature

    # geometry produced by the feature
    def GetFaces(self):
        return tuple(self.faces) if self.faces else None

    def GetEdges(self):
        return tuple(self.edges) if self.edges else None

    # definition editing
    def GetDefinition(self):
        return self.definition

    def ModifyDefinition(self, definition, top_doc, component):
        definition.accessed = False
        return True

    def GetSpecificFeature2(self):
        return self.specific

    # state
    def GetErrorCode2(self, *out):
        if out:
            set_out(out[0], self.is_warning)
            return self.error_code
        return (self.error_code, self.is_warning)

    def SetSuppression2(self, state, config_option, config_names):
        self.suppressed = state == 0
        return True

    def IsSuppressed(self):
        return self.suppressed

    def Select2(self, append, mark):
        if self.doc is not None:
            self.doc._select(self, append, mark)
        return True


class FakeSketch(FakeFeature):
    def __init__(self, name: str):
        super().__init__(name, "ProfileFeature")
        self.segments: list = []
        self.points: list = []

    def GetSketchSegments(self):
        return tuple(self.segments) if self.segments else None

    def GetConstrainedStatus(self):
        return 2


class FakeSegment(FakeComObject):
    def __init__(self, kind: str, *points):
        super().__init__()
        self.kind = kind
        self.points = points
        self.ConstructionGeometry = False

    def Select4(self, append, data):
        return True


# ---------------------------------------------------------------------------
# Managers
# ---------------------------------------------------------------------------


class _SelectData:
    def __init__(self):
        self.Mark = 0


class FakeSelectionManager(FakeComObject):
    def __init__(self):
        super().__init__()
        self.items: list[tuple[object, int]] = []

    def GetSelectedObjectCount2(self, mark):
        return len(self.items)

    def GetSelectedObject6(self, index, mark):
        return self.items[index - 1][0] if 0 < index <= len(self.items) else None

    def GetSelectedObjectType3(self, index, mark):
        return 0

    def GetSelectedObjectMark(self, index):
        return self.items[index - 1][1] if 0 < index <= len(self.items) else 0

    def SetSelectedObjectMark(self, index, mark, action):
        if not 0 < index <= len(self.items):
            return False
        self.items[index - 1] = (self.items[index - 1][0], mark)
        return True

    def CreateSelectData(self):
        return _SelectData()


class FakeSketchManager(FakeComObject):
    def __init__(self, doc: FakeDoc):
        super().__init__()
        self._doc = doc
        self.ActiveSketch = None
        self.AddToDB = False
        self.DisplayWhenAdded = True
        self._sketch_count = 0

    def InsertSketch(self, update):
        if self.ActiveSketch is not None:
            self.ActiveSketch = None
            return None
        self._sketch_count += 1
        sketch = FakeSketch(f"Sketch{self._sketch_count}")
        self._doc.add_feature(sketch)
        self.ActiveSketch = sketch
        return None

    def Insert3DSketch(self, update):
        if self.ActiveSketch is not None:
            self.ActiveSketch = None
            return None
        self._sketch3d_count = getattr(self, "_sketch3d_count", 0) + 1
        sketch = FakeSketch(f"3DSketch{self._sketch3d_count}")
        sketch.type_name = "3DProfileFeature"
        self._doc.add_feature(sketch)
        self.ActiveSketch = sketch
        return None

    def Create3PointArc(self, *args):
        return self._add(FakeSegment("arc", *args))

    def CreateSpline3(self, *args):
        return self._add(FakeSegment("spline", *args))

    def CreateFillet(self, radius, corners):
        return self._add(FakeSegment("fillet", radius))

    def _add(self, segment):
        if self.ActiveSketch is not None:
            self.ActiveSketch.segments.append(segment)
        return segment

    def CreateLine(self, *args):
        return self._add(FakeSegment("line", *args))

    def CreateCenterLine(self, *args):
        segment = FakeSegment("centerline", *args)
        segment.ConstructionGeometry = True
        return self._add(segment)

    def CreateCornerRectangle(self, *args):
        return tuple(self._add(FakeSegment("line", *args)) for _ in range(4))

    def CreateCenterRectangle(self, *args):
        return tuple(self._add(FakeSegment("line", *args)) for _ in range(4))

    def CreateCircleByRadius(self, *args):
        return self._add(FakeSegment("circle", *args))

    def CreateCircle(self, *args):
        return self._add(FakeSegment("circle", *args))

    def CreatePoint(self, *args):
        return self._add(FakeSegment("point", *args))


class FakeFeatureManager(FakeComObject):
    """``IFeatureManager``. Creation methods are registered per test via ``creates``."""

    def __init__(self, doc: FakeDoc):
        super().__init__()
        self._doc = doc
        self.definitions: dict[int, object] = {}
        self.created: list[FakeFeature] = []

    def creates(self, method: str, type_name: str, base_name: str | None = None, *, body=None):
        """Register ``method`` as a creation API that appends a feature and returns it."""

        def create(*args):
            feature = self._doc.new_feature(base_name or type_name, type_name)
            if body is not None:
                self._doc.bodies = [body]
                feature.faces = list(body.faces)
                feature.edges = list(body.edges)
                for entity in feature.faces + feature.edges:
                    entity.feature = feature
            self.created.append(feature)
            return feature

        return self.handle(method, create)

    def CreateDefinition(self, feature_id):
        return self.definitions.get(feature_id)

    def CreateFeature(self, definition):
        feature = self._doc.new_feature(
            getattr(definition, "TypeName", "Feature"), getattr(definition, "TypeName", "Feature")
        )
        feature.definition = definition
        self.created.append(feature)
        return feature

    def EditRollback(self, mode, name):
        return True


class FakeExtension(FakeComObject):
    def __init__(self, doc: FakeDoc):
        super().__init__()
        self._doc = doc

    def SelectByID2(self, name, kind, x, y, z, append, mark, callout, option):
        target = self._doc.find(name) if name else None
        if target is None:
            return False
        self._doc._select(target, append, mark)
        return True

    def GetWhatsWrongCount(self):
        return self._doc.whats_wrong

    def NeedsRebuild2(self):
        return 0


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------


class FakeDoc(FakeComObject):
    DOC_TYPE = 1

    def __init__(self, title: str = "Part1", *, bodies=None, default_planes: bool = True):
        super().__init__()
        self.title = title
        self.path = ""
        self.features: list[FakeFeature] = []
        self.bodies: list[FakeBody] = list(bodies or [])
        self.whats_wrong = 0
        self.rebuilds = 0
        self.SelectionManager = FakeSelectionManager()
        self.SketchManager = FakeSketchManager(self)
        self.FeatureManager = FakeFeatureManager(self)
        self.Extension = FakeExtension(self)
        if default_planes:
            for plane in ("Front Plane", "Top Plane", "Right Plane"):
                self.add_feature(FakeFeature(plane, "RefPlane"))
            self.add_feature(FakeFeature("Origin", "OriginProfileFeature"))
        for body in self.bodies:
            self._own(body)

    # -- helpers for tests -------------------------------------------------

    def _own(self, body):
        for entity in list(body.faces) + list(body.edges):
            entity.owner = self

    def add_feature(self, feature: FakeFeature) -> FakeFeature:
        feature.doc = self
        self.features.append(feature)
        for entity in feature.faces + feature.edges:
            entity.owner = self
        return feature

    def new_feature(self, base: str, type_name: str) -> FakeFeature:
        same = sum(1 for f in self.features if f.type_name == type_name) + 1
        return self.add_feature(FakeFeature(f"{base}{same}", type_name))

    def find(self, name: str):
        for feature in self.features:
            if feature.Name == name:
                return feature
            for sub in feature.sub_features:
                if sub.Name == name:
                    return sub
        return None

    def set_bodies(self, *bodies):
        self.bodies = list(bodies)
        for body in self.bodies:
            self._own(body)

    def _select(self, entity, append, mark):
        manager = self.SelectionManager
        if not append:
            manager.items.clear()
        manager.items.append((entity, mark))

    # -- IModelDoc2 --------------------------------------------------------

    def GetType(self):
        return self.DOC_TYPE

    def GetTitle(self):
        return self.title

    def GetPathName(self):
        return self.path

    def FirstFeature(self):
        return self.features[0] if self.features else None

    def GetBodies2(self, body_type, visible_only):
        return tuple(self.bodies) if self.bodies else None

    def ClearSelection2(self, all_):
        self.SelectionManager.items.clear()
        return None

    def EditRebuild3(self):
        self.rebuilds += 1
        return True

    def ForceRebuild3(self, top_only):
        self.rebuilds += 1
        return True

    def EditDelete(self):
        for entity, _mark in list(self.SelectionManager.items):
            if isinstance(entity, FakeFeature):
                if entity in self.features:
                    self.features.remove(entity)
                elif entity.parent is not None:
                    entity.parent.sub_features.remove(entity)
        self.SelectionManager.items.clear()
        return True

    def EditSketch(self):
        return None


class FakePart(FakeDoc):
    DOC_TYPE = 1


class FakeTransform:
    def __init__(self, values=None):
        self.ArrayData = tuple(values or [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0])


class FakeComponent(FakeComObject):
    def __init__(self, name: str, body: FakeBody | None = None, *, fixed: bool = False):
        super().__init__()
        self.Name2 = name
        self.body = body
        self.fixed = fixed
        self.ReferencedConfiguration = "Default"
        self.Transform2 = FakeTransform()
        self.selected = False

    def IsFixed(self):
        return self.fixed

    def IsSuppressed(self):
        return False

    def GetPathName(self):
        return f"C:/parts/{self.Name2.rsplit('-', 1)[0]}.sldprt"

    def GetChildren(self):
        return None

    def GetBodies2(self, body_type):
        return (self.body,) if self.body is not None else None

    def Select4(self, append, data, show_popup):
        self.selected = True
        return True


class FakeMate(FakeComObject):
    """``IMate2``: what ``GetSpecificFeature2`` returns for a mate feature."""

    def __init__(self, type_code: int, alignment: int = 2, entities=()):
        super().__init__()
        self.Type = type_code
        self.Alignment = alignment
        self.entities = list(entities)
        self.Flipped = False

    def MateEntity(self, index):
        return self.entities[index] if 0 <= index < len(self.entities) else None

    def GetMateEntityCount(self):
        return len(self.entities)


class FakeAssembly(FakeDoc):
    DOC_TYPE = 2

    def __init__(self, title: str = "Assem1", *, components=()):
        super().__init__(title)
        self.components = list(components)
        self.mate_group = self.add_feature(FakeFeature("Mates", "MateGroup"))
        self.mate_data: dict[int, FakeDefinition] = {}
        self.next_mate_error = 0
        for component in self.components:
            if component.body is not None:
                self._own(component.body)

    def GetComponents(self, top_level_only):
        return tuple(self.components) if self.components else None

    def _new_mate(self, type_code, alignment, data=None):
        index = len(self.mate_group.sub_features) + 1
        mate = FakeMate(type_code, alignment)
        feature = FakeFeature(f"Mate{index}", "MateCoincident", specific=mate, definition=data)
        feature.error_code = self.next_mate_error
        self.mate_group.add_sub_feature(feature)
        return mate, feature

    def AddMate5(self, mate_type, align, flip, *rest):
        error_status = rest[-1] if rest else None
        mate, _feature = self._new_mate(mate_type, align)
        set_out(error_status, 1)  # swAddMateError_NoError
        return mate

    def CreateMateData(self, mate_type):
        return self.mate_data.get(mate_type)

    def CreateMate(self, data):
        _mate, feature = self._new_mate(
            getattr(data, "mate_type", -1), getattr(data, "MateAlignment", 2), data
        )
        return feature


class FakeApp(FakeComObject):
    """``ISldWorks``."""

    def __init__(self, doc: FakeDoc | None = None, *, revision: str = "31.1.0"):
        super().__init__()
        self.RevisionNumber = revision
        self.documents: list[FakeDoc] = [doc] if doc is not None else []
        self.ActiveDoc = doc
        self.Visible = True

    def activate(self, doc: FakeDoc):
        if doc not in self.documents:
            self.documents.append(doc)
        self.ActiveDoc = doc

    def NewDocument(self, template, paper, width, height):
        doc = (
            FakeAssembly(f"Assem{len(self.documents) + 1}")
            if "asm" in str(template).lower()
            else FakePart(f"Part{len(self.documents) + 1}")
        )
        self.activate(doc)
        return doc

    def GetUserPreferenceStringValue(self, pref):
        return ""

    def SetUserPreferenceToggle(self, pref, value):
        return None


# ---------------------------------------------------------------------------
# Hole Wizard / Advanced Hole
# ---------------------------------------------------------------------------


class FakeSketchPoint(FakeComObject):
    """``ISketchPoint``: ``SetCoords`` returns False unless the sketch is open (2023)."""

    def __init__(self, doc, x, y):
        super().__init__()
        self._doc = doc
        self.X, self.Y = x, y

    def SetCoords(self, x, y, z):
        if not getattr(self._doc, "editing", False):
            return False
        self.X, self.Y = x, y
        return True


class FakeHoleData(FakeDefinition):
    """``IWizardHoleFeatureData2`` as 2023 behaves: ``InitializeHole`` loads defaults, the
    thread properties cannot be written before the feature exists (``AttributeError``)."""

    LOCKED_BEFORE_CREATE = frozenset(
        {"ThreadDiameter", "ThreadDepth", "ThreadEndCondition", "ReverseDirection"}
    )
    TAP_TYPES = {4: 31, 3: 37}
    TYPES = {0: 10, 1: 44, 2: 22}

    def __init__(self):
        super().__init__("HoleWzd")
        object.__setattr__(self, "created", False)
        object.__setattr__(self, "initialized", None)
        object.__setattr__(self, "Type", 25)

    def __setattr__(self, name, value):
        if name in self.LOCKED_BEFORE_CREATE and not self.created:
            raise AttributeError(f"Property '<unknown>.{name}' can not be set.")
        object.__setattr__(self, name, value)

    def InitializeHole(self, hole_type, standard, fastener, size, end):
        self.initialized = (hole_type, standard, fastener, size, end)
        self.Type = self.TAP_TYPES.get(hole_type) or self.TYPES.get(hole_type, 25)
        self.EndCondition = end
        self.FastenerSize = size
        if hole_type == 4:
            self.TapDrillDiameter = 0.005
            self.TapDrillDepth = 0.1
        else:
            self.HoleDiameter = 0.0066
            self.HoleDepth = 0.1
        if hole_type == 0:
            self.CounterBoreDiameter, self.CounterBoreDepth = 0.011, 0.0064
        if hole_type == 1:
            self.CounterSinkDiameter, self.CounterSinkAngle = 0.0126, 90.0
        return None

    def mark_created(self):
        object.__setattr__(self, "created", True)
        if self.Type in (31, 33):
            object.__setattr__(self, "ThreadDiameter", 0.006)


class FakeHoleWizard:
    """Installs Hole Wizard and Advanced Hole creation on a part.

    The hole feature has the sub-features of 2023: the position sketch first (one point, the
    pick snapped a little off its target) and the profile sketch second. Tests read
    ``wizard.features``, ``wizard.data`` and the position points.
    """

    def __init__(self, doc: FakeDoc, *, snap=(0.0003, -0.0002), top=0.01):
        from .geometry import FakeBody  # noqa: F401 - documents the dependency

        self.doc = doc
        self.snap = snap
        self.top = top
        self.features: list[FakeFeature] = []
        self.data: list[FakeHoleData] = []
        self.refuse_sizes: set[str] = set()
        self.advanced_results: tuple = (0, 0)
        self.advanced_creates = True
        self.advanced_calls: list[tuple] = []
        self.wizard5_calls: list[tuple] = []
        doc.editing = False
        doc.handle("EditSketch", self._edit_sketch)
        doc.SketchManager.handle("InsertSketch", self._insert_sketch)
        doc.SketchManager.handle("CreatePoint", self._create_point)
        doc.Extension.handle("SelectByID2", self._select_by_id)
        doc.Extension.handle("CreateAdvancedHoleElementData", self._element)
        doc.FeatureManager.definitions[25] = None
        doc.FeatureManager.handle("CreateDefinition", self._create_definition)
        doc.FeatureManager.handle("CreateFeature", self._create_feature)
        doc.FeatureManager.handle("HoleWizard5", self._hole_wizard5)
        doc.FeatureManager.handle("AdvancedHole2", self._advanced_hole2)
        self.elements: list[FakeDefinition] = []
        self._active: FakeSketch | None = None

    # -- selection and sketches -------------------------------------------

    def _select_by_id(self, name, kind, x, y, z, append, mark, callout, option):
        for body in self.doc.bodies:
            for face in body.faces:
                x0, y0, z0, x1, y1, z1 = face.box
                eps = 1e-6
                if x0 - eps <= x <= x1 + eps and y0 - eps <= y <= y1 + eps and z0 - eps <= z <= z1 + eps:
                    self.doc._select(face, append, mark)
                    return True
        return False

    def _edit_sketch(self):
        self.doc.editing = True
        selected = [item for item, _mark in self.doc.SelectionManager.items]
        self._active = selected[0] if selected and isinstance(selected[0], FakeSketch) else None

    def _insert_sketch(self, update):
        self.doc.editing = False
        self._active = None

    def _create_point(self, x, y, z):
        sketch = self._active
        if sketch is None:
            return None
        point = FakeSketchPoint(self.doc, x, y)
        sketch.points.append(point)
        return point

    # -- hole features -----------------------------------------------------

    def _create_definition(self, feature_id):
        return FakeHoleData() if feature_id == 25 else None

    def _hole_feature(self, data: FakeHoleData, name: str) -> FakeFeature:
        feature = self.doc.new_feature(name, "HoleWzd")
        feature.definition = data
        position = feature.add_sub_feature(FakeSketch("Sketch-position"))
        profile = feature.add_sub_feature(FakeSketch("Sketch-profile"))
        for sketch, count_ in ((position, 1), (profile, 9)):
            sketch.specific = sketch
            sketch.points = [
                FakeSketchPoint(self.doc, self.snap[0] if i == 0 else 0.0, self.snap[1] if i == 0 else 0.0)
                for i in range(count_)
            ]
            sketch.handle("GetSketchPoints2", lambda s=sketch: tuple(s.points))
            sketch.ModelToSketchTransform = FakeTransform(
                (1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, self.top, 1, 0, 0, 0)
            )
        # the position sketch starts at the pick, which the selected face gave
        picked = [item for item, _mark in self.doc.SelectionManager.items]
        if picked and hasattr(picked[0], "box"):
            x0, y0, _z0, x1, y1, _z1 = picked[0].box
            position.points[0].X = (x0 + x1) / 2 + self.snap[0]
            position.points[0].Y = (y0 + y1) / 2 + self.snap[1]
        data.mark_created()
        if data.Type == 31 and not getattr(data, "ThreadDepth", 0):
            feature.error_code, feature.is_warning = 51, True

        def modify(definition, top_doc, component, feature=feature):
            definition.accessed = False
            if getattr(definition, "ThreadDepth", 0):
                feature.error_code, feature.is_warning = 0, False
            return True

        feature.handle("ModifyDefinition", modify)
        self.features.append(feature)
        self.data.append(data)
        return feature

    def _create_feature(self, data):
        if str(getattr(data, "FastenerSize", "")) in self.refuse_sizes:
            return None
        return self._hole_feature(data, "Hole Wizard")

    def _hole_wizard5(self, *args):
        self.wizard5_calls.append(args)
        data = FakeHoleData()
        data.InitializeHole(args[0], args[1], args[2], args[3], args[4])
        data.Length = args[7]
        data.HoleDiameter, data.HoleDepth = args[5], args[6]
        return self._hole_feature(data, "Hole Wizard Slot")

    # -- advanced hole -----------------------------------------------------

    def _element(self, kind):
        element = FakeDefinition("AdvancedHoleElement", ElementType=kind, Orientation=0)
        self.elements.append(element)
        return element

    def _advanced_hole2(self, near, far, baseline, custom, tip, results):
        self.advanced_calls.append((near, far, baseline, custom, tip))
        set_out(results, self.advanced_results)
        if not self.advanced_creates:
            return None
        return self._hole_feature(FakeHoleData(), "Advanced Hole")


def make_session(doc: FakeDoc | None = None, app: FakeApp | None = None, **config):
    """A real ``SolidWorksSession`` whose application handle is a fake.

    Everything above the COM boundary -- ``require_doc``, ``doc_type``, the STA
    worker -- is the production code. Call ``session.shutdown()`` when done (the
    ``sw`` fixture in ``conftest.py`` does).
    """
    from solidworks_mcp.com import enums
    from solidworks_mcp.com.connection import SolidWorksSession
    from solidworks_mcp.config import Config

    settings = Config(log_file="", **config)
    session = SolidWorksSession(settings)
    session._app = app or FakeApp(doc)
    session._revision = session._app.RevisionNumber
    session._year = enums.year_for_revision(session._revision)
    return session


# ---------------------------------------------------------------------------
# Drawings: sheets, views, tables
# ---------------------------------------------------------------------------


class FakeVertexBody(FakeBody):
    """A body that also lists its vertices (``IBody2.GetVertices``): the distinct edge ends."""

    def GetVertices(self):
        seen, out = set(), []
        for edge in self.edges:
            for end in (edge.start, edge.end):
                if end is not None and tuple(end) not in seen:
                    seen.add(tuple(end))
                    out.append(FakeVertex(end))
        return tuple(out)


class _FakePick:
    """What ``SelectByID2`` selects in a drawing: a kind at a sheet position."""

    SELECT_TYPES = {"VERTEX": 3, "EDGE": 1, "FACE": 2}

    def __init__(self, kind: str, x: float, y: float):
        self.kind, self.x, self.y = kind, x, y
        self.type_code = self.SELECT_TYPES.get(kind, 0)


class _ViewPick:
    """The drawing view that every pick in it selects first (selection type 12)."""

    type_code = 12


class FakeDrawingSelectionManager(FakeSelectionManager):
    def GetSelectedObjectType3(self, index, mark):
        if 0 < index <= len(self.items):
            return getattr(self.items[index - 1][0], "type_code", 0)
        return 0


class FakeDrawingExtension(FakeExtension):
    """``SelectByID2`` by sheet position; a pick of a kind already selected there toggles it off."""

    def SelectByID2(self, name, kind, x, y, z, append, mark, callout, option):
        manager = self._doc.SelectionManager
        if not append:
            manager.items.clear()
        if not manager.items:
            manager.items.append((_ViewPick(), 0))
        for item, _mark in list(manager.items):
            if isinstance(item, _FakePick) and (item.kind, item.x, item.y) == (kind, x, y):
                manager.items = [entry for entry in manager.items if entry[0] is not item]
                return False
        if (kind, round(x, 6), round(y, 6)) in self._doc.unpickable:
            return False
        manager.items.append((_FakePick(kind, x, y), mark))
        return True


class FakeAnnotation(FakeComObject):
    def __init__(self, table):
        super().__init__()
        self.table = table

    def GetName(self):
        return self.table.name

    def Select2(self, append, mark):
        doc = self.table.doc
        if not append:
            doc.SelectionManager.items.clear()
        doc.SelectionManager.items.append((self.table, mark))
        return True


class _OleShim:
    """``table._oleobj_``: the dispatch-id property put the ops use for cell text."""

    def __init__(self, table):
        self.table = table

    def GetIDsOfNames(self, name):
        return name

    def Invoke(self, dispid, lcid, flags, want_result, *args):
        if dispid != "Text" or flags != 4 or len(args) != 3:
            raise FakeComError("Member not found.")
        row, column, text = args
        self.table.texts[(row, column)] = text


class FakeTable(FakeComObject):
    """An ``ITableAnnotation`` (and its subtypes) with ``RowCount`` / ``ColumnCount`` and cell text."""

    def __init__(self, doc, kind: str, rows: int, columns: int, name: str | None = None):
        super().__init__()
        self.doc = doc
        self.kind = kind
        self.data_rows = rows
        self.ColumnCount = columns
        self.texts: dict[tuple[int, int], str] = {}
        self.Title = ""
        self.TitleVisible = False
        self.name = name or f"DetailItem{len(doc.tables) + 1}"
        self._oleobj_ = _OleShim(self)
        doc.tables.append(self)

    @property
    def RowCount(self):
        """A visible title is a row of its own (2023), shifting the data rows down."""
        return self.data_rows + (1 if self.TitleVisible else 0)

    def Text(self, row, column):
        return self.texts.get((row, column), "")

    def GetAnnotation(self):
        return FakeAnnotation(self)


class FakeSheet(FakeComObject):
    """``ISheet``: ``GetProperties2`` = (paper, template, scale1, scale2, first angle, width, height, 1)."""

    def __init__(self, doc, name: str = "Sheet1"):
        super().__init__()
        self.doc = doc
        self.name = name
        self.paper, self.template, self.scale1, self.scale2 = 8, 13, 2.0, 1.0
        self.first_angle, self.width, self.height = False, 0.42, 0.297
        self.template_name = "*.drt"
        self.SheetFormatVisible = True

    def GetName(self):
        return self.name

    def GetTemplateName(self):
        return self.template_name

    def GetSheetFormatName(self):
        return "Sheet Format1"

    def GetProperties2(self):
        return (
            float(self.paper), float(self.template), self.scale1, self.scale2,
            1.0 if self.first_angle else 0.0, self.width, self.height, 1.0,
        )  # fmt: skip

    def InsertRevisionTable2(self, use_anchor, x, y, anchor, template, shape, auto_update):
        return self.doc._make_table(
            "revision", 2, 5, ("InsertRevisionTable2", use_anchor, x, y, anchor, template)
        )

    def InsertRevisionTable(self, use_anchor, x, y, anchor, template):
        return self.doc._make_table(
            "revision", 2, 5, ("InsertRevisionTable", use_anchor, x, y, anchor, template)
        )


class FakeView(FakeComObject):
    """A drawing view (``IView``). The first view of a drawing is the sheet itself."""

    def __init__(self, doc, name: str, model=None, *, position=(0.1, 0.15), scale=2.0, matrix=None):
        super().__init__()
        self.doc = doc
        self.Name = name
        self.ReferencedDocument = model
        self.ReferencedConfiguration = "Default"
        self.Position = tuple(position)
        self.ScaleDecimal = scale
        # model -> sheet: translation puts the model origin at ``position`` minus half the part
        self.ModelToViewTransform = FakeTransform(
            matrix or [1, 0, 0, 0, 1, 0, 0, 0, 1, 0.02, 0.09, -0.008, scale, 0, 0, 0]
        )
        self.rows = {"bom": 2, "hole": None, "weldment_cut_list": 2, "weld": 1, "bend": 4, "punch": 3}
        self.null = set()  # table kinds whose Insert call returns null

    def GetNextView(self):
        views = self.doc.views
        index = views.index(self)
        return views[index + 1] if index + 1 < len(views) else None

    def GetTableAnnotations(self):
        return tuple(self.doc.tables) if self is self.doc.views[0] and self.doc.tables else None

    # -- tables ------------------------------------------------------------

    def _insert(self, kind, call, columns=4, rows=None):
        if kind in self.null:
            return None
        return self.doc._make_table(kind, rows if rows is not None else self.rows[kind], columns, call)

    def InsertBomTable4(
        self, use_anchor, x, y, anchor, bom_type, config, template, hidden, indented, detailed
    ):
        return self._bom("InsertBomTable4", use_anchor, x, y, anchor, bom_type, config, template)

    def _bom(self, name, use_anchor, x, y, anchor, bom_type, config, template):
        part = isinstance(self.ReferencedDocument, FakePart)
        if part and bom_type != 1:
            return None  # a part has no components: only "parts only" works (2023)
        return self._insert("bom", (name, use_anchor, x, y, anchor, bom_type, config, template))

    def InsertBomTable3(self, use_anchor, x, y, anchor, bom_type, config, template, hidden):
        return self._bom("InsertBomTable3", use_anchor, x, y, anchor, bom_type, config, template)

    def InsertHoleTable2(self, use_anchor, x, y, anchor, start, template):
        picks = [
            (item, mark) for item, mark in self.doc.SelectionManager.items if isinstance(item, _FakePick)
        ]
        datum = [item for item, mark in picks if mark == 1]
        holes = [item for item, mark in picks if mark == 2]
        if not datum:
            return None
        call = ("InsertHoleTable2", use_anchor, x, y, anchor, start, template)
        table = self._insert("hole", call, rows=1 + len(holes))
        table.picks = picks
        return table

    def InsertWeldmentTable(self, use_anchor, x, y, anchor, config, template):
        if config == "Default":  # 2023: only the empty configuration name worked on a part
            return None
        return self._insert(
            "weldment_cut_list", ("InsertWeldmentTable", use_anchor, x, y, anchor, config, template)
        )

    def InsertWeldTable(self, use_anchor, annotations, combine, x, y, anchor, config, template):
        call = ("InsertWeldTable", use_anchor, x, y, anchor, config, template)
        if "weld" in self.null:
            return False
        self._insert("weld", call)
        return True  # 2023 returns True whether or not there are welds

    def InsertBendTable(self, use_anchor, x, y, anchor, start, template):
        if not template:
            return None  # an empty template returns null (2023)
        return self._insert("bend", ("InsertBendTable", use_anchor, x, y, anchor, start, template))

    def InsertPunchTable(self, use_anchor, x, y, anchor, start, template):
        return self._insert("punch", ("InsertPunchTable", use_anchor, x, y, anchor, start, template))


class FakeDrawingDoc(FakeDoc):
    """``IDrawingDoc``: sheets (``SetupSheet6`` / ``NewSheet4``...), views and table inserts.

    ``self.views[0]`` is the sheet view; ``add_view`` appends a model view. Every table made is in
    ``self.tables`` with the call that made it in ``table.call``.
    """

    DOC_TYPE = 3

    def __init__(self, title: str = "Drawing1", **kwargs):
        super().__init__(title, default_planes=False, **kwargs)
        self.SelectionManager = FakeDrawingSelectionManager()
        self.Extension = FakeDrawingExtension(self)
        self.sheets: list[FakeSheet] = [FakeSheet(self)]
        self.current = self.sheets[0]
        self.tables: list[FakeTable] = []
        self.unpickable: set[tuple] = set()
        self.views: list[FakeView] = [FakeView(self, "Sheet1")]

    def add_view(self, model, name: str | None = None, **kwargs) -> FakeView:
        view = FakeView(self, name or f"Drawing View{len(self.views)}", model, **kwargs)
        self.views.append(view)
        return view

    def _make_table(self, kind, rows, columns, call) -> FakeTable:
        table = FakeTable(self, kind, rows, columns)
        table.call = call
        return table

    # -- sheets ------------------------------------------------------------

    def GetFirstView(self):
        return self.views[0]

    def GetCurrentSheet(self):
        return self.current

    def GetSheetNames(self):
        return tuple(sheet.name for sheet in self.sheets)

    def GetSheetCount(self):
        return len(self.sheets)

    def ActivateSheet(self, name):
        for sheet in self.sheets:
            if sheet.name == name:
                self.current = sheet
                return True
        return False

    def _apply(self, sheet, name, paper, template, s1, s2, first, template_name, width, height):
        sheet.name, sheet.paper, sheet.template = name, paper, template
        sheet.scale1, sheet.scale2, sheet.first_angle = s1, s2, first
        sheet.width, sheet.height = width, height
        sheet.template_name = "" if template == 13 else (template_name or f"<standard {paper}>.slddrt")
        return True

    def SetupSheet6(self, name, paper, template, s1, s2, first, template_name, w, h, view, notes, *zones):
        return self._apply(self.current, name, paper, template, s1, s2, first, template_name, w, h)

    def SetupSheet5(self, name, paper, template, s1, s2, first, template_name, w, h, view, notes):
        return self._apply(self.current, name, paper, template, s1, s2, first, template_name, w, h)

    def SetupSheet4(self, name, paper, template, s1, s2, first, template_name, w, h, view):
        return self._apply(self.current, name, paper, template, s1, s2, first, template_name, w, h)

    def SetupSheet3(self, name, paper, template, s1, s2, first, template_name, w, h):
        return self._apply(self.current, name, paper, template, s1, s2, first, template_name, w, h)

    def _new(self, name, paper, template, s1, s2, first, template_name, width, height):
        if any(sheet.name == name for sheet in self.sheets):
            return False
        sheet = FakeSheet(self, name)
        self.sheets.append(sheet)
        self.current = sheet
        return self._apply(sheet, name, paper, template, s1, s2, first, template_name, width, height)

    def NewSheet4(self, name, paper, template, s1, s2, first, template_name, w, h, view, *zones):
        return self._new(name, paper, template, s1, s2, first, template_name, w, h)

    def NewSheet3(self, name, paper, template, s1, s2, first, template_name, w, h, view):
        return self._new(name, paper, template, s1, s2, first, template_name, w, h)

    def NewSheet2(self, name, paper, template, s1, s2, first, template_name, w, h):
        return self._new(name, paper, template, s1, s2, first, template_name, w, h)

    # -- tables on the drawing ------------------------------------------------

    def InsertTableAnnotation2(self, use_anchor, x, y, anchor, template, rows, columns):
        return self._make_table(
            "general", rows, columns, ("InsertTableAnnotation2", use_anchor, x, y, anchor, template)
        )

    def EditDelete(self):
        for entity, _mark in list(self.SelectionManager.items):
            if isinstance(entity, FakeTable) and entity in self.tables:
                self.tables.remove(entity)
        self.SelectionManager.items.clear()
        return True


# ---------------------------------------------------------------------------
# Weldments
# ---------------------------------------------------------------------------


class FakeProfileFile(FakeComObject):
    """A ``.sldlfp`` opened read-only: only its configurations (the sizes) are readable."""

    def __init__(self, path: str, configurations):
        super().__init__()
        self.path = path
        self.configurations = tuple(configurations)

    def GetConfigurationNames(self):
        return self.configurations

    def GetTitle(self):
        return path_title(self.path)


def path_title(path: str) -> str:
    return str(path).replace("\\", "/").rsplit("/", 1)[-1]


class FakeWeldments:
    """Installs the weldment creation APIs of 2023 on a part's ``FeatureManager``.

    Quirks kept from the live run: ``InsertStructuralWeldment5`` returns null for a
    ``ConnectedSegmentsOption`` of 0 (1 and 2 work); ``InsertWeldmentTrimFeature2`` returns an
    error feature (code 51) when the boundary is empty; the end cap takes its faces from the
    selection and adds one cap body per face. Calls are recorded in ``*_calls`` lists and every
    created feature in ``features``. Member, cap and gusset bodies are real boxes, so face and
    body indices behave as on a live part.
    """

    def __init__(self, doc: FakeDoc, *, half: float = 0.01):
        self.doc = doc
        self.half = half
        self.features: list[FakeFeature] = []
        self.groups: list[FakeDefinition] = []
        self.member_calls: list[tuple] = []
        self.trim_calls: list[tuple] = []
        self.end_cap_calls: list[tuple] = []
        self.gusset_calls: list[tuple] = []
        self.bead_calls: list[tuple] = []
        self.weldment_calls = 0
        self.refuse: set[str] = set()
        manager = doc.FeatureManager
        for name, func in (
            ("InsertWeldmentFeature", self._insert_weldment),
            ("CreateStructuralMemberGroup", self._create_group),
            ("InsertStructuralWeldment5", self._members5),
            ("InsertStructuralWeldment4", self._members4),
            ("InsertWeldmentTrimFeature2", self._trim),
            ("InsertEndCapFeature3", self._end_cap),
            ("InsertGussetFeature3", self._gusset),
            ("InsertCosmeticWeldBead2", self._weld_bead),
            ("InsertCosmeticWeldBead", self._weld_bead_selected),
        ):
            manager.handle(name, func)
        for sketch_call in ("InsertSketch", "Insert3DSketch"):
            self._expose_sketches(doc.SketchManager, sketch_call)

    @staticmethod
    def _expose_sketches(manager, name: str) -> None:
        original = getattr(type(manager), name).__get__(manager)

        def insert(update, original=original, manager=manager):
            before = manager.ActiveSketch
            result = original(update)
            sketch = manager.ActiveSketch
            if sketch is not None and sketch is not before:
                sketch.specific = sketch  # IFeature.GetSpecificFeature2 -> ISketch
            return result

        manager.handle(name, insert)

    # -- bodies -----------------------------------------------------------

    def _add_body(self, box, name: str):
        from .geometry import box_body

        body = box_body(*box)
        body.Name = name
        self.doc.set_bodies(*self.doc.bodies, body)
        return body

    def _feature(self, base: str, type_name: str, *, error: int = 0) -> FakeFeature:
        feature = self.doc.new_feature(base, type_name)
        feature.error_code = error
        self.features.append(feature)
        return feature

    # -- features ---------------------------------------------------------

    def _insert_weldment(self):
        self.weldment_calls += 1
        feature = self.doc.add_feature(FakeFeature("Weldment", "WeldmentFeature"))
        self.features.append(feature)
        return feature

    def _create_group(self):
        group = FakeDefinition(
            "StructuralMemberGroup",
            Segments=(),
            ApplyCornerTreatment=False,
            CornerTreatmentType=0,
            GapWithinGroup=0.0,
            GapForOtherGroups=0.0,
            Angle=0.0,
            MirrorProfile=False,
            MirrorProfileAxis=1,
            MiterMergeCondition=False,
        )
        group.handle("GetSegmentsCount", lambda: len(unwrap(group.Segments) or ()))
        self.groups.append(group)
        return group

    def _members5(self, path, option, protrusion, groups, configuration):
        self.member_calls.append((path, option, protrusion, unwrap(groups), configuration))
        if "InsertStructuralWeldment5" in self.refuse or option not in (1, 2):
            return None
        return self._make_members(path, unwrap(groups), configuration)

    def _members4(self, path, option, protrusion, groups):
        self.member_calls.append((path, option, protrusion, unwrap(groups), None))
        if "InsertStructuralWeldment4" in self.refuse or option not in (1, 2):
            return None
        return self._make_members(path, unwrap(groups), "")

    def _make_members(self, path, groups, configuration):
        stem = path_title(path).rsplit(".", 1)[0]
        name = f"{stem} {configuration}(1)".replace(" (1)", "(1)")
        feature = self.doc.add_feature(FakeFeature(name, "WeldMemberFeat"))
        self.features.append(feature)
        feature.definition = FakeDefinition(
            "StructuralMemberFeatureData",
            WeldmentProfilePath=path,
            ConfigurationName=configuration,
            TransferMaterial=False,
            ConnectedSegmentsOption=1,
        )
        h = self.half
        count_ = 0
        for group in groups:
            for segment in unwrap(group.Segments):
                x0, y0, z0, x1, y1, z1 = (float(v) for v in segment.points[:6])
                count_ += 1
                self._add_body(
                    (
                        min(x0, x1) - h,
                        min(y0, y1) - h,
                        min(z0, z1) - h,
                        max(x0, x1) + h,
                        max(y0, y1) + h,
                        max(z0, z1) + h,
                    ),
                    f"{feature.Name}[{count_}]",
                )
        return feature

    def _trim(self, end_cond, options, gap, trimmed, boundary):
        self.trim_calls.append((end_cond, options, gap, unwrap(trimmed), unwrap(boundary)))
        if "InsertWeldmentTrimFeature2" in self.refuse:
            return None
        empty = not unwrap(boundary)
        return self._feature("Trim/Extend", "WeldmentTrimExtend", error=51 if empty else 0)

    def _end_cap(self, *args):
        faces = [item for item, _mark in self.doc.SelectionManager.items]
        self.end_cap_calls.append((args, faces))
        if "InsertEndCapFeature3" in self.refuse or not faces:
            return None
        feature = self._feature("End Cap", "EndCap")
        depth = args[0]
        for index, face in enumerate(faces):
            x0, y0, z0, x1, y1, z1 = face.box
            n = face.Normal
            sign = 1.0 if args[9] != 2 else -1.0
            lo = [x0, y0, z0]
            hi = [x1, y1, z1]
            for axis in range(3):
                if n[axis]:
                    delta = sign * n[axis] * depth
                    lo[axis], hi[axis] = min(lo[axis], lo[axis] + delta), max(hi[axis], hi[axis] + delta)
            self._add_body((*lo, *hi), f"{feature.Name}[{index + 1}]")
        return feature

    def _gusset(self, *args):
        faces = [item for item, _mark in self.doc.SelectionManager.items]
        self.gusset_calls.append((args, faces))
        if "InsertGussetFeature3" in self.refuse or len(faces) != 2:
            return None
        feature = self._feature("Gusset", "Gusset")
        x0, y0, z0, x1, y1, z1 = faces[0].box
        self._add_body((x0, y0, z0, x0 + args[4], y0 + args[5], z0 + args[0]), f"{feature.Name}[1]")
        return feature

    def _weld_bead(self, mode, first, second, size, features_out=None):
        self.bead_calls.append((mode, unwrap(first), unwrap(second), size))
        if "InsertCosmeticWeldBead2" in self.refuse:
            return None
        feature = self._feature("Fillet Weld", "WeldBead")
        feature.definition = FakeDefinition("WeldmentBeadFeatureData", UseOtherSide=False)
        set_out(features_out, (feature,))
        return (feature,)

    def _weld_bead_selected(self, size):
        """The older call: the faces or edges are the selection, the bead is the return value."""
        self.bead_calls.append(("selected", len(self.doc.SelectionManager.items), size))
        if "InsertCosmeticWeldBead" in self.refuse:
            return None
        feature = self._feature("Weld Bead", "CosmeticWeldBead")
        feature.definition = FakeDefinition(
            "CosmeticWeldBeadFeatureData", BeadSize=size, Side=1, IntermittentWeld=False
        )
        return feature


def install_profile_library(app: FakeApp, root, configurations: dict[str, list[str]]) -> None:
    """Make ``app`` report ``root`` as its weldment-profile folder and open ``.sldlfp`` files
    read-only. ``configurations`` maps a file stem (``square tube``) to its configuration names."""
    app.opened: list[str] = []
    app.closed: list[str] = []
    app.handle("GetUserPreferenceStringValue", lambda pref: str(root) if pref == 29 else "")

    def open_doc(path, doc_type, options, config, errors, warnings):
        app.opened.append(str(path))
        stem = path_title(path).rsplit(".", 1)[0]
        return FakeProfileFile(path, configurations.get(stem, ()))

    app.handle("OpenDoc6", open_doc)
    app.handle("CloseDoc", lambda title: app.closed.append(title))
    app.handle("ActivateDoc3", lambda title, flag, option, errors: app.documents[0])


# ---------------------------------------------------------------------------
# Toolbox master parts and their copies (ops/toolbox.py)
# ---------------------------------------------------------------------------


class FakeDimension(FakeComObject):
    """``IDimension`` of a Toolbox part: a value per configuration."""

    def __init__(self, doc: FakeToolboxPart, name: str, dimension_type: int = 3):
        super().__init__()
        self.doc = doc
        self.name = name
        self.dimension_type = dimension_type

    @property
    def SystemValue(self):
        return self.doc.dimension_values[self.doc.active][self.name]

    def SetSystemValue3(self, value, which, names):
        self.doc.dimension_values[self.doc.active][self.name] = float(value)
        self.doc.dirty = True
        return 0

    def GetSystemValue3(self, which, names):
        return (self.doc.dimension_values[self.doc.active][self.name],)

    def GetType(self):
        return self.dimension_type


class FakeConfigurationManager(FakeComObject):
    def __init__(self, doc: FakeToolboxPart):
        super().__init__()
        self.doc = doc

    @property
    def ActiveConfiguration(self):
        return type("Config", (), {"Name": self.doc.active})()

    def AddConfiguration2(self, name, comment, alternate, options, parent, description, rebuild):
        doc = self.doc
        if name in doc.configurations:
            return None
        doc.configurations.append(name)
        doc.dimension_values[name] = dict(doc.dimension_values.get(parent) or doc.dimension_values["Default"])
        doc.active = name
        doc.dirty = True
        return object()


class FakeToolboxPart(FakePart):
    """A Toolbox master (or a copy of one): configurations and named dimensions per configuration.

    ``state`` is the on-disk content shared by every open of the same path:
    ``{"configurations": [...], "values": {configuration: {dimension: value}}, "saves": n}``.
    """

    def __init__(self, path: str, state: dict):
        super().__init__(path_title(path), default_planes=False)
        self.path = path
        self.state = state
        self.configurations = list(state["configurations"])
        self.dimension_values = {k: dict(v) for k, v in state["values"].items()}
        self.active = self.configurations[0]
        self.dirty = False
        self.ConfigurationManager = FakeConfigurationManager(self)
        for name in ("ThreadCosmetic", "ThreadSchematic"):
            self.add_feature(FakeFeature(name, "Thread"))
        self.properties = dict(state.get("properties", {}))
        props = FakeComObject().handle(
            "Add3", lambda name, kind, value, option: self.properties.update({name: value}) or 0
        )
        self.Extension.handle("CustomPropertyManager", lambda configuration: props)
        self.Extension.ToolboxPartType = state.get("toolbox_type", 1)  # a library (standard) part

    def GetConfigurationNames(self):
        return tuple(self.configurations)

    def ShowConfiguration2(self, name):
        if name not in self.configurations:
            return False
        self.active = name
        return True

    def Parameter(self, name):
        if name not in self.dimension_values["Default"]:
            return None
        return FakeDimension(self, name)

    def GetSaveFlag(self):
        return self.dirty

    def Save3(self, options, errors, warnings):
        self.state["configurations"] = list(self.configurations)
        self.state["values"] = {k: dict(v) for k, v in self.dimension_values.items()}
        self.state["saves"] = self.state.get("saves", 0) + 1
        self.state["toolbox_type"] = self.Extension.ToolboxPartType
        self.state["properties"] = dict(self.properties)
        self.dirty = False
        return True


def install_toolbox_files(
    app: FakeApp, dimensions: dict[str, float], configurations=("Default", "PreviewCfg")
):
    """Open ``.sldprt`` files as :class:`FakeToolboxPart` s. Returns ``disk`` (path -> state).

    Every file starts with ``configurations`` and the named ``dimensions`` (metres) in each.
    ``app.opened`` / ``app.closed`` record the opens and the closes; ``app.open_docs`` holds what is
    open now. A path that is not a file, or whose title is open from another folder, opens as null.
    """
    import os

    disk: dict[str, dict] = {}
    app.disk = disk
    app.opened: list[str] = []
    app.closed: list[str] = []
    app.open_docs: dict[str, FakeToolboxPart] = {}

    def open_doc(path, doc_type, options, config, errors, warnings):
        path = str(path)
        if not os.path.isfile(path):
            return None
        state = disk.setdefault(
            path,
            {"configurations": list(configurations), "values": {c: dict(dimensions) for c in configurations}},
        )
        if any(d.title == path_title(path) and d.path != path for d in app.open_docs.values()):
            return None  # swFileWithSameTitleAlreadyOpenError (65536): same title, another folder
        app.opened.append(path)
        doc = FakeToolboxPart(path, state)
        app.open_docs[path] = doc
        return doc

    def close_doc(title):
        app.closed.append(title)
        for path, doc in list(app.open_docs.items()):
            if doc.title == title:
                del app.open_docs[path]

    app.handle("OpenDoc6", open_doc)
    app.handle("GetOpenDocumentByName", lambda path: app.open_docs.get(str(path)))
    app.handle("CloseDoc", close_doc)
    app.handle("ActivateDoc3", lambda title, flag, option, errors: None)
    return disk
