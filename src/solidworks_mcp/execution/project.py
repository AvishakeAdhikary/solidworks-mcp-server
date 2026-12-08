"""Run a project: each document in dependency order, in one tool call.

Every document goes through the ordinary :class:`~.runner.Runner`, so it gets
the same per-step STA calls, timeouts, feature naming, checkpoints, resume and
verification as a single plan. On top of that this module:

* creates the folders the layout resolved, before the document is built;
* checks memory before each document (the guard may close idle documents, or
  refuse with ``MEMORY_LOW`` before SolidWorks runs out);
* closes each saved document once it is finished, unless it is the last one or
  marked ``keep_open`` -- later assemblies and drawings load it from disk, so
  holding it open only costs memory;
* records a project checkpoint, so ``resume_from=<project execution id>`` skips
  finished documents and resumes the partial one through its own execution id.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from ..com.compat import pm
from ..dsl.project import ProjectIR
from ..util.result import ToolError
from .checkpoint import CheckpointStore

logger = logging.getLogger(__name__)

_ID = re.compile(r"^prj-[a-f0-9]{12}$")


@dataclass
class ProjectRecord:
    execution_id: str
    project_id: str
    order: list[str]
    documents: dict[str, dict] = field(default_factory=dict)
    status: str = "running"
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)

    @classmethod
    def new(cls, pir: ProjectIR) -> ProjectRecord:
        return cls(
            execution_id="prj-" + uuid.uuid4().hex[:12],
            project_id=pir.project_id,
            order=list(pir.order),
            documents={
                d.id: {"status": "pending", "plan_id": d.ir.plan_id, "path": str(d.path) if d.path else None}
                for d in pir.documents
            },
        )


class ProjectStore:
    def __init__(self, executions: CheckpointStore):
        self.directory = Path(executions.directory).parent / "projects"
        self._memory: dict[str, ProjectRecord] = {}
        self._lock = threading.Lock()

    def save(self, record: ProjectRecord) -> None:
        record.updated = time.time()
        with self._lock:
            self._memory[record.execution_id] = record
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            target = self.directory / f"{record.execution_id}.json"
            temp = target.with_suffix(".tmp")
            temp.write_text(json.dumps(asdict(record), indent=1), encoding="utf-8")
            temp.replace(target)
        except OSError as exc:
            logger.info("project checkpoint not written: %s", exc)

    def load(self, execution_id: str) -> ProjectRecord | None:
        if not isinstance(execution_id, str) or not _ID.match(execution_id):
            return None
        with self._lock:
            if execution_id in self._memory:
                return self._memory[execution_id]
        try:
            raw = json.loads((self.directory / f"{execution_id}.json").read_text(encoding="utf-8"))
            record = ProjectRecord(**raw)
        except (OSError, ValueError, TypeError):
            return None
        with self._lock:
            self._memory[execution_id] = record
        return record


def is_project_execution(execution_id) -> bool:
    return isinstance(execution_id, str) and bool(_ID.match(execution_id))


class ProjectRunner:
    def __init__(self, session, runner, store: ProjectStore, guard=None):
        self.session = session
        self.runner = runner
        self.store = store
        self.guard = guard

    def _record_result(
        self, pir: ProjectIR, doc, state: dict, result: dict, last
    ) -> tuple[dict, dict | None]:
        """Fold one document's runner result into the checkpoint; return (entry, error or None)."""
        state["execution_id"] = result.get("execution_id")
        entry = {
            "status": result["status"],
            "path": state.get("path"),
            "execution_id": result.get("execution_id"),
        }
        if result.get("ok"):
            state["status"] = "done"
            state.pop("error", None)
            if self._should_close(pir, doc, last):
                entry["closed"] = self._close(doc)
            return entry, None
        state["status"] = "partial" if result.get("completed") else "failed"
        for key in ("failed", "error", "not_run", "verify"):
            if key in result:
                entry[key] = result[key]
        return entry, result.get("error") or {"code": "PLAN_FAILED", "message": "document did not complete"}

    def run(
        self, pir: ProjectIR, *, verify: bool = True, resume_from: str | None = None, verbose=False
    ) -> dict:
        record = self._start(pir, resume_from)
        self._write_source(pir)
        ordered = pir.ordered()
        last = ordered[-1].id if ordered else None
        results: dict[str, dict] = {}
        failed_id: str | None = None
        failure: dict | None = None
        memory_reports: list[dict] = []

        for doc in ordered:
            state = record.documents[doc.id]
            if state["status"] == "done" and (doc.path is None or doc.path.exists()):
                results[doc.id] = {"status": "done", "path": state.get("path"), "skipped": True}
                continue
            try:
                report = self._memory_check()
                if report:
                    memory_reports.append(report)
                self._make_folders(doc)
                resume = state.get("execution_id") if state["status"] in ("partial", "failed") else None
                result = self.runner.run(
                    doc.ir, doc.steps, verify=verify, resume_from=resume, verbose=verbose
                )
            except BaseException as exc:  # noqa: BLE001 - recorded and reported
                state["status"] = "failed"
                failure = _error(exc)
                state["error"] = failure
                failed_id = doc.id
                self.store.save(record)
                break

            entry, error = self._record_result(pir, doc, state, result, last)
            if error is not None:
                failure, failed_id = error, doc.id
            if verbose:
                entry["features"] = result.get("features")
            results[doc.id] = entry
            self.store.save(record)
            if failed_id and pir.execution.get("stop_on_error", True):
                break

        done = [d for d, s in record.documents.items() if s["status"] == "done"]
        if failed_id is None and len(done) == len(record.documents):
            record.status = "done"
        else:
            record.status = "partial" if done else "failed"
        self.store.save(record)

        out: dict = {
            "ok": record.status == "done",
            "status": record.status,
            "kind": "project",
            "execution_id": record.execution_id,
            "project_id": record.project_id,
            "root": str(pir.naming.root),
            "documents": results,
        }
        if failed_id:
            out["failed"] = failed_id
            if failure:
                out["error"] = failure
            not_run = [
                i for i in record.order if record.documents[i]["status"] == "pending" and i not in results
            ]
            if not_run:
                out["not_run"] = not_run
            out["resume"] = f"execute_cad_plan(plan, resume_from='{record.execution_id}')"
        if memory_reports:
            out["memory"] = memory_reports[-1]
        return out

    # -- internals -------------------------------------------------------------

    def _start(self, pir: ProjectIR, resume_from: str | None) -> ProjectRecord:
        if not resume_from:
            record = ProjectRecord.new(pir)
            self.store.save(record)
            return record
        record = self.store.load(resume_from)
        if record is None:
            raise ToolError(
                "RESUME_MISMATCH",
                f"No project execution '{resume_from}' is known.",
                hint="Use the execution_id a previous project run returned (it starts with 'prj-').",
            )
        changed = [
            d.id
            for d in pir.documents
            if d.id in record.documents
            and record.documents[d.id]["status"] == "done"
            and record.documents[d.id].get("plan_id") != d.ir.plan_id
        ]
        if changed:
            raise ToolError(
                "RESUME_MISMATCH",
                f"Finished documents changed: {', '.join(changed)}.",
                hint="Only unfinished documents can be edited before resuming. Run without resume_from.",
            )
        for d in pir.documents:
            state = record.documents.setdefault(d.id, {"status": "pending"})
            if state["status"] != "done":
                state["plan_id"] = d.ir.plan_id
            state["path"] = str(d.path) if d.path else None
        record.order = list(pir.order)
        record.project_id = pir.project_id
        record.status = "running"
        self.store.save(record)
        return record

    def _memory_check(self) -> dict | None:
        if self.guard is None or not self.guard.needs_attention():
            return None
        return self.session.com.call(self.guard.check, self.session, "execute_cad_plan", timeout=120.0)

    @staticmethod
    def _make_folders(doc) -> None:
        paths = [doc.path] if doc.path else []
        for node in doc.ir.nodes:
            if node.op == "export" and node.args.get("path"):
                paths.append(Path(node.args["path"]))
        for path in paths:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ToolError(
                    "PATH_NOT_WRITABLE",
                    f"Cannot create the folder '{path.parent}': {exc.strerror or exc}.",
                    hint="Choose an output_dir you can write to.",
                ) from None

    def _write_source(self, pir: ProjectIR) -> None:
        folder = pir.naming.folders.get("plan")
        if not folder:
            return
        target = pir.naming.root / folder / "project.yaml"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                yaml.safe_dump(pir.source, sort_keys=False, allow_unicode=True), encoding="utf-8"
            )
        except (OSError, yaml.YAMLError) as exc:
            logger.info("project source not copied: %s", exc)

    @staticmethod
    def _should_close(pir: ProjectIR, doc, last: str | None) -> bool:
        return (
            bool(pir.execution.get("close_when_done", True))
            and not doc.keep_open
            and doc.id != last
            and doc.path is not None
        )

    def _close(self, doc) -> bool:
        def close() -> bool:
            app = self.session.app
            target = pm(app, "GetOpenDocumentByName", str(doc.path), default=None)
            if target is None:
                target = pm(app, "ActiveDoc", default=None)
            if target is None or bool(pm(target, "GetSaveFlag", default=False)):
                return False  # never discard unsaved work
            title = pm(target, "GetTitle", default=None)
            if not title:
                return False
            app.CloseDoc(title)
            if self.guard is not None:
                from ..memory import doc_key

                self.guard.ledger.forget(doc_key(title, str(doc.path)))
            return True

        try:
            return bool(self.session.com.call(close, timeout=60.0))
        except Exception as exc:  # noqa: BLE001 - closing is an optimisation
            logger.info("could not close %s: %s", doc.id, exc)
            return False


def _error(exc: BaseException) -> dict:
    error = {
        "code": str(getattr(exc, "code", None) or "PROJECT_FAILED"),
        "message": getattr(exc, "message", None) or str(exc),
    }
    hint = getattr(exc, "hint", "")
    if hint:
        error["hint"] = hint
    return error
