"""Shared test configuration.

* Puts ``src`` on ``sys.path`` so the suite runs from a plain checkout.
* Auto-skips environment-dependent tests by marker:
  ``windows``, ``solidworks``/``requires_solidworks``, ``photoview``,
  ``sw_license``, ``live``. ``live`` also needs ``SOLIDWORKS_MCP_LIVE=1`` so a
  developer's open SolidWorks session is never driven by accident.
* Installs the fake VARIANT backend when pywin32 is missing (Linux/macOS CI), so
  ``compat.nothing()`` and friends work against fakes.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

HAS_PYWIN32 = importlib.util.find_spec("pythoncom") is not None
IS_WINDOWS = sys.platform == "win32"
LIVE_ENABLED = os.environ.get("SOLIDWORKS_MCP_LIVE", "").strip().lower() in {"1", "true", "yes"}


def _solidworks_installed() -> bool:
    if not IS_WINDOWS:
        return False
    from solidworks_mcp.com.finder import find_solidworks_exe

    return find_solidworks_exe() is not None


def pytest_collection_modifyitems(config, items):
    needs_sw = {"solidworks", "requires_solidworks", "photoview", "sw_license", "live"}
    sw_available: bool | None = None

    for item in items:
        markers = {mark.name for mark in item.iter_markers()}
        if "windows" in markers and not IS_WINDOWS:
            item.add_marker(pytest.mark.skip(reason="needs Windows"))
            continue
        if "live" in markers and not LIVE_ENABLED:
            item.add_marker(pytest.mark.skip(reason="live SolidWorks test; set SOLIDWORKS_MCP_LIVE=1"))
            continue
        if markers & needs_sw:
            if sw_available is None:
                sw_available = HAS_PYWIN32 and _solidworks_installed()
            if not sw_available:
                item.add_marker(pytest.mark.skip(reason="needs a SolidWorks installation"))


@pytest.fixture(autouse=True)
def _variant_backend():
    """Fake VARIANTs off Windows; the real pywin32 ones on Windows."""
    from solidworks_mcp.com import compat

    if HAS_PYWIN32:
        yield
        return
    from fakes import FakeVariants

    compat.set_variant_backend(FakeVariants())
    yield
    compat.set_variant_backend(None)


@pytest.fixture
def sw():
    """Factory for real sessions over fake SolidWorks objects; shuts them down after."""
    from fakes import make_session

    sessions = []

    def factory(doc=None, app=None, **config):
        session = make_session(doc, app, **config)
        sessions.append(session)
        return session

    yield factory
    for session in sessions:
        session.shutdown()
