"""Live-suite guard: report (and close) any SolidWorks dialog a test leaves on screen.

A message box that SolidWorks raises during a live test (a rebuild error, "Some items are no
longer in the model", a failed-feature notice) blocks whoever is watching the machine and
can stall the next test. After every live test this guard lists the visible dialog windows
(class ``#32770``) owned by ``SLDWORKS.exe``, records their title and text against the test
that raised them, closes them, and prints them in the terminal summary. Set
``SOLIDWORKS_MCP_FAIL_ON_DIALOG=1`` to fail the test instead.
"""

from __future__ import annotations

import os
import sys

import pytest

_SEEN: list[tuple[str, str, str]] = []


def _solidworks_dialogs() -> list[tuple[int, str, str]]:
    """``(hwnd, title, text)`` of the visible dialogs owned by a SolidWorks process."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def text_of(hwnd) -> str:
        buffer = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buffer, 512)
        return buffer.value

    def class_of(hwnd) -> str:
        buffer = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, buffer, 64)
        return buffer.value

    def exe_of(hwnd) -> str:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(260)
            buffer = ctypes.create_unicode_buffer(260)
            kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
            return os.path.basename(buffer.value).lower()
        finally:
            kernel32.CloseHandle(handle)

    found: list[tuple[int, str, str]] = []

    def on_window(hwnd, _):
        if user32.IsWindowVisible(hwnd) and class_of(hwnd) == "#32770" and exe_of(hwnd) == "sldworks.exe":
            parts: list[str] = []

            def on_child(child, _):
                if class_of(child) == "Static" and text_of(child).strip():
                    parts.append(text_of(child).strip())
                return True

            user32.EnumChildWindows(hwnd, enum_proc(on_child), 0)
            found.append((hwnd, text_of(hwnd), " | ".join(parts)))
        return True

    user32.EnumWindows(enum_proc(on_window), 0)
    return found


def _close(hwnd: int) -> None:
    import ctypes

    ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE, as pressing the X


@pytest.fixture(autouse=True)
def _no_solidworks_dialogs(request):
    yield
    if not os.environ.get("SOLIDWORKS_MCP_LIVE"):
        return
    dialogs = _solidworks_dialogs()
    for hwnd, title, text in dialogs:
        _SEEN.append((request.node.nodeid, title, text))
        _close(hwnd)
    if dialogs and os.environ.get("SOLIDWORKS_MCP_FAIL_ON_DIALOG"):
        pytest.fail(f"SolidWorks left {len(dialogs)} dialog(s) open: {[d[1:] for d in dialogs]}")


def pytest_terminal_summary(terminalreporter):
    if not _SEEN:
        return
    terminalreporter.section("SolidWorks dialogs raised during live tests (closed)")
    for nodeid, title, text in _SEEN:
        terminalreporter.write_line(f"{nodeid}: [{title}] {text}")
