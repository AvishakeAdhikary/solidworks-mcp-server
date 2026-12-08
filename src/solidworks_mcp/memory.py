"""The memory guard: keep SolidWorks, the OS and other applications alive while
agents open, build and compare many documents.

SolidWorks keeps every open document (and every component an open assembly
loaded) in memory, and it crashes when the system runs out of **commit** --
long before physical RAM is the visible problem. Agents and sub-agents that
open one file per task never close anything. This module closes what is no
longer needed, in a way that never loses work and never pulls a document out
from under another agent.

How it works:

* **Probe** -- available physical memory *and* available commit, through
  ``GlobalMemoryStatusEx`` (``/proc/meminfo`` off Windows, for tests and offline
  use). Cheap enough to run before every connected tool call.
* **Ledger** -- this process's last-used time per document, updated from the
  ``doc_state`` snapshot every tool call already makes.
* **Leases** -- each server process mirrors its ledger (throttled) to
  ``<state>/leases/<pid>.json``. A document another *live* server process used
  within ``memory_lease_seconds`` is never closed: that is how agents in
  separate processes (or separate clients) share one SolidWorks safely.
* **Release** -- when free memory is below the threshold, close idle documents
  with no unsaved changes, least recently used first, until free memory is back
  above the target. The active document, pinned and leased documents, and
  documents an open assembly or drawing references (closing those frees
  nothing) are kept. Documents with unsaved changes follow
  ``memory_save_policy``: ``ask`` reports them for the user to confirm, ``auto``
  saves the ones that have a path and closes them, ``never`` only reports.
* **Refuse** -- below ``memory_critical_free_mb`` an operation that loads more
  data fails with ``MEMORY_LOW`` and a hint, instead of crashing SolidWorks.

Everything that touches COM runs on the STA thread (the caller marshals);
probing and the lease files do not touch COM.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .com import compat, enums
from .com.compat import pm
from .util.result import ToolError

logger = logging.getLogger(__name__)

#: Operations that load more data into SolidWorks: refused at critical memory.
HEAVY_OPERATIONS = frozenset(
    {
        "open_document",
        "new_document",
        "insert_component",
        "compare_documents",
        "execute_cad_plan",
        "create_drawing_view",
        "render",
    }
)
SAVE_POLICIES = ("ask", "auto", "never")
_LEASE_WRITE_INTERVAL = 5.0
_MB = 1024 * 1024


# ---------------------------------------------------------------------------
# probing
# ---------------------------------------------------------------------------


@dataclass
class Snapshot:
    total_mb: float
    available_mb: float
    commit_total_mb: float | None = None
    commit_available_mb: float | None = None
    solidworks_mb: float | None = None

    @property
    def available_percent(self) -> float:
        return 100.0 * self.available_mb / self.total_mb if self.total_mb else 100.0

    @property
    def free_mb(self) -> float:
        """The binding constraint: physical or commit, whichever is lower."""
        if self.commit_available_mb is None:
            return self.available_mb
        return min(self.available_mb, self.commit_available_mb)

    def describe(self) -> dict:
        out = {
            "free_mb": round(self.free_mb),
            "available_mb": round(self.available_mb),
            "total_mb": round(self.total_mb),
            "available_percent": round(self.available_percent, 1),
        }
        if self.commit_available_mb is not None:
            out["commit_available_mb"] = round(self.commit_available_mb)
        if self.solidworks_mb is not None:
            out["solidworks_mb"] = round(self.solidworks_mb)
        return out


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def probe_system() -> Snapshot:
    """Free and total physical memory and commit. Never raises."""
    try:
        if sys.platform == "win32":
            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return Snapshot(
                    total_mb=status.ullTotalPhys / _MB,
                    available_mb=status.ullAvailPhys / _MB,
                    commit_total_mb=status.ullTotalPageFile / _MB,
                    commit_available_mb=status.ullAvailPageFile / _MB,
                )
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            values = {}
            for line in meminfo.read_text().splitlines():
                key, _, rest = line.partition(":")
                parts = rest.split()
                if parts:
                    values[key] = int(parts[0]) / 1024
            return Snapshot(
                total_mb=values.get("MemTotal", 0.0),
                available_mb=values.get("MemAvailable", values.get("MemFree", 0.0)),
            )
        pages, page_size = os.sysconf("SC_PHYS_PAGES"), os.sysconf("SC_PAGE_SIZE")
        free = os.sysconf("SC_AVPHYS_PAGES") if "SC_AVPHYS_PAGES" in os.sysconf_names else pages
        return Snapshot(total_mb=pages * page_size / _MB, available_mb=free * page_size / _MB)
    except Exception as exc:  # noqa: BLE001 - an unknown platform must not break tools
        logger.debug("memory probe failed: %s", exc)
        return Snapshot(total_mb=0.0, available_mb=float("inf"))


def process_memory_mb(pid: int | None) -> float | None:
    """Working set of ``pid`` in MB (Windows), or ``None``."""
    if not pid or sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000 | 0x0010, False, int(pid))  # QUERY_LIMITED | VM_READ
        if not handle:
            return None
        try:
            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
            if kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return counters.WorkingSetSize / _MB
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return None
    return None


def pid_alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return False
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# ---------------------------------------------------------------------------
# ledger and leases
# ---------------------------------------------------------------------------


def doc_key(title: str | None, path: str | None) -> str:
    if path:
        return os.path.normcase(os.path.normpath(path))
    return f"title:{(title or '').lower()}"


@dataclass
class Ledger:
    """This process's view: when it last used each document, and what is pinned."""

    used: dict[str, float] = field(default_factory=dict)
    pinned: set[str] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def touch(self, title: str | None, path: str | None, when: float | None = None) -> None:
        if not title and not path:
            return
        with self.lock:
            self.used[doc_key(title, path)] = when if when is not None else time.time()

    def forget(self, key: str) -> None:
        with self.lock:
            self.used.pop(key, None)
            self.pinned.discard(key)


class Leases:
    """Per-process lease files, so separate server processes respect each other."""

    def __init__(self, directory: Path, clock=time.time):
        self.directory = directory
        self.clock = clock
        self._last_write = 0.0

    def write(self, ledger: Ledger, force: bool = False) -> None:
        now = self.clock()
        if not force and now - self._last_write < _LEASE_WRITE_INTERVAL:
            return
        self._last_write = now
        with ledger.lock:
            payload = {
                "pid": os.getpid(),
                "written": now,
                "used": dict(ledger.used),
                "pinned": sorted(ledger.pinned),
            }
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            target = self.directory / f"{os.getpid()}.json"
            temp = target.with_suffix(".tmp")
            temp.write_text(json.dumps(payload), encoding="utf-8")
            temp.replace(target)
        except OSError as exc:
            logger.debug("lease write failed: %s", exc)

    def held_by_others(self, window: float) -> dict[str, int]:
        """``{document key: pid}`` for documents another live process holds."""
        held: dict[str, int] = {}
        if not self.directory.is_dir():
            return held
        now = self.clock()
        for path in self.directory.glob("*.json"):
            try:
                pid = int(path.stem)
            except ValueError:
                continue
            if pid == os.getpid():
                continue
            if not pid_alive(pid):
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for key in payload.get("pinned") or ():
                held[key] = pid
            for key, used in (payload.get("used") or {}).items():
                if now - float(used) <= window:
                    held.setdefault(key, pid)
        return held


# ---------------------------------------------------------------------------
# the guard
# ---------------------------------------------------------------------------


@dataclass
class OpenDoc:
    doc: object
    title: str
    path: str | None
    type: str
    dirty: bool
    active: bool
    key: str
    last_used: float
    protected: str | None = None  # why it may not be closed

    def describe(self) -> dict:
        out = {"title": self.title, "path": self.path, "type": self.type, "dirty": self.dirty}
        if self.active:
            out["active"] = True
        if self.protected:
            out["kept"] = self.protected
        return out


class MemoryGuard:
    def __init__(self, config, *, state_root: Path | None = None, probe=probe_system, clock=time.time):
        self.config = config
        self.probe = probe
        self.clock = clock
        self.ledger = Ledger()
        root = state_root or _default_state_root(config)
        self.leases = Leases(root / "leases", clock=clock)

    # -- thresholds ------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.config, "memory_guard", True))

    def is_low(self, snap: Snapshot) -> bool:
        if not snap.total_mb:
            return False
        return snap.free_mb < self.config.memory_min_free_mb or (
            snap.available_percent < self.config.memory_min_free_percent
        )

    def is_critical(self, snap: Snapshot) -> bool:
        return bool(snap.total_mb) and snap.free_mb < self.config.memory_critical_free_mb

    def target_mb(self) -> float:
        """Hysteresis: release until comfortably above the threshold."""
        return self.config.memory_min_free_mb * 1.25

    def needs_attention(self) -> bool:
        """Cheap, COM-free test the server runs before every connected call."""
        if not self.enabled:
            return False
        if self.config.memory_max_open_documents > 0:
            return True
        return self.is_low(self.probe())

    def touch(self, title: str | None, path: str | None) -> None:
        self.ledger.touch(title, path, self.clock())
        self.leases.write(self.ledger)

    # -- documents (STA thread) ------------------------------------------------

    def open_documents(self, session) -> list[OpenDoc]:
        docs = compat.as_list(pm(session.app, "GetDocuments", default=None))
        active = pm(session.app, "ActiveDoc", default=None)
        active_title = pm(active, "GetTitle", default=None) if active is not None else None
        with self.ledger.lock:
            used = dict(self.ledger.used)
            pinned = set(self.ledger.pinned)
        held = self.leases.held_by_others(self.config.memory_lease_seconds)
        referenced = _referenced_paths(docs)

        out: list[OpenDoc] = []
        for doc in docs:
            title = pm(doc, "GetTitle", default=None) or ""
            path = pm(doc, "GetPathName", default="") or None
            key = doc_key(title, path)
            entry = OpenDoc(
                doc=doc,
                title=title,
                path=path,
                type=session.doc_type(doc),
                dirty=bool(pm(doc, "GetSaveFlag", default=False)),
                active=bool(active_title) and title == active_title,
                key=key,
                last_used=used.get(key, 0.0),
            )
            if entry.active:
                entry.protected = "active"
            elif key in pinned:
                entry.protected = "pinned"
            elif key in held:
                entry.protected = f"in use by another agent (pid {held[key]})"
            elif path and os.path.normcase(os.path.normpath(path)) in referenced:
                entry.protected = "referenced by an open assembly or drawing"
            out.append(entry)
        return out

    def status(self, session) -> dict:
        snap = self._snapshot(session)
        docs = self.open_documents(session)
        return {
            "memory": snap.describe(),
            "low": self.is_low(snap),
            "critical": self.is_critical(snap),
            "thresholds": {
                "min_free_mb": self.config.memory_min_free_mb,
                "min_free_percent": self.config.memory_min_free_percent,
                "critical_free_mb": self.config.memory_critical_free_mb,
                "save_policy": self.config.memory_save_policy,
                "max_open_documents": self.config.memory_max_open_documents,
            },
            "documents": [d.describe() for d in sorted(docs, key=lambda d: d.last_used)],
            "pinned": sorted(self.ledger.pinned),
        }

    def check(self, session, operation: str = "") -> dict | None:
        """Run before a tool call (STA thread). Returns a report when it acted."""
        if not self.enabled:
            return None
        snap = self._snapshot(session)
        low = self.is_low(snap)
        over = self._over_count(session)
        if not low and not over:
            return None

        report = self.release(session, auto=True, snapshot=snap)
        after = self._snapshot(session)
        report["memory"] = after.describe()
        if operation in HEAVY_OPERATIONS and self.is_critical(after):
            raise ToolError(
                "MEMORY_LOW",
                f"Only {round(after.free_mb)} MB of memory is free (critical: "
                f"{self.config.memory_critical_free_mb} MB); '{operation}' would load more data.",
                hint=_hint(report)
                or "Close other applications, or save and close documents with "
                "manage_memory(action='release', save=[...]) after asking the user.",
                details=report,
            )
        return report if (report.get("closed") or report.get("needs_confirmation") or low) else None

    def release(
        self,
        session,
        *,
        auto: bool = False,
        documents: list[str] | None = None,
        save: list[str] | None = None,
        target_free_mb: float | None = None,
        dry_run: bool = False,
        snapshot: Snapshot | None = None,
    ) -> dict:
        """Close documents (STA thread).

        ``auto`` is the guard's own pass: clean idle documents until the target is
        reached, then the save policy for dirty ones. Otherwise ``documents`` names
        what to close (titles or paths; all eligible ones when omitted) and ``save``
        names dirty documents the user agreed to save first.
        """
        docs = self.open_documents(session)
        wanted = {_norm(n) for n in documents} if documents else None
        to_save = {_norm(n) for n in save or ()}
        snap = snapshot or self._snapshot(session)

        closed: list[str] = []
        saved: list[str] = []
        kept: list[dict] = []
        confirm: list[dict] = []
        candidates = sorted(docs, key=lambda d: (d.last_used, d.type != "ASSEMBLY"))
        open_count = len(docs)

        for entry in candidates:
            if wanted is not None and not _named(entry, wanted):
                continue
            if entry.protected:
                if wanted is not None:
                    kept.append(entry.describe())
                continue
            if self._enough(snap, open_count, auto=auto, explicit=wanted is not None, target=target_free_mb):
                break
            if entry.dirty:
                verdict = self._dirty_verdict(entry, to_save, auto=auto, dry_run=dry_run)
                if verdict == "saved":
                    saved.append(entry.title)
                elif verdict == "confirm":
                    confirm.append({"title": entry.title, "path": entry.path})
                    continue
                elif verdict == "skip":
                    continue
                else:
                    kept.append({**entry.describe(), "kept": verdict})
                    continue
            if not dry_run:
                try:
                    session.app.CloseDoc(entry.title)
                except Exception as exc:  # noqa: BLE001 - reported, not fatal
                    kept.append({**entry.describe(), "kept": f"close failed: {exc}"})
                    continue
                self.ledger.forget(entry.key)
                snap = self._snapshot(session)
            closed.append(entry.title)
            open_count -= 1

        report = _release_report(closed, saved, confirm, kept, dry_run=dry_run)
        self.leases.write(self.ledger, force=True)
        return report

    def _enough(self, snap: Snapshot, open_count: int, *, auto: bool, explicit: bool, target) -> bool:
        """Whether a release pass can stop: memory is back above its target."""
        if auto:
            limit = self.config.memory_max_open_documents
            over = limit > 0 and open_count > limit
            return (
                not self.is_low(snap)
                and snap.free_mb >= (target if target is not None else self.target_mb())
                and not over
            )
        return not explicit and target is not None and snap.free_mb >= target

    def _dirty_verdict(self, entry: OpenDoc, to_save: set[str], *, auto: bool, dry_run: bool) -> str:
        """Decide a dirty document: 'saved', 'confirm', 'skip', or the reason it was kept."""
        policy = self.config.memory_save_policy
        if not (_named(entry, to_save) or (auto and policy == "auto" and entry.path)):
            return "skip" if (auto and policy == "never") else "confirm"
        if not entry.path:
            return "never saved: needs a file path"
        if not dry_run and not _save(entry.doc):
            return "save failed"
        return "saved"

    def pin(self, names: list[str], session=None, pinned: bool = True) -> list[str]:
        keys = []
        docs = self.open_documents(session) if session is not None else []
        for name in names:
            match = next((d for d in docs if _norm(name) in (_norm(d.title), _norm(d.path or ""))), None)
            key = (
                match.key if match else doc_key(name if "/" not in name and "\\" not in name else None, name)
            )
            with self.ledger.lock:
                (self.ledger.pinned.add if pinned else self.ledger.pinned.discard)(key)
            keys.append(match.title if match else name)
        self.leases.write(self.ledger, force=True)
        return keys

    # -- internals -------------------------------------------------------------

    def _snapshot(self, session) -> Snapshot:
        snap = self.probe()
        if snap.solidworks_mb is None and session is not None:
            pid = pm(getattr(session, "app", None), "GetProcessID", default=None)
            snap.solidworks_mb = process_memory_mb(pid if isinstance(pid, int) else None)
        return snap

    def _over_count(self, session) -> bool:
        limit = self.config.memory_max_open_documents
        if limit <= 0:
            return False
        return len(compat.as_list(pm(session.app, "GetDocuments", default=None))) > limit


def _norm(name: str) -> str:
    return os.path.normcase(os.path.normpath(name)) if ("/" in name or "\\" in name) else name.lower()


def _release_report(closed: list, saved: list, confirm: list, kept: list, *, dry_run: bool) -> dict:
    report: dict = {"closed": closed}
    if saved:
        report["saved"] = saved
    if confirm:
        report["needs_confirmation"] = confirm
        report["hint"] = (
            "Memory is low and these documents have unsaved changes. Ask the user, then call "
            "manage_memory(action='release', save=[titles they approved])."
        )
    if kept:
        report["kept"] = kept
    if dry_run:
        report["dry_run"] = True
    return report


def _named(entry: OpenDoc, names: set[str]) -> bool:
    """Whether a normalized name set mentions this document by title or path."""
    return _norm(entry.title) in names or bool(entry.path and _norm(entry.path) in names)


def _save(doc) -> bool:
    report = compat.invoke_bool(
        doc, [("Save3", (enums.SAVE_SILENT, compat.byref_int(), compat.byref_int())), ("Save2", (True,))]
    )
    return report.ok


def _referenced_paths(docs: list) -> set[str]:
    """Paths open assemblies and drawings depend on (closing those frees nothing)."""
    out: set[str] = set()
    for doc in docs:
        name = str(pm(doc, "GetPathName", default="") or pm(doc, "GetTitle", default="") or "").lower()
        is_container = pm(doc, "GetType", default=None) in (2, 3)  # swDocASSEMBLY, swDocDRAWING
        if not (is_container or name.endswith((".sldasm", ".slddrw"))):
            continue
        deps = compat.as_list(pm(doc, "GetDependencies2", True, True, False, default=None))
        # [name1, path1, name2, path2, ...]
        for item in deps[1::2]:
            if isinstance(item, str) and item:
                out.add(os.path.normcase(os.path.normpath(item)))
    return out


def _hint(report: dict) -> str:
    return report.get("hint", "")


def _default_state_root(config) -> Path:
    state_dir = getattr(config, "state_dir", "")
    if state_dir:
        return Path(state_dir).parent
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "solidworks-mcp"
    return Path.home() / ".solidworks-mcp"
