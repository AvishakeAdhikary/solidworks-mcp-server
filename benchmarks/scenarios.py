"""The bracket scenario expressed three ways, as agent transcripts.

Each approach is a list of ``Turn(tool, input, result)``: the tool call the
model writes and the tool result it reads back. The token benchmark replays
these through ``count_tokens``; the live runner executes the same calls.

Where the results come from
---------------------------
* ``analyze_model`` face and edge listings are produced by the **real**
  ``ops.analysis`` code running over the test suite's fake box body
  (80 x 60 x 8 mm). The real part has a hole by the time the edges are listed,
  so the real listings are longer: this undercounts the individual-call
  approach, which favours it.
* Every other result is an **illustrative** envelope built with the server's own
  ``util.result.ok`` (same JSON layout and indentation) and data keys taken from
  the ops code. Values are plausible, not recorded.
* ``run_live.py`` records real results on a machine with SolidWorks;
  ``token_bench.py --recorded FILE`` substitutes them.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from solidworks_mcp.util import result as R  # noqa: E402

BRACKET_PLAN = (ROOT / "examples" / "plans" / "bracket.yaml").read_text(encoding="utf-8")


@dataclass(frozen=True)
class Turn:
    tool: str
    input: dict
    result: str
    #: For a call whose indices come from the listing just read: maps that
    #: ``analyze_model`` data to the index arguments, as the agent would choose them.
    #: ``input`` already holds what it picks from the illustrative listing;
    #: ``run_live.py`` applies it to the live listing instead.
    pick: Callable[[dict], dict] | None = None


def top_face(listing: dict) -> dict:
    """The largest face whose normal is +Z: the plate's top."""
    faces = [f for f in listing["faces"] if f.get("normal") == [0.0, 0.0, 1.0]]
    return {"face_index": max(faces, key=lambda f: f.get("area", 0.0))["i"]}


def listed_edges(listing: dict) -> dict:
    """Every straight edge of a filtered listing (the plate's vertical corners)."""
    return {"edge_indices": [e["i"] for e in listing["edges"] if e.get("line")]}


def nearest_edge(listing: dict) -> dict:
    """The edge nearest the queried point."""
    return {"edge_indices": [min(listing["edges"], key=lambda e: e.get("distance_m", 0.0))["i"]]}


def _picked(static: dict, pick: Callable[[dict], dict], listing: dict) -> dict:
    return {**static, **pick(listing)}


def _state(sketch: str | None = None) -> dict:
    return {"document": "Part1", "type": "PART", "path": None, "active_sketch": sketch}


def _ok(op: str, message: str, data: dict | None = None, sketch: str | None = None) -> str:
    return R.ok(op, message, data, _state(sketch))


def _topology(kind: str, **kwargs) -> dict:
    """Real analyze_model output for an 80 x 60 x 8 mm box (fake COM)."""
    sys.path.insert(0, str(ROOT / "tests"))
    from fakes import FakeFeature, FakePart, box_body, make_session

    from solidworks_mcp.com import compat
    from solidworks_mcp.ops import analysis

    try:
        import pythoncom  # noqa: F401
    except ImportError:  # off Windows: the same fake VARIANTs the test suite uses
        from fakes.sw import FakeVariants

        compat.set_variant_backend(FakeVariants())
    body = box_body(x1=0.08, y1=0.06, z1=0.008)
    doc = FakePart(bodies=[body])
    doc.add_feature(FakeFeature("Boss-Extrude1", "Extrusion", faces=body.faces))
    session = make_session(doc)
    try:
        return session.com.call(analysis.analyze_model, session, kind, unit="mm", **kwargs)
    finally:
        session.shutdown()


def individual_calls() -> list[Turn]:
    """What an agent sends with one MCP tool per modelling step."""
    faces = _topology("faces")
    z_edges = _topology("edges", axis=[0, 0, 1])
    near_edges = _topology("edges", near=[40, 60, 8], limit=3)
    rect = {"entity_type": "rectangle", "x1": 0, "y1": 0, "x2": 80, "y2": 60}
    circle = {"entity_type": "circle", "cx": 40, "cy": 30, "radius": 5}
    return [
        Turn(
            "new_document",
            {"doc_type": "part"},
            _ok("new_document", "Created Part1.", {"document": "Part1", "template": "Part.prtdot"}),
        ),
        Turn(
            "create_sketch",
            {"plane": "front"},
            _ok("create_sketch", "Opened Sketch1 on Front Plane.", {"sketch": "Sketch1"}, "Sketch1"),
        ),
        Turn(
            "add_sketch_entities",
            {"entities": [rect], "unit": "mm"},
            _ok(
                "add_sketch_entities",
                "Added 1 entity.",
                {"created": [{"type": "rectangle", "segments": 4}], "sketch": "Sketch1"},
                "Sketch1",
            ),
        ),
        Turn(
            "extrude_feature",
            {"depth": 8, "unit": "mm"},
            _ok(
                "extrude_feature",
                "Created Boss-Extrude1 (8 mm blind).",
                {
                    "feature": "Boss-Extrude1",
                    "depth": "8 mm",
                    "api": "FeatureExtrusion3",
                    "bodies": 1,
                    "volume": "38400 mm^3",
                },
            ),
        ),
        Turn(
            "analyze_model", {"analysis_type": "faces", "unit": "mm"}, _ok("analyze_model", "6 faces.", faces)
        ),
        Turn(
            "create_sketch",
            top_face(faces),
            _ok(
                "create_sketch",
                f"Opened Sketch2 on face {top_face(faces)['face_index']}.",
                {"sketch": "Sketch2"},
                "Sketch2",
            ),
            pick=top_face,
        ),
        Turn(
            "add_sketch_entities",
            {"entities": [circle], "unit": "mm"},
            _ok(
                "add_sketch_entities",
                "Added 1 entity.",
                {"created": [{"type": "circle", "segments": 1}], "sketch": "Sketch2"},
                "Sketch2",
            ),
        ),
        Turn(
            "extrude_feature",
            {"feature_type": "cut", "through_all": True},
            _ok(
                "extrude_feature",
                "Created Cut-Extrude1 (through all).",
                {"feature": "Cut-Extrude1", "api": "FeatureCut4", "bodies": 1, "volume": "37771.68 mm^3"},
            ),
        ),
        Turn(
            "analyze_model",
            {"analysis_type": "edges", "axis": [0, 0, 1], "unit": "mm"},
            _ok("analyze_model", "Edges parallel to Z.", z_edges),
        ),
        Turn(
            "add_edge_feature",
            _picked({"feature_type": "fillet", "size": 6, "unit": "mm"}, listed_edges, z_edges),
            _ok("add_edge_feature", "Created Fillet1 (6 mm).", {"feature": "Fillet1", "edges": 4}),
            pick=listed_edges,
        ),
        Turn(
            "analyze_model",
            {"analysis_type": "edges", "near": [40, 60, 8], "limit": 3, "unit": "mm"},
            _ok("analyze_model", "Nearest edges.", near_edges),
        ),
        Turn(
            "add_edge_feature",
            _picked({"feature_type": "chamfer", "size": 1, "unit": "mm"}, nearest_edge, near_edges),
            _ok("add_edge_feature", "Created Chamfer1 (1 mm).", {"feature": "Chamfer1", "edges": 1}),
            pick=nearest_edge,
        ),
        Turn(
            "set_material",
            {"material": "AISI 1020"},
            _ok("set_material", "Material set to AISI 1020.", {"material": "AISI 1020"}),
        ),
        Turn(
            "appearance",
            {"action": "apply", "target": "part", "color": "#3a6ea5"},
            _ok("appearance", "Applied colour to the part.", {"target": "part", "color": [58, 110, 165]}),
        ),
    ]


PYTHON_SCRIPT = """\
import math
template = sw.GetUserPreferenceStringValue(8)  # swDefaultTemplatePart
doc = sw.NewDocument(template, 0, 0, 0)
ext = doc.Extension
sm = doc.SketchManager
fm = doc.FeatureManager

ext.SelectByID2("Front Plane", "PLANE", 0, 0, 0, False, 0, compat.nothing(), 0)
sm.InsertSketch(True)
sm.CreateCornerRectangle(0, 0, 0, 0.08, 0.06, 0)
sm.InsertSketch(True)
plate = fm.FeatureExtrusion3(True, False, False, 0, 0, 0.008, 0, False, False, False, False,
                             0, 0, False, False, False, False, True, True, True, 0, 0, False)
plate.Name = "plate"

doc.ClearSelection2(True)
top = [f for f in sel.flatten_faces(doc) if sel.face_geometry(f).get("normal") == [0, 0, 1]][0]
top.Select4(False, compat.nothing())
sm.InsertSketch(True)
sm.CreateCircleByRadius(0.04, 0.03, 0, 0.005)
sm.InsertSketch(True)
fm.FeatureCut4(True, False, False, 1, 0, 0, 0, False, False, False, False, 0, 0, False, False,
               False, False, False, True, True, False, False, False, 0, 0, False, False)

doc.ClearSelection2(True)
edges = sel.flatten_edges(doc)
for e in edges:
    g = sel.edge_geometry(e)
    if g.get("type") == "line" and abs(abs(g["direction"][2]) - 1) < 1e-6:
        e.Select4(True, compat.nothing())
none = compat.nothing()
fm.FeatureFillet3(enums.FILLET_UNIFORM_RADIUS, 0.006, 0, 0, 0, 0, 0,
                  none, none, none, none, none, none, none)

doc.ClearSelection2(True)
target = (0.04, 0.06, 0.008)
def dist(e):
    m = sel.edge_geometry(e).get("mid") or [0, 0, 0]
    return math.dist(m, target)
min(sel.flatten_edges(doc), key=dist).Select4(False, compat.nothing())
fm.InsertFeatureChamfer(4, enums.CHAMFER_ANGLE_DISTANCE, 0.001, math.radians(45), 0, 0, 0, 0)

doc.SetMaterialPropertyName2("", "SolidWorks Materials", "AISI 1020")
values = list(doc.MaterialPropertyValues)
values[0:3] = [58 / 255, 110 / 255, 165 / 255]
doc.MaterialPropertyValues = values
doc.ForceRebuild3(False)
result = {"errors": compat.pm(doc.Extension, "GetWhatsWrongCount"),
          "features": [f.Name for f in compat.iter_features(doc)][-6:]}
"""


def python_script() -> list[Turn]:
    """One execute_python call carrying the whole build."""
    data = {
        "result": {
            "errors": 0,
            "features": ["plate", "Sketch2", "Cut-Extrude1", "Fillet1", "Chamfer1", "Material"],
        },
        "stdout": "",
    }
    return [Turn("execute_python", {"code": PYTHON_SCRIPT}, _ok("execute_python", "Script completed.", data))]


def dsl_plan(*, with_inspect: bool = True) -> list[Turn]:
    """inspect_cad_plan (optional) then execute_cad_plan."""
    turns = []
    if with_inspect:
        from solidworks_mcp import dsl

        report = dsl.inspect(BRACKET_PLAN)
        turns.append(Turn("inspect_cad_plan", {"plan": BRACKET_PLAN}, json.dumps(report, indent=2)))
    executed = {
        "ok": True,
        "status": "done",
        "execution_id": "exec-20261207-0001",
        "plan_id": "9c9e052c6e06e98f",
        "completed": [
            "plate_sketch",
            "plate",
            "hole_sketch",
            "hole",
            "corners",
            "top_chamfer",
            "steel",
            "paint",
        ],
        "failed": [],
        "features": {
            "plate_sketch": "plate_sketch",
            "plate": "plate",
            "hole_sketch": "hole_sketch",
            "hole": "hole",
            "corners": "corners",
            "top_chamfer": "top_chamfer",
        },
        "verify": {"ok": True, "rebuild_errors": 0, "bodies": 1},
    }
    turns.append(Turn("execute_cad_plan", {"plan": BRACKET_PLAN}, json.dumps(executed, indent=2)))
    return turns


def approaches() -> dict[str, list[Turn]]:
    return {
        "individual_calls": individual_calls(),
        "execute_python": python_script(),
        "dsl_plan": dsl_plan(with_inspect=False),
        "dsl_plan_with_inspect": dsl_plan(with_inspect=True),
    }
