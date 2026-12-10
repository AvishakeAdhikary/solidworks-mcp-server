# ruff: noqa: E501 -- catalog rows read best unwrapped
"""Toolbox ops (browse, prepare_fastener) against a tmp_path Toolbox tree and a small SQLite database
built here, with the fakes standing in for SolidWorks. The tables mirror the 2023 swbrowser.sldedb
(see the module docstring of ``ops/toolbox.py``)."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import FakeApp, FakeAssembly, FakePart, install_toolbox_files

from solidworks_mcp.com.connection import SolidWorksError
from solidworks_mcp.ops import toolbox
from solidworks_mcp.util import units
from solidworks_mcp.util.result import ToolError

ISO = "ISO"
HEX_BOLTS = "Bolts and Screws/Hex Bolts and Screws"
HEX_BOLT = "Hex Bolt Grade AB (4014)"
NUTS = "Nuts/Hex Nuts"
WASHERS = "Washers/Plain Washers"

#: Named dimensions every fake master has (metres), like the real Toolbox masters.
DIMENSIONS = dict.fromkeys(
    (
        "Length@BodySke",
        "Thread_nom@BodySke",
        "Minor_dia@BodySke",
        "Advance@BodySke",
        "Diameter@BodySke",
        "Width_flats@Sketch1",
        "Head_ht@BaseHead",
        "Fillet_radius@HeadFillet",
        "Bearing_ht@Sketch4",
        "Inside_dia@Sketch1",
        "Outside_dia@Sketch1",
        "Thickness@Sketch1",
        "Thread_major@ThreadCosmetic",
    ),
    0.001,
)

BOLT_GRID = [
    (1, "Size", "STRING_COMBO", "", "", "{[size]}", "", ""),
    (10, "Length", "NUMERIC_COMBO", "Length@BodySke", "+DATA_BS_HBOLT4014_LENGTHS", "{[Length]}", "[Size=Controller@Size]", ""),
    (30, "", "Hidden", "Minor_dia@BodySke", "+DATA_THRD", "{[THD_MINOR]}", "[Size=Controller@Size][TPU=Controller@Pitch]", ""),
    (70, "", "Hidden", "Head_ht@BaseHead", "", "{[head_ht]}", "", ""),
    (80, "", "Hidden", "Head_ch_ang@Sketch3", "", "30", "", "1"),
    (999, "Configuration Name", "Edit", "", "", "{ISO 4014 - [SIZE] x <Grid10> x <Grid20>-<Grid800>}", "", ""),
    (50, "", "Hidden", "Width_flats@Sketch1", "", "{[WIDTH_FLATS]}", "", ""),
    (90, "", "Hidden", "Diameter@BodySke", "", "{[DIAMETER]}", "", ""),
    (40, "Thread Display", "STRING_COMBO", "SUPPRESSION", "+DATA_THRD_Types", "{[Description]}", "[Thread_Types=SimCosSch]", ""),
    (60, "", "Hidden", "Advance@BodySke", "+DATA_THRD", "{[ADVANCE]}", "[Size=Controller@Size][TPU=Controller@Pitch]", ""),
    (800, "", "Hidden", "", "+DATA_THRD_Types", "{[DescriptionPreFix]}", "[Thread_Types=SimCosSch][Description=<Grid40>]", ""),
    (20, "Thread Length", "NUMERIC_COMBO", "Thread_nom@BodySke", "+DATA_BS_HBOLT4014_LENGTHS", "{[THREAD_LENGTH]}", "[Size=Controller@Size][Length = <Grid10>]", ""),
]  # fmt: skip
NUT_GRID = [
    (1, "Size", "STRING_COMBO", "", "", "{[size]}", "", ""),
    (20, "", "Hidden", "Width_flats@Sketch1", "", "{[WIDTH_FLATS]}", "", ""),
    (999, "Configuration Name", "Edit", "", "", "{Hexagon Nut ISO - 4032 - [Size]}", "", ""),
]  # fmt: skip
WASHER_GRID = [
    (1, "Size", "STRING_COMBO", "", "", "{M[size]}", "", ""),
    (10, "Inside Diameter", "Disabled", "Inside_dia@Sketch1", "", "{[Insid_dia]}", "", ""),
    (-999, "Configuration Name", "Edit", "", "", "{Washer ISO [STD] - [SIZE] - <Grid40>}", "", ""),
    (20, "Outside Diameter", "Disabled", "Outside_dia@Sketch1", "", "{[Outsid_dia]}", "", ""),
    (999, "Configuration Name", "Edit", "", "", "{Washer ISO [STD] - [SIZE]}", "", ""),
]  # fmt: skip
INCH_GRID = [
    (1, "Size", "STRING_COMBO", "", "", "{[size]-[pitch]}", "", ""),
    (10, "Length", "NUMERIC_COMBO", "Length@BodySke", "+DATA_HHMS_LENGTHS", "{[Length]}", "[Size=Controller@Size]", ""),
    (70, "", "Hidden", "Diameter@BodySke", "", "{[DIAMETER]}", "", ""),
    (999, "Configuration Name", "Edit", "", "", "{HHMS [DIAMETER]-[PITCH]x<Grid10>}", "", ""),
]  # fmt: skip

TYPE_COLUMNS = "ID, enabled, Name, Title, Filename, ConfigurationTable, DataTable, DataTableUnits"


def _make_table(db, name, columns, rows):
    db.execute(f'create table "{name}" ({", ".join(columns)})')
    for row in rows:
        db.execute(f'insert into "{name}" values ({", ".join("?" * len(row))})', row)


def _grid_table(db, name, rows):
    cols = ("Grid_Item_Number", "Grid_Item_Name", "Grid_Item_Type", "Dimension", "AltDataSource",
            "ValueList", "RelationField", "NoUnitConversion")  # fmt: skip
    _make_table(db, name, cols, rows)


def _build_database(path):
    db = sqlite3.connect(path)
    _make_table(
        db,
        "Standards",
        (
            "Name",
            "enabled",
            "Installed",
            "IsToolbox",
            "TableNamePrefix",
            "DefaultUnits",
            "CategoryID",
            "TypeID",
        ),
        [
            ("ISO", 1, 1, 1, "ISO_", "MILLIMETER", "ISO_Categories", "ISO_Types"),
            ("Ansi Inch", 1, 1, 1, "AI_", "INCH", "AI_Categories", "AI_Types"),
            ("DME", 1, 1, 0, "DME_", "INCH", "DME_Categories", "DME_Types"),
        ],
    )
    _make_table(
        db,
        "ISO_Categories",
        ("Name", "enabled", "IsToolbox", "TypeID"),
        [
            ("Bolts and Screws", 1, 1, "ISO_TYPE_BS"),
            ("Nuts", 1, 1, "ISO_TYPE_NUTS"),
            ("Washers", 1, 1, "ISO_TYPE_WASHERS"),
            ("Hole Wizard Holes", 1, 0, "ISO_TYPE_HOLES"),
        ],
    )
    _make_table(
        db,
        "ISO_Types",
        ("CategoryID", "enabled", "Name", "ID"),
        [
            ("ISO_TYPE_BS", 1, "Hex Bolts and Screws", "ISO_BS_HEX"),
            ("ISO_TYPE_NUTS", 1, "Hex Nuts", "ISO_NUTS_HEX"),
            ("ISO_TYPE_WASHERS", 1, "Plain Washers", "ISO_WASHERS_PLAIN"),
        ],
    )
    bolt_file = "ISO\\Bolts And Screws\\Hex Bolt GradeAB_ISO.SLDPRT"
    _make_table(
        db,
        "ISO_TYPE_BS",
        TYPE_COLUMNS.split(", "),
        [
            ("ISO_BS_HEX", 1, "Hex Bolt Grade AB (4014)", "Hex Screw Grade AB ISO 4014", bolt_file,
             "+CFG_BS_HBOLT4014", "+DATA_BS_HBOLT4014", ""),
            ("ISO_BS_HEX", 1, "Hex Bolt Grade AB Fine (8765)", "Hex Screw Grade AB ISO 8765", bolt_file,
             "+CFG_BS_HBOLT4014", "+DATA_BS_HBOLT4014", ""),
            ("ISO_BS_HEX", 0, "Disabled Bolt (1)", "Disabled", bolt_file, "", "", ""),
        ],
    )  # fmt: skip
    _make_table(
        db,
        "ISO_TYPE_NUTS",
        TYPE_COLUMNS.split(", "),
        [("ISO_NUTS_HEX", 1, "Style 1 (4032)", "Hex Nut Style 1 ISO - 4032", "Iso\\Nuts\\Hex Nut Style 1 GradeAB_ISO.SLDPRT",
          "+CFG_NUTS_HNUT4032", "+DATA_NUTS_HNUT4032", "")],
    )  # fmt: skip
    _make_table(
        db,
        "ISO_TYPE_WASHERS",
        TYPE_COLUMNS.split(", "),
        [("ISO_WASHERS_PLAIN", 1, "Normal - A (7089)", "Washer - ISO 7089 Normal Grade A",
          "ISO\\washers\\Plain Washer Normal Grade A_ISO.sldprt", "+CFG_WASHERS_FW7089", "+DATA_FW7089", "")],
    )  # fmt: skip
    _grid_table(db, "ISO_CFG_BS_HBOLT4014", BOLT_GRID)
    _grid_table(db, "ISO_CFG_NUTS_HNUT4032", NUT_GRID)
    _grid_table(db, "ISO_CFG_WASHERS_FW7089", WASHER_GRID)
    _make_table(
        db,
        "ISO_DATA_BS_HBOLT4014",
        ("SIZE", "PITCH", "DIAMETER", "WIDTH_FLATS", "HEAD_HT", "enabled"),
        [("M6", "1.0", "6", "10", "4", 1), ("M8", "1.25", "8", "13", "5.3", 1), ("M10", "1.5", "10", "16", "6.4", 0)],
    )  # fmt: skip
    _make_table(
        db,
        "ISO_DATA_BS_HBOLT4014_LENGTHS",
        ("SIZE", "LENGTH", "THREAD_LENGTH", "enabled"),
        [("M6", "30", "30", 1), ("M6", "30", "18", 1), ("M8", "40", "40", 1), ("M8", "40", "22", 1),
         ("M8", "50", "28", 1), ("M8", "60", "38", 1)],
    )  # fmt: skip
    _make_table(
        db,
        "ISO_DATA_THRD",
        ("SIZE", "THD_MINOR", "ADVANCE", "TPU", "enabled"),
        [
            ("M6", "4.917", "1.0", "1.0", 1),
            ("M8", "6.619", "1.25", "1.25", 1),
            ("M8", "6.917", "1.0", "1.0", 1),
        ],
    )
    _make_table(
        db,
        "ISO_DATA_THRD_Types",
        ("Thread_Types", "Description", "DescriptionPreFix", "DroplistOrder", "OffFeatures", "enabled"),
        [
            ("SimCosSch", "Cosmetic", "C", "2", "ThreadSchematic", 1),
            ("SimCosSch", "Simplified", "N", "1", "ThreadCosmetic,ThreadSchematic,NoSuchFeature", 1),
        ],
    )
    _make_table(
        db,
        "ISO_DATA_NUTS_HNUT4032",
        ("SIZE", "PITCH", "WIDTH_FLATS", "enabled"),
        [("M6", "1.0", "10", 1), ("M8", "1.25", "13", 1)],
    )
    _make_table(
        db,
        "ISO_DATA_FW7089",
        ("SIZE", "INSID_DIA", "OUTSID_DIA", "THICKNESS", "STD", "enabled"),
        [("6", "6.4", "12", "1.6", "7089", 1), ("8", "8.4", "16", "1.6", "7089", 1)],
    )
    _make_table(
        db,
        "AI_Categories",
        ("Name", "enabled", "IsToolbox", "TypeID"),
        [("Bolts and Screws", 1, 1, "AI_TYPE_BS")],
    )
    _make_table(
        db, "AI_Types", ("CategoryID", "enabled", "Name", "ID"), [("AI_TYPE_BS", 1, "Hex Head", "AI_BS_HEX")]
    )
    _make_table(
        db,
        "AI_TYPE_BS",
        TYPE_COLUMNS.split(", "),
        [("AI_BS_HEX", 1, "Hex Head", "Hex Screw", "Ansi Inch\\Bolts And Screws\\Hex Screw_AI.sldprt",
          "+CFG_BS_HHMS", "+DATA_HHMS", "")],
    )  # fmt: skip
    _grid_table(db, "AI_CFG_BS_HHMS", INCH_GRID)
    _make_table(
        db,
        "AI_DATA_HHMS",
        ("SIZE", "PITCH", "DIAMETER", "enabled"),
        [("1/4", "20", "0.25", 1), ("5/16", "18", "0.3125", 1)],
    )
    _make_table(
        db,
        "AI_DATA_HHMS_LENGTHS",
        ("SIZE", "LENGTH", "enabled"),
        [("1/4", "0.5", 1), ("1/4", "1", 1), ("1/4", "1.5", 1)],
    )
    db.commit()
    db.close()


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A Toolbox data folder: ``browser`` with masters (lower-case, in folders that differ from the
    database file names) and ``lang/english/swbrowser.sldedb``."""
    root = tmp_path / "SOLIDWORKS Data"
    masters = {
        "ISO/bolts and screws/hex bolts and screws/hex bolt gradeab_iso.sldprt",
        "ISO/nuts/hex nuts/hex nut style 1 gradeab_iso.sldprt",
        "ISO/washers/plain washers/plain washer normal grade a_iso.sldprt",
        "Ansi Inch/bolts and screws/hex head/hex screw_ai.sldprt",
        "Ansi Inch/nuts/hex nuts/hex jam nut_ai.sldprt",
    }
    for rel in masters:
        path = root / "browser" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"master")
        path.chmod(0o444)  # the real masters are read-only
    (root / "lang" / "english").mkdir(parents=True)
    _build_database(root / "lang" / "english" / "swbrowser.sldedb")
    monkeypatch.setenv("SOLIDWORKS_TOOLBOX_DATA", str(root))
    return root


def master_path(data, rel):
    return str(data / "browser" / rel)


BOLT_MASTER = "ISO/bolts and screws/hex bolts and screws/hex bolt gradeab_iso.sldprt"


@pytest.fixture
def world(sw, data, tmp_path, monkeypatch):
    """A session on a saved assembly in ``tmp_path/project`` over fake Toolbox masters."""
    project = tmp_path / "project"
    project.mkdir()
    assembly = FakeAssembly("Frame")
    assembly.path = str(project / "Frame.sldasm")
    app = FakeApp(assembly)
    disk = install_toolbox_files(app, DIMENSIONS)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "temp"))
    session = sw(assembly, app)
    return SimpleNamespace(session=session, app=app, disk=disk, project=project, assembly=assembly, data=data)


def prepare(world, **kwargs):
    defaults = {
        "standard": ISO,
        "category": HEX_BOLTS,
        "part": HEX_BOLT,
        "size": "M8",
        "length": 0.04,
        "unit": "m",
    }
    defaults.update(kwargs)
    return world.session.com.call(lambda: toolbox.prepare_fastener(world.session, **defaults))


def error(world, **kwargs) -> ToolError:
    with pytest.raises(ToolError) as caught:
        prepare(world, **kwargs)
    return caught.value


def browse(world, *args):
    return world.session.com.call(lambda: toolbox.browse(world.session, *args))


# ---------------------------------------------------------------------------
# browse
# ---------------------------------------------------------------------------


def test_browse_levels(world):
    top = browse(world)
    assert top["standards"] == ["Ansi Inch", "ISO"]  # DME is not a Toolbox standard
    assert set(top["paths"]) == {"data", "browser", "database"}
    assert top["addin"]["registered"] is False

    iso = browse(world, "iso")
    assert iso["standard"] == "ISO"
    assert iso["categories"] == [
        "Bolts and Screws/Hex Bolts and Screws",
        "Nuts/Hex Nuts",
        "Washers/Plain Washers",
    ]  # Hole Wizard Holes (IsToolbox 0) is not listed

    bolts = browse(world, "ISO", HEX_BOLTS)
    assert [p["name"] for p in bolts["parts"]] == [
        "Hex Bolt Grade AB (4014)",
        "Hex Bolt Grade AB Fine (8765)",
    ]
    # the master is found by file name although the folders and the case differ from the database
    assert bolts["parts"][0]["path"].endswith(
        os.path.join("hex bolts and screws", "hex bolt gradeab_iso.sldprt")
    )

    part = browse(world, "ISO", HEX_BOLTS, "4014")
    assert part["part"] == HEX_BOLT
    assert part["sizes"] == ["M6", "M8"]  # M10 is disabled
    assert part["lengths"] == [30.0, 40.0, 50.0, 60.0]
    assert part["lengths_by_size"]["M8"] == [40.0, 50.0, 60.0]
    assert part["units"] == "mm"
    assert part["configurations"] == ["Default", "PreviewCfg"]

    sized = browse(world, "iso", "bolts and screws", "hex bolt grade ab (4014)", "m8")
    assert sized["size"] == "M8"
    assert sized["lengths"] == [40.0, 50.0, 60.0]
    assert sized["category"] == HEX_BOLTS
    assert sized["snippet"].startswith("- {id: fastener_1, op: fastener, standard: ISO, category:")
    assert "part: 'Hex Bolt Grade AB (4014)'" in sized["snippet"]
    assert "size: M8, length: 50" in sized["snippet"]


def test_browse_nut_and_washer_have_no_lengths_and_washer_sizes_are_labelled(world):
    nut = browse(world, "ISO", NUTS, "Style 1 (4032)", "M8")
    assert nut["lengths"] == []
    assert "length:" not in nut["snippet"]
    washer = browse(world, "ISO", WASHERS, "7089", "8")  # the raw SIZE column works too
    assert washer["sizes"] == ["M6", "M8"]
    assert washer["size"] == "M8"


def test_browse_inch_standard_label_and_units(world):
    part = browse(world, "ansi inch", "Bolts and Screws/Hex Head", "Hex Head")
    assert part["sizes"] == ["1/4-20", "5/16-18"]
    assert part["units"] == "in"
    assert part["lengths"] == [0.5, 1.0, 1.5]
    assert browse(world, "Ansi Inch", "Hex Head", "Hex Head", "1/4-20")["size"] == "1/4-20"


def test_browse_unknown_names_list_what_exists(world):
    for args, available in (
        (("nope",), "ISO"),
        (("ISO", "nope"), "Nuts/Hex Nuts"),
        (("ISO", NUTS, "nope"), "Style 1 (4032)"),
        (("ISO", NUTS, "4032", "M99"), "M8"),
    ):
        with pytest.raises(ToolError) as caught:
            browse(world, *args)
        assert caught.value.code in {"TOOLBOX_NOT_FOUND", "TOOLBOX_SIZE_UNAVAILABLE"}
        assert available in caught.value.hint


def test_browse_a_level_needs_the_ones_above(world):
    with pytest.raises(ToolError) as caught:
        browse(world, None, "Nuts")
    assert caught.value.code == "MISSING_PARAMETER"
    with pytest.raises(ToolError) as caught:
        browse(world, "ISO", None, "4032")
    assert caught.value.code == "MISSING_PARAMETER"


def test_browse_ambiguous_part_name_by_shared_master(world):
    with pytest.raises(ToolError) as caught:
        browse(world, "ISO", HEX_BOLTS, "hex bolt gradeab_iso")  # the master of 4014 and 8765
    assert caught.value.code == "TOOLBOX_AMBIGUOUS"
    assert "4014" in caught.value.hint
    assert "8765" in caught.value.hint


def test_browse_without_solidworks_notes_it(data):
    offline = SimpleNamespace(app=None)
    top = toolbox.browse(offline)
    assert "ISO" in top["standards"]
    assert "not connected" in top["note"]
    part = toolbox.browse(offline, "ISO", HEX_BOLTS, "4014")
    assert part["configurations"] == []
    assert part["sizes"] == ["M6", "M8"]


def test_browse_falls_back_to_the_folder_tree_without_the_database(data):
    os.remove(data / "lang" / "english" / "swbrowser.sldedb")
    offline = SimpleNamespace(app=None)
    top = toolbox.browse(offline)
    assert "ISO" in top["standards"]
    assert "database was not found" in top["note"]
    iso = toolbox.browse(offline, "ISO")
    assert "bolts and screws/hex bolts and screws" in iso["categories"]
    parts = toolbox.browse(offline, "ISO", "bolts and screws/hex bolts and screws")["parts"]
    assert parts[0]["name"] == "hex bolt gradeab_iso"
    with pytest.raises(ToolError) as caught:
        toolbox.prepare_fastener(
            SimpleNamespace(app=None, config=SimpleNamespace(default_unit="mm")),
            standard="ISO", category="x", part="y", size="M8",
        )  # fmt: skip
    assert caught.value.code == "TOOLBOX_NOT_FOUND"
    assert caught.value.hint


def test_no_toolbox_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("SOLIDWORKS_TOOLBOX_DATA", str(tmp_path / "missing"))
    monkeypatch.setattr(
        toolbox.libraries,
        "toolbox_paths",
        lambda app=None, data_dir=None: {"data": None, "browser": None, "database": None},
    )
    with pytest.raises(ToolError) as caught:
        toolbox.browse(SimpleNamespace(app=None))
    assert caught.value.code == "TOOLBOX_NOT_FOUND"
    assert "SOLIDWORKS_TOOLBOX_DATA" in caught.value.hint


# ---------------------------------------------------------------------------
# prepare_fastener: route 3, a sized copy
# ---------------------------------------------------------------------------


def test_bolt_gets_a_copy_with_the_toolbox_configuration_name_and_driving_dimensions(world):
    result = prepare(world)
    copy = world.project / "Toolbox Parts" / "ISO 4014 - M8 x 40 x 22-N.sldprt"  # one file per size
    assert result["route"] == "copy"
    assert result["created"] is True
    assert result["file_path"] == str(copy)
    assert copy.is_file()
    assert result["configuration"] == "ISO 4014 - M8 x 40 x 22-N"  # shortest thread length at 40
    assert result["part"] == HEX_BOLT
    assert result["size"] == "M8"
    assert result["length"] == 0.04
    assert result["standard"] == "ISO"
    assert result["category"] == HEX_BOLTS
    assert not result.get("warnings")

    state = world.disk[str(copy)]
    assert state["configurations"] == ["Default", "PreviewCfg", "ISO 4014 - M8 x 40 x 22-N"]
    values = state["values"]["ISO 4014 - M8 x 40 x 22-N"]
    expected = {
        "Length@BodySke": 0.04, "Thread_nom@BodySke": 0.022, "Diameter@BodySke": 0.008,
        "Width_flats@Sketch1": 0.013, "Head_ht@BaseHead": 0.0053, "Minor_dia@BodySke": 0.006619,
        "Advance@BodySke": 0.00125,
    }  # fmt: skip
    for name, value in expected.items():
        assert values[name] == pytest.approx(value)
    assert "Head_ch_ang@Sketch3" not in values  # constants stay as the master has them
    # the other configurations of the copy and the shared master are untouched
    assert state["values"]["Default"]["Length@BodySke"] == 0.001
    master = world.disk.get(master_path(world.data, BOLT_MASTER))
    assert master is None or master.get("saves", 0) == 0
    assert state["saves"] == 1
    assert state["toolbox_type"] == toolbox.TOOLBOX_COPIED_PART  # never swapped for the library master
    assert state["properties"] == {"Description": "ISO 4014 - M8 x 40 x 22-N"}


def test_copy_is_a_real_copy_and_the_master_stays_read_only(world):
    result = prepare(world)
    master = master_path(world.data, BOLT_MASTER)
    assert Path(result["file_path"]).read_bytes() == b"master"
    assert os.stat(master).st_mode & 0o777 == 0o444 or os.name == "nt"  # the master's mode is untouched
    assert os.access(result["file_path"], os.W_OK)


def test_documents_opened_here_are_closed_and_nothing_else(world):
    prepare(world)
    assert world.app.open_docs == {}
    assert world.app.ActiveDoc is world.assembly
    assert not world.assembly.called("Save3")
    assert not world.assembly.called("Close")
    assert set(world.app.closed) <= {"ISO 4014 - M8 x 40 x 22-N.sldprt", "hex bolt gradeab_iso.sldprt"}
    assert "ISO 4014 - M8 x 40 x 22-N.sldprt" in world.app.closed


def test_second_call_reuses_the_copy_and_configuration(world):
    first = prepare(world)
    saves = world.disk[first["file_path"]]["saves"]
    second = prepare(world)
    assert second["created"] is False
    assert second["route"] == "copy"
    assert (second["file_path"], second["configuration"]) == (first["file_path"], first["configuration"])
    assert world.disk[first["file_path"]]["saves"] == saves


def test_a_second_size_gets_its_own_copy(world):
    first = prepare(world)
    second = prepare(world, size="M6", length=0.03)
    assert Path(second["file_path"]).name == "ISO 4014 - M6 x 30 x 18-N.sldprt"
    assert second["configuration"] == "ISO 4014 - M6 x 30 x 18-N"
    assert len(world.disk[first["file_path"]]["configurations"]) == 3
    assert len(world.disk[second["file_path"]]["configurations"]) == 3


def test_thread_length_picks_the_full_thread_variant(world):
    result = prepare(world, thread_length=0.04)
    assert result["configuration"] == "ISO 4014 - M8 x 40 x 40-N"
    values = world.disk[result["file_path"]]["values"][result["configuration"]]
    assert values["Thread_nom@BodySke"] == pytest.approx(0.04)


def test_nut_and_washer_and_a_length_that_the_part_does_not_have(world):
    nut = prepare(world, category=NUTS, part="Style 1 (4032)", length=None)
    assert nut["configuration"] == "Hexagon Nut ISO - 4032 - M8"
    assert nut["length"] is None
    assert world.disk[nut["file_path"]]["values"][nut["configuration"]][
        "Width_flats@Sketch1"
    ] == pytest.approx(0.013)
    washer = prepare(world, category=WASHERS, part="7089", length=None)
    assert washer["configuration"] == "Washer ISO 7089 - 8"  # the disabled (negative) item is ignored
    values = world.disk[washer["file_path"]]["values"][washer["configuration"]]
    assert values["Inside_dia@Sketch1"] == pytest.approx(0.0084)
    assert values["Outside_dia@Sketch1"] == pytest.approx(0.016)
    ignored = prepare(world, category=NUTS, part="Style 1 (4032)", length=0.01)
    assert ignored["length"] is None
    assert any("no length" in w for w in ignored["warnings"])


def test_inch_catalog_converts_through_the_requested_unit(world):
    inch = 0.0254
    result = prepare(
        world, standard="Ansi Inch", category="Bolts and Screws", part="Hex Head", size="1/4-20", length=inch
    )
    assert result["configuration"] == "HHMS 0.25-20x1"
    assert result["length"] == pytest.approx(inch)
    values = world.disk[result["file_path"]]["values"][result["configuration"]]
    assert values["Length@BodySke"] == pytest.approx(inch)
    assert values["Diameter@BodySke"] == pytest.approx(0.25 * inch)
    mm = prepare(
        world,
        standard="Ansi Inch",
        category="Bolts and Screws",
        part="Hex Head",
        size="1/4-20",
        length=12.7,
        unit="mm",
    )
    assert mm["configuration"] == "HHMS 0.25-20x0.5"
    assert mm["length"] == pytest.approx(12.7)


def test_names_match_case_insensitively_and_by_part_number(world):
    result = prepare(world, standard="iso", category="BOLTS AND SCREWS", part="iso 4014", size="m8")
    assert result["configuration"] == "ISO 4014 - M8 x 40 x 22-N"
    assert result["part"] == HEX_BOLT
    assert result["standard"] == "ISO"


# ---------------------------------------------------------------------------
# prepare_fastener: route 1, a configuration the master already has
# ---------------------------------------------------------------------------


def test_route_one_uses_a_master_configuration_without_copying(world):
    master = master_path(world.data, BOLT_MASTER)
    world.disk[master] = {
        "configurations": ["Default", "iso 4014 - m8 x 40 x 22-n"],
        "values": {"Default": dict(DIMENSIONS), "iso 4014 - m8 x 40 x 22-n": dict(DIMENSIONS)},
    }
    result = prepare(world)
    assert result["route"] == "master"
    assert result["file_path"] == master
    assert result["configuration"] == "iso 4014 - m8 x 40 x 22-n"
    assert not (world.project / "Toolbox Parts").exists()
    assert world.disk[master].get("saves", 0) == 0
    assert world.app.open_docs == {}


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------


def test_unavailable_length_lists_the_lengths(world):
    err = error(world, length=0.045)
    assert err.code == "TOOLBOX_SIZE_UNAVAILABLE"
    assert "40, 50, 60" in err.hint
    assert err.details["lengths"] == [40.0, 50.0, 60.0]
    assert not (world.project / "Toolbox Parts").exists()


def test_missing_length_for_a_bolt(world):
    err = error(world, length=None)
    assert err.code == "TOOLBOX_SIZE_UNAVAILABLE"
    assert "40, 50, 60" in err.hint


def test_unknown_size_lists_sizes(world):
    err = error(world, size="M99")
    assert err.code == "TOOLBOX_SIZE_UNAVAILABLE"
    assert "M6, M8" in err.hint


def test_unknown_part_standard_category(world):
    assert error(world, part="nope").code == "TOOLBOX_NOT_FOUND"
    assert error(world, standard="nope").code == "TOOLBOX_NOT_FOUND"
    err = error(world, category="nope")
    assert err.code == "TOOLBOX_NOT_FOUND"
    assert "browse_toolbox" in err.hint
    assert error(world, part="hex bolt gradeab_iso").code == "TOOLBOX_AMBIGUOUS"


def test_master_file_missing_from_the_tree(world):
    os.chmod(master_path(world.data, BOLT_MASTER), 0o644)
    os.remove(master_path(world.data, BOLT_MASTER))
    err = error(world)
    assert err.code == "TOOLBOX_NOT_FOUND"
    assert "Repair" in err.hint


def test_a_failed_save_leaves_no_copy_and_no_open_document(world):
    world.app.handle("OpenDoc6", _open_with_failing_save(world))
    with pytest.raises(SolidWorksError) as caught:
        prepare(world)
    assert caught.value.code == "TOOLBOX_COPY_FAILED"
    assert not list((world.project / "Toolbox Parts").glob("*.sldprt"))
    assert world.app.open_docs == {}


def _open_with_failing_save(world):
    from fakes import FakeToolboxPart

    def open_doc(path, doc_type, options, config, errors, warnings):
        state = world.disk.setdefault(
            str(path),
            {
                "configurations": ["Default", "PreviewCfg"],
                "values": {c: dict(DIMENSIONS) for c in ("Default", "PreviewCfg")},
            },
        )
        doc = FakeToolboxPart(str(path), state)
        doc.fail("Save3", returns=False)
        world.app.open_docs[str(path)] = doc
        return doc

    return open_doc


# ---------------------------------------------------------------------------
# the user's own documents
# ---------------------------------------------------------------------------


def test_a_copy_that_is_already_open_and_clean_is_used_and_left_open(world):
    first = prepare(world)
    from fakes import FakeToolboxPart

    world.disk[first["file_path"]]["configurations"].remove(first["configuration"])  # the size is missing
    held = FakeToolboxPart(first["file_path"], world.disk[first["file_path"]])
    world.app.open_docs[first["file_path"]] = held
    second = prepare(world)
    assert second["created"] is True
    assert first["configuration"] in world.disk[first["file_path"]]["configurations"]
    assert first["file_path"] in world.app.open_docs  # not closed: the user had it open


def test_a_copy_that_is_open_with_unsaved_changes_is_not_touched(world):
    first = prepare(world)
    from fakes import FakeToolboxPart

    world.disk[first["file_path"]]["configurations"].remove(first["configuration"])  # the size is missing
    held = FakeToolboxPart(first["file_path"], world.disk[first["file_path"]])
    held.dirty = True
    world.app.open_docs[first["file_path"]] = held
    saves = world.disk[first["file_path"]]["saves"]
    err = error(world)
    assert err.code == "TOOLBOX_COPY_BUSY"
    assert "Save or close" in err.hint
    assert world.disk[first["file_path"]]["saves"] == saves
    assert first["file_path"] in world.app.open_docs
    assert held.dirty


# ---------------------------------------------------------------------------
# where copies go
# ---------------------------------------------------------------------------


def test_relative_target_dir_is_next_to_the_assembly(world):
    result = prepare(world, target_dir="fasteners/iso")
    assert result["file_path"] == str(
        world.project / "fasteners" / "iso" / "ISO 4014 - M8 x 40 x 22-N.sldprt"
    )


def test_absolute_target_dir_is_used_as_given(world, tmp_path):
    result = prepare(world, target_dir=str(tmp_path / "elsewhere"))
    assert result["file_path"] == str(tmp_path / "elsewhere" / "ISO 4014 - M8 x 40 x 22-N.sldprt")


def test_unsaved_assembly_uses_a_temp_folder_and_says_so(world, tmp_path):
    world.assembly.path = ""
    result = prepare(world)
    assert result["file_path"].startswith(str(tmp_path / "temp"))
    assert any("not been saved" in w for w in result["warnings"])
    relative = prepare(world, target_dir="mine", size="M6", length=0.03)
    assert str(tmp_path / "temp") in relative["file_path"]
    assert relative["file_path"].count("mine") == 1


def test_no_active_document_uses_a_temp_folder(sw, data, tmp_path, monkeypatch):
    app = FakeApp(None)
    install_toolbox_files(app, DIMENSIONS)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "temp"))
    session = sw(None, app)
    result = session.com.call(
        lambda: toolbox.prepare_fastener(
            session, standard=ISO, category=HEX_BOLTS, part="4014", size="M8", length=40, unit="mm"
        )
    )
    assert result["file_path"].startswith(str(tmp_path / "temp"))
    assert result["warnings"]


def test_a_part_document_is_a_valid_active_document(world):
    part = FakePart("Part1")
    part.path = str(world.project / "sub" / "Part1.sldprt")
    world.app.activate(part)
    assert prepare(world)["file_path"].startswith(str(world.project / "sub" / "Toolbox Parts"))


def test_converter_default_unit_is_used_when_unit_is_omitted(world):
    converter = units.UnitConverter("mm")
    result = world.session.com.call(
        lambda: toolbox.prepare_fastener(
            world.session,
            standard=ISO,
            category=HEX_BOLTS,
            part="4014",
            size="M8",
            length=40,
            converter=converter,
        )
    )
    assert result["configuration"] == "ISO 4014 - M8 x 40 x 22-N"
    assert result["length"] == 40


def test_parts_that_share_a_name_are_told_apart_by_title(world, data):
    db = sqlite3.connect(data / "lang" / "english" / "swbrowser.sldedb")
    db.execute(
        "insert into ISO_TYPE_NUTS values ('ISO_NUTS_HEX', 1, 'Style 1 (4032)', 'Other Nut Title', ?, '+CFG_NUTS_HNUT4032', '+DATA_NUTS_HNUT4032', '')",
        ("Iso\\Nuts\\Hex Nut Style 1 GradeAB_ISO.SLDPRT",),
    )
    db.commit()
    db.close()
    err = error(world, category=NUTS, part="Style 1 (4032)", length=None)
    assert err.code == "TOOLBOX_AMBIGUOUS"
    assert "Style 1 (4032) [Other Nut Title]" in err.hint
    chosen = prepare(world, category=NUTS, part="Style 1 (4032) [Other Nut Title]", length=None)
    assert chosen["configuration"] == "Hexagon Nut ISO - 4032 - M8"
    assert prepare(world, category=NUTS, part="Other Nut Title", length=None)["created"] is False


def test_each_size_is_its_own_file_and_inch_names_are_file_safe(world):
    m8 = prepare(world)
    m8_long = prepare(world, length=0.05)
    assert m8["file_path"] != m8_long["file_path"]
    assert toolbox._copy_path("d", "x/hex.sldprt", 'Hex Bolt 1/4-20 x 1"') == os.path.join(
        "d", "Hex Bolt 1_4-20 x 1_.sldprt"
    )
