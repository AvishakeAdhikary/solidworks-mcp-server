"""The memory guard, offline: an injected probe and fake open documents.

What must hold: under low memory, idle saved documents close least recently used
first, until memory is back above target. The guard never closes the active,
pinned, leased or referenced documents, and never discards unsaved work without
consent. At critical memory, heavy operations are refused.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fakes import FakeApp, FakeAssembly, FakePart, make_session

from solidworks_mcp.config import Config
from solidworks_mcp.memory import MemoryGuard, Snapshot, doc_key
from solidworks_mcp.util.result import ToolError

TOTAL = 16000.0


class World:
    """Open documents plus a probe whose free memory grows as documents close."""

    def __init__(self, base_free: float, per_doc: float = 1500.0):
        self.app = FakeApp()
        self.base_free = base_free
        self.per_doc = per_doc
        self.closed: list[str] = []
        self.saved: list[str] = []
        self.app.handle("GetDocuments", lambda: list(self.app.documents))
        self.app.handle("CloseDoc", self._close)

    def add(self, title, path=None, *, dirty=False, kind=FakePart, active=False, deps=()):
        doc = kind(title)
        doc.handle("GetPathName", lambda: path or "")
        doc.handle("GetSaveFlag", lambda: doc.dirty)
        doc.dirty = dirty

        def save(*_args):
            self.saved.append(title)
            doc.dirty = False
            return True

        doc.handle("Save3", save)
        if deps:
            flat = [x for p in deps for x in (Path(p).name, p)]
            doc.handle("GetDependencies2", lambda *_a: flat)
        self.app.documents.append(doc)
        if active:
            self.app.ActiveDoc = doc
        return doc

    def _close(self, title):
        self.closed.append(title)
        self.app.documents = [d for d in self.app.documents if d.GetTitle() != title]

    def probe(self) -> Snapshot:
        free = self.base_free + self.per_doc * len(self.closed)
        return Snapshot(total_mb=TOTAL, available_mb=free, commit_available_mb=free)


def guard_for(world: World, tmp_path, **settings) -> tuple[MemoryGuard, object]:
    config = Config(
        log_file="",
        memory_min_free_mb=settings.pop("min_free", 2048),
        memory_min_free_percent=settings.pop("min_percent", 0.0),
        memory_critical_free_mb=settings.pop("critical", 1024),
        **settings,
    )
    guard = MemoryGuard(config, state_root=tmp_path / "state", probe=world.probe, clock=lambda: 1000.0)
    session = make_session(app=world.app)
    return guard, session


@pytest.fixture
def cleanup():
    sessions = []
    yield sessions.append
    for session in sessions:
        session.shutdown()


def test_nothing_happens_when_memory_is_fine(tmp_path, cleanup):
    world = World(base_free=8000)
    world.add("A.SLDPRT", "C:/w/A.SLDPRT")
    guard, session = guard_for(world, tmp_path)
    cleanup(session)
    assert not guard.needs_attention()
    assert guard.check(session, "open_document") is None
    assert world.closed == []


def test_low_memory_closes_clean_idle_documents_lru_first_until_target(tmp_path, cleanup):
    world = World(base_free=1500)  # target is 2048 * 1.25 = 2560: one close is enough
    world.add("Old.SLDPRT", "C:/w/Old.SLDPRT")
    world.add("Newer.SLDPRT", "C:/w/Newer.SLDPRT")
    world.add("Active.SLDPRT", "C:/w/Active.SLDPRT", active=True)
    guard, session = guard_for(world, tmp_path)
    cleanup(session)
    guard.ledger.touch("Old.SLDPRT", "C:/w/Old.SLDPRT", 10.0)
    guard.ledger.touch("Newer.SLDPRT", "C:/w/Newer.SLDPRT", 20.0)

    assert guard.needs_attention()
    report = guard.check(session, "open_document")
    assert world.closed == ["Old.SLDPRT"]
    assert report["closed"] == ["Old.SLDPRT"]
    assert report["memory"]["free_mb"] == 3000


def test_active_pinned_and_referenced_documents_are_never_closed(tmp_path, cleanup):
    world = World(base_free=500, per_doc=0)  # memory never recovers: try everything
    world.add("Active.SLDPRT", "C:/w/Active.SLDPRT", active=True)
    world.add("Pinned.SLDPRT", "C:/w/Pinned.SLDPRT")
    world.add("Child.SLDPRT", "C:/w/Child.SLDPRT")
    world.add("Top.SLDASM", "C:/w/Top.SLDASM", kind=FakeAssembly, deps=["C:/w/Child.SLDPRT"])
    world.add("Free.SLDPRT", "C:/w/Free.SLDPRT")
    guard, session = guard_for(world, tmp_path)
    cleanup(session)
    guard.pin(["Pinned.SLDPRT"], session)

    guard.check(session, "list_documents")
    assert "Active.SLDPRT" not in world.closed
    assert "Pinned.SLDPRT" not in world.closed
    assert "Child.SLDPRT" not in world.closed
    assert "Free.SLDPRT" in world.closed


def test_documents_another_agent_uses_are_protected_by_its_lease(tmp_path, cleanup):
    world = World(base_free=500, per_doc=0)
    world.add("Theirs.SLDPRT", "C:/w/Theirs.SLDPRT")
    world.add("Mine.SLDPRT", "C:/w/Mine.SLDPRT")
    guard, session = guard_for(world, tmp_path)
    cleanup(session)
    other = os.getppid()  # a live process that is not this one
    leases = tmp_path / "state" / "leases"
    leases.mkdir(parents=True)
    payload = {
        "pid": other,
        "written": 1000.0,
        "used": {doc_key("Theirs.SLDPRT", "C:/w/Theirs.SLDPRT"): 990.0},
    }
    (leases / f"{other}.json").write_text(json.dumps(payload), encoding="utf-8")

    guard.check(session, "list_documents")
    assert world.closed == ["Mine.SLDPRT"]
    status = {d["title"]: d for d in guard.status(session)["documents"]}
    assert "another agent" in status["Theirs.SLDPRT"]["kept"]


def test_unsaved_documents_need_confirmation_under_the_default_policy(tmp_path, cleanup):
    world = World(base_free=500, per_doc=0)
    world.add("Dirty.SLDPRT", "C:/w/Dirty.SLDPRT", dirty=True)
    guard, session = guard_for(world, tmp_path)
    cleanup(session)

    report = guard.check(session, "list_documents")
    assert world.closed == []
    assert world.saved == []
    assert report["needs_confirmation"] == [{"title": "Dirty.SLDPRT", "path": "C:/w/Dirty.SLDPRT"}]
    assert "manage_memory" in report["hint"]

    # The user agreed: save, then close.
    report = guard.release(session, save=["Dirty.SLDPRT"])
    assert world.saved == ["Dirty.SLDPRT"]
    assert world.closed == ["Dirty.SLDPRT"]
    assert report["saved"] == ["Dirty.SLDPRT"]


def test_auto_policy_saves_documents_with_a_path_but_never_untitled_ones(tmp_path, cleanup):
    world = World(base_free=500, per_doc=0)
    world.add("Part3", None, dirty=True)  # never saved: no path
    world.add("Dirty.SLDPRT", "C:/w/Dirty.SLDPRT", dirty=True)
    guard, session = guard_for(world, tmp_path, memory_save_policy="auto")
    cleanup(session)

    report = guard.check(session, "list_documents")
    assert world.saved == ["Dirty.SLDPRT"]
    assert world.closed == ["Dirty.SLDPRT"]
    assert "Part3" not in world.closed
    assert report["needs_confirmation"] == [{"title": "Part3", "path": None}]


def test_never_policy_only_reports(tmp_path, cleanup):
    world = World(base_free=500, per_doc=0)
    world.add("Dirty.SLDPRT", "C:/w/Dirty.SLDPRT", dirty=True)
    guard, session = guard_for(world, tmp_path, memory_save_policy="never")
    cleanup(session)
    report = guard.check(session, "list_documents")
    assert world.closed == []
    assert world.saved == []
    assert not report.get("needs_confirmation")


def test_critical_memory_refuses_heavy_operations_only(tmp_path, cleanup):
    world = World(base_free=600, per_doc=0)
    world.add("Active.SLDPRT", "C:/w/Active.SLDPRT", active=True)
    guard, session = guard_for(world, tmp_path)
    cleanup(session)

    with pytest.raises(ToolError) as error:
        guard.check(session, "execute_cad_plan")
    assert error.value.code == "MEMORY_LOW"
    guard.check(session, "analyze_model")  # a read still runs


def test_open_document_limit_closes_extra_idle_documents(tmp_path, cleanup):
    world = World(base_free=9000)
    for name in ("A", "B", "C"):
        world.add(f"{name}.SLDPRT", f"C:/w/{name}.SLDPRT")
    guard, session = guard_for(world, tmp_path, memory_max_open_documents=2)
    cleanup(session)
    for when, name in enumerate(("A", "B", "C")):
        guard.ledger.touch(f"{name}.SLDPRT", f"C:/w/{name}.SLDPRT", float(when))

    assert guard.needs_attention()
    guard.check(session, "list_documents")
    assert world.closed == ["A.SLDPRT"]


def test_dry_run_reports_without_closing(tmp_path, cleanup):
    world = World(base_free=500, per_doc=0)
    world.add("A.SLDPRT", "C:/w/A.SLDPRT")
    guard, session = guard_for(world, tmp_path)
    cleanup(session)
    report = guard.release(session, documents=["A.SLDPRT"], dry_run=True)
    assert report["closed"] == ["A.SLDPRT"]
    assert report["dry_run"]
    assert world.closed == []


def test_disabled_guard_does_nothing(tmp_path, cleanup):
    world = World(base_free=100, per_doc=0)
    world.add("A.SLDPRT", "C:/w/A.SLDPRT")
    guard, session = guard_for(world, tmp_path, memory_guard=False)
    cleanup(session)
    assert not guard.needs_attention()
    assert guard.check(session, "execute_cad_plan") is None
