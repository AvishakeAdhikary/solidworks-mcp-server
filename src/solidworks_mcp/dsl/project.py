"""Projects: several documents (parts, assemblies, drawings) in one plan.

A project is a plan whose top level has ``documents:``. Each document is an
ordinary single-document plan (inline ``plan:`` or ``plan_file:``), so every
op, selector, generator and verification rule works unchanged inside it::

    version: 1
    project: {name: Gearbox, code: GBX, revision: A}
    units: mm
    parameters: {wall: 4}                 # inherited by every document
    output_dir: C:/work                   # layout + naming: see layout.py
    documents:
      - id: housing
        name: Housing
        plan_file: housing.yaml           # relative to this file
        exports: [STEP]
      - id: pin
        name: "Pin {d}mm"
        for_each: {as: d, values: [8, 10]}    # a family: pin_8, pin_10
        plan: {features: [...uses $d...]}
      - id: gearbox
        name: Gearbox
        type: assembly
        plan: {features: [{id: Housing_1, op: component, file: "@housing"}, ...]}
      - id: gearbox_drawing
        type: drawing
        drawing_of: gearbox               # same number and name as its model
        sheet: {size: A3, scale: [1, 2]}  # optional: a sheet op before the plan's features
        plan: {features: [{id: Front_View, op: view, view: front}]}

``"@<document id>"`` anywhere in a document's plan is replaced by that
document's saved path and orders the documents. Each document is validated
with the ordinary plan pipeline **before anything runs**, and every problem in
every document is reported together.
"""

from __future__ import annotations

import copy
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr, ValidationError

from . import expand, layout
from .errors import DslError, join_path
from .ir import PlanIR, digest
from .normalizer import PlanInvalid, schema_problems
from .parser import load_plan
from .schema import Expr, Id, Model
from .steps import CompiledStep

MAX_DOCUMENTS = 100
_PLAN_SUFFIXES = (".yaml", ".yml", ".json")


class ProjectInfo(Model):
    name: StrictStr | None = None
    code: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]{0,11}$")] | None = None
    revision: StrictStr = "A"


class NamingSpec(Model):
    #: Tokens: {code} {project} {type} {seq} {name}.
    template: StrictStr | None = None
    width: Annotated[int, Field(ge=1, le=8)] | None = None
    start: Annotated[int, Field(ge=0)] | None = None


class ProjectExecution(Model):
    stop_on_error: StrictBool = True
    #: Close each saved document once later documents no longer need it open.
    close_when_done: StrictBool = True
    #: Write PartNo / Description / Revision custom properties automatically.
    properties: StrictBool = True


class ProjectSpec(Model):
    version: StrictInt
    project: ProjectInfo = ProjectInfo()
    units: StrictStr = "mm"
    parameters: dict[Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")], Expr] = {}
    output_dir: StrictStr | None = None
    layout: Literal["auto", "standard", "flat"] = "auto"
    naming: NamingSpec | None = None
    documents: Annotated[list[dict[str, Any]], Field(min_length=1, max_length=MAX_DOCUMENTS)]
    execution: ProjectExecution = ProjectExecution()


class DocumentEntry(Model):
    id: Id
    name: StrictStr | None = None
    type: Literal["part", "assembly", "drawing"] | None = None
    #: Refines the type code and folder: sheet_metal, weldment or purchased.
    kind: Literal["part", "sheet_metal", "weldment", "purchased"] | None = None
    plan: dict[str, Any] | None = None
    plan_file: StrictStr | None = None
    parameters: dict[Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")], Expr] = {}
    #: Explicit save path (relative to the project root); wins over naming.
    save: StrictStr | None = None
    #: Explicit sequence number for the file name.
    number: Annotated[int, Field(ge=0)] | None = None
    #: Drawings: the model document this drawing details.
    drawing_of: Id | None = None
    #: Drawings: the ``sheet`` op's fields (size, format, scale, projection, ...), run
    #: before the plan's own features. Not part of any plan; it only adds an op.
    sheet: dict[str, Any] | None = None
    properties: dict[StrictStr, StrictStr | StrictInt | float] = {}
    exports: list[StrictStr] = []
    keep_open: StrictBool = False
    after: list[Id] = []


@dataclass
class ProjectDocument:
    id: str
    type: str
    kind: str | None
    name: str
    path: Path | None
    part_no: str | None
    ir: PlanIR
    steps: list[CompiledStep]
    deps: tuple[str, ...]
    keep_open: bool
    position: int
    exports: list[str] = field(default_factory=list)

    def describe(self, verbose: bool = False) -> dict:
        out: dict = {
            "id": self.id,
            "type": self.type,
            "path": str(self.path) if self.path else None,
            "plan_id": self.ir.plan_id,
            "features": len(self.ir.nodes),
            "calls": sum(len(s.calls) for s in self.steps),
        }
        if self.part_no:
            out["part_no"] = self.part_no
        if self.deps:
            out["deps"] = list(self.deps)
        if self.keep_open:
            out["keep_open"] = True
        if verbose:
            out["order"] = list(self.ir.order)
        return out


@dataclass
class ProjectIR:
    documents: list[ProjectDocument]
    order: list[str]
    naming: layout.Naming
    execution: dict
    source: dict
    warnings: list[str] = field(default_factory=list)
    advice: list[str] = field(default_factory=list)

    @property
    def project_id(self) -> str:
        return digest([(d.id, d.ir.plan_id, str(d.path)) for d in self.documents])

    def document(self, doc_id: str) -> ProjectDocument:
        return next(d for d in self.documents if d.id == doc_id)

    def ordered(self) -> list[ProjectDocument]:
        return [self.document(i) for i in self.order]


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------


def looks_like_path(plan) -> bool:
    return (
        isinstance(plan, str)
        and "\n" not in plan
        and len(plan) < 1024
        and plan.strip().lower().endswith(_PLAN_SUFFIXES)
    )


def read_plan_file(
    path_text: str, base_dir: Path | None = None, where: str | None = None
) -> tuple[dict, Path]:
    path = Path(os.path.expandvars(os.path.expanduser(path_text.strip())))
    if not path.is_absolute():
        path = (base_dir or Path.cwd()) / path
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DslError(
            "DSL_YAML_INVALID",
            f"Cannot read plan file '{path}': {exc.strerror or exc}.",
            hint="Give an absolute path, or one relative to the project file.",
            path=where,
        ) from None
    return load_plan(text), path.parent


def load_source(plan) -> tuple[dict, Path]:
    """The parsed plan and the directory relative paths resolve against."""
    if looks_like_path(plan):
        return read_plan_file(plan)
    return load_plan(plan), Path.cwd()


def is_project(raw: dict) -> bool:
    return isinstance(raw, dict) and "documents" in raw


# ---------------------------------------------------------------------------
# preparation
# ---------------------------------------------------------------------------


def prepare_project(raw: dict, base_dir: Path) -> ProjectIR:
    """Validate, lay out, resolve and compile every document. Raises :class:`PlanInvalid`."""
    from . import prepare  # the single-plan pipeline

    try:
        spec = ProjectSpec.model_validate(raw)
    except ValidationError as exc:
        raise PlanInvalid(schema_problems(exc)) from None
    if spec.version != 1:
        raise DslError(
            "DSL_VERSION_UNSUPPORTED", f"Plan version {spec.version!r} is not supported.", path="version"
        )

    problems: list[DslError] = []
    entries = _expand_families(spec.documents, problems)
    naming = layout.resolve(raw, base_dir)

    # Pass 1: validate entries, load plans, assign names and paths.
    staged: list[dict] = []
    seen: dict[str, int] = {}
    for position, (where, row) in enumerate(entries):
        try:
            entry = DocumentEntry.model_validate(row)
        except ValidationError as exc:
            problems.extend(schema_problems(exc, where))
            continue
        if entry.id in seen:
            problems.append(
                DslError("DSL_DUPLICATE_ID", f"Document id '{entry.id}' is used twice.", path=where)
            )
            continue
        seen[entry.id] = position
        try:
            staged.append(_stage(entry, where, position, spec, base_dir))
        except PlanInvalid as exc:
            problems.extend(exc.problems)
        except DslError as exc:
            problems.append(exc if exc.path else DslError(exc.code, exc.message, hint=exc.hint, path=where))

    by_id = {s["entry"].id: s for s in staged}
    _assign_paths(staged, by_id, naming, problems)

    # Pass 2: resolve @refs, add generated ops, compile each document.
    documents: list[ProjectDocument] = []
    advice: list[str] = []
    for item in staged:
        entry, where = item["entry"], item["where"]
        try:
            plan, deps = _resolve_refs(item, by_id)
            _append_ops(item, plan, spec, naming)
            ir, steps = prepare(plan)
        except PlanInvalid as exc:
            problems.extend(_prefixed(p, f"{where}.plan") for p in exc.problems)
            continue
        except DslError as exc:
            problems.append(_prefixed(exc, f"{where}.plan"))
            continue
        generic = [n.id for n in ir.nodes if not n.id.startswith("_") and layout.is_generic_id(n.id)]
        if generic:
            advice.append(
                f"{entry.id}: feature ids {', '.join(generic[:6])} are generic; descriptive ids "
                "(Base_Extrude, Mounting_Holes) become readable feature-tree names."
            )
        documents.append(
            ProjectDocument(
                id=entry.id,
                type=item["type"],
                kind=entry.kind,
                name=item["name"],
                path=item["path"],
                part_no=item["part_no"],
                ir=ir,
                steps=steps,
                deps=tuple(dict.fromkeys([*deps, *entry.after])),
                keep_open=entry.keep_open,
                position=item["position"],
                exports=list(entry.exports),
            )
        )

    if problems:
        raise PlanInvalid(problems)
    order = _order(documents)
    return ProjectIR(
        documents=documents,
        order=order,
        naming=naming,
        execution=spec.execution.model_dump(),
        source=raw,
        advice=advice,
    )


def _prefixed(problem: DslError, prefix: str) -> DslError:
    path = f"{prefix}.{problem.path}" if problem.path else prefix
    return DslError(problem.code, problem.message, hint=problem.hint, path=path)


def _expand_families(documents: list[dict], problems: list) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    for index, row in enumerate(documents):
        where = join_path("documents", index)
        if not isinstance(row, dict) or "for_each" not in row:
            out.append((where, row))
            continue
        try:
            rows = expand._rows("for_each", row["for_each"], {}, f"{where}.for_each")
        except DslError as exc:
            problems.append(exc)
            continue
        body = {k: v for k, v in row.items() if k != "for_each"}
        for binding in rows:
            member = expand.substitute(copy.deepcopy(body), binding)
            if member.get("id") == body.get("id") and isinstance(body.get("id"), str):
                # No {var} in the id: suffix the row's values (pin -> pin_8, pin_10).
                member["id"] = "_".join([body["id"], *(_id_part(v) for v in binding.values())])
            numeric = {k: v for k, v in binding.items() if isinstance(v, (int, float, str))}
            member["parameters"] = {**numeric, **(member.get("parameters") or {})}
            out.append((where, member))
    return out


def _id_part(value) -> str:
    text = format(value, "g") if isinstance(value, float) else str(value)
    return re.sub(r"[^A-Za-z0-9_]+", "_", text).strip("_") or "x"


def _stage(entry: DocumentEntry, where: str, position: int, spec: ProjectSpec, base_dir: Path) -> dict:
    if (entry.plan is None) == (entry.plan_file is None):
        raise DslError("DSL_SCHEMA_INVALID", "Give exactly one of plan or plan_file.", path=where)
    if entry.plan is not None:
        plan = copy.deepcopy(entry.plan)
    else:
        plan, _ = read_plan_file(entry.plan_file, base_dir, f"{where}.plan_file")
    if "documents" in plan:
        raise DslError("DSL_SCHEMA_INVALID", "A document's plan cannot itself be a project.", path=where)

    plan.setdefault("version", 1)
    plan.setdefault("units", spec.units)
    document = dict(plan.get("document") or {})
    doc_type = entry.type or document.get("type") or ("drawing" if entry.drawing_of else "part")
    if entry.type and document.get("type") and document["type"] != entry.type:
        raise DslError(
            "DSL_SCHEMA_INVALID",
            f"type '{entry.type}' conflicts with the plan's document.type '{document['type']}'.",
            path=where,
        )
    document["type"] = doc_type
    document.setdefault("mode", "new")
    plan["document"] = document
    plan["parameters"] = {**spec.parameters, **(plan.get("parameters") or {}), **entry.parameters}
    if entry.drawing_of and doc_type != "drawing":
        raise DslError("DSL_SCHEMA_INVALID", "drawing_of applies to drawing documents.", path=where)
    if entry.sheet is not None and doc_type != "drawing":
        raise DslError("DSL_SCHEMA_INVALID", "sheet applies to drawing documents.", path=f"{where}.sheet")
    return {
        "entry": entry,
        "where": where,
        "position": position,
        "plan": plan,
        "type": doc_type,
        "name": entry.name or entry.id,
        "path": None,
        "part_no": None,
        "stem": None,
    }


def _explicit_save(item: dict) -> str | None:
    if item["entry"].save:
        return item["entry"].save
    for feature in item["plan"].get("features") or ():
        if isinstance(feature, dict) and feature.get("op") == "save" and feature.get("path"):
            return str(feature["path"])
    return None


def _assign_paths(staged: list[dict], by_id: dict, naming: layout.Naming, problems: list) -> None:
    # Models first (declaration order), then drawings, which may borrow a model's name.
    for item in sorted(staged, key=lambda s: (s["type"] == "drawing", s["position"])):
        entry = item["entry"]
        explicit = _explicit_save(item)
        if explicit:
            path = Path(os.path.expandvars(os.path.expanduser(explicit)))
            if not path.is_absolute():
                path = naming.root / path
            if not path.suffix:
                path = path.with_suffix(layout.EXTENSIONS[item["type"]])
            item["path"], item["stem"] = path, path.stem
        elif entry.drawing_of:
            model = by_id.get(entry.drawing_of)
            if model is None:
                problems.append(
                    DslError(
                        "DSL_UNDEFINED_REFERENCE",
                        f"drawing_of '{entry.drawing_of}' is not a document in this project.",
                        path=f"{item['where']}.drawing_of",
                    )
                )
                continue
            if model["stem"] is None:
                continue
            item["stem"], item["part_no"] = model["stem"], model["part_no"]
            item["path"] = naming.path_for("drawing", None, model["stem"])
        else:
            kind = entry.kind if entry.kind not in (None, "part") else None
            number = naming.take_number(entry.number, naming.series(item["type"], kind))
            item["stem"] = naming.stem(item["type"], kind, item["name"], number)
            item["part_no"] = naming.part_number(item["type"], kind, number) or item["stem"]
            item["path"] = naming.path_for(item["type"], kind, item["stem"])
        try:
            layout.check_path(item["path"], item["where"])
        except DslError as exc:
            problems.append(exc)


def _resolve_refs(item: dict, by_id: dict) -> tuple[dict, list[str]]:
    deps: list[str] = []
    entry = item["entry"]

    def walk(value, path):
        if isinstance(value, str) and value.startswith("@") and len(value) > 1:
            target = by_id.get(value[1:])
            if target is None:
                raise DslError(
                    "DSL_UNDEFINED_REFERENCE",
                    f"'{value}' does not name a document in this project.",
                    hint=f"Documents: {', '.join('@' + k for k in by_id)}.",
                    path=path,
                )
            if target["entry"].id == entry.id:
                raise DslError("DSL_CIRCULAR_DEPENDENCY", f"'{value}' refers to its own document.", path=path)
            deps.append(target["entry"].id)
            return str(target["path"])
        if isinstance(value, list):
            return [walk(v, f"{path}[{i}]") for i, v in enumerate(value)]
        if isinstance(value, dict):
            return {k: walk(v, f"{path}.{k}" if path else k) for k, v in value.items()}
        return value

    plan = walk(copy.deepcopy(item["plan"]), "")
    if entry.drawing_of:
        target = by_id.get(entry.drawing_of)
        if target is not None and target["path"] is not None:
            deps.append(entry.drawing_of)
            for feature in plan.get("features") or ():
                if isinstance(feature, dict) and feature.get("op") == "view" and not feature.get("model"):
                    feature["model"] = str(target["path"])
    return plan, deps


def _fastener_dirs(features, folder: str) -> None:
    """Give every ``fastener`` without a ``target_dir`` the project's purchased-parts folder,
    so sized Toolbox copies live in the project, never in a temporary folder."""
    for feature in features or ():
        if not isinstance(feature, dict):
            continue
        if feature.get("op") == "fastener" and not feature.get("target_dir"):
            feature["target_dir"] = folder
        _fastener_dirs(feature.get("features"), folder)


def _append_ops(item: dict, plan: dict, spec: ProjectSpec, naming: layout.Naming) -> None:
    entry = item["entry"]
    features = list(plan.get("features") or [])
    if item["type"] == "assembly":
        purchased = naming.root / naming.folders.get("purchased", naming.folders.get("part", ""))
        _fastener_dirs(features, str(purchased / "Toolbox Parts"))
    if entry.sheet is not None:
        features.insert(0, {**entry.sheet, "id": "_sheet", "op": "sheet"})
    if spec.execution.properties and item["type"] != "drawing":
        properties = {"Description": layout.title_case(item["name"]).replace("_", " ")}
        if item["part_no"]:
            properties["PartNo"] = item["part_no"]
        if naming.revision:
            properties["Revision"] = naming.revision
        properties.update(entry.properties)
        features.append({"id": "_properties", "op": "properties", "properties": properties})
    elif entry.properties:
        features.append({"id": "_properties", "op": "properties", "properties": dict(entry.properties)})
    has_save = any(isinstance(f, dict) and f.get("op") == "save" for f in features)
    if item["path"] is not None and not has_save:
        features.append({"id": "_save", "op": "save", "path": str(item["path"])})
    elif has_save:
        # Normalise a relative save path in the plan to the resolved one.
        for feature in features:
            if isinstance(feature, dict) and feature.get("op") == "save" and feature.get("path"):
                feature["path"] = str(item["path"])
    for fmt in entry.exports:
        stem = item["stem"] or entry.id
        features.append(
            {
                "id": f"_export_{layout.safe_component(fmt).lower()}",
                "op": "export",
                "formats": [fmt.upper()],
                "path": str(naming.export_path(stem, fmt)),
            }
        )
    plan["features"] = features


def _order(documents: list[ProjectDocument]) -> list[str]:
    import heapq

    by_id = {d.id: d for d in documents}
    for doc in documents:
        for dep in doc.deps:
            if dep not in by_id:
                raise DslError(
                    "DSL_UNDEFINED_REFERENCE",
                    f"Document '{doc.id}' runs after '{dep}', which is not in this project.",
                    path=join_path("documents", doc.position, "after"),
                )
    indegree = {d.id: len(d.deps) for d in documents}
    dependents: dict[str, list[str]] = {d.id: [] for d in documents}
    for doc in documents:
        for dep in doc.deps:
            dependents[dep].append(doc.id)
    ready = [(d.position, d.id) for d in documents if indegree[d.id] == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        _, doc_id = heapq.heappop(ready)
        order.append(doc_id)
        for child in dependents[doc_id]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, (by_id[child].position, child))
    if len(order) != len(documents):
        stuck = sorted(i for i, n in indegree.items() if n > 0)
        raise DslError(
            "DSL_CIRCULAR_DEPENDENCY",
            f"Documents depend on each other in a loop: {', '.join(stuck)}.",
            hint="Remove an @reference, drawing_of or after entry from the loop.",
            path="documents",
        )
    return order


def inspect_project(raw: dict, base_dir: Path, verbose: bool = False) -> dict:
    """What ``inspect_cad_plan`` reports for a project. Never raises for plan problems."""
    try:
        pir = prepare_project(raw, base_dir)
    except DslError as exc:
        problems = exc.details.get("problems") or [exc.as_problem()]
        return {"valid": False, "kind": "project", "problems": problems}
    report: dict = {
        "valid": True,
        "kind": "project",
        "project_id": pir.project_id,
        "layout": pir.naming.describe(),
        "order": pir.order,
        "documents": [d.describe(verbose) for d in pir.ordered()],
        "calls": sum(sum(len(s.calls) for s in d.steps) for d in pir.documents),
    }
    warnings = [f"{d.id}: {w}" for d in pir.documents for w in d.ir.warnings]
    if warnings:
        report["warnings"] = warnings
    if pir.advice:
        report["advice"] = pir.advice
    return report
