<p align="center">
  <img src="docs/media/banner.svg" alt="SolidWorks MCP Server: parts, assemblies and drawings from any AI agent, in one call" width="100%">
</p>

# SolidWorks MCP Server

[![CI](https://github.com/AvishakeAdhikary/solidworks-mcp-server/actions/workflows/ci.yml/badge.svg)](https://github.com/AvishakeAdhikary/solidworks-mcp-server/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/github/license/AvishakeAdhikary/solidworks-mcp-server)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078D6)
![SolidWorks 2018-2027](https://img.shields.io/badge/SolidWorks-2018--2027-red)
[![MCP](https://img.shields.io/badge/MCP-server-6f42c1)](https://modelcontextprotocol.io)
[![Last commit](https://img.shields.io/github/last-commit/AvishakeAdhikary/solidworks-mcp-server)](https://github.com/AvishakeAdhikary/solidworks-mcp-server/commits/main)

Drive SolidWorks from an MCP client (Claude Code, Claude Desktop, any MCP host) through
its COM API. **Pure Python — no `SolidWorks.Interop.*` assemblies, no .NET service, no
generated type-library cache.** One install drives SolidWorks **2018 through 2027**.
The original tools are **directly verified, tool by tool, against a live SolidWorks 2023
install**. Every other supported year runs on the same code path and is checked
automatically at connect time (see [Version support](#version-support)).

58 tools covering parts, assemblies, drawings, sheet metal, analysis and export, plus:

* a validated YAML **CAD plan language** with 54 ops that builds a whole part, or a whole
  **project** of parts, assemblies and drawings, in **one call**. It has loops
  (`repeat`/`for_each`), `@doc` references, industry-standard file names and folders, and
  resume after a failure ([docs/dsl.md](docs/dsl.md));
* **`run_batch`**: any chain of tool calls in one round trip;
* a **memory guard** that closes idle, saved documents before SolidWorks or the OS runs
  out of RAM. It asks before touching unsaved work, and it is safe with several agents;
* **eight workflow skills**, delivered to every client: as Skills over MCP, as native
  skills for Claude Code and Codex, as `/mcp__solidworks__<skill>` slash commands, and
  through `get_skill` ([docs/agent-workflows.md](docs/agent-workflows.md));
* reference geometry of every type, 3D sketches, Hole Wizard holes, curves, surfaces,
  weldments, Toolbox fasteners, and drawing sheets and tables (BOM, hole, revision, cut list
  ...), each a plan op, with read-only catalogs (`browse_toolbox`, `browse_hole_wizard`,
  `browse_weldment_profiles`, `list_drawing_resources`) so names are looked up, not guessed
  ([docs/capability-matrix.md](docs/capability-matrix.md));
* mechanical mates, exploded views, appearances, scenes, decals, PhotoView 360 rendering and
  add-in loading.

**Install in one line** (details in [Install](#install)):

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/AvishakeAdhikary/solidworks-mcp-server/main/scripts/install.ps1 | iex"
```

```bash
# WSL, Linux, macOS (Linux/macOS: offline mode, for plan authoring and validation)
curl -LsSf https://raw.githubusercontent.com/AvishakeAdhikary/solidworks-mcp-server/main/scripts/install.sh | sh
```

The tools are **live-verified on SolidWorks 2023 SP5**. Where SolidWorks 2023 itself does not
do what the API documents (double hems, tab and slot, a hinge's angle limits) the tool reports
`UNSUPPORTED_CAPABILITY` instead of claiming success; PhotoView 360 rendering could not be run on
the test machine. Details in [docs/capability-matrix.md](docs/capability-matrix.md) and the
[live test report](docs/live-test-report.md).

## Demo

A separate Claude Code session builds a mounting bracket with this server, one tool call per
step (left), and the same build seen in SolidWorks (right): plate, centre hole, corner fillets,
a chamfer, steel and a colour.

<table>
  <tr>
    <td align="center">
      <img src="docs/media/claude-session.gif" alt="Claude Code calling the solidworks MCP tools to build a bracket" width="380">
    </td>
    <td align="center">
      <img src="docs/media/solidworks-build.gif" alt="SolidWorks 2023 building the bracket step by step" width="440">
    </td>
  </tr>
</table>

---

## Design

A pure-Python server can reach the full SolidWorks API, sheet metal, drawings and
assemblies included, on every release from 2018 to 2027. Two things usually stand in
the way:

* compiled interop assemblies pin one release;
* plain `win32com.Dispatch` runs on an MTA thread, where the advanced APIs *fail
  silently*.

Four mechanisms remove both.

### 1. Every COM call runs on one STA thread

SolidWorks is an apartment-threaded COM server. Called from an MTA thread, simple
property reads marshal fine — which is why a basic extrude-and-fillet server appears to
work. What does *not* survive marshalling is precisely the advanced surface:

- `IFeatureManager.CreateDefinition` / `CreateFeature` — sheet-metal base flange, shell
- `AccessSelections` / `ModifyDefinition` — edge-flange length, sketched-bend direction
- selection state that must persist across several calls

These return `null` with no error from an MTA caller, which reads as "the API is broken"
rather than "the apartment is wrong."

[`com/connection.py`](src/solidworks_mcp/com/connection.py) owns a single thread
initialised with `COINIT_APARTMENTTHREADED`, and every COM touch in the server is
marshalled onto it. COM objects never cross threads. That one decision is what lets a
pure-Python implementation reach the full API without a compiled interop service. It is also the natural place to enforce a call timeout, so a modal
SolidWorks dialog blocks one tool call instead of wedging the server.

### 2. Signature churn is absorbed at runtime, not at build time

SolidWorks revs feature APIs by suffixing a number (`FeatureExtrusion2` → `3`,
`FeatureCut3` → `4`, `AddMate3` → `5`) *and* by appending parameters to existing methods
between releases. A single hard-coded argument vector only works on the release it was
written against.

[`compat.invoke_first`](src/solidworks_mcp/com/compat.py) takes an ordered candidate
list and returns the first attempt that actually produces a result:

```python
report = compat.invoke_first(
    manager,
    [
        ("FeatureExtrusion3", args_23),  # SolidWorks 2014+
        ("FeatureExtrusion2", args_23),  # older, parameter added mid-generation
        ("FeatureExtrusion2", args_20),  # older still
    ],
)
```

Older releases do not expose the newer method and fall through; a mid-generation
parameter addition is covered by listing both vectors for the same name. Every result
reports which signature won (`"api": "FeatureExtrusion3/23"`), and a total failure
reports *every* signature tried and how each failed — so a failure on an unusual build
is debuggable rather than mysterious.

Success is tracked explicitly rather than inferred from the return value, because
void-returning APIs like `InsertRib` succeed *with* a `None` result while
`InsertAxis2` fails with a `False` one. Three predicates cover the cases:
`invoke_first` (null means failure), `invoke_bool` (false means failure), `invoke_any`
(void, caller verifies the effect).

### 3. Property-vs-method binding is resolved once, centrally

Under `win32com` dynamic dispatch, zero-argument accessors like `FirstFeature`,
`GetNextFeature`, `GetTypeName2` and `GetTitle` bind as *properties* on some SolidWorks
builds and *methods* on others. Instead of ad-hoc `try/except` pairs at every call
site, it is one helper:

```python
compat.pm(doc, "GetTitle")  # works either way
compat.pm(feature, "IsSuppressed", default=False)
```

### 4. Enum constants come from the installation, not from memory

`swconst.tlb` ships next to `SLDWORKS.exe` in every install, so it can be loaded **by
path** — no GUID, no registry walk, no code generation, no version pinning — and its
enumerations read directly. [`com/constants.py`](src/solidworks_mcp/com/constants.py)
does this once and caches the result, giving the value *this* SolidWorks actually uses.

Hand-maintained fallbacks live in [`com/enums.py`](src/solidworks_mcp/com/enums.py) for
when the type library cannot be read. Where a wrong constant would be *actively harmful*
rather than merely ineffective — the user-preference toggles, which mutate SolidWorks
settings — the operation is **skipped unless the value was verified**, because flipping
an unrelated preference is worse than not applying the optimisation.
`get_solidworks_info` reports which mode you are in.

---

## Version support

This server has been directly, tool-by-tool tested against a live **SolidWorks 2023**
install. It also runs on every year from **2018 to 2027** without code changes, because
the COM interfaces it calls have been stable across that whole range and — per the enum
mechanism above — every constant is re-read from *that install's own* `swconst.tlb` at
connect time rather than assumed from a build-time guess. A different version whose
numeric constants happen to differ from 2023's still gets its own correct values, not
this server's fallbacks.

`connect_solidworks` and `get_solidworks_info` both report `version_support`, one of:

| `level` | Meaning |
|---|---|
| `verified` | This exact year has been directly tested (currently: 2023 only). |
| `compatible` | An untested year, but its own type library confirmed every constant this server uses — expected to behave like a tested version. |
| `degraded` | A recognized year, but its type library could not be read — falling back to another version's hardcoded constants. Preference toggles and some feature calls may silently use the wrong value. |
| `unsupported` | The `RevisionNumber` did not map to any known marketing year at all — a release older or newer than this server has ever seen. It may still work if the underlying COM interfaces are unchanged, but nothing is checked. |

Only `verified` and `compatible` are silent; `degraded` and `unsupported` add a
`WARNING:` line to the tool's own message so it surfaces without a separate call. The
decision logic lives in [`enums.version_support`](src/solidworks_mcp/com/enums.py) and
is unit-tested directly (`TestVersionSupport` in `tests/test_offline.py`).

To mark a new year as directly tested, run the live suite against it
(`SOLIDWORKS_MCP_LIVE=1 uv run pytest -m live`), then add the year to
`enums.VERIFIED_VERSIONS`. The API changes reviewed across 2018–2027, and the fixes made for
them, are in [docs/version-compatibility.md](docs/version-compatibility.md).

---

## Selection: prefer indices over coordinates

This is the single most important thing to know when using the server.

`SelectByID2` with coordinates picks *the nearest* entity within a tolerance. That is
fine for a lone face on a cube and unusable for a concave inner corner, a small-radius
fillet edge, or a revolve end-cap where several faces meet near one point.

So the analysis tools hand out **stable indices**, and the feature tools consume them:

```
analyze_model(analysis_type="faces")   →  [{i: 0, planar: true, normal: [...], ...}, ...]
create_sketch(face_index=3)
extrude_feature(up_to_face_index=7)

analyze_model(analysis_type="edges")   →  [{i: 0, start: [...], mid: [...], ...}, ...]
add_edge_feature("fillet", 2, edge_indices=[3, 5])
```

The enumeration behind the reporting and the selection is *the same code*
([`com/selection.py`](src/solidworks_mcp/com/selection.py)), so an index always resolves
to the entity you meant. Coordinate picking remains available as a fallback.

`get_selection` closes the loop from the other direction: when the user clicks geometry
in the SolidWorks window while describing what they want, it maps their click back onto
those same indices.

On a large import, narrow the result instead of dumping thousands of entities:

```
analyze_model(analysis_type="faces", near=[0.05, 0, 0.02], limit=5)
analyze_model(analysis_type="edges", axis=[0, 0, 1])     # only edges along Z
```

---

## Install

### One line (recommended)

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/AvishakeAdhikary/solidworks-mcp-server/main/scripts/install.ps1 | iex"
```

```bash
# WSL, Linux, macOS
curl -LsSf https://raw.githubusercontent.com/AvishakeAdhikary/solidworks-mcp-server/main/scripts/install.sh | sh
```

The installer:

1. installs [uv](https://docs.astral.sh/uv/) if it is missing;
2. fetches the server into `%LOCALAPPDATA%\solidworks-mcp\server` (or
   `~/.local/share/solidworks-mcp/server`);
3. runs `uv sync`, which also provides Python;
4. asks for the **scope** and the **clients**:
   * global: every project;
   * project: shared files in a repository;
   * local: one project, just you;
   * clients: the ones it detects (Claude Code, Claude Desktop, Cursor, VS Code,
     Antigravity, Gemini CLI, Codex, Windsurf), all selected by default.

It registers the server with an absolute command path, installs the skills natively for
Claude Code and Codex, and tells you which clients to restart. Re-running it updates
everything in place. Edits you made to an installed skill are never overwritten.

* **WSL:** installs the Windows server on the host, then registers the clients inside WSL
  with the Windows executable.
* **Linux and macOS:** offline mode. Plan authoring, validation, dry runs and skills work;
  live CAD needs Windows.
* **Non-interactive:** set `SOLIDWORKS_MCP_SCOPE`, `SOLIDWORKS_MCP_CLIENTS` (a comma list,
  `all` or `detected`), `SOLIDWORKS_MCP_PROJECT_DIR` and `SOLIDWORKS_MCP_YES=1`.
  `SOLIDWORKS_MCP_REF` picks a branch or tag.

Afterwards, from the install directory:

```bash
uv run solidworks-mcp doctor        # OS, SolidWorks, pywin32, registered clients, memory
uv run solidworks-mcp install       # register more clients or another scope
uv run solidworks-mcp uninstall     # remove the entries and the installed skills
```

### Manual

Requires Windows, Python 3.10+, a local SolidWorks installation and
[uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/AvishakeAdhikary/solidworks-mcp-server.git C:/solidworks-mcp
cd C:/solidworks-mcp
uv sync
uv run solidworks-mcp install       # or register by hand:
claude mcp add solidworks -- uv run --directory C:/solidworks-mcp solidworks-mcp
```

Or with any MCP client:

```json
{
  "mcpServers": {
    "solidworks": {
      "command": "uv",
      "args": ["run", "--directory", "C:/solidworks-mcp", "solidworks-mcp"]
    }
  }
}
```

Verify (works without SolidWorks):

```bash
uv run python -c "import asyncio; from solidworks_mcp.server import mcp; print(len(asyncio.run(mcp.list_tools())), 'tools')"
```

### Skills in every client

The eight skills are organised the way a company divides the work, one skill per role, in
department folders under `src/solidworks_mcp/skills/`:

| Department | Skills |
|---|---|
| Foundation | `cad-plans`: the plan language every role uses |
| Engineering | `part-design`, `assembly-integration` (mate-first assembly), `weldment-frames` |
| Documentation | `drawing-release` |
| Manufacturing | `manufacturing-review` |
| Quality | `quality-validation` |
| Administration | `cad-administration` |

Skill names stay flat, and they reach the model however the client consumes them:

| Client | How the skills arrive |
|---|---|
| VS Code Copilot, fast-agent, MCP Inspector | Skills over MCP (`skills/list`, `skill://` resources) |
| Claude Code, Codex | Native skills installed by `solidworks-mcp install` (`solidworks-*`), triggered automatically |
| Claude Code | Slash commands `/mcp__solidworks__<skill>` (MCP prompts) |
| Everyone else | The skill catalog in the server instructions, and the `get_skill` tool |

See [docs/agent-workflows.md](docs/agent-workflows.md).
`pip install -e .` still works if you prefer it; `uv.lock` records resolved versions.

---

## Units

Lengths default to **millimetres**; every tool takes an optional `unit`
(`mm`, `cm`, `m`, `um`, `in`, `ft`, plus aliases like `inch`). Angles are **always in
degrees**, consistently; no tool takes radians.

Internally everything is SI, and analysis results report both:

```json
{ "meters": 0.025, "value": 25.0, "unit": "mm" }
```

`set_units("in")` changes the default for the session. An unrecognised unit is a hard
error, not a silent fallback to millimetres — a typo should not become wrong geometry.

---

## Tools

The full generated reference, with every parameter, type and default, is
[docs/tools.md](docs/tools.md). New tools and modes are marked *(live-verified on 2023)* or with what was not verified.

### Connection
| Tool | Purpose |
|---|---|
| `connect_solidworks` | Connect, launching SolidWorks if needed. Reports version and probed API capabilities. Optional — every tool connects automatically. |
| `get_solidworks_info` | Installations, version, capability probe, constant-verification status, effective config. |
| `set_units` | Default length unit for the session. |

### Documents
| Tool | Purpose |
|---|---|
| `new_document` | Blank part, assembly or drawing. Template auto-resolved. |
| `open_document` | Open native or foreign files. Three-stage import escalation for STEP/IGES/NX/CATIA/Creo. |
| `save_document` | Save, or Save As with directory creation. |
| `close_document` | Close one document, or all (including invisibly-loaded components). |
| `activate_document` | Switch to an open document by title. |
| `list_documents` | Open documents, active flag, unsaved-changes flag. |
| `rebuild_document` | Rebuild and report feature errors. |
| `export_document` | STEP, IGES, STL, Parasolid, 3MF, OBJ, PDF, DWG, DXF, JPG, PNG — one or many at once. |
| `set_configuration` | Activate a named configuration. |

### Sketching
| Tool | Purpose |
|---|---|
| `create_sketch` | New sketch on a plane or a model face (by index or coordinate). |
| `edit_sketch` | Reopen an existing sketch. |
| `exit_sketch` | Close the active sketch without consuming it. |
| `add_sketch_entities` | **Batch** — line, centerline, rectangle, center_rectangle, circle, arc, arc_center, ellipse, spline, polygon, slot, point, fillet, chamfer. Any record can be construction geometry. |
| `add_sketch_constraint` | horizontal, vertical, fix, coincident, parallel, perpendicular, tangent, equal, concentric, collinear, midpoint, symmetric. |
| `add_sketch_dimension` | Driving dimension on the nearest segment. Reports whether the sketch is now fully defined. |

### Features
| Tool | Purpose |
|---|---|
| `extrude_feature` | boss, cut, revolve, sweep, loft, thin. Blind / through-all / mid-plane / up-to-face. Auto-retries a failed cut in the opposite direction. |
| `add_edge_feature` | fillet, or chamfer (distance-angle, distance-distance, equal-distance). |
| `create_rib` | Rib from an open profile. Auto-retries the flipped material direction. |
| `create_shell` | Hollow to a uniform wall, optionally opening through faces. |
| `create_hole` | Round hole on a face in one call; stays a recognisable Hole feature for drawing callouts. |
| `add_reference_geometry` | Plane (signed offset), axis, point. |
| `create_pattern` | linear, circular, mirror. |
| `set_material` | Assign a library material. |
| `modify_dimension` | Drive a named dimension. Reads the effective value back and flags clamping. |
| `edit_feature` | suppress, unsuppress, delete, rename, rollback_to, rollback_end; *(live-verified on 2023)* `inspect` and `modify` of a feature's definition (sheet-metal features, mates). Finds mates inside the MateGroup. |

### Sheet metal
One tool, `sheet_metal_feature`, selected by `feature_type`:

| `feature_type` | Purpose |
|---|---|
| `base_flange` | Sheet-metal part from a closed sketch, with thickness, bend radius and K-factor. |
| `edge_flange` | Flange on an edge (by index): length, angle, bend position. |
| `edge_flange_sketch` / `edge_flange_finish` | Two-step custom-profile flange: generate the profile sketch, draw into it, finish. |
| `sketched_bend` | Bend along the line(s) in the active sketch, about a fixed face. |
| `flat_pattern` / `fold` | Unfold and re-fold all bends. |
| `hem` | *(live-verified on 2023)* open, closed, tear_drop, rolled; inside or outside. A `double` hem is not created by 2023 and returns `UNSUPPORTED_CAPABILITY`. |
| `miter_flange` | *(live-verified on 2023)* Flange from an open profile along `edge_indices`. |
| `swept_flange` | *(live-verified on 2023)* Profile swept along path edges (2021+). |
| `tab_and_slot` | Tabs on an edge, slots in a face (2019+). On 2023 the API does not accept the tab edge, so it returns `UNSUPPORTED_CAPABILITY`. |
| `forming_tool` | *(live-verified on 2023)* Place a forming tool (dimple, louver...) on a face. |
| `vent` | `UNSUPPORTED_CAPABILITY`: the API has no vent method. |

See [docs/sheet-metal.md](docs/sheet-metal.md).

### Drawings
| Tool | Purpose |
|---|---|
| `create_drawing_view` | Standard projections, `flat_pattern` (the correct way to detail sheet metal), and `section` views. |
| `annotate_drawing` | `model_dimensions` (robust — no coordinate picking), `center_marks`, `hole_callout`, `dimension`, `note`. |
| `analyze_drawing` | Views, dimensions, optionally projected 2D geometry. |

### Assemblies
| Tool | Purpose |
|---|---|
| `insert_component` | Insert with position or a full 13-number transform; explicit fixed state. |
| `add_mate` | Index-based mating. Returns both components' resulting transforms. *(live-verified on 2023)* gear, cam, slot, hinge, rack_pinion, screw, universal_joint, profile_center and linear_coupler through `CreateMateData`, with `entities` and `options`; rack and pinion, universal joint and linear coupler were driven and their motion measured. |
| `analyze_assembly` | components, components_flat, mates, faces, edges; *(live-verified on 2023)* `mate_diagnostics`. |
| `exploded_view` | *(live-verified on 2023)* create, list, inspect, add/modify/delete step, delete, show, collapse. |
| `save_body_as_part` | Extract one body of a multibody part — the missing half of flattened-assembly reconstruction. |

### Analysis
| Tool | Purpose |
|---|---|
| `analyze_model` | summary, mass_properties, geometry, bodies, faces, edges, features, sketch, configurations. *(live-verified on 2023)* `select` returns only the faces or edges matching a semantic selector, or an explicit ambiguity error. |
| `get_selection` | What the user has selected, mapped to stable indices. |
| `compare_documents` | Objective two-document diff with a pass/fail verdict. |

### Scripting
| Tool | Purpose |
|---|---|
| `execute_python` | Advanced escape hatch for API gaps or custom queries; prefer the DSL for supported multi-step work. |
| `run_macro` | Run an existing `.swp` / `.swb` / `.dll` macro. *(live-verified on 2023 with a `.swb`)* |

### CAD plans *(single-document plans live-verified on 2023)*
| Tool | Purpose |
|---|---|
| `inspect_cad_plan` | Validate a plan, project or `.yaml` path without touching SolidWorks: order, paths, naming, every problem. |
| `execute_cad_plan` | Build a plan or a whole project in one call: checkpoints, partial-failure reporting, resume, verification. |
| `describe_cad_ops` | Fields, types, units, defaults and an example for any of the 54 ops. Offline. |
| `run_batch` | Run any chain of tool calls in one round trip; `$ref` passes results along. |
| `browse_hole_wizard` | Hole Wizard standards, fastener types and sizes (from the Toolbox database) with a ready-to-paste `hole_wizard` snippet. Offline; works inside `run_batch`. |
| `list_drawing_resources` | Paper sizes, sheet formats, drawing templates and table templates the `sheet` and `table` plan ops accept. Read-only; `paper_sizes` works offline; works inside `run_batch`. |
| `browse_weldment_profiles` | Weldment-profile standards, profile types and sizes (`.sldlfp` files) the `structural_member` plan op accepts. Read-only; works without SolidWorks (default folders) and inside `run_batch`. |
| `browse_toolbox` | SOLIDWORKS Toolbox standards, categories, parts, sizes and lengths, one level at a time, with a ready-to-paste `fastener` op. Read-only; works without SolidWorks (default Toolbox folder) and inside `run_batch`. |

### Memory and skills
| Tool | Purpose |
|---|---|
| `manage_memory` | Memory status, release idle documents (saving only those the user approved), pin/unpin. |
| `get_skill` | The workflow skills and their reference files, for clients without native skill support. |

### Rendering *(appearance, scene and decals live-verified on 2023)*
| Tool | Purpose |
|---|---|
| `appearance` | Colour or `.p2m` appearance on a face, feature, body, part or component; read, remove, copy/paste. Every change is read back. |
| `scene` | Scene background and floor, lights, cameras (position checked by read-back), display states. |
| `decal` | Create, list, read, update and delete decals. Create calls `IRenderMaterial` through its vtable, which late-bound pywin32 cannot reach. |
| `render` | PhotoView 360 settings, preview, final render as a background job. PhotoView 360 ends with 2023 SP5; not run on the test machine, which does not have it. |

See [docs/rendering.md](docs/rendering.md).

### Add-ins *(live-verified on 2023)*
| Tool | Purpose |
|---|---|
| `add_addin` | Load a registered add-in by GUID, title or DLL path. |
| `remove_addin` | Unload it. Unregistering or changing startup returns `REQUIRES_USER_ACTION`; the registry is never written. |

See [docs/addins.md](docs/addins.md).

---

## Result format

Every tool returns the same JSON envelope, so an agent can branch on `ok` without
parsing prose:

```json
{
  "ok": true,
  "op": "extrude_feature",
  "message": "Created Boss-Extrude1 (boss). Body now has 6 faces, 12 edges.",
  "data": {
    "feature": "Boss-Extrude1",
    "api": "FeatureExtrusion3/23",
    "body": { "bodies": 1, "faces": 6, "edges": 12, "vertices": 8, "volume": 0.000125 }
  },
  "state": { "document": "Part1", "type": "PART", "active_sketch": null }
}
```

Failures carry a stable code and — importantly — a hint naming the next action, so an
agent can usually recover without asking the user:

```json
{
  "ok": false,
  "op": "add_edge_feature",
  "error": {
    "code": "EDGE_NOT_FOUND",
    "message": "edge_index 14 is out of range: the part has 12 edges (0-11).",
    "hint": "Call analyze_model(analysis_type='edges') for valid indices."
  }
}
```

Geometry-changing tools return a body summary in-band, so a caller can confirm a feature
landed without a separate analysis round-trip. When output is capped, the result says so
explicitly — a silently truncated list reads as "this is everything".

---

## Example: a bracket, start to finish

```
new_document(doc_type="part")

create_sketch(plane="Front Plane")
add_sketch_entities(entities=[
  {"entity_type": "rectangle", "x1": 0, "y1": 0, "x2": 80, "y2": 60}
])
extrude_feature(feature_type="boss", depth=10)

analyze_model(analysis_type="faces")           # → pick the top face, say i=1
create_sketch(face_index=1)
add_sketch_entities(entities=[
  {"entity_type": "circle", "cx": 20, "cy": 20, "radius": 4},
  {"entity_type": "circle", "cx": 60, "cy": 40, "radius": 4}
])
extrude_feature(feature_type="cut", through_all=True)

analyze_model(analysis_type="edges", axis=[0, 0, 1])   # → vertical edges only
add_edge_feature(feature_type="fillet", size=5, edge_indices=[2, 5, 8, 11])

set_material(material="1060 Alloy")
save_document(file_path="C:/parts/bracket.sldprt")

new_document(doc_type="drawing")
create_drawing_view(view_type="front", position=[80, 200])
create_drawing_view(view_type="isometric", position=[280, 200], scale=0.5)
annotate_drawing(action="model_dimensions")
annotate_drawing(action="center_marks")
export_document(formats=["PDF", "DWG"], output_path="C:/parts/bracket")
```

### The same part as a CAD plan

```yaml
version: 1
document: {type: part, mode: new}
units: mm
parameters: {width: 80, depth: 60, thickness: 10}
features:
  - {id: plate_sketch, op: sketch, plane: front,
     entities: [{type: rectangle, x1: 0, y1: 0, x2: $width, y2: $depth}]}
  - {id: plate, op: extrude, profile: plate_sketch, depth: $thickness}
  - {id: holes_sketch, op: sketch, on: {of: plate, select: front},
     entities: [{type: circle, cx: 20, cy: 20, radius: 4}, {type: circle, cx: 60, cy: 40, radius: 4}]}
  - {id: holes, op: cut, profile: holes_sketch, through_all: true}
  - {id: corners, op: fillet, radius: 5, edges: {of: plate, type: straight, direction: z, count: all}}
  - {id: alloy, op: material, material: "1060 Alloy"}
```

`inspect_cad_plan(plan)` checks the plan without SolidWorks. `execute_cad_plan(plan)` builds it in
one call, selecting faces and edges by meaning instead of index. Features are renamed to their
`id`. If a step fails, the result says which; nothing is rolled back, and
`resume_from=execution_id` continues after the fix. More in [docs/dsl.md](docs/dsl.md) and
`examples/plans/`. For the token cost compared with individual calls, see
[benchmarks/README.md](benchmarks/README.md).

---

## Configuration

Defaults are sensible; override via `SOLIDWORKS_*` environment variables or a
`solidworks_mcp.json` next to the package (env wins).

| Setting | Env var | Default | Notes |
|---|---|---|---|
| `exe_path` | `SOLIDWORKS_EXE` | auto-detect | Registry-enumerated, newest first. |
| `auto_launch` | `SOLIDWORKS_AUTO_LAUNCH` | `true` | |
| `visible` | `SOLIDWORKS_VISIBLE` | `true` | Leave on: an invisible instance with a modal dialog is unrecoverable. |
| `startup_timeout` | `SOLIDWORKS_STARTUP_TIMEOUT` | `180` | Seconds to wait for a cold start. |
| `call_timeout` | `SOLIDWORKS_CALL_TIMEOUT` | `300` | Exceeding it almost always means an open dialog. |
| `default_unit` | `SOLIDWORKS_DEFAULT_UNIT` | `mm` | |
| `allow_execute_python` | `SOLIDWORKS_ALLOW_EXEC` | `true` | **Set false for shared deployments** — it grants arbitrary code execution. |
| `max_entities` | `SOLIDWORKS_MAX_ENTITIES` | `2000` | Caps face/edge dumps. |
| `log_level` | `SOLIDWORKS_LOG_LEVEL` | `INFO` | |
| `state_dir` | `SOLIDWORKS_MCP_STATE_DIR` | `%LOCALAPPDATA%\solidworks-mcp\executions` | CAD-plan checkpoints. |
| `memory_guard` | `SOLIDWORKS_MEMORY_GUARD` | `true` | Close idle, saved documents when memory is low. |
| `memory_min_free_mb` | `SOLIDWORKS_MEMORY_MIN_FREE_MB` | `2048` | Low-memory threshold (RAM or commit, whichever is lower). |
| `memory_min_free_percent` | `SOLIDWORKS_MEMORY_MIN_FREE_PERCENT` | `10` | Also low below this share of RAM. |
| `memory_critical_free_mb` | `SOLIDWORKS_MEMORY_CRITICAL_FREE_MB` | `1024` | Below this, heavy operations are refused with `MEMORY_LOW`. |
| `memory_save_policy` | `SOLIDWORKS_MEMORY_SAVE_POLICY` | `ask` | Unsaved documents: `ask` the user, `auto`-save those with a path, or `never`. |
| `memory_lease_seconds` | `SOLIDWORKS_MEMORY_LEASE_SECONDS` | `900` | Documents another agent used this recently are never closed. |
| `memory_max_open_documents` | `SOLIDWORKS_MEMORY_MAX_OPEN_DOCUMENTS` | `0` | Close idle saved documents above this count (0 = off). |

Logging goes to a rotating file only — stdout is the MCP transport and must stay clean.

---

## Development

Everything except the live suite runs without SolidWorks, on Windows, Linux or macOS. COM
imports (`pythoncom`, `win32com`, `winreg`) are lazy, and `tests/fakes/` provides fake
SolidWorks objects with real box geometry and failure injection.

```bash
uv sync                                   # runtime + dev group (pytest, ruff)
uv run pytest                             # offline suite; live tests are skipped
uv run ruff check .
uv run ruff format --check .
uv run python scripts/gen_tool_docs.py    # regenerate docs/tools.md after changing a tool
uv run python scripts/gen_skill_refs.py   # regenerate the cad-plans op references after changing an op
```

* **Tests.** Markers `windows`, `solidworks`, `photoview`, `sw_license` and `live` skip
  automatically when that environment is missing. `live` also needs `SOLIDWORKS_MCP_LIVE=1`,
  so an open SolidWorks session is never driven by accident:

  ```bash
  set SOLIDWORKS_MCP_LIVE=1
  uv run pytest -m live -v
  ```

  A test fails if `docs/tools.md` is stale, if an original tool's name or required arguments
  change, or if a module imports COM at import time.
* **Ruff.** Configured in `pyproject.toml`:
  * rules `E F W I UP B SIM C4 C90 PIE PT RUF100`;
  * complexity limit 15;
  * the few pre-existing, live-verified functions over the limit carry a commented
    `noqa: C901`.
* **CI** (`.github/workflows/ci.yml`):
  * Ubuntu and Windows × Python 3.10 and 3.12: `uv sync --locked`, ruff check, ruff format
    check and pytest;
  * the installers: linted (shellcheck, PSScriptAnalyzer), then run end to end on Windows,
    Ubuntu and macOS against a throwaway home directory.
  * No job needs SolidWorks.
* **Contributor guide.** [AGENTS.md](AGENTS.md) lists the invariants and how to add a tool,
  a DSL op or a skill.
* **Benchmarks.** `benchmarks/` holds the token comparison and a live timing runner
  (`uv sync --group bench`).

```
src/solidworks_mcp/
├── server.py            MCP tool definitions and dispatch
├── cli.py               solidworks-mcp: server (no args), install, uninstall, doctor, skills
├── config.py            Settings resolution
├── memory.py            Memory guard: probes, open-document ledger, cross-agent leases
├── installer/           MCP client registration and native skill install
├── skills/              The eight workflow skills (+ Skills over MCP, prompts, get_skill)
├── com/                 STA thread, compat layer, selection, constants, enums, finder
├── ops/                 documents, sketches, features, sheetmetal, drawings, assemblies,
│                        mates, exploded, rendering, addins, definitions, analysis, scripting
├── dsl/                 CAD plan parser, schema, expressions, normalizer, IR, planner,
│                        selectors, registry, compiler, generators, projects, layout
├── execution/           runner, project runner, checkpoints, reconcile (resume), verifier
└── util/                units, result envelope
```

---

## Known limitations

- **Live CAD is Windows only**, and requires a local SolidWorks installation. The COM API
  has no remote or headless mode. On Linux and macOS the server runs offline: plans,
  projects, skills and dry runs work; CAD tools report SolidWorks as unavailable.
- **A modal dialog blocks the call it lands in.** The server suppresses the
  "enter dimension value" popup where it can verify the toggle index, but a license
  prompt or rebuild-error dialog will time out the current tool call. The worker
  survives; dismiss the dialog and retry.
- **Coordinate selection is inherently ambiguous.** Where a tool offers both, the
  index path is the supported one; coordinates are a convenience.
- **Sheet-metal and drawing APIs vary most between releases.** These are the tools most
  likely to need a new candidate signature on an unusual build — the failure message
  names every signature tried, which is the information needed to add one.
- **CAD operations are not transactional.** A batch of sketch entities that fails
  partway leaves the earlier entities in place; the error reports how many were created.
- Live COM behaviour has been directly exercised only against SolidWorks 2023; other
  supported years (2018-2027) rely on stable COM interfaces plus runtime constant
  verification rather than direct testing. The compatibility layer is designed to
  degrade with a clear diagnostic rather than silently — see
  [Version support](#version-support) and `get_solidworks_info`'s `version_support` field.
- **SolidWorks 2023 does not do everything its API documents.** A double hem is not created,
  tab and slot does not accept its tab edge, and a hinge mate keeps a 30° angle whatever is
  set. These return `UNSUPPORTED_CAPABILITY` (the hinge is removed rather than left wrong).
  PhotoView 360 rendering was not run (not installed on the test machine). See
  [docs/capability-matrix.md](docs/capability-matrix.md).
- **Not created by SolidWorks 2023 through its API:** Advanced Hole, gusset, the intersection
  split line, ruled surfaces, and surface trim and untrim. These ops are implemented to the
  documented API and fail with a clear error (`ADVANCED_HOLE_FAILED`, `WELDMENT_FAILED`,
  `CURVE_FAILED`, `SURFACE_FAILED`); weld-bead `sides: both` and `intermittent` are not applied
  (the result carries a warning).
- **No API exists** for creating vents, for a curve linked to reference points, for a surface
  from a mesh, for path mates through `CreateMateData`, for
  deleting an empty exploded view, or for setting a camera's field of view. These return
  `UNSUPPORTED_CAPABILITY` or say what remains.
- **PhotoView 360 ended with SolidWorks 2023 SP5.** On 2024+ `render` reports
  `UNSUPPORTED_CAPABILITY`.

## License

MIT. See [LICENSE](LICENSE).
