"""Shared groundwork for the arsenal extension: selector kinds, nested selectors,
library discovery, the Toolbox database reader and nested placeholder resolution."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from solidworks_mcp.com import constants
from solidworks_mcp.dsl import nested
from solidworks_mcp.dsl.errors import DslError
from solidworks_mcp.dsl.selectors import build, match
from solidworks_mcp.dsl.steps import RefName, SelectorArg, StepResult
from solidworks_mcp.execution import runner as runner_module
from solidworks_mcp.ops import libraries


def _convert(value, kind, path):
    return float(value) / 1000.0 if kind == "length" else value


# ---------------------------------------------------------------------------
# selector kinds
# ---------------------------------------------------------------------------


class TestSelectorKinds:
    def test_bodies_take_body_types_and_no_axis(self):
        assert build("bodies", {"type": "sheet"}).type == "sheet"
        with pytest.raises(DslError, match="does not apply"):
            build("bodies", {"type": "planar"})
        with pytest.raises(DslError, match="normal/direction"):
            build("bodies", {"of": "Surf", "direction": "z"})

    def test_segments_and_any_kinds_use_edge_and_face_vocabulary(self):
        segments = build("segments", {"of": "Frame", "type": "straight", "direction": "z"})
        assert segments.axis == (0.0, 0.0, 1.0)
        assert build("any_faces", {"of": "Surf", "normal": "y"}).axis == (0.0, 1.0, 0.0)
        with pytest.raises(DslError):
            build("any_edges", {"of": "Surf", "normal": "y"})

    def test_match_bodies_by_type_and_size(self):
        candidates = [
            (0, {"body_type": "solid", "volume": 2.0, "point": [0, 0, 0]}),
            (1, {"body_type": "sheet", "area": 5.0, "point": [0, 1, 0]}),
            (2, {"body_type": "sheet", "area": 9.0, "point": [0, 2, 0]}),
        ]
        assert match(build("bodies", {"type": "sheet", "count": "all"}), candidates) == [1, 2]
        assert match(build("bodies", {"type": "sheet", "select": "largest"}), candidates) == [2]
        assert match(build("bodies", {"select": "top"}), candidates) == [2]

    def test_match_segments_by_direction(self):
        candidates = [
            (0, {"start": [0, 0, 0], "end": [1, 0, 0], "mid": [0.5, 0, 0], "length": 1}),
            (1, {"start": [1, 0, 0], "end": [1, 0, 1], "mid": [1, 0, 0.5], "length": 1}),
            (2, {"start": [1, 0, 1], "end": [0, 0, 1], "mid": [0.5, 0, 1], "length": 1}),
        ]
        selector = build("segments", {"of": "Frame", "direction": "x", "count": "all"})
        assert match(selector, candidates) == [0, 2]
        with pytest.raises(DslError) as error:
            match(build("segments", {"of": "Frame", "direction": "x"}), candidates)
        assert error.value.code == "EDGE_SELECTION_AMBIGUOUS"
        with pytest.raises(DslError, match="sketch segment"):
            match(build("segments", {"of": "Frame"}, radius=0.002), candidates)


class TestNestedSelectors:
    def test_builds_and_converts(self):
        sel = nested.selector("segments", {"of": "Frame", "near": [10, 0, 0]}, _convert, "groups[0].segments")
        assert sel.near == (0.01, 0.0, 0.0)
        assert sel.kind == "segments"

    def test_rejects_non_mapping_and_bad_keys(self):
        with pytest.raises(DslError, match="mapping"):
            nested.selector("segments", "Frame", _convert, "x")
        with pytest.raises(DslError):
            nested.selector("segments", {"of": "Frame", "bogus": 1}, _convert, "x")


# ---------------------------------------------------------------------------
# runner: placeholders at any depth
# ---------------------------------------------------------------------------


def test_runner_resolves_nested_placeholders(monkeypatch):
    calls = []

    def fake_resolve(session, selector, features, *, label):
        calls.append(label)
        return [3, 4]

    monkeypatch.setattr(runner_module.resolve, "resolve", fake_resolve)
    run = runner_module.Runner(SimpleNamespace(), store=None)
    record = SimpleNamespace(nodes={"Frame": SimpleNamespace(sw_name="3DSketch1")}, features=dict)
    node = SimpleNamespace(id="Members", selectors={"groups.0.segments": object()})
    value = {
        "groups": [{"sketch": RefName("Frame"), "segments": SelectorArg("groups.0.segments", many=True)}],
        "file": StepResult(0, "file"),
    }
    out = run._value(value, node, record, [{"file": "C:/x.sldprt"}])
    assert out == {"groups": [{"sketch": "3DSketch1", "segments": [3, 4]}], "file": "C:/x.sldprt"}
    assert calls == ["Members.groups.0.segments"]


# ---------------------------------------------------------------------------
# libraries
# ---------------------------------------------------------------------------


def _toolbox_tree(root):
    (root / "browser" / "ISO" / "bolts and screws").mkdir(parents=True)
    database = root / "lang" / "english" / "swbrowser.sldedb"
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as connection:
        connection.execute("create table Standards (Name text, TableNamePrefix text)")
        connection.execute("insert into Standards values ('ISO', 'ISO_')")
    return database


class TestLibraries:
    def test_toolbox_paths_from_the_lang_folder_preference(self, tmp_path):
        database = _toolbox_tree(tmp_path)
        app = SimpleNamespace(GetUserPreferenceStringValue=lambda _value: str(database.parent))
        found = libraries.toolbox_paths(app)
        assert found == {
            "data": str(tmp_path),
            "browser": str(tmp_path / "browser"),
            "database": str(database),
        }

    def test_toolbox_paths_from_the_data_root_and_override(self, tmp_path):
        database = _toolbox_tree(tmp_path)
        assert libraries.toolbox_paths(None, data_dir=str(tmp_path))["database"] == str(database)

    def test_database_is_read_only(self, tmp_path):
        database = _toolbox_tree(tmp_path)
        assert libraries.query(str(database), "select Name from Standards") == [("ISO",)]
        assert libraries.table_names(str(database)) == {"standards": "Standards"}
        assert libraries.columns(str(database), "Standards") == ["Name", "TableNamePrefix"]
        with pytest.raises(sqlite3.OperationalError):
            libraries.query(str(database), "insert into Standards values ('X', 'X_')")

    def test_folders_split_and_keep_existing(self, tmp_path):
        (tmp_path / "a").mkdir()
        value = f"{tmp_path / 'a'};{tmp_path / 'missing'}"
        app = SimpleNamespace(GetUserPreferenceStringValue=lambda _v: value)
        assert libraries.folders(app, "sheet_formats") == [str(tmp_path / "a")]

    def test_find_named_by_stem(self, tmp_path):
        (tmp_path / "formats").mkdir()
        target = tmp_path / "formats" / "a3 - iso.slddrt"
        target.write_text("x")
        assert libraries.find_named([str(tmp_path)], "A3 - ISO", ("*.slddrt",)) == str(target)
        assert libraries.find_named([str(tmp_path)], "a4 - iso", ("*.slddrt",)) is None


def test_constant_members_fall_back(monkeypatch):
    monkeypatch.setattr(constants, "_table", {})
    monkeypatch.setattr(constants, "_by_enum", {})
    assert constants.members("swDwgPaperSizes_e", {"swDwgPaperA3size": 8}) == {"swDwgPaperA3size": 8}
    monkeypatch.setattr(constants, "_by_enum", {"swDwgPaperSizes_e": {"swDwgPaperA3size": 8}})
    assert constants.members("swDwgPaperSizes_e") == {"swDwgPaperA3size": 8}


def test_runner_leaves_a_drawing_sheet_sketch_alone():
    """A drawing reports its sheet sketch as active; closing it used to fail every
    drawing plan in a project with WRONG_DOCUMENT_TYPE (seen live on 2023)."""
    from fakes import FakeDoc, make_session

    class Drawing(FakeDoc):
        DOC_TYPE = 3

    drawing = Drawing("Draw1", default_planes=False)
    drawing.SketchManager.ActiveSketch = object()
    session = make_session(drawing)
    try:
        ir = SimpleNamespace(execution={"name_features": False}, nodes=())
        runner_module.Runner(session, store=None)._finish_sketches(ir, record=None)
        assert drawing.SketchManager.ActiveSketch is not None
    finally:
        session.shutdown()
