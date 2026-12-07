"""Post-run verification against the live model (runs on the STA thread).

Checks, in order: optional rebuild, the rebuild error count
(``GetWhatsWrongCount``, which counts errors *and* warnings), that every
completed feature is still in the tree, and the plan's ``expect`` block (body
count, volume within a relative tolerance). Only failed checks are listed, to
keep the result small.
"""

from __future__ import annotations

from ..com import compat, selection
from ..dsl.ir import PlanIR
from .checkpoint import ExecutionRecord


def verify(session, ir: PlanIR, record: ExecutionRecord) -> dict:
    doc = session.active_doc()
    spec = ir.verification
    if spec.get("rebuild", True):
        compat.invoke_any(doc, [("EditRebuild3", ()), ("EditRebuild", ())])

    failed: list[dict] = []
    errors = compat.error_count(doc)
    if errors is not None and errors > spec.get("max_errors", 0):
        failed.append(
            {"check": "rebuild_errors", "expected": f"<= {spec.get('max_errors', 0)}", "actual": errors}
        )

    present = compat.tree_names(doc)
    missing = [node_id for node_id, name in record.features().items() if name not in present]
    if missing:
        failed.append({"check": "features_present", "missing": missing})

    is_part = session.doc_type(doc) == "PART"
    body = selection.body_summary(doc) if is_part else None
    if body is not None:
        if "bodies" in spec and body["bodies"] != spec["bodies"]:
            failed.append({"check": "bodies", "expected": spec["bodies"], "actual": body["bodies"]})
        if "volume_m3" in spec:
            expected, tolerance = spec["volume_m3"], spec["volume_tolerance"]
            actual = body["volume"]
            if expected == 0 or abs(actual - expected) / abs(expected) > tolerance:
                failed.append(
                    {
                        "check": "volume",
                        "expected_m3": expected,
                        "actual_m3": actual,
                        "tolerance": tolerance,
                    }
                )

    result: dict = {"ok": not failed, "errors": errors}
    if body is not None:
        result["body"] = body
    if failed:
        result["failed"] = failed
    return result
