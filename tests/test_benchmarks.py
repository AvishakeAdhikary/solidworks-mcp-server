"""The token benchmark runs offline and its transcripts call real tools with valid arguments."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[1] / "benchmarks"
sys.path.insert(0, str(BENCH))

import scenarios  # noqa: E402
import token_bench  # noqa: E402


@pytest.fixture(scope="module")
def schemas():
    from solidworks_mcp.server import mcp

    return {t.name: t.input_schema for t in asyncio.run(mcp.list_tools())}


def test_every_turn_uses_a_real_tool_with_known_arguments(schemas):
    for name, turns in scenarios.approaches().items():
        for turn in turns:
            assert turn.tool in schemas, (name, turn.tool)
            schema = schemas[turn.tool]
            assert set(turn.input) <= set(schema.get("properties", {})), (name, turn.tool)
            assert set(schema.get("required", [])) <= set(turn.input), (name, turn.tool)
            json.loads(turn.result)


def test_topology_listings_come_from_the_real_analysis_code():
    faces = scenarios._topology("faces")
    assert len(faces["faces"]) == 6


def test_the_dsl_transcript_carries_the_example_plan():
    turns = scenarios.dsl_plan(with_inspect=True)
    assert [t.tool for t in turns] == ["inspect_cad_plan", "execute_cad_plan"]
    assert json.loads(turns[0].result)["valid"] is True


def test_approximate_run_reports_its_method(tmp_path, capsys):
    out = tmp_path / "bench.json"
    assert token_bench.main(["--approx", "--json", str(out)]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["counting"].startswith("approximation")
    assert payload["model"] is None
    rows = {r["approach"]: r for r in payload["approaches"]}
    assert rows["individual_calls"]["mcp_calls"] == 14
    assert rows["dsl_plan"]["mcp_calls"] == 1
    assert "not a Claude tokenizer" in capsys.readouterr().out


def test_recorded_results_must_match_the_scenario(tmp_path):
    approaches = scenarios.approaches()
    bad = tmp_path / "live.json"
    bad.write_text(json.dumps({"results": {"dsl_plan": ["{}", "{}"]}}), encoding="utf-8")
    with pytest.raises(SystemExit):
        token_bench.load_recorded(bad, approaches)


def test_individual_calls_use_the_documented_sketch_entity_key():
    """add_sketch_entities takes ``entity_type``; ``type`` failed live on 2023."""
    for turn in scenarios.individual_calls():
        for entity in turn.input.get("entities", []):
            assert "entity_type" in entity
            assert "type" not in entity


def test_python_script_does_not_call_zero_argument_members_late_bound():
    """pywin32's lookup already invokes a zero-argument member; calling the result fails."""
    assert "GetWhatsWrongCount()" not in scenarios.PYTHON_SCRIPT


def test_individual_call_indices_are_picked_from_the_listing_before_them():
    # The transcript used to hard-code indices that matched neither the illustrative
    # listings nor the live part (fillet [0, 2, 4, 6], chamfer [5], face 1).
    listing = None
    picked = 0
    for turn in scenarios.individual_calls():
        if turn.pick is not None:
            assert listing is not None
            assert {**turn.input, **turn.pick(listing)} == turn.input
            picked += 1
        if turn.tool == "analyze_model":
            listing = json.loads(turn.result)["data"]
    assert picked == 3
