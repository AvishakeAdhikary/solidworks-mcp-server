"""The offline-development guarantees themselves.

* The whole package -- including ``server.py`` and every ``ops`` module -- imports
  with pywin32 unavailable, and the STA worker still runs (as a plain serial
  worker). A missing pywin32 is reported as "not connected", never as success.
* The fake COM library drives the *real* ops code end to end.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from fakes import FakeFeature, FakePart, FakeVariants, box_body

from solidworks_mcp.com import compat, selection
from solidworks_mcp.ops import documents, features

SRC = Path(__file__).resolve().parents[1] / "src"

# Blocks only the modules this package imports. The ``mcp`` SDK itself imports
# ``pywintypes`` on Windows, so that one stays importable for the simulation.
_BLOCK_PYWIN32 = textwrap.dedent(
    """
    import sys, importlib.abc
    class _Block(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path, target=None):
            if name.split(".")[0] in {"pythoncom", "win32com"}:
                raise ImportError("blocked for the offline test: " + name)
    sys.meta_path.insert(0, _Block())
    """
)


def _run_without_pywin32(body: str) -> subprocess.CompletedProcess:
    code = _BLOCK_PYWIN32 + textwrap.dedent(body)
    return subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=str(SRC), timeout=60
    )


class TestImportsWithoutPywin32:
    def test_the_server_and_every_ops_module_import(self):
        result = _run_without_pywin32(
            """
            import asyncio
            import solidworks_mcp.ops as ops
            from solidworks_mcp.server import mcp, SESSION
            print(len(asyncio.run(mcp.list_tools())))
            SESSION.shutdown()
            """
        )
        assert result.returncode == 0, result.stderr
        assert int(result.stdout.strip().splitlines()[-1]) >= 41

    def test_the_worker_thread_still_runs_and_connecting_fails_honestly(self):
        result = _run_without_pywin32(
            """
            from solidworks_mcp.server import SESSION
            print(SESSION.com.call(lambda: 6 * 7))
            try:
                SESSION.ensure(launch=False)
                print("CONNECTED")
            except Exception as exc:
                print(getattr(exc, "code", type(exc).__name__))
            SESSION.shutdown()
            """
        )
        assert result.returncode == 0, result.stderr
        lines = result.stdout.strip().splitlines()
        assert lines[0] == "42"
        assert lines[-1] == "NOT_RUNNING"  # never a fake "connected"

    def test_variant_helpers_explain_themselves_without_pywin32(self):
        result = _run_without_pywin32(
            """
            from solidworks_mcp.com import compat
            try:
                compat.nothing()
            except RuntimeError as exc:
                print("pywin32" in str(exc))
            """
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "True"


class TestVariantBackendHook:
    def test_an_installed_backend_is_used(self):
        compat.set_variant_backend(FakeVariants())
        try:
            assert compat.nothing().kind == "dispatch"
            assert compat.byref_int(3).value == 3
            assert compat.double_array([1, 2]).value == [1.0, 2.0]
        finally:
            compat.set_variant_backend(None)

    def test_fake_objects_are_not_mistaken_for_com_pointers(self):
        assert compat.is_com_object(FakePart()) is False


class TestFakesDriveRealOps:
    """Smoke tests proving the fakes are faithful enough for ops-level tests."""

    def test_stable_face_and_edge_indices_come_from_the_body(self, sw):
        doc = FakePart(bodies=[box_body()])
        session = sw(doc)
        faces = session.com.call(selection.flatten_faces, doc)
        edges = session.com.call(selection.flatten_edges, doc)
        assert len(faces) == 6
        assert len(edges) == 12
        top = session.com.call(selection.face_geometry, faces[1])
        assert top["planar"] is True
        assert top["normal"] == [0.0, 0.0, 1.0]

    def test_rebuild_reports_errors_from_the_whats_wrong_count(self, sw):
        doc = FakePart(bodies=[box_body()])
        doc.whats_wrong = 2
        session = sw(doc)
        data = session.com.call(documents.rebuild_document, session, False)
        assert data["feature_errors"] == 2
        assert data["body"]["faces"] == 6

    def test_edit_feature_deletes_a_named_feature(self, sw):
        doc = FakePart(bodies=[box_body()])
        doc.add_feature(FakeFeature("Boss-Extrude1"))
        session = sw(doc)
        data = session.com.call(features.edit_feature, session, "delete", feature="Boss-Extrude1")
        assert data["feature"] is None
        assert doc.find("Boss-Extrude1") is None

    def test_wrong_document_type_is_a_coded_error(self, sw):
        from fakes import FakeAssembly

        session = sw(FakeAssembly())
        from solidworks_mcp.com.connection import SolidWorksError

        with pytest.raises(SolidWorksError) as excinfo:
            session.com.call(session.require_doc, "PART")
        assert excinfo.value.code == "WRONG_DOCUMENT_TYPE"

    def test_null_feature_return_surfaces_as_feature_failed(self, sw):
        doc = FakePart(bodies=[box_body()])
        doc.FeatureManager.fail("FeatureCut4", returns=None)
        doc.FeatureManager.fail("FeatureCut3", missing=True)
        doc.FeatureManager.fail("FeatureCut2", missing=True)
        session = sw(doc)
        session.com.call(doc.SketchManager.InsertSketch, True)
        from solidworks_mcp.com.connection import SolidWorksError

        with pytest.raises(SolidWorksError) as excinfo:
            session.com.call(features.extrude_feature, session, "cut", 5.0)
        assert excinfo.value.code == "FEATURE_FAILED"
        assert "FeatureCut4" in json.dumps(excinfo.value.details)
