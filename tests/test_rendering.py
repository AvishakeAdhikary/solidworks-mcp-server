"""Offline tests for appearances, scenes, decals and renders (mock-tested routes)."""

from __future__ import annotations

import time

import pytest
from fakes import FakeApp, FakeComObject, FakeFeature, FakePart, box_body
from fakes.sw import set_out, unwrap

from solidworks_mcp.com.connection import SolidWorksError
from solidworks_mcp.ops import rendering
from solidworks_mcp.util.result import ToolError


class FakeScene(FakeComObject):
    def __init__(self):
        super().__init__()
        self.BackgroundType = 1
        self.BackgroundTopGradientColor = 0xFFFFFF
        self.FloorShadows = False
        self.modified = False

    def Modify(self):
        self.modified = True
        return True


class FakeConfiguration(FakeComObject):
    def __init__(self):
        super().__init__()
        self.Name = "Default"
        self.scene = FakeScene()
        self.states = ["Display State-1"]

    def GetScene(self):
        return self.scene

    def GetDisplayStates(self):
        return tuple(self.states)

    def CreateDisplayState(self, name):
        self.states.append(name)
        return True

    def ApplyDisplayState(self, name):
        self.states.remove(name)
        self.states.insert(0, name)
        return True

    def DeleteDisplayState(self, name):
        self.states.remove(name)
        return True

    def RenameDisplayState(self, old, new):
        self.states[self.states.index(old)] = new
        return True


class FakeConfigManager:
    def __init__(self, config):
        self.ActiveConfiguration = config


class FakeRenderMaterial(FakeComObject):
    def __init__(self, path):
        super().__init__()
        self.FileName = path
        self.PrimaryColor = 0x0000FF
        self.MappingType = 0
        self.entities = []

    def AddEntity(self, entity):
        self.entities.append(entity)
        return True

    def GetEntitiesCount(self):
        return len(self.entities)

    def GetMaterialIds(self, id1, id2):
        set_out(id1, 7)
        set_out(id2, 8)


class FakeDecal(FakeRenderMaterial):
    def __init__(self):
        super().__init__("")
        self.TextureFilename = None
        self.FitWidth = False
        self.DecalID = None
        self.Hidden = False
        self.MaskType = 0


class RenderExtension(FakeComObject):
    def __init__(self, doc):
        super().__init__()
        self._doc = doc
        self.color = None
        self.materials = []
        self.decals = {}

    def SetMaterialPropertyValues(self, values, config_opt, names):
        self.color = list(unwrap(values))

    def GetMaterialPropertyValues(self, config_opt, names):
        return tuple(self.color) if self.color else (-1.0,) * 9

    def RemoveMaterialProperty(self, config_opt, names):
        self.color = None
        return True

    def CreateRenderMaterial(self, path):
        return FakeRenderMaterial(path)

    def AddDisplayStateSpecificRenderMaterial(self, material, option, names, id1, id2):
        self.materials.append(material)
        set_out(id1, 1)
        set_out(id2, 2)
        return True

    def GetRenderMaterials2(self, option, names):
        return tuple(self.materials) if self.materials else None

    def DeleteDisplayStateSpecificRenderMaterial(self, ids1, ids2):
        self.materials.pop()
        return True

    def InsertScene(self, path):
        return True

    def CreateDecal(self):
        return FakeDecal()

    def AddDecal(self, item, out_id):
        new_id = len(self.decals) + 1
        item.DecalID = new_id
        self.decals[new_id] = item
        set_out(out_id, new_id)
        return True

    def GetDecals(self):
        return tuple(self.decals.values()) or None

    def GetDecal(self, decal_id, config):
        return self.decals.get(decal_id)

    def DeleteDecal(self, decal_id, reassign):
        return self.decals.pop(decal_id, None) is not None

    def GetCameraCount(self):
        return 0

    def InsertCamera(self):
        return None


def _part():
    doc = FakePart(bodies=[box_body()])
    doc.Extension = RenderExtension(doc)
    doc.config = FakeConfiguration()
    doc.ConfigurationManager = FakeConfigManager(doc.config)
    return doc


class TestAppearance:
    def test_part_colour_is_applied_and_read_back(self, sw):
        doc = _part()
        session = sw(doc)
        data = session.com.call(rendering.appearance, session, "apply", color="#ff8000", transparency=0.25)
        assert doc.Extension.color[:3] == pytest.approx([1.0, 128 / 255, 0.0])
        assert doc.Extension.color[7] == 0.25
        assert data["color"] == [255, 128, 0]
        read = session.com.call(rendering.appearance, session, "read")
        assert read["color"] == [255, 128, 0]

    def test_a_colour_that_does_not_stick_is_a_failure(self, sw):
        doc = _part()
        doc.Extension.handle("SetMaterialPropertyValues", lambda *args: None)
        session = sw(doc)
        with pytest.raises(SolidWorksError) as excinfo:
            session.com.call(rendering.appearance, session, "apply", color=[10, 20, 30])
        assert excinfo.value.code == "APPEARANCE_FAILED"

    def test_bad_colour(self, sw):
        session = sw(_part())
        with pytest.raises(ToolError):
            session.com.call(rendering.appearance, session, "apply", color=[300, 0, 0])

    def test_p2m_on_a_face(self, sw, tmp_path):
        p2m = tmp_path / "red.p2m"
        p2m.write_text("x")
        doc = _part()
        session = sw(doc)
        data = session.com.call(rendering.appearance, session, "apply", target="face", index=1, p2m=str(p2m))
        assert data["material_ids"] == [1, 2]
        assert len(doc.Extension.materials[0].entities) == 1
        removed = session.com.call(rendering.appearance, session, "remove", p2m="")
        assert removed["removed_render_materials"] == [str(p2m)]

    def test_paste_uses_the_documented_target_type(self, sw):
        doc = _part()
        doc.add_feature(FakeFeature("Boss-Extrude1"))
        app = FakeApp(doc)
        app.handle("PasteAppearance", lambda obj, target: target == 1)
        session = sw(doc, app=app)
        data = session.com.call(
            rendering.appearance, session, "paste", target="feature", name="Boss-Extrude1"
        )
        assert data["api"] == "ISldWorks.PasteAppearance"


class TestScene:
    def test_update_applies_and_calls_modify(self, sw):
        doc = _part()
        session = sw(doc)
        data = session.com.call(
            rendering.scene,
            session,
            "scene",
            "update",
            settings={
                "background_type": "graduated",
                "background_top_color": [0, 0, 255],
                "floor_shadows": True,
            },
        )
        assert doc.config.scene.BackgroundType == 2
        assert doc.config.scene.BackgroundTopGradientColor == 0xFF0000
        assert doc.config.scene.modified
        assert data["updated"] == ["background_top_color", "background_type", "floor_shadows"]
        read = session.com.call(rendering.scene, session, "scene", "read")
        assert read["settings"]["background_type"] == "graduated"
        assert read["settings"]["background_top_color"] == [0, 0, 255]

    def test_unknown_setting(self, sw):
        session = sw(_part())
        with pytest.raises(ToolError) as excinfo:
            session.com.call(rendering.scene, session, "scene", "update", settings={"sky": 1})
        assert excinfo.value.code == "INVALID_PARAMETER"

    def test_field_of_view_is_read_only(self, sw):
        session = sw(_part())
        with pytest.raises(ToolError) as excinfo:
            session.com.call(rendering.scene, session, "camera", "add", settings={"field_of_view": 30})
        assert excinfo.value.code == "UNSUPPORTED_CAPABILITY"

    def test_display_state_crud(self, sw):
        doc = _part()
        session = sw(doc)
        session.com.call(rendering.scene, session, "display_state", "create", name="Red")
        session.com.call(rendering.scene, session, "display_state", "apply", name="Red")
        listed = session.com.call(rendering.scene, session, "display_state", "list")
        assert listed["active"] == "Red"
        session.com.call(rendering.scene, session, "display_state", "rename", name="Red", new_name="Crimson")
        session.com.call(rendering.scene, session, "display_state", "delete", name="Crimson")
        assert doc.config.states == ["Display State-1"]

    def test_light_add_needs_a_new_light_to_appear(self, sw):
        doc = _part()
        doc.handle("AddLightSource", lambda *args: True)
        doc.handle("GetLightSourceCount", lambda: 0)
        session = sw(doc)
        with pytest.raises(SolidWorksError) as excinfo:
            session.com.call(rendering.scene, session, "light", "add", name="Key")
        assert excinfo.value.code == "LIGHT_FAILED"


class TestDecal:
    def test_create_list_update_delete(self, sw, tmp_path):
        image = tmp_path / "logo.png"
        image.write_bytes(b"png")
        doc = _part()
        session = sw(doc)
        created = session.com.call(rendering.decal, session, "create", image=str(image), face_indices=[1])
        assert created["decal_id"] == 1
        item = doc.Extension.decals[1]
        assert item.TextureFilename == str(image)
        assert len(item.entities) == 1
        listed = session.com.call(rendering.decal, session, "list")
        assert listed["decals"][0]["image"] == str(image)
        session.com.call(rendering.decal, session, "update", decal_id=1, settings={"hidden": True})
        assert item.Hidden is True
        session.com.call(rendering.decal, session, "delete", decal_id=1)
        assert doc.Extension.decals == {}

    def test_unknown_decal(self, sw):
        session = sw(_part())
        with pytest.raises(ToolError) as excinfo:
            session.com.call(rendering.decal, session, "read", decal_id=9)
        assert excinfo.value.code == "DECAL_NOT_FOUND"


class FakeOptions(FakeComObject):
    def __init__(self):
        super().__init__()
        self.ImageWidth = 800
        self.ImageHeight = 600
        self.ImageFormat = 8
        self.FinalRenderQuality = 0


class FakeRenderer(FakeComObject):
    def __init__(self, delay=0.0, writes=True):
        super().__init__()
        self.RayTraceRendererOptions = FakeOptions()
        self.delay = delay
        self.writes = writes
        self.closed = False

    def RenderToFile(self, path, width, height):
        time.sleep(self.delay)
        if self.writes:
            with open(path, "wb") as handle:
                handle.write(b"img")
        return self.writes

    def CloseRayTraceRender(self):
        self.closed = True
        return True


def _render_session(sw, renderer):
    doc = _part()
    app = FakeApp(doc)
    app.handle("GetRayTraceRenderer", lambda kind: renderer)
    return sw(doc, app=app)


class TestRender:
    def test_no_renderer_is_unsupported_and_explains_photoview_retirement(self, sw):
        session = _render_session(sw, None)
        with pytest.raises(ToolError) as excinfo:
            session.com.call(rendering.render, session, "get_settings")
        assert excinfo.value.code == "UNSUPPORTED_CAPABILITY"
        assert "2023 SP5" in excinfo.value.message

    def test_configure_maps_names_to_enums(self, sw):
        ray = FakeRenderer()
        session = _render_session(sw, ray)
        data = session.com.call(
            rendering.render,
            session,
            "configure",
            settings={"format": "jpeg", "final_quality": "best", "width": 1920},
        )
        assert ray.RayTraceRendererOptions.ImageFormat == 7
        assert ray.RayTraceRendererOptions.FinalRenderQuality == 2
        assert data["settings"]["format"] == "jpeg"

    def test_file_render_is_a_job_checked_without_com(self, sw, tmp_path):
        ray = FakeRenderer(delay=0.2)
        session = _render_session(sw, ray)
        out = tmp_path / "shot.png"
        started = session.com.call(rendering.render, session, "final", output_path=str(out))
        assert started["status"] == "running"
        job = started["job_id"]
        assert rendering.job_status(job)["status"] in {"running", "done"}
        deadline = time.time() + 5
        while rendering.job_status(job)["status"] == "running" and time.time() < deadline:
            time.sleep(0.05)
        final = rendering.job_status(job)
        assert final["status"] == "done"
        assert final["bytes"] == 3
        assert ray.closed
        with pytest.raises(ToolError) as excinfo:
            rendering.cancel_job(job)
        assert excinfo.value.code == "UNSUPPORTED_CAPABILITY"

    def test_a_render_that_writes_nothing_is_failed_not_done(self, sw, tmp_path):
        session = _render_session(sw, FakeRenderer(writes=False))
        job = session.com.call(rendering.render, session, "final", output_path=str(tmp_path / "x.png"))[
            "job_id"
        ]
        session.com.call(lambda: None)  # wait for the queued job to run
        assert rendering.job_status(job)["status"] == "failed"

    def test_unknown_job(self):
        with pytest.raises(ToolError) as excinfo:
            rendering.job_status("nope")
        assert excinfo.value.code == "JOB_NOT_FOUND"
