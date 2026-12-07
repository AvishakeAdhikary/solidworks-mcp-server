"""Calls to SolidWorks dual-interface members through the vtable.

Late-bound pywin32 reaches an object through its ``IDispatch``. SolidWorks shares one
``IDispatch`` between all the interfaces an object implements, so members of a second
interface are unreachable that way: on 2023 a decal (``IDecal``) refused
``TextureFilename``, which belongs to ``IRenderMaterial``, and even after a
``QueryInterface`` for ``IRenderMaterial`` its ``IDispatch`` knew only the ``IDecal``
names. The interfaces are *dual*, though, so the same members are vtable entries.

This module calls them there, with :mod:`ctypes`:

* the vtable layout (offset, parameter types) is read from ``sldworks.tlb``, which ships
  next to ``SLDWORKS.exe``, so nothing is generated or cached on disk;
* the raw interface pointer is read from the pywin32 object. Its offset is checked
  once against an object whose address is known independently
  (:func:`_calibrate`); if the check fails, :func:`available` is false and callers
  report the capability as unsupported instead of guessing.

Objects that are not pywin32 COM objects (the offline fakes) are served by ordinary
attribute access, so the same code paths run in tests.

Run every call on the STA thread, like any other COM call.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading

logger = logging.getLogger(__name__)

GET, PUT, METHOD = "get", "put", "method"
_INVKIND = {METHOD: 1, GET: 2, PUT: 4}

# VARTYPEs used by the SolidWorks interfaces this module calls.
_VT_I2, _VT_I4, _VT_R4, _VT_R8, _VT_BSTR, _VT_DISPATCH = 2, 3, 4, 5, 8, 9
_VT_BOOL, _VT_UNKNOWN, _VT_PTR, _VT_USERDEFINED = 11, 13, 26, 29
_PARAMFLAG_FRETVAL = 8

_lock = threading.Lock()
_layout: dict[str, dict] = {}
_offset: int | None = None
_calibrated = False
_tlb_path: str | None = None


class VTableError(RuntimeError):
    """A vtable call failed (bad HRESULT, unknown member, unsupported type)."""


def is_com(obj) -> bool:
    return getattr(obj, "_oleobj_", None) is not None or type(obj).__name__.startswith("PyI")


def available() -> bool:
    """True when raw interface pointers can be read from pywin32 objects."""
    return sys.platform == "win32" and _pointer_offset() is not None


# ---------------------------------------------------------------------------
# Raw pointers
# ---------------------------------------------------------------------------


def _pointer_offset() -> int | None:
    global _offset, _calibrated
    with _lock:
        if not _calibrated:
            _calibrated = True
            try:
                _offset = _calibrate()
            except Exception as exc:  # noqa: BLE001 - any failure means "not available"
                logger.info("vtable calls unavailable: %s", exc)
                _offset = None
        return _offset


def _calibrate() -> int | None:
    """Find where pywin32 keeps the interface pointer, using a known address.

    ``CreateBindCtx`` through ctypes gives an ``IBindCtx`` pointer whose address we
    know; pywin32 then wraps that address. The offset at which the wrapper holds the
    same address is the one to use. Nothing at an unverified address is dereferenced.
    """
    import pythoncom

    raw = ctypes.c_void_p()
    if ctypes.windll.ole32.CreateBindCtx(0, ctypes.byref(raw)) != 0 or not raw.value:
        return None
    try:
        wrapped = pythoncom.ObjectFromAddress(raw.value, pythoncom.IID_IBindCtx)
        base = id(wrapped)
        header = ctypes.sizeof(ctypes.c_ssize_t) + ctypes.sizeof(ctypes.c_void_p)
        for offset in range(
            header, header + 4 * ctypes.sizeof(ctypes.c_void_p), ctypes.sizeof(ctypes.c_void_p)
        ):
            if ctypes.c_void_p.from_address(base + offset).value == raw.value:
                return offset
        return None
    finally:
        _release(raw.value)


def _release(pointer: int) -> None:
    vtbl = ctypes.c_void_p.from_address(pointer).value
    release = ctypes.c_void_p.from_address(vtbl + 2 * ctypes.sizeof(ctypes.c_void_p)).value
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(release)(pointer)


def _raw(ole) -> int:
    offset = _pointer_offset()
    if offset is None:
        raise VTableError("raw interface pointers are not readable from this pywin32 build")
    pointer = ctypes.c_void_p.from_address(id(ole) + offset).value
    if not pointer:
        raise VTableError("null interface pointer")
    return pointer


# ---------------------------------------------------------------------------
# Type library layout
# ---------------------------------------------------------------------------


def type_library_path() -> str | None:
    """``sldworks.tlb`` next to ``SLDWORKS.exe``, or None."""
    global _tlb_path
    if _tlb_path is None:
        from .finder import find_solidworks_exe

        executable = os.environ.get("SOLIDWORKS_EXE") or find_solidworks_exe()
        candidate = os.path.join(os.path.dirname(executable), "sldworks.tlb") if executable else ""
        _tlb_path = candidate if candidate and os.path.isfile(candidate) else ""
    return _tlb_path or None


def _interface_layout(name: str) -> dict:
    with _lock:
        if name in _layout:
            return _layout[name]
    import pythoncom

    path = type_library_path()
    if not path:
        raise VTableError("sldworks.tlb was not found next to SLDWORKS.exe")
    library = pythoncom.LoadTypeLib(path)
    info = None
    for index in range(library.GetTypeInfoCount()):
        if library.GetDocumentation(index)[0] == name:
            info = library.GetTypeInfo(index)
            break
    if info is None:
        raise VTableError(f"{name} is not in {path}")
    iid = info.GetTypeAttr().iid
    # A dual interface's dispinterface refers to its vtable interface at index -1.
    vinfo = info.GetRefTypeInfo(info.GetRefTypeOfImplType(-1))
    members: dict[tuple[str, int], tuple[int, list]] = {}
    for index in range(vinfo.GetTypeAttr().cFuncs):
        desc = vinfo.GetFuncDesc(index)
        params = []
        for vartype, flags, _default in desc.args:
            if (
                isinstance(vartype, tuple)
                and vartype[0] == _VT_PTR
                and isinstance(vartype[1], tuple)
                and vartype[1][0] == _VT_USERDEFINED
            ):
                params.append((("iface", vinfo.GetRefTypeInfo(vartype[1][1]).GetDocumentation(-1)[0]), flags))
            else:
                params.append((vartype, flags))
        members[(vinfo.GetNames(desc.memid)[0], desc.invkind)] = (desc.oVft, params)
    layout = {"iid": iid, "members": members}
    with _lock:
        _layout[name] = layout
    return layout


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------


def query(obj, interface: str):
    """``obj`` as ``interface`` (a pywin32 object holding that interface's pointer).

    Keep the returned object alive for as long as calls are made through it.
    """
    if not is_com(obj):
        return obj
    import pythoncom

    ole = getattr(obj, "_oleobj_", obj)
    return ole.QueryInterface(_interface_layout(interface)["iid"], pythoncom.IID_IUnknown)


def call(obj, interface: str, member: str, kind: str = METHOD, *args):
    """Call ``interface.member`` on ``obj``; returns the [out, retval] value."""
    return call_with_refs(obj, interface, member, kind, *args)[0]


def call_with_refs(obj, interface: str, member: str, kind: str = METHOD, *args) -> tuple:
    """Like :func:`call`, returning ``(retval, [values of the by-reference parameters])``."""
    if not is_com(obj):
        return _fallback(obj, member, kind, args), []
    handle = query(obj, interface)
    layout = _interface_layout(interface)
    try:
        offset, params = layout["members"][(member, _INVKIND[kind])]
    except KeyError:
        raise VTableError(f"{interface} has no {kind} member {member}") from None
    return _invoke(handle, offset, params, args, f"{interface}.{member}")


def _fallback(obj, member, kind, args):
    if kind == GET:
        return getattr(obj, member)
    if kind == PUT:
        setattr(obj, member, args[0])
        return None
    return getattr(obj, member)(*args)


_CTYPES = {
    _VT_I2: ctypes.c_short,
    _VT_I4: ctypes.c_long,
    _VT_R4: ctypes.c_float,
    _VT_R8: ctypes.c_double,
    _VT_BOOL: ctypes.c_short,
    _VT_BSTR: ctypes.c_void_p,
    _VT_DISPATCH: ctypes.c_void_p,
    _VT_UNKNOWN: ctypes.c_void_p,
}


def _oleaut():
    library = ctypes.windll.oleaut32
    library.SysAllocString.restype = ctypes.c_void_p
    library.SysAllocString.argtypes = [ctypes.c_wchar_p]
    library.SysFreeString.argtypes = [ctypes.c_void_p]
    return library


def _to_c(vartype, value, keep: list, frees: list):
    if isinstance(vartype, tuple) and vartype[0] == "iface":
        if value is None:
            return ctypes.c_void_p(None)
        handle = query(value, vartype[1])
        keep.append(handle)
        return ctypes.c_void_p(_raw(handle))
    if vartype == _VT_BSTR:
        bstr = _oleaut().SysAllocString(str(value))
        frees.append(bstr)
        return ctypes.c_void_p(bstr)
    if vartype in (_VT_DISPATCH, _VT_UNKNOWN):
        if value is None:
            return ctypes.c_void_p(None)
        ole = getattr(value, "_oleobj_", value)
        keep.append(ole)
        return ctypes.c_void_p(_raw(ole))
    if vartype == _VT_BOOL:
        return ctypes.c_short(-1 if value else 0)
    if vartype in _CTYPES:
        return _CTYPES[vartype](value)
    raise VTableError(f"unsupported parameter type {vartype!r}")


def _from_c(vartype, value):
    if vartype == _VT_BSTR:
        if not value:
            return None
        text = ctypes.wstring_at(value)
        _oleaut().SysFreeString(value)
        return text
    if vartype in (_VT_DISPATCH, _VT_UNKNOWN):
        if not value:
            return None
        import pythoncom
        from win32com.client import Dispatch

        # ObjectFromAddress AddRefs; the out-parameter already carries a reference.
        obj = pythoncom.ObjectFromAddress(value, pythoncom.IID_IDispatch)
        _release(value)
        return Dispatch(obj)
    if vartype == _VT_BOOL:
        return bool(value)
    return value


def _invoke(handle, offset: int, params: list, args: tuple, label: str) -> tuple:
    this = _raw(handle)
    vtbl = ctypes.c_void_p.from_address(this).value
    function = ctypes.c_void_p.from_address(vtbl + offset).value
    values = iter(args)
    c_args, c_types, keep, frees, refs = [], [], [], [], []
    retval = None
    for vartype, flags in params:
        if isinstance(vartype, tuple) and vartype[0] == _VT_PTR:
            inner = vartype[1]
            if flags & _PARAMFLAG_FRETVAL:
                holder = _CTYPES[inner]()
                retval = (inner, holder)
            else:
                holder = _to_c(inner, next(values), keep, frees)
                refs.append((inner, holder))
            c_args.append(ctypes.pointer(holder))
            c_types.append(ctypes.POINTER(type(holder)))
        else:
            converted = _to_c(vartype, next(values), keep, frees)
            c_args.append(converted)
            c_types.append(type(converted))
    prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *c_types)
    try:
        result = prototype(function)(this, *c_args)
    finally:
        for bstr in frees:
            _oleaut().SysFreeString(bstr)
    if result < 0:
        raise VTableError(f"{label} failed with HRESULT {result & 0xFFFFFFFF:#010x}")
    out = _from_c(retval[0], retval[1].value) if retval else None
    return out, [_from_c(kind, holder.value) for kind, holder in refs]
