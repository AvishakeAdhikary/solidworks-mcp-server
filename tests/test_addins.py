"""Offline tests for add-in loading and unloading (registry faked, never written)."""

from __future__ import annotations

import pytest
from fakes import FakeApp, FakePart

from solidworks_mcp.com.connection import SolidWorksError
from solidworks_mcp.ops import addins
from solidworks_mcp.util.result import ToolError

GUID = "1d2a3c4b-0000-1111-2222-333344445555"
DLL = "C:/Program Files/Vendor/route.dll"


@pytest.fixture
def registry(monkeypatch):
    entries = [
        {"guid": GUID, "title": "Routing", "description": "x", "load_at_startup": False, "dll": DLL},
        {"guid": "9" * 8 + "-0000-0000-0000-" + "0" * 12, "title": "Toolbox", "dll": "C:/tb.dll"},
    ]
    monkeypatch.setattr(addins, "_read_registry", lambda: [dict(e) for e in entries])
    return entries


class AddinApp(FakeApp):
    def __init__(self, doc, load_code=0):
        super().__init__(doc)
        self.loaded: set[str] = set()
        self.load_code = load_code

    def LoadAddIn(self, dll):
        if self.load_code in (0, 2):
            self.loaded.add(dll)
        return self.load_code

    def UnloadAddIn(self, dll):
        if dll in self.loaded:
            self.loaded.discard(dll)
            return 0
        return -1

    def GetAddInObject(self, clsid):
        return object() if clsid == f"{{{GUID}}}" and DLL in self.loaded else None


def _session(sw, **kwargs):
    doc = FakePart()
    app = AddinApp(doc, **kwargs)
    return sw(doc, app=app), app


@pytest.mark.parametrize("identifier", [GUID, "{" + GUID.upper() + "}", "routing", DLL])
def test_load_by_guid_title_or_dll(sw, registry, identifier):
    session, app = _session(sw)
    data = session.com.call(addins.add_addin, session, identifier)
    assert app.loaded == {DLL}
    assert data["loaded"] is True
    assert data["result"] == "Success"


def test_load_error_codes_are_named(sw, registry):
    session, _app = _session(sw, load_code=7)
    with pytest.raises(SolidWorksError) as excinfo:
        session.com.call(addins.add_addin, session, "Routing")
    assert "LicenseError" in excinfo.value.message


def test_startup_change_requires_the_user(sw, registry):
    session, app = _session(sw)
    with pytest.raises(ToolError) as excinfo:
        session.com.call(addins.add_addin, session, "Routing", load_at_startup=True)
    assert excinfo.value.code == "REQUIRES_USER_ACTION"
    assert "Tools > Add-Ins" in excinfo.value.hint
    assert app.loaded == set()


def test_unload_and_never_unregister(sw, registry):
    session, app = _session(sw)
    session.com.call(addins.add_addin, session, GUID)
    data = session.com.call(addins.remove_addin, session, GUID)
    assert data["loaded"] is False
    assert data["registry_changed"] is False
    with pytest.raises(ToolError) as excinfo:
        session.com.call(addins.remove_addin, session, GUID, unregister=True)
    assert excinfo.value.code == "REQUIRES_USER_ACTION"
    assert "regsvr32 /u" in excinfo.value.hint


def test_unknown_and_missing_dll(sw, registry):
    session, _app = _session(sw)
    with pytest.raises(ToolError) as excinfo:
        session.com.call(addins.add_addin, session, "Nope")
    assert excinfo.value.code == "ADDIN_NOT_FOUND"
    assert "Routing" in excinfo.value.details["titles"]
    with pytest.raises(ToolError) as excinfo:
        session.com.call(addins.add_addin, session, "C:/missing/thing.dll")
    assert excinfo.value.code == "FILE_NOT_FOUND"


def test_list_reports_loaded_state(sw, registry):
    session, app = _session(sw)
    app.loaded.add(DLL)
    listed = session.com.call(addins.list_addins, session)
    assert {e["title"]: e["loaded"] for e in listed} == {"Routing": True, "Toolbox": False}


def test_the_real_registry_reader_never_raises():
    assert isinstance(addins._read_registry(), list)
