"""Where project files go and what they are called.

Two rules, in this order:

1. **Adapt.** If the project's output directory already holds SolidWorks files,
   infer its convention -- the folder each document type lives in, the file
   name pattern (prefix, separator, number width, description) and the next
   free number -- and follow it.
2. **Otherwise use an industry-standard layout**::

       <output_dir>/<CODE>_<Name>/
         01_Parts/ 02_Assemblies/ 03_Drawings/ 04_Sheet_Metal/
         05_Exports/<FORMAT>/ 06_Renders/ 07_Plans/

   with file names ``<CODE>-<TYPE><NNNN>_<Description>`` (``GBX-P0001_Housing``).
   Type codes: P part, A assembly, SM sheet metal, W weldment, PB purchased.
   A drawing shares its model's number and name (the SolidWorks/PDM
   convention); the revision lives in a custom property and only export file
   names carry ``_Rev<X>``.

Filesystem reads only (never writes), no COM: the plan tools can report the
resolved layout before anything is built.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .errors import DslError

NATIVE = {".sldprt": "part", ".sldasm": "assembly", ".slddrw": "drawing"}
EXTENSIONS = {"part": ".SLDPRT", "assembly": ".SLDASM", "drawing": ".SLDDRW"}
TYPE_CODES = {"part": "P", "assembly": "A", "sheet_metal": "SM", "weldment": "W", "purchased": "PB"}
STANDARD_FOLDERS = {
    "part": "01_Parts",
    "assembly": "02_Assemblies",
    "drawing": "03_Drawings",
    "sheet_metal": "04_Sheet_Metal",
    "weldment": "01_Parts",
    "purchased": "01_Parts",
    "export": "05_Exports",
    "render": "06_Renders",
    "plan": "07_Plans",
}
EXPORT_EXTENSIONS = {
    "STEP": ".STEP",
    "IGES": ".IGS",
    "STL": ".STL",
    "PARASOLID": ".X_T",
    "3MF": ".3MF",
    "OBJ": ".OBJ",
    "PDF": ".PDF",
    "DWG": ".DWG",
    "DXF": ".DXF",
    "EDRW": ".EDRW",
    "JPG": ".JPG",
    "PNG": ".PNG",
}
DEFAULT_TEMPLATE = "{code}-{type}{seq}_{name}"
_GENERIC_ID = re.compile(r"^(?:[a-z]{1,2}\d*|feat(?:ure)?\d*|sketch\d+|step\d+|tmp\d*)$", re.IGNORECASE)
_NUMBERED = re.compile(
    r"^(?P<prefix>[A-Za-z][A-Za-z0-9]*)(?P<sep>[-_.])(?P<code>[A-Za-z]{0,3})(?P<num>\d{2,})"
    r"(?:(?P<sep2>[-_ ])(?P<desc>.+))?$"
)
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
#: Windows MAX_PATH less headroom for temp files SolidWorks writes beside a file.
MAX_PATH = 240
_SCAN_LIMIT = 5000


def is_generic_id(feature_id: str) -> bool:
    """``s1``, ``f2``, ``sketch3``: valid, but meaningless in a feature tree."""
    return bool(_GENERIC_ID.match(feature_id))


def title_case(text: str) -> str:
    """``"gear housing"`` / ``"gearHousing"`` / ``"gear-housing"`` -> ``Gear_Housing``."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(text))
    words = [w for w in re.split(r"[^A-Za-z0-9]+", spaced) if w]
    return "_".join(w if w.isupper() and len(w) > 1 else w[:1].upper() + w[1:] for w in words) or "Untitled"


def project_code(name: str | None) -> str:
    letters = re.sub(r"[^A-Za-z0-9]", "", name or "").upper()
    return (letters[:3] or "PRJ").ljust(3, "X")


def safe_component(text: str) -> str:
    return _INVALID_CHARS.sub("_", str(text)).strip(" .") or "Untitled"


# ---------------------------------------------------------------------------
# detection
# ---------------------------------------------------------------------------


@dataclass
class Detected:
    """The convention found in an existing directory tree."""

    folders: dict[str, str] = field(default_factory=dict)
    template: str | None = None
    prefix: str | None = None
    width: int = 4
    codes: dict[str, str] = field(default_factory=dict)
    next_seq: int = 1
    #: Next free number per type code (P, A, ...) when names carry one.
    next_by_code: dict[str, int] = field(default_factory=dict)
    files: int = 0

    def describe(self) -> dict:
        out: dict = {"files": self.files, "folders": dict(self.folders), "next_seq": self.next_seq}
        if self.template:
            out["template"] = self.template
        if self.codes:
            out["type_codes"] = dict(self.codes)
        return out


def detect(root: Path, max_depth: int = 4) -> Detected | None:
    """Infer the layout and naming convention under ``root``; ``None`` if it has no CAD files."""
    if not root.is_dir():
        return None
    by_type: dict[str, list[Path]] = {}
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        if depth >= max_depth:
            dirnames[:] = []
        dirnames[:] = [d for d in dirnames if not d.startswith((".", "~"))]
        for name in filenames:
            if name.startswith("~$"):
                continue  # SolidWorks lock files
            kind = NATIVE.get(Path(name).suffix.lower())
            if kind:
                by_type.setdefault(kind, []).append(Path(dirpath) / name)
            scanned += 1
        if scanned > _SCAN_LIMIT:
            break
    if not by_type:
        return None

    found = Detected(files=sum(len(v) for v in by_type.values()))
    for kind, paths in by_type.items():
        folder = Counter(str(p.parent.relative_to(root)) for p in paths).most_common(1)[0][0]
        found.folders[kind] = "" if folder == "." else folder

    matches = [(kind, _NUMBERED.match(p.stem)) for kind, paths in by_type.items() for p in paths]
    numbered = [(kind, m) for kind, m in matches if m]
    if numbered and len(numbered) * 2 >= len(matches):
        prefix = Counter(m["prefix"] for _, m in numbered).most_common(1)[0][0]
        sep = Counter(m["sep"] for _, m in numbered).most_common(1)[0][0]
        width = Counter(len(m["num"]) for _, m in numbered).most_common(1)[0][0]
        descs = [m["sep2"] for _, m in numbered if m["desc"]]
        sep2 = Counter(descs).most_common(1)[0][0] if descs else None
        for kind, m in numbered:
            if m["code"] and kind != "drawing":
                found.codes.setdefault(kind, m["code"])
        uses_codes = any(m["code"] for _, m in numbered)
        found.prefix, found.width = prefix, width
        found.template = (
            "{code}" + sep + ("{type}" if uses_codes else "") + "{seq}" + (f"{sep2}{{name}}" if sep2 else "")
        )
        found.next_seq = max(int(m["num"]) for _, m in numbered if m["prefix"] == prefix) + 1
        for _, m in numbered:
            if m["prefix"] == prefix and m["code"]:
                code = m["code"]
                found.next_by_code[code] = max(found.next_by_code.get(code, 1), int(m["num"]) + 1)
    return found


# ---------------------------------------------------------------------------
# resolution
# ---------------------------------------------------------------------------


@dataclass
class Naming:
    """The resolved convention for one project."""

    root: Path
    code: str
    source: str  # "detected" | "standard" | "flat" | "custom"
    template: str
    width: int
    folders: dict[str, str]
    codes: dict[str, str]
    revision: str
    next_seq: int
    detected: Detected | None = None
    _used: set[tuple[str, int]] = field(default_factory=set)
    _next: dict[str, int] = field(default_factory=dict)

    def describe(self) -> dict:
        out = {
            "source": self.source,
            "root": str(self.root),
            "template": self.template,
            "code": self.code,
            "revision": self.revision,
            "folders": {
                k: v for k, v in self.folders.items() if k in ("part", "assembly", "drawing", "export")
            },
        }
        if self.detected is not None:
            out["detected"] = self.detected.describe()
        return out

    def series(self, doc_type: str, kind: str | None) -> str:
        """Numbering series: one per type code when the name carries it (P0001, A0001)."""
        if "{type}" not in self.template:
            return ""
        return (
            self.codes.get(kind or doc_type)
            or self.codes.get(doc_type)
            or TYPE_CODES.get(kind or doc_type, "P")
        )

    def take_number(self, wanted: int | None = None, series: str = "") -> int:
        number = wanted if wanted is not None else self._next.get(series, self.next_seq)
        while (series, number) in self._used:
            number += 1
        self._used.add((series, number))
        self._next[series] = max(self._next.get(series, self.next_seq), number + 1)
        return number

    def stem(self, doc_type: str, kind: str | None, description: str, number: int) -> str:
        code_key = kind or doc_type
        type_code = self.codes.get(code_key) or self.codes.get(doc_type) or TYPE_CODES.get(code_key, "P")
        values = {
            "code": self.code,
            "project": self.code,
            "type": type_code,
            "seq": str(number).zfill(self.width),
            "name": title_case(description),
        }
        stem = self.template
        for key, value in values.items():
            stem = stem.replace("{" + key + "}", value)
        if "{" in stem or "}" in stem:
            raise DslError(
                "DSL_SCHEMA_INVALID",
                f"naming.template has an unknown token: {self.template!r}.",
                hint="Tokens: {code} {project} {type} {seq} {name}.",
                path="naming.template",
            )
        return safe_component(stem)

    def part_number(self, doc_type: str, kind: str | None, number: int) -> str | None:
        """The stem up to its description token (``GBX-P0001``), or None without one."""
        head = self.template.split("{name}", 1)[0]
        if head == self.template or not head.strip("-_ ."):
            return None
        saved, self.template = self.template, head
        try:
            return self.stem(doc_type, kind, "", number).rstrip("-_ .") or None
        finally:
            self.template = saved

    def path_for(self, doc_type: str, kind: str | None, stem: str) -> Path:
        folder_key = kind if kind in self.folders else doc_type
        folder = self.folders.get(folder_key, "")
        return self.root / folder / f"{stem}{EXTENSIONS[doc_type]}"

    def export_path(self, stem: str, fmt: str) -> Path:
        ext = EXPORT_EXTENSIONS.get(fmt.upper(), "." + fmt.lower())
        folder = self.folders.get("export", "")
        sub = fmt.upper() if self.source in ("standard", "custom") else ""
        rev = f"_Rev{self.revision}" if self.revision else ""
        return self.root / folder / sub / f"{stem}{rev}{ext}"


def resolve(spec: dict, base_dir: Path) -> Naming:
    """Resolve the project's naming/layout from its ``project``, ``output_dir``,
    ``layout`` and ``naming`` keys (already validated)."""
    project = spec.get("project") or {}
    name = project.get("name")
    code = project.get("code") or project_code(name)
    revision = str(project.get("revision", "A"))
    output_dir = Path(os.path.expandvars(os.path.expanduser(spec.get("output_dir") or str(base_dir))))
    if not output_dir.is_absolute():
        output_dir = (base_dir / output_dir).resolve()
    mode = spec.get("layout", "auto")
    naming = spec.get("naming") or {}

    detected = detect(output_dir) if mode == "auto" else None
    if detected is not None:
        folders = dict(detected.folders)
        folders.setdefault("export", folders.get("drawing", folders.get("part", "")))
        return Naming(
            root=output_dir,
            code=detected.prefix or code,
            source="detected",
            template=naming.get("template") or detected.template or "{name}",
            width=int(naming.get("width") or detected.width),
            folders=folders,
            codes={**TYPE_CODES, **detected.codes},
            revision=revision,
            next_seq=int(naming.get("start") or detected.next_seq),
            detected=detected,
            _next={} if naming.get("start") else dict(detected.next_by_code),
        )

    folder_name = safe_component(f"{code}_{title_case(name)}" if name else code)
    if mode == "flat":
        root, folders, source = output_dir, {}, "flat"
    else:
        root, folders = output_dir / folder_name, dict(STANDARD_FOLDERS)
        source = "custom" if naming.get("template") else "standard"
    return Naming(
        root=root,
        code=code,
        source=source,
        template=naming.get("template") or DEFAULT_TEMPLATE,
        width=int(naming.get("width") or 4),
        folders=folders,
        codes=dict(TYPE_CODES),
        revision=revision,
        next_seq=int(naming.get("start") or 1),
    )


def check_path(path: Path, where: str) -> None:
    if len(str(path)) > MAX_PATH:
        raise DslError(
            "DSL_SCHEMA_INVALID",
            f"The resolved path is {len(str(path))} characters, over the {MAX_PATH} Windows limit: {path}",
            hint="Shorten output_dir, the project name or the document names.",
            path=where,
        )
