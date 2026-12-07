"""Offline tests for exploded views (mock-tested routes)."""

from __future__ import annotations

import pytest
from fakes import FakeAssembly, FakeComObject, FakeComponent, box_body
from fakes.sw import set_out

from solidworks_mcp.com.connection import SolidWorksError
from solidworks_mcp.ops import exploded
from solidworks_mcp.util.result import ToolError


class FakeStep(FakeComObject):
    def __init__(self, name, distance, angle=0.0):
        super().__init__()
        self.Name = name
        self.ExplodeDistance = distance
        self.RotationAngle = angle
        self.ReverseTranslationDirection = False
        self.ReverseRotationDirection = False
        self.ExplodeStepType = 0

    def GetNumOfComponents(self):
        return 1


class FakeConfiguration(FakeComObject):
    def __init__(self, name="Default"):
        super().__init__()
        self.Name = name
        self.steps: list[FakeStep] = []

    def GetNumberOfExplodeSteps(self):
        return len(self.steps)

    def GetExplodeStep(self, index):
        return self.steps[index]

    def AddExplodeStep2(self, dist, dir_index, reverse, angle, axis_index, rev_angle, origin, auto, error):
        step = FakeStep(f"Explode Step{len(self.steps) + 1}", dist, angle)
        self.steps.append(step)
        set_out(error, 0)
        return step

    def DeleteExplodeStep(self, name):
        before = len(self.steps)
        self.steps = [s for s in self.steps if s.Name != name]
        return len(self.steps) < before


class FakeConfigManager:
    def __init__(self, config):
        self.ActiveConfiguration = config


class ExplodingAssembly(FakeAssembly):
    def __init__(self):
        super().__init__(components=[FakeComponent("Base-1", box_body()), FakeComponent("Lid-1", box_body())])
        self.config = FakeConfiguration()
        self.ConfigurationManager = FakeConfigManager(self.config)
        self.views: list[str] = []
        self.shown: str | None = None

    def GetExplodedViewNames2(self, config):
        return tuple(self.views) if self.views else None

    def CreateExplodedView(self):
        self.views.append(f"ExplView{len(self.views) + 1}")
        return True

    def ShowExploded2(self, show, name):
        self.shown = name if show else None
        return name in self.views


def _call(sw, doc, action, **kwargs):
    session = sw(doc)
    return session.com.call(exploded.exploded_view, session, action, unit="mm", **kwargs)


def test_create_then_list(sw):
    doc = ExplodingAssembly()
    assert _call(sw, doc, "create")["view"] == "ExplView1"
    assert _call(sw, doc, "list")["views"] == ["ExplView1"]


def test_add_step_selects_components_mark_1_and_direction_mark_2(sw):
    doc = ExplodingAssembly()
    doc.views.append("ExplView1")
    marks = []
    original = doc.config.AddExplodeStep2

    def record(*args):
        marks.append([mark for _entity, mark in doc.SelectionManager.items])
        return original(*args)

    doc.config.handle("AddExplodeStep2", record)
    doc.SelectionManager.items.clear()

    def select_lid(append, data, popup):
        doc._select(doc.components[1], append, data.Mark)
        return True

    doc.components[1].Select4 = select_lid
    data = _call(
        sw,
        doc,
        "add_step",
        name="ExplView1",
        components=["Lid-1"],
        direction={"component": "Base-1", "kind": "edge", "index": 0},
        distance=40,
    )
    assert marks == [[1, 2]]
    assert data["step"] == "Explode Step1"
    assert doc.config.steps[0].ExplodeDistance == pytest.approx(0.04)
    assert doc.shown == "ExplView1"


def test_add_step_requires_a_direction_entity(sw):
    doc = ExplodingAssembly()
    doc.views.append("ExplView1")
    with pytest.raises(ToolError) as excinfo:
        _call(sw, doc, "add_step", name="ExplView1", components=["Lid-1"], distance=10)
    assert excinfo.value.code == "MISSING_PARAMETER"
    assert "not confirmed" in excinfo.value.hint


def test_inspect_and_modify_step_read_back(sw):
    doc = ExplodingAssembly()
    doc.views.append("ExplView1")
    doc.config.steps.append(FakeStep("Explode Step1", 0.01))
    data = _call(sw, doc, "inspect", name="ExplView1")
    assert data["steps"][0]["distance"]["value"] == pytest.approx(10.0)
    changed = _call(
        sw,
        doc,
        "modify_step",
        name="ExplView1",
        step="Explode Step1",
        parameters={"distance": 25, "angle": 90},
    )
    assert changed["applied"] == ["angle", "distance"]
    assert doc.config.steps[0].ExplodeDistance == pytest.approx(0.025)


def test_modify_step_reports_values_that_did_not_stick(sw):
    doc = ExplodingAssembly()
    doc.views.append("ExplView1")

    class ReadOnlyStep(FakeStep):
        def __setattr__(self, key, value):
            if key == "ExplodeDistance" and hasattr(self, key):
                return  # silently ignored, like a read-only COM property
            super().__setattr__(key, value)

    doc.config.steps.append(ReadOnlyStep("Explode Step1", 0.01))
    with pytest.raises(SolidWorksError) as excinfo:
        _call(sw, doc, "modify_step", name="ExplView1", step="Explode Step1", parameters={"distance": 25})
    assert excinfo.value.code == "EXPLODE_STEP_FAILED"


def test_delete_removes_every_step_and_says_the_view_remains(sw):
    doc = ExplodingAssembly()
    doc.views.append("ExplView1")
    doc.config.steps += [FakeStep("Explode Step1", 0.01), FakeStep("Explode Step2", 0.02)]
    data = _call(sw, doc, "delete", name="ExplView1")
    assert data["deleted_steps"] == ["Explode Step1", "Explode Step2"]
    assert data["view_remains"] is True
    assert doc.config.steps == []


def test_unknown_view_lists_the_real_ones(sw):
    doc = ExplodingAssembly()
    doc.views.append("ExplView1")
    with pytest.raises(ToolError) as excinfo:
        _call(sw, doc, "show", name="Nope")
    assert excinfo.value.code == "EXPLODED_VIEW_NOT_FOUND"
    assert excinfo.value.details["views"] == ["ExplView1"]


def test_collapse(sw):
    doc = ExplodingAssembly()
    doc.views.append("ExplView1")
    doc.shown = "ExplView1"
    _call(sw, doc, "collapse", name="ExplView1")
    assert doc.shown is None
