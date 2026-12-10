"""Run a compiled plan against SolidWorks, one STA call per step.

* Each step (all the ops calls one plan feature compiles to) is a single
  ``session.com.call``, so every step gets the configured call timeout and all
  COM work stays on the STA thread. The runner itself runs on the caller's
  thread and never touches COM directly.
* After a step, the created feature is renamed to its plan id (when
  ``execution.name_features`` is on). Sketches are renamed once they have been
  closed, because renaming goes through the feature tree.
* A failure stops the run (``stop_on_error``) and leaves completed features in
  place: there is no rollback. The record says exactly what exists.
* A timeout marks the step ``unknown``: SolidWorks may still finish it. Resuming
  inspects the model first (:mod:`.reconcile`).
* Steps already ``done`` in a resumed record are skipped, which is what makes a
  resume idempotent.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from ..com import compat, enums
from ..com.compat import byref_int, pm
from ..dsl import registry
from ..dsl.errors import DslError
from ..dsl.ir import PlanIR
from ..dsl.steps import CompiledStep, NodeName, OpCall, RefName, SelectorArg, StepResult
from ..ops import (
    addins,
    assemblies,
    curves,
    documents,
    drawings,
    exploded,
    features,
    holes,
    refgeom,
    rendering,
    scripting,
    sheetmetal,
    sheets,
    sketch3d,
    sketches,
    surfaces,
    tables,
    toolbox,
    weldments,
)
from ..util.result import ToolError
from . import reconcile, resolve, verifier
from .checkpoint import DONE, FAILED, PENDING, UNKNOWN, CheckpointStore, ExecutionRecord, NodeRecord

logger = logging.getLogger(__name__)

#: The fixed table compiled calls are looked up in. Must match dsl.steps.TARGETS.
TARGETS: dict[str, Callable[..., dict]] = {
    "sketches.create_sketch": sketches.create_sketch,
    "sketches.add_entities": sketches.add_entities,
    "sketches.edit_sketch": sketches.edit_sketch,
    "sketches.exit_sketch": sketches.exit_sketch,
    "features.extrude_feature": features.extrude_feature,
    "features.add_edge_feature": features.add_edge_feature,
    "features.create_shell": features.create_shell,
    "features.set_material": features.set_material,
    "documents.save_document": documents.save_document,
    "rendering.appearance": rendering.appearance,
    "sheetmetal.sheet_metal_feature": sheetmetal.sheet_metal_feature,
    "assemblies.insert_component": assemblies.insert_component,
    "assemblies.add_mate": assemblies.add_mate,
    # The full-coverage op set (dsl/ops_extra.py); all existing ops functions.
    "sketches.add_constraint": sketches.add_constraint,
    "sketches.add_dimension": sketches.add_dimension,
    "features.create_rib": features.create_rib,
    "features.create_hole": features.create_hole,
    "features.add_reference_geometry": features.add_reference_geometry,
    "features.create_pattern": features.create_pattern,
    "features.modify_dimension": features.modify_dimension,
    "features.edit_feature": features.edit_feature,
    "documents.set_configuration": documents.set_configuration,
    "documents.export_document": documents.export_document,
    "documents.set_custom_properties": documents.set_custom_properties,
    "drawings.add_view": drawings.add_view,
    "drawings.annotate": drawings.annotate,
    "exploded.exploded_view": exploded.exploded_view,
    "assemblies.save_body_as_part": assemblies.save_body_as_part,
    "rendering.scene": rendering.scene,
    "rendering.decal": rendering.decal,
    "rendering.render": rendering.render,
    "scripting.run_macro": scripting.run_macro,
    # The arsenal extension.
    "refgeom.create": refgeom.create,
    "sketch3d.create_sketch3d": sketch3d.create_sketch3d,
    "holes.create_hole_wizard": holes.create_hole_wizard,
    "holes.create_advanced_hole": holes.create_advanced_hole,
    "sheets.setup_sheet": sheets.setup_sheet,
    "tables.insert_table": tables.insert_table,
    "weldments.create_structural_member": weldments.create_structural_member,
    "weldments.trim_extend": weldments.trim_extend,
    "weldments.end_cap": weldments.end_cap,
    "weldments.gusset": weldments.gusset,
    "weldments.weld_bead": weldments.weld_bead,
    # Toolbox fasteners and add-ins.
    "toolbox.prepare_fastener": toolbox.prepare_fastener,
    "addins.add_addin": addins.add_addin,
    # Curves.
    "curves.create_curve": curves.create_curve,
    # Surfaces.
    "surfaces.create_surface": surfaces.create_surface,
    "surfaces.edit_surface": surfaces.edit_surface,
    "surfaces.thicken": surfaces.thicken,
}


def _adopt_edited_plan(record: ExecutionRecord, ir: PlanIR) -> None:
    """Resume with a plan whose unfinished steps were edited: the usual fix.

    Verified on 2023: the example sheet-metal plan stopped on an ambiguous edge
    selector, and resuming with the selector fixed was refused because the
    plan_id (a hash of every node) changed. docs/dsl.md promises a refusal only
    when a completed step changed. Here, completed and timed-out steps must be
    unchanged, and no edited or new step may come before a completed one,
    because it would run after features that follow it in the plan.
    """
    wanted = {n.id: n.node_hash for n in ir.ordered_nodes()}
    kept = [i for i in record.order if record.nodes[i].status in (DONE, UNKNOWN)]
    changed = [i for i in kept if wanted.get(i) != record.nodes[i].node_hash]
    if changed:
        raise ToolError(
            "RESUME_MISMATCH",
            f"Completed steps changed or were removed: {', '.join(changed)}.",
            hint="Only steps that have not completed can be edited before resuming. "
            "Run the new plan without resume_from instead.",
            details={"recorded": record.plan_id, "given": ir.plan_id},
        )
    order = list(wanted)
    last_kept = max((order.index(i) for i in kept), default=-1)
    edited = [
        i
        for i in order[: last_kept + 1]
        if i not in kept and (i not in record.nodes or record.nodes[i].node_hash != wanted[i])
    ]
    if edited:
        raise ToolError(
            "RESUME_MISMATCH",
            f"Edited or new steps come before completed ones: {', '.join(edited)}.",
            hint="They would run after features that follow them in the plan. Run the new "
            "plan without resume_from instead.",
        )
    record.nodes = {
        i: record.nodes[i]
        if i in record.nodes and record.nodes[i].node_hash == node_hash
        else NodeRecord(i, node_hash)
        for i, node_hash in wanted.items()
    }
    record.order = order
    record.plan_id = ir.plan_id


def _error_dict(exc: BaseException) -> dict:
    code = getattr(exc, "code", None) or ("TIMEOUT" if isinstance(exc, TimeoutError) else "STEP_FAILED")
    error = {"code": str(code), "message": getattr(exc, "message", None) or str(exc)}
    hint = getattr(exc, "hint", "")
    if hint:
        error["hint"] = hint
    details = getattr(exc, "details", None)
    if details:
        error["details"] = details
    return error


class Runner:
    def __init__(self, session, store: CheckpointStore):
        self.session = session
        self.store = store
        self._plan_doc = None

    # -- public ----------------------------------------------------------------

    def run(
        self,
        ir: PlanIR,
        steps: list[CompiledStep],
        *,
        verify: bool = True,
        resume_from: str | None = None,
        verbose: bool = False,
    ) -> dict:
        session = self.session
        nodes = {n.id: n for n in ir.nodes}
        record, reconciled = self._start(ir, resume_from)
        self._plan_doc = session.com.call(session.active_doc)

        timings: dict[str, float] = {}
        failure: dict | None = None
        failed_id: str | None = None
        for step in steps:
            node_record = record.nodes[step.node_id]
            if node_record.status == DONE:
                continue
            started = time.perf_counter()
            try:
                session.com.call(self._run_step, ir, record, nodes[step.node_id], step)
            except TimeoutError as exc:
                node_record.status = UNKNOWN
                failure = {
                    "code": "STEP_OUTCOME_UNKNOWN",
                    "message": f"'{step.node_id}' did not finish in time: {exc}",
                    "hint": f"Dismiss any SolidWorks dialog, then execute_cad_plan(plan, "
                    f"resume_from='{record.execution_id}'). The model is inspected before "
                    "anything runs again.",
                }
            except BaseException as exc:  # noqa: BLE001 - recorded and reported
                node_record.status = FAILED
                node_record.error = failure = _error_dict(exc)
            finally:
                node_record.seconds = round(time.perf_counter() - started, 3)
                timings[step.node_id] = node_record.seconds
                self.store.save(record)
            if node_record.status != DONE:
                failed_id = step.node_id
                if node_record.status == UNKNOWN or ir.execution.get("stop_on_error", True):
                    break

        if failed_id is None:
            session.com.call(self._finish_sketches, ir, record)

        verification = None
        if verify and failed_id is None:
            verification = session.com.call(verifier.verify, session, ir, record)

        return self._result(ir, record, failed_id, failure, verification, reconciled, timings, verbose)

    # -- start / resume --------------------------------------------------------

    def _start(self, ir: PlanIR, resume_from: str | None) -> tuple[ExecutionRecord, dict | None]:
        session = self.session
        if resume_from:
            record = self.store.load(resume_from)
            if record is None:
                raise ToolError(
                    "RESUME_MISMATCH",
                    f"No execution '{resume_from}' is known.",
                    hint="Use the execution_id a previous execute_cad_plan returned.",
                )
            if record.plan_id != ir.plan_id:
                _adopt_edited_plan(record, ir)
            reconciled = session.com.call(reconcile.reconcile, session, record)
            record.status = "running"
            self.store.save(record)
            return record, reconciled

        record = ExecutionRecord.new(ir.plan_id, [(n.id, n.node_hash) for n in ir.ordered_nodes()])
        record.document = session.com.call(self._open_document, ir)
        self.store.save(record)
        return record, None

    def _open_document(self, ir: PlanIR) -> dict:
        session = self.session
        spec = ir.document
        if spec["mode"] == "new":
            documents.new_document(session, spec["type"], template_path=spec.get("template"))
            doc = session.active_doc()
        else:
            doc = session.require_doc(spec["type"].upper())
        if ir.execution.get("name_features", True):
            taken = sorted(set(compat.feature_names(doc)) & {n.id for n in ir.nodes})
            if taken:
                raise ToolError(
                    "FEATURE_NAME_COLLISION",
                    f"The document already has features named {', '.join(taken)}.",
                    hint="Rename those plan ids, use document.mode: new, or set "
                    "execution.name_features: false.",
                )
        return {
            "title": pm(doc, "GetTitle", default=None),
            "path": pm(doc, "GetPathName", default="") or None,
        }

    # -- one step (STA thread) -------------------------------------------------

    def _run_step(self, ir: PlanIR, record: ExecutionRecord, node, step: CompiledStep) -> None:
        session = self.session
        node_record = record.nodes[step.node_id]
        self._restore_plan_document()
        doc = session.active_doc()
        node_record.before_last = compat.last_feature_name(doc)
        node_record.status = PENDING

        results = []
        for call in step.calls:
            kwargs = self._materialize(call, node, record, results)
            results.append(TARGETS[call.target](session, **kwargs))
        result = results[step.result_call] or {}
        node_record.api = result.get("api")
        if step.result_key is not None:
            sw_name = result.get(step.result_key)
            if not sw_name:
                raise ToolError("STEP_FAILED", f"'{step.node_id}' finished but reported no feature name.")
            node_record.sw_name = sw_name
            if ir.execution.get("name_features", True) and step.kind == "feature":
                node_record.sw_name = self._rename(doc, sw_name, step.node_id)
        if ir.execution.get("rebuild_each", False):
            rebuilt = documents.rebuild_document(session)
            if rebuilt.get("feature_errors"):
                raise ToolError(
                    "STEP_REBUILD_ERRORS",
                    f"The model has {rebuilt['feature_errors']} rebuild error(s) after '{step.node_id}'.",
                    hint="analyze_model(features) shows which feature is failing.",
                )
        node_record.status = DONE
        if ir.execution.get("name_features", True):
            self._rename_closed_sketches(ir, record, doc)

    def _restore_plan_document(self) -> None:
        """Bring the plan's document back to the front when a step left another one active.

        Verified on 2023: placing a drawing view of an assembly that is already open can
        leave the assembly active, and every later drawing step then fails.
        """
        app = getattr(self.session, "app", None)
        plan_doc = self._plan_doc
        title = pm(plan_doc, "GetTitle", default=None) if plan_doc is not None else None
        if app is None or not title:
            return
        active = pm(app, "ActiveDoc", default=None)
        if active is not None and pm(active, "GetTitle", default=None) == title:
            return
        errors = byref_int()
        pm(app, "ActivateDoc3", title, False, enums.ACTIVATE_DONT_REBUILD, errors, default=None)

    def _materialize(self, call: OpCall, node, record: ExecutionRecord, results: list | None = None) -> dict:
        return {key: self._value(value, node, record, results or []) for key, value in call.kwargs.items()}

    def _value(self, value, node, record: ExecutionRecord, results: list):
        """Replace every placeholder, including ones nested in lists and dicts.

        Nested selectors (structural-member groups, weld paths) and step results
        resolve exactly like top-level ones.
        """
        if isinstance(value, dict):
            return {k: self._value(v, node, record, results) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._value(v, node, record, results) for v in value]
        if isinstance(value, RefName):
            return self._ref_name(value, record)
        if isinstance(value, StepResult):
            earlier = results[value.call] if value.call < len(results) else None
            found = (earlier or {}).get(value.key)
            if found is None or found == "":
                raise ToolError("STEP_FAILED", f"'{node.id}': call {value.call} returned no '{value.key}'.")
            return found
        if isinstance(value, SelectorArg):
            return self._selector_value(value, node, record)
        if isinstance(value, NodeName):
            name = record.nodes[value.node_id].sw_name
            if not name:
                raise ToolError("STEP_FAILED", f"'{value.node_id}' has no tree name yet.")
            return name
        return value

    def _selector_value(self, value: SelectorArg, node, record: ExecutionRecord):
        label = f"{node.id}.{value.name}"
        selector = node.selectors[value.name]
        indices = resolve.resolve(self.session, selector, record.features(), label=label)
        if value.many:
            return indices
        if len(indices) == 1:
            return indices[0]
        raise DslError(
            selector.ambiguity_code,
            f"{label} needs exactly one {selector.noun} but matched {len(indices)}.",
            hint="Use count: one with near/type to narrow it, or index:.",
        )

    @staticmethod
    def _ref_name(value: RefName, record: ExecutionRecord) -> str:
        """A plan id resolves to its tree name; any other name passes through."""
        node_record = record.nodes.get(value.name)
        if node_record is not None and node_record.sw_name:
            return node_record.sw_name
        return value.name

    # -- naming (STA thread) ---------------------------------------------------

    @staticmethod
    def _rename(doc, current: str, wanted: str) -> str:
        if current == wanted:
            return current
        if compat.find_feature(doc, wanted) is not None:
            raise ToolError(
                "FEATURE_NAME_COLLISION",
                f"Cannot name the new feature '{wanted}': a feature with that name exists.",
                hint="Use a different plan id or set execution.name_features: false.",
            )
        feature = compat.find_feature(doc, current)
        if feature is None:
            return current
        try:
            feature.Name = wanted
        except Exception as exc:  # the feature exists; the rename is cosmetic
            logger.info("rename %s -> %s failed: %s", current, wanted, exc)
            return current
        return compat.feature_name(feature, default=current)

    def _rename_closed_sketches(self, ir: PlanIR, record: ExecutionRecord, doc) -> None:
        manager = pm(doc, "SketchManager", default=None)
        active = (
            compat.feature_name(pm(manager, "ActiveSketch", default=None), default=None) if manager else None
        )
        for node in ir.nodes:
            if registry.get(node.op).produces != "sketch":
                continue
            node_record = record.nodes[node.id]
            if node_record.status != DONE or node_record.sw_name in (None, node.id, active):
                continue
            try:
                node_record.sw_name = self._rename(doc, node_record.sw_name, node.id)
            except ToolError as exc:
                logger.info("sketch rename skipped: %s", exc.message)

    def _finish_sketches(self, ir: PlanIR, record: ExecutionRecord) -> None:
        """Close a sketch the plan left open, then apply pending sketch names."""
        doc = self.session.active_doc()
        manager = pm(doc, "SketchManager", default=None)
        # A drawing always reports its sheet's sketch as active (verified on 2023), and
        # exit_sketch is a part/assembly operation, so closing it failed every drawing
        # plan in a project with WRONG_DOCUMENT_TYPE. Plan sketches live in models only.
        is_model = self.session.doc_type(doc) in ("PART", "ASSEMBLY")
        if is_model and manager is not None and pm(manager, "ActiveSketch", default=None) is not None:
            sketches.exit_sketch(self.session)
        if ir.execution.get("name_features", True):
            self._rename_closed_sketches(ir, record, doc)

    # -- result ----------------------------------------------------------------

    def _result(self, ir, record, failed_id, failure, verification, reconciled, timings, verbose) -> dict:
        completed = record.ids_with(DONE)
        if failed_id is None:
            status = "done" if verification is None or verification["ok"] else "verify_failed"
        else:
            status = "partial" if completed else "failed"
        record.status = status
        self.store.save(record)

        result: dict = {
            "ok": status == "done",
            "status": status,
            "execution_id": record.execution_id,
            "plan_id": record.plan_id,
            "completed": completed,
        }
        if failed_id:
            result["failed"] = failed_id
            result["error"] = failure
            pending = [i for i in record.order if record.nodes[i].status == PENDING and i != failed_id]
            if pending:
                result["not_run"] = pending
            result["resume"] = f"execute_cad_plan(plan, resume_from='{record.execution_id}')"
        if verification is not None:
            result["verify"] = verification
            if not verification["ok"]:
                result["error"] = {
                    "code": "VERIFICATION_FAILED",
                    "message": "The plan ran, but the model failed verification.",
                    "hint": "See verify.failed; analyze_model(features) shows rebuild errors.",
                }
        result["features"] = record.features()
        if reconciled:
            result["reconciled"] = reconciled
        if self.store.persist_error:
            result["checkpoint_warning"] = f"checkpoint not written to disk: {self.store.persist_error}"
        if verbose:
            result["document"] = record.document
            result["steps"] = {
                i: {"status": n.status, "sw_name": n.sw_name, "api": n.api, "seconds": n.seconds}
                for i, n in record.nodes.items()
            }
            result["timings_s"] = timings
        return result
