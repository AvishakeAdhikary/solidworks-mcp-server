"""plan_id stability: hashes of existing ops and plans must never change.

Resume compares node hashes, so a plan written against an older release must keep
its ``plan_id`` when ops gain new optional fields. The fixture pins the hashes of
every op example that existed before the arsenal extension, the example plan files
and the skill plans. Regenerate it only when an op is *added* (new keys), never to
paper over a changed hash::

    uv run python tests/test_plan_id_golden.py --write

A project's ``project_id`` includes absolute output paths, so it differs between
checkouts and operating systems. Project plans are pinned by a fingerprint of the
same content with the project root replaced by a placeholder.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

from solidworks_mcp import dsl
from solidworks_mcp.dsl import project
from solidworks_mcp.dsl.describe import EXAMPLES
from solidworks_mcp.dsl.ir import _canonical, digest
from solidworks_mcp.dsl.registry import REGISTRY

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "golden_plan_ids.json"


def _doc_type(op: str) -> str:
    doc_types = REGISTRY[op].doc_types
    return "part" if "part" in doc_types else sorted(doc_types)[0]


def example_hash(op: str) -> str:
    head = f"version: 1\ndocument: {{type: {_doc_type(op)}, mode: active}}\nunits: mm\nfeatures:\n"
    ir = dsl.normalize(dsl.load_plan(head + "  - " + EXAMPLES[op] + "\n"))
    return ir.nodes[0].node_hash


def _portable(value, root: str):
    """``value`` with paths under ``root`` rewritten to ``<root>/...``."""
    if isinstance(value, dict):
        return {k: _portable(v, root) for k, v in value.items()}
    if isinstance(value, list):
        return [_portable(v, root) for v in value]
    if isinstance(value, str) and value.startswith(root):
        return "<root>" + value[len(root) :].replace("\\", "/")
    return value


def project_fingerprint(path: Path) -> str:
    raw, base_dir = project.load_source(str(path))
    pir = project.prepare_project(raw, base_dir)
    documents = [
        {
            "id": doc.id,
            "path": str(doc.path),
            "document": doc.ir.document,
            "units": doc.ir.units,
            "verification": doc.ir.verification,
            "nodes": [
                {"id": n.id, "op": n.op, "args": n.args, "selectors": n.selectors} for n in doc.ir.nodes
            ],
        }
        for doc in pir.documents
    ]
    return digest(_portable(_canonical(documents), str(pir.naming.root)))


def example_plan_id(path: Path) -> str:
    report = dsl.inspect(str(path))
    return project_fingerprint(path) if "project_id" in report else report["plan_id"]


def plan_ids() -> dict[str, str]:
    out = {}
    for path in sorted((ROOT / "examples" / "plans").glob("*.yaml")):
        out[f"examples/{path.name}"] = example_plan_id(path)
    for path in sorted((ROOT / "src" / "solidworks_mcp" / "skills").glob("*/*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        for index, block in enumerate(re.findall(r"```yaml\n(.*?)```", text, flags=re.DOTALL)):
            if block.startswith("version: 1") and "..." not in block and "plan_file" not in block:
                out[f"skills/{path.parent.name}/{index}"] = dsl.inspect(block).get("plan_id")
    return out


def snapshot() -> dict:
    return {"examples": {op: example_hash(op) for op in sorted(EXAMPLES)}, "plans": plan_ids()}


def test_existing_op_hashes_are_unchanged():
    pinned = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for op, expected in pinned["examples"].items():
        assert example_hash(op) == expected, f"node hash of the '{op}' example changed"


def test_example_and_skill_plan_ids_are_unchanged():
    pinned = json.loads(FIXTURE.read_text(encoding="utf-8"))["plans"]
    current = plan_ids()
    for key, expected in pinned.items():
        if key in current:  # a skill block may move; a changed id may not
            assert current[key] == expected, f"plan_id of {key} changed"


def test_project_fingerprint_does_not_depend_on_the_checkout_location(tmp_path):
    original = ROOT / "examples" / "plans" / "project_gearbox.yaml"
    moved = Path(shutil.copy(original, tmp_path))
    assert project_fingerprint(moved) == project_fingerprint(original)


if __name__ == "__main__":  # pragma: no cover - fixture maintenance
    if "--write" not in sys.argv:
        print(json.dumps(snapshot(), indent=2))
        raise SystemExit(0)
    existing = json.loads(FIXTURE.read_text(encoding="utf-8")) if FIXTURE.exists() else {}
    fresh = snapshot()
    # Only add keys: a changed hash for an existing key is a bug, not an update.
    for section in ("examples", "plans"):
        merged = dict(fresh[section])
        merged.update(existing.get(section, {}))
        fresh[section] = dict(sorted(merged.items()))
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(json.dumps(fresh, indent=2) + "\n", encoding="utf-8")
