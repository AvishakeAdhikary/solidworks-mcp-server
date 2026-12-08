"""Live checks of the 1.1 additions against a running SolidWorks.

Skipped unless SolidWorks is installed **and** ``SOLIDWORKS_MCP_LIVE=1`` is set.
Covers the code paths that are new at the COM boundary: custom properties, the
new DSL ops run as plan steps, a whole project in one call (with the project
runner closing finished documents), and the memory tool. Files are written to a
pytest temporary directory only.

    set SOLIDWORKS_MCP_LIVE=1
    uv run pytest tests/integration/test_new_features_live.py -m live -v
"""

from __future__ import annotations

import json
import shutil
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

    call(srv.connect_solidworks, launch=True)
    return srv


def test_properties_and_new_part_ops_as_one_plan(server, tmp_path):
    plan = f"""
version: 1
document: {{type: part, mode: new}}
units: mm
features:
  - id: Base_Sketch
    op: sketch
    plane: front
    entities: [{{type: rectangle, x1: 0, y1: 0, x2: 100, y2: 60}}]
    dimensions: [{{at: [50, 0], value: 100}}]
  - {{id: Base_Plate, op: extrude, profile: Base_Sketch, depth: 8}}
  - id: Mount_Hole
    op: hole
    on: {{of: Base_Plate, select: front}}
    at: [15, 15, 8]
    diameter: 6.6
    through_all: true
  - {{id: Mount_Hole_Row, op: pattern, type: linear, features: [Mount_Hole], count: 3, spacing: 30}}
  - {{id: Offset_Plane, op: plane, base: front, offset: 20}}
  - {{id: Props, op: properties, properties: {{PartNo: LIVE-P0001, Description: Live test plate}}}}
  - {{id: Save, op: save, path: '{(tmp_path / "LIVE-P0001_Plate.SLDPRT").as_posix()}'}}
verification: {{rebuild: true, expect: {{bodies: 1}}}}
"""
    result = call(server.execute_cad_plan, plan=plan)
    assert result["status"] == "done", result
    assert (tmp_path / "LIVE-P0001_Plate.SLDPRT").exists()
    server.close_document(save=False)


def test_drawing_package_project_in_one_call(server, tmp_path):
    shutil.copy(EXAMPLES / "drawing_package.yaml", tmp_path)
    result = call(server.execute_cad_plan, plan=str(tmp_path / "drawing_package.yaml"))
    data = result.get("data", result)
    assert data["status"] == "done", data
    root = tmp_path / "BRK_Bracket"
    assert (root / "01_Parts" / "BRK-P0001_Mounting_Bracket.SLDPRT").exists()
    assert (root / "03_Drawings" / "BRK-P0001_Mounting_Bracket.SLDDRW").exists()
    assert data["documents"]["bracket"].get("closed") is True  # closed before the drawing
    server.close_document(save=False, close_all=True)


def test_manage_memory_status_lists_open_documents(server):
    call(server.new_document, doc_type="part")
    try:
        status = call(server.manage_memory, action="status")["data"]
        assert status["memory"]["total_mb"] > 0
        assert any(d.get("active") for d in status["documents"])
    finally:
        server.close_document(save=False)
