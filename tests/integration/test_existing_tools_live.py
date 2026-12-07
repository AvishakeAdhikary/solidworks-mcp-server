"""Live checks of the existing tools against a running SolidWorks.

Skipped unless SolidWorks is installed **and** ``SOLIDWORKS_MCP_LIVE=1`` is set
(see ``tests/conftest.py``). Run on each SolidWorks release to verify it::

    set SOLIDWORKS_MCP_LIVE=1
    uv run pytest -m live -v

Every test builds in a new, unsaved part and closes it without saving. The
``version_support`` reported by the server is printed, so a run's log records
which release was verified.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = [pytest.mark.live, pytest.mark.solidworks, pytest.mark.windows]

EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "plans"


def call(func, **kwargs) -> dict:
    payload = json.loads(func(**kwargs))
    assert payload["ok"], payload
    return payload


@pytest.fixture(scope="module")
def server():
    from solidworks_mcp import server as srv

    info = call(srv.connect_solidworks, launch=True)
    print("SolidWorks:", json.dumps(info.get("data", {}).get("version_support"), indent=2))
    return srv


@pytest.fixture
def part(server):
    call(server.new_document, doc_type="part")
    yield server
    server.close_document(save=False)


def _plate(srv, depth=10):
    call(srv.create_sketch, plane="front")
    call(
        srv.add_sketch_entities,
        entities=[{"entity_type": "rectangle", "x1": 0, "y1": 0, "x2": 80, "y2": 60}],
        unit="mm",
    )
    return call(srv.extrude_feature, depth=depth, unit="mm")


def test_info(server):
    data = call(server.get_solidworks_info)["data"]
    assert data.get("version_year")
    assert "addins" in data


def test_sketch_extrude_and_summary(part):
    _plate(part)
    summary = call(part.analyze_model, analysis_type="summary", unit="mm")["data"]
    assert summary["topology"]["bodies"] == 1


def test_cut_fillet_chamfer(part):
    _plate(part)
    call(part.create_sketch, face_point=[40, 30, 10], unit="mm")
    call(
        part.add_sketch_entities,
        entities=[{"entity_type": "circle", "cx": 40, "cy": 30, "radius": 5}],
        unit="mm",
    )
    call(part.extrude_feature, feature_type="cut", through_all=True)
    edges = call(part.analyze_model, analysis_type="edges", axis=[0, 0, 1], unit="mm")["data"]["edges"]
    straight = [e["i"] for e in edges if e.get("line")][:4]
    call(part.add_edge_feature, feature_type="fillet", size=3, edge_indices=straight, unit="mm")
    call(part.rebuild_document)


def test_shell_material_and_mass(part):
    _plate(part, depth=30)
    faces = call(part.analyze_model, analysis_type="faces", unit="mm")["data"]["faces"]
    top = max(faces, key=lambda f: (f.get("normal") or [0, 0, 0])[2])["i"]
    call(part.create_shell, thickness=2, face_indices=[top], unit="mm")
    call(part.set_material, material="AISI 1020")
    mass = call(part.analyze_model, analysis_type="mass_properties", unit="mm")["data"]
    assert mass.get("mass_kg")


def test_edit_feature_rename_and_inspect(part):
    created = _plate(part)["data"]["feature"]
    call(part.edit_feature, action="rename", feature=created, new_name="plate")
    info = call(part.edit_feature, action="inspect", feature="plate")["data"]
    assert info["feature"] == "plate"


def test_reference_plane_and_pattern(part):
    created = _plate(part)["data"]["feature"]
    call(part.add_reference_geometry, geometry_type="plane", base_plane="front", offset=20, unit="mm")
    call(
        part.create_pattern,
        pattern_type="linear",
        features_list=[created],
        direction="X",
        count=2,
        spacing=100,
        unit="mm",
    )


def test_export_step(part, tmp_path):
    _plate(part)
    out = tmp_path / "plate.step"
    call(part.export_document, formats=["step"], output_path=str(out))
    assert out.exists()


@pytest.mark.parametrize("plan", ["bracket.yaml"])
def test_dsl_example(server, plan):
    text = (EXAMPLES / plan).read_text(encoding="utf-8")
    result = json.loads(server.execute_cad_plan(text))
    try:
        assert result["ok"], result
        assert result["status"] == "done"
    finally:
        server.close_document(save=False)
