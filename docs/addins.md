# SolidWorks add-ins

| Tool | What it does |
|---|---|
| `get_solidworks_info` | Lists the registered add-ins (`addins`): title, GUID, DLL, load-at-startup flag, and whether each is loaded. |
| `add_addin(identifier)` | Loads an add-in into the running SolidWorks. |
| `remove_addin(identifier)` | Unloads it. |

`identifier` is a GUID (with or without braces), an exact title (not case-sensitive) or a DLL path.
* No match is `ADDIN_NOT_FOUND`. The error lists the known titles.
* More than one match is `ADDIN_AMBIGUOUS`.
* A DLL path that does not exist is `FILE_NOT_FOUND`.

Status: live-verified on 2023 SP5 with Presentation Manager:
* `add_addin` loaded it by title, by GUID (braces, upper case) and by DLL path;
* `remove_addin` unloaded it by GUID, by DLL path and by title (any case);
* `load_at_startup` and `unregister=True` returned `REQUIRES_USER_ACTION`, and the listing was the
  same before and after;
* the add-in state at the end matched the state at the start.

`get_solidworks_info` reports `loaded: null` until the server has connected to SolidWorks, because
`GetAddInObject` needs the session.

## How it works

* **Discovery is read-only.** The server reads two registry locations and never writes either:
  * `HKLM\SOFTWARE\SolidWorks\AddIns\{GUID}`: `Title`, `Description`, and the default DWORD
    (1 = load at startup), as documented in the SolidWorks API Help for add-in registration.
  * `HKCR\CLSID\{GUID}\InprocServer32`: the DLL path, from standard COM registration.

  `HKCU\...\AddInsStartup` is not in the official help, so it is not read. Off Windows the
  listing is empty.
* **Loading and unloading** go through `ISldWorks.LoadAddIn(dll)` and `UnloadAddIn(dll)`:
  * `LoadAddIn` returns a `swLoadAddinError_e` value. Success and AddinAlreadyLoaded count as
    success. Every other code is `ADDIN_LOAD_FAILED` with the code's name (`FileNotFound`,
    `AddinsDisabled`, `RegistrationError`, `LicenseError`, ...).
  * `UnloadAddIn` returns 0 for success and -1 for failure.
  * Both are checked against `GetAddInObject("{GUID}")`, so a load that reports success but did
    not happen is a failure.
  * On 2023 SP5, `LoadAddIn` raised `RPC_E_SERVERFAULT` ("The server threw an exception") for
    Presentation Manager, although the add-in did load: `GetAddInObject` found it, and a second
    `LoadAddIn` returned AddinAlreadyLoaded. When `LoadAddIn` raises or returns no code,
    `GetAddInObject` decides. If the add-in is running, the result is a success with
    `result: "Exception"` and a `warning`; if it is not, the result is `ADDIN_LOAD_FAILED`.

## Unloading versus unregistering

These are different operations, and this server performs only the first.

| Request | Result |
|---|---|
| `remove_addin(identifier)` | Unloads the add-in from this session. The registry is untouched (`registry_changed: false`). It may load again at the next start. |
| `remove_addin(identifier, unregister=True)` | **Nothing is changed.** The result is `REQUIRES_USER_ACTION`, with the manual steps: the vendor's uninstaller, or as administrator `regsvr32 /u "<dll>"` (native) or `RegAsm /unregister "<dll>"` (.NET). |
| `add_addin(identifier, load_at_startup=True/False)` | **Nothing is changed.** The result is `REQUIRES_USER_ACTION`, with the steps: Tools > Add-Ins > Start Up in SolidWorks, or as administrator set the default DWORD of the add-in's `HKLM` key. |

The server never edits the registry, never deletes files and never runs regsvr32 or RegAsm.

## Requirements

Windows, a running SolidWorks, and an add-in that is registered for this SolidWorks. Some add-ins
need a particular licence tier, in which case `LoadAddIn` returns `LicenseError`. Loading an add-in
that is installed for all users does not need administrator rights. Changing registrations does,
which is one more reason the server leaves that to the user.
