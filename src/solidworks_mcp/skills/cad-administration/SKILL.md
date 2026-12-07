---
name: cad-administration
description: Maintain SolidWorks automation, inspect add-ins, and run approved legacy macros or narrowly scoped COM automation. Use for CAD administration and API gaps outside typed tools and DSL.
---

# CAD administration

Confirm the target SolidWorks installation, active document, macro/add-in provenance, requested operation, and whether it is allowed to change user or machine settings.

- Use `get_solidworks_info` to inspect version and capabilities. Use add-in tools for supported registration and load operations.
- Prefer `run_macro` for an existing, reviewed macro when the user explicitly requests it; confirm its exact file, module, and procedure. A macro can have side effects beyond the active document.
- Use `execute_python` only when a typed tool or DSL operation is missing, or for a narrowly defined custom query. Use the provided `compat` helpers for version-portable access and return concise JSON-compatible results.
- Do not run code or macros from an untrusted source, change global preferences, or overwrite files without explicit user authorization.
- Record the operation, target document, result, and any API/version-specific limitations for the CAD owner.

Both `run_macro` and `execute_python` can execute code in the SolidWorks server process. Treat them as privileged operations, not routine shortcuts; they do not have CAD-plan checkpoint or resume guarantees.
