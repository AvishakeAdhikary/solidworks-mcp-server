"""Before resuming: compare the execution record with the real model.

Runs on the STA thread. Because the STA thread is serial, this probe queues
behind any call that is still running from the interrupted execution, so it
sees the model *after* that call finished -- or times out itself, which means
SolidWorks is still busy and nothing should run yet.

Rules:

* ``done`` nodes must still exist by their recorded tree name; if any are gone
  the model changed since the run, and resuming would build on a different
  model, so the resume is refused (``RESUME_MISMATCH``).
* ``unknown`` nodes (their step timed out) are decided by the tree: if the last
  feature in the tree changed from what it was before the step started, the
  step completed and that feature is adopted; otherwise the node goes back to
  ``pending`` and runs again.
* ``failed`` nodes go back to ``pending`` (failures never roll back, and a
  failed step created nothing that is tracked).
"""

from __future__ import annotations

from ..com import compat
from ..util.result import ToolError
from .checkpoint import DONE, FAILED, PENDING, UNKNOWN, ExecutionRecord


def reconcile(session, record: ExecutionRecord) -> dict:
    doc = session.active_doc()
    title = compat.pm(doc, "GetTitle", default=None)
    expected_title = record.document.get("title")
    if expected_title and title != expected_title:
        raise ToolError(
            "RESUME_MISMATCH",
            f"The active document is '{title}', but this execution built '{expected_title}'.",
            hint=f"activate_document(title='{expected_title}') and resume again.",
        )

    names = compat.tree_names(doc)
    # Actions (sheet, material, save, ...) leave nothing named in the tree: nothing to find.
    named = [i for i in record.ids_with(DONE) if record.nodes[i].sw_name]
    missing = [i for i in named if record.nodes[i].sw_name not in names]
    if missing:
        raise ToolError(
            "RESUME_MISMATCH",
            f"Features completed earlier are no longer in the model: {', '.join(missing)}.",
            hint="The model changed since the run. Start a fresh execution instead of resuming.",
            details={"missing": missing},
        )

    report: dict = {}
    last = compat.last_feature_name(doc)
    for node_id in record.ids_with(UNKNOWN):
        node = record.nodes[node_id]
        if last and last != node.before_last and last not in record.features().values():
            node.status, node.sw_name, node.error = DONE, last, None
            report[node_id] = f"adopted '{last}' (the step completed after its timeout)"
        else:
            node.status, node.error = PENDING, None
            report[node_id] = "not found; will run again"
    for node_id in record.ids_with(FAILED):
        record.nodes[node_id].status = PENDING
        record.nodes[node_id].error = None
    return report
