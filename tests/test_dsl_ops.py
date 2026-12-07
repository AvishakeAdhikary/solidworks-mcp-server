"""DSL ops added in Phase 5: compile shapes, reference kinds, example plans, and
running non-feature steps (actions, components, mates) through the runner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes import FakeAssembly, FakeFeature, FakePart, box_body

from solidworks_mcp import dsl
from solidworks_mcp.dsl.errors import DslError
from solidworks_mcp.dsl.steps import NodeName, SelectorArg
from solidworks_mcp.execution import CheckpointStore, Runner
from solidworks_mcp.execution import runner as runner_module

EXAMPLES = sorted((Path(__file__).resolve().parent.parent / "examples" / "plans").glob("*.yaml"))

HEAD = "version: 1\ndocument: {mode: active}\nunits: mm\nfeatures:\n"
BASE = (
    "  - {id: s, op: sketch, plane: front, entities: [{type: rectangle, x1: 0, y1: 0, x2: 80, y2: 60}]}\n"
    "  - {id: base, op: extrude, profile: s, depth: 10}\n"
)


def steps_for(features: str, head: str = HEAD):
    _ir, steps = dsl.prepare(head + features)
    return {step.node_id: step for step in steps}


def error_of(plan: str) -> DslError:
    with pytest.raises(DslError) as excinfo:
        dsl.prepare(plan)
    return excinfo.value


class TestExamples:
    @pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
    def test_every_example_inspects_and_dry_runs(self, path):
        from solidworks_mcp import server

        text = path.read_text(encoding="utf-8")
        report = dsl.inspect(text)
        assert report["valid"] is True
        payload = json.loads(server.execute_cad_plan(text, dry_run=True))
        assert payload["ok"] is True, payload

    def test_there_are_examples(self):
        assert {p.stem for p in EXAMPLES} >= {"bracket", "sheet_metal_box", "two_part_assembly"}


class TestCompile:
    def test_fillet_passes_all_matched_edges(self):
        step = steps_for(
            BASE + "  - {id: r, op: fillet, radius: 2, edges: {of: base, direction: z, count: all}}\n"
        )["r"]
        call = step.calls[-1]
        assert call.target == "features.add_edge_feature"
        assert call.kwargs["size"] == pytest.approx(0.002)
        assert call.kwargs["edge_indices"] == SelectorArg("edges", many=True)
        # The open sketch from 's' is closed by the extrude, so no exit is needed.
        assert [c.target for c in step.calls] == ["features.add_edge_feature"]

    def test_chamfer_forms(self):
        steps = steps_for(
            BASE
            + "  - {id: a, op: chamfer, distance: 1, edges: {of: base, select: top}}\n"
            + "  - {id: b, op: chamfer, distance: 1, distance2: 2, edges: {of: base, select: top}}\n"
        )
        assert steps["a"].calls[0].kwargs["chamfer_type"] == "distance_angle"
        assert steps["a"].calls[0].kwargs["angle"] == 45.0
        assert steps["b"].calls[0].kwargs["distance2"] == pytest.approx(0.002)

    def test_chamfer_rejects_both_forms(self):
        problem = error_of(
            HEAD
            + BASE
            + "  - {id: c, op: chamfer, distance: 1, angle: 30, distance2: 2, edges: {of: base}}\n"
        )
        assert problem.code == "DSL_SCHEMA_INVALID"

    def test_revolve_reopens_its_profile_and_converts_the_axis(self):
        steps = steps_for(
            "  - {id: p, op: sketch, plane: front,\n"
            "     entities: [{type: rectangle, x1: 10, y1: 0, x2: 20, y2: 30}]}\n"
            "  - {id: other, op: sketch, plane: top, entities: [{type: point, x: 0, y: 0}]}\n"
            "  - {id: rev, op: revolve, profile: p, axis: [0, 0, 0, 30], angle: 180}\n"
        )
        calls = steps["rev"].calls
        assert calls[0].target == "sketches.edit_sketch"
        assert calls[0].kwargs["sketch_name"] == NodeName("p")
        assert calls[-1].kwargs["axis"] == pytest.approx([0, 0, 0, 0.03])
        assert calls[-1].kwargs["angle"] == 180

    def test_actions_have_no_result_key(self):
        steps = steps_for(
            BASE
            + "  - {id: m, op: material, material: 'AISI 1020'}\n"
            + "  - {id: c, op: appearance, color: [200, 0, 0], feature: base}\n"
        )
        assert steps["m"].result_key is None
        assert steps["m"].kind == "action"
        assert steps["c"].calls[0].kwargs["name"] == NodeName("base")

    def test_appearance_on_a_sketch_is_a_reference_kind_error(self):
        problem = error_of(HEAD + BASE + "  - {id: c, op: appearance, color: '#ff0000', feature: s}\n")
        assert problem.code == "DSL_REFERENCE_KIND"

    def test_hem_options_carry_converted_values(self):
        step = steps_for(
            BASE
            + "  - {id: h, op: hem, type: rolled, radius: 2, angle: 270, edges: {of: base, select: top}}\n"
        )["h"]
        options = step.calls[0].kwargs["options"]
        assert options["radius"] == pytest.approx(0.002)
        assert options["angle"] == 270
        assert options["type"] == "rolled"


ASSEMBLY_HEAD = "version: 1\ndocument: {type: assembly, mode: active}\nunits: mm\nfeatures:\n"
COMPONENTS = (
    "  - {id: a, op: component, file: C:/a.sldprt, fixed: true}\n"
    "  - {id: b, op: component, file: C:/b.sldprt, position: [10, 0, 0]}\n"
)


class TestAssemblyOps:
    def test_mate_entities_reference_components_by_plan_id(self):
        steps = steps_for(
            COMPONENTS
            + "  - id: g\n    op: mate\n    type: gear\n"
            + "    options: {ratio_numerator: 2, pitch_diameter: 20}\n"
            + "    entities: [{of: a, index: 0}, {component: Other-1, kind: edge, index: 3}]\n",
            head=ASSEMBLY_HEAD,
        )
        kwargs = steps["g"].calls[0].kwargs
        assert kwargs["entity_a"]["component"] == NodeName("a")
        assert kwargs["entity_b"] == {"component": "Other-1", "kind": "edge", "index": 3}
        assert kwargs["options"]["pitch_diameter"] == pytest.approx(0.02)
        assert steps["b"].calls[0].kwargs["position"] == pytest.approx([0.01, 0, 0])

    def test_mate_of_must_be_a_component(self):
        problem = error_of(
            ASSEMBLY_HEAD
            + COMPONENTS
            + "  - {id: m1, op: mate, type: coincident, entities: [{of: a, index: 0}, {of: b, index: 0}]}\n"
            + "  - {id: m2, op: mate, type: coincident, entities: [{of: m1, index: 0}, {of: b, index: 0}]}\n"
        )
        assert problem.code == "DSL_REFERENCE_KIND"

    def test_unknown_mate_option(self):
        problem = error_of(
            ASSEMBLY_HEAD
            + COMPONENTS
            + "  - {id: m, op: mate, type: gear, options: {ratio: 2},\n"
            + "     entities: [{of: a, index: 0}, {of: b, index: 0}]}\n"
        )
        assert problem.code == "DSL_SCHEMA_INVALID"

    def test_component_in_a_part_plan_is_unsupported(self):
        problem = error_of(HEAD + "  - {id: a, op: component, file: C:/a.sldprt}\n")
        assert problem.code == "DSL_UNSUPPORTED_OP"


@pytest.fixture
def store(tmp_path):
    return CheckpointStore(tmp_path / "executions")


class TestRunningNewKinds:
    def test_actions_complete_without_a_feature_name(self, sw, store, monkeypatch):
        doc = FakePart()
        doc.FeatureManager.creates("FeatureExtrusion3", "Extrusion", "Boss-Extrude", body=box_body(z1=0.01))
        calls = []

        def fake_fillet(session, **kwargs):
            calls.append(kwargs)
            feature = doc.add_feature(FakeFeature("Fillet1", "Fillet"))
            return {"feature": feature.Name}

        monkeypatch.setitem(runner_module.TARGETS, "features.add_edge_feature", fake_fillet)
        monkeypatch.setitem(
            runner_module.TARGETS, "features.set_material", lambda session, **kw: {"material": "x"}
        )
        ir, steps = dsl.prepare(
            HEAD
            + BASE
            + "  - {id: round, op: fillet, radius: 1, edges: {of: base, direction: z, count: all}}\n"
            + "  - {id: steel, op: material, material: 'AISI 1020'}\n"
        )
        result = Runner(sw(doc), store).run(ir, steps)
        assert result["ok"] is True, result
        assert result["completed"] == ["s", "base", "round", "steel"]
        assert result["features"]["round"] == "round"  # renamed to its plan id
        assert "steel" not in result["features"]
        assert len(calls[0]["edge_indices"]) == 4

    def test_components_and_mates_get_their_names_resolved_and_are_not_renamed(self, sw, store, monkeypatch):
        doc = FakeAssembly()
        mate_calls = []

        def fake_insert(session, file_path, **kwargs):
            name = f"{Path(file_path).stem}-1"
            doc.add_feature(FakeFeature(name, "Reference"))
            return {"component": name}

        def fake_mate(session, mate_type, entity_a, entity_b, **kwargs):
            mate_calls.append((entity_a, entity_b))
            mate = doc.mate_group.add_sub_feature(FakeFeature("Coincident1", "MateCoincident"))
            return {"mate": mate.Name}

        monkeypatch.setitem(runner_module.TARGETS, "assemblies.insert_component", fake_insert)
        monkeypatch.setitem(runner_module.TARGETS, "assemblies.add_mate", fake_mate)
        ir, steps = dsl.prepare(
            ASSEMBLY_HEAD
            + COMPONENTS
            + "  - {id: m, op: mate, type: coincident, entities: [{of: a, index: 0}, {of: b, index: 2}]}\n"
        )
        result = Runner(sw(doc), store).run(ir, steps)
        assert result["ok"] is True, result
        assert result["features"] == {"a": "a-1", "b": "b-1", "m": "Coincident1"}
        assert mate_calls == [
            (
                {"component": "a-1", "kind": "face", "index": 0},
                {"component": "b-1", "kind": "face", "index": 2},
            )
        ]


class TestAnalyzeSelect:
    def _session(self, sw):
        from fakes import FakeFeature

        body = box_body(z1=0.01)
        doc = FakePart(bodies=[body])
        doc.add_feature(FakeFeature("Boss-Extrude1", "Extrusion", faces=body.faces))
        return sw(doc)

    def test_top_face_of_a_tree_feature(self, sw):
        from solidworks_mcp.ops import analysis

        session = self._session(sw)
        data = session.com.call(
            analysis.select_entities, session, "faces", {"of": "Boss-Extrude1", "select": "front"}
        )
        assert data["indices"] == [1]  # +Z face of the box
        assert data["face_count"] == 1

    def test_ambiguity_is_an_error_with_candidates(self, sw):
        from solidworks_mcp.ops import analysis

        session = self._session(sw)
        with pytest.raises(DslError) as excinfo:
            session.com.call(analysis.select_entities, session, "edges", {"direction": "z"})
        assert excinfo.value.code == "EDGE_SELECTION_AMBIGUOUS"

    def test_count_all(self, sw):
        from solidworks_mcp.ops import analysis

        session = self._session(sw)
        data = session.com.call(
            analysis.select_entities, session, "edges", {"direction": "z", "count": "all"}
        )
        assert len(data["indices"]) == 4

    def test_bad_selector_field(self, sw):
        from solidworks_mcp.ops import analysis

        session = self._session(sw)
        with pytest.raises(DslError) as excinfo:
            session.com.call(analysis.select_entities, session, "faces", {"selct": "top"})
        assert excinfo.value.code == "DSL_SELECTOR_INVALID"
