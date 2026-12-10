---
name: cad-administration
description: Administer the SolidWorks automation environment. Use for server health (doctor), memory and open-document management, add-ins, approved macros, units and settings, and narrowly scoped API gaps.
---

# CAD administration

## Routing (strict, in this order)

1. **`execute_cad_plan`**: any modeling, even during admin work. A `macro` op runs an
   approved macro as a checkpointed plan step.
2. **`run_batch`**: status checks chained in one call (info, documents, memory, add-ins).
3. **A single typed tool**: one isolated admin action.
4. **`execute_python`, last resort**: a narrowly defined API gap. State it first.

## Health and installation

* `get_solidworks_info`: version, revision, the capabilities this build supports, and
  loaded add-ins.
* From a shell, `solidworks-mcp doctor` (or `--offline`) checks the OS, the SolidWorks
  install, pywin32, the environment, the registered MCP clients and memory.
* `solidworks-mcp install` / `uninstall` registers or removes the server for each client
  (global, project or local scope). Re-running the installer updates it in place.

## Memory and open documents

* The server watches free RAM and commit before every call. When memory is low, it
  closes **idle, saved** documents least recently used first. It never closes:
  * the active document;
  * pinned documents;
  * documents referenced by an open assembly or drawing;
  * documents another agent used recently.
* `manage_memory(action="status")`: the memory figures, thresholds and every open
  document with why it is kept.
* Unsaved documents are never closed silently. They come back in
  `state.memory.needs_confirmation`. **Ask the user**, then call
  `manage_memory(action="release", save=[approved titles])`. Use `dry_run: true` to
  preview.
* `manage_memory(action="pin", documents=[...])` / `unpin` protects a document that a
  workflow still needs.
* Settings (environment): `SOLIDWORKS_MEMORY_MIN_FREE_MB`, `..._CRITICAL_FREE_MB`,
  `..._SAVE_POLICY` (`ask`, `auto` or `never`), `..._MAX_OPEN_DOCUMENTS`. Below the critical
  level, heavy operations are refused with `MEMORY_LOW` so neither SolidWorks nor the OS
  crashes.

## Shared sessions

Several agents or sub-agents may drive one SolidWorks:

* plans run one at a time per server;
* each server process records which documents it is using, so another agent's memory
  guard leaves them open;
* coordinate through file paths and document names, never through the active window.

## Add-ins, macros and settings

* `add_addin` / `remove_addin`, by name or GUID, with `load_at_startup` when asked. In a plan,
  the `addin` op (`{id: Toolbox_On, op: addin, name: "SOLIDWORKS Toolbox Library"}`) loads one
  at the start of a part, assembly or drawing plan.
* The Toolbox and Weldments add-ins load on demand when a `fastener` or weldment op needs
  them, so an explicit `addin` step is rarely required. Whether Toolbox is loaded shows in
  `browse_toolbox()`. `load_at_startup` changes the registry, so it needs the user.
* `run_macro(file_path, module, procedure)`, or the `macro` plan op, only for a reviewed
  macro the user names. Confirm the file, module and procedure. A macro can touch more
  than the active document.
* `set_units` changes the document units. Do not change global preferences or overwrite
  files without explicit authorization.

## Status in one call

```json
[{"tool": "get_solidworks_info", "args": {}},
 {"tool": "list_documents", "args": {}},
 {"tool": "manage_memory", "args": {"action": "status"}}]
```

## Last resort: execute_python

Only when no tool, op or macro covers the task, or for a narrowly defined query:

* state the gap first;
* use the `compat` helpers for version-portable COM;
* return concise JSON-compatible results;
* record what ran, against which document, and the outcome.

`run_macro` and `execute_python` both execute code inside the server process. Treat them
as privileged operations. They have no plan checkpoint, rollback or resume.
