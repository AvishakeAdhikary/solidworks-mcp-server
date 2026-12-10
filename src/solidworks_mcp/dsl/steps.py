"""Compiled steps: calls into existing ``ops`` functions, by fixed name.

A step is what one plan feature becomes: an ordered list of :class:`OpCall`.
``target`` is a key into the runner's fixed table of ops functions
(:data:`TARGETS` lists the allowed keys), never something resolved from user
text. Arguments that can only be known at run time are placeholders:

* :class:`SelectorArg` -- the stable index (or indices) a selector resolves to.
* :class:`NodeName` -- the SolidWorks tree name a previous feature ended up with.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Every ops function a compiled plan may call. The runner maps these names to
#: the functions themselves; the compiler refuses anything else.
TARGETS = frozenset(
    {
        "sketches.create_sketch",
        "sketches.add_entities",
        "sketches.edit_sketch",
        "sketches.exit_sketch",
        "features.extrude_feature",
        "features.add_edge_feature",
        "features.create_shell",
        "features.set_material",
        "documents.save_document",
        "rendering.appearance",
        "sheetmetal.sheet_metal_feature",
        "assemblies.insert_component",
        "assemblies.add_mate",
        # Added with the full-coverage op set; all are existing ops functions.
        "sketches.add_constraint",
        "sketches.add_dimension",
        "features.create_rib",
        "features.create_hole",
        "features.add_reference_geometry",
        "features.create_pattern",
        "features.modify_dimension",
        "features.edit_feature",
        "documents.set_configuration",
        "documents.export_document",
        "documents.set_custom_properties",
        "drawings.add_view",
        "drawings.annotate",
        "exploded.exploded_view",
        "assemblies.save_body_as_part",
        "rendering.scene",
        "rendering.decal",
        "rendering.render",
        "scripting.run_macro",
        # The arsenal extension.
        "refgeom.create",
        "sketch3d.create_sketch3d",
        "holes.create_hole_wizard",
        "holes.create_advanced_hole",
        "sheets.setup_sheet",
        "tables.insert_table",
        "weldments.create_structural_member",
        "weldments.trim_extend",
        "weldments.end_cap",
        "weldments.gusset",
        "weldments.weld_bead",
        # Toolbox fasteners and add-ins.
        "toolbox.prepare_fastener",
        "addins.add_addin",
        # Curves.
        "curves.create_curve",
        # Surfaces.
        "surfaces.create_surface",
        "surfaces.edit_surface",
        "surfaces.thicken",
    }
)


@dataclass(frozen=True)
class SelectorArg:
    """Placeholder for the stable indices the named selector resolves to."""

    name: str
    many: bool = False  # a list of indices rather than exactly one

    def describe(self) -> str:
        return f"<{'indices' if self.many else 'index'} of selector '{self.name}'>"


@dataclass(frozen=True)
class NodeName:
    """Placeholder for the tree name of an earlier plan feature."""

    node_id: str

    def describe(self) -> str:
        return f"<tree name of '{self.node_id}'>"


@dataclass(frozen=True)
class RefName:
    """Placeholder for a name that is a plan id *or* an existing tree name.

    At run time a plan id resolves to the tree name its feature ended up with;
    anything else (``"Front Plane"``, ``"Boss-Extrude1"``) is passed through.
    """

    name: str

    def describe(self) -> str:
        return f"<tree name of '{self.name}' (plan id or existing name)>"


@dataclass(frozen=True)
class StepResult:
    """Placeholder for a value an earlier call in the *same* step returned."""

    call: int
    key: str

    def describe(self) -> str:
        return f"<result '{self.key}' of call {self.call}>"


@dataclass(frozen=True)
class OpCall:
    target: str
    kwargs: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.target not in TARGETS:
            raise ValueError(f"'{self.target}' is not a registered ops target")

    def describe(self) -> dict:
        def show(value):
            if isinstance(value, (SelectorArg, NodeName, RefName, StepResult)):
                return value.describe()
            if isinstance(value, (list, tuple)):
                return [show(v) for v in value]
            if isinstance(value, dict):
                return {k: show(v) for k, v in value.items()}
            return value

        return {"call": self.target, "args": {k: show(v) for k, v in self.kwargs.items()}}


@dataclass(frozen=True)
class CompiledStep:
    node_id: str
    op: str
    calls: tuple[OpCall, ...]
    #: Index into ``calls`` and the result key holding the created object's name;
    #: ``None`` for actions (material, save, appearance) that create nothing.
    result_call: int
    result_key: str | None
    #: Whether the feature is a sketch (renamed only once it has been closed).
    is_sketch: bool = False
    #: What the step creates: sketch, feature, component, mate or action. Only
    #: features are renamed to their plan id.
    kind: str = "feature"

    def describe(self) -> dict:
        return {"id": self.node_id, "op": self.op, "calls": [c.describe() for c in self.calls]}
