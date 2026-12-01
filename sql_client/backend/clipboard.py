"""Text to the system clipboard, from the backend process: the editor's plugin API has no
clipboard, and the plugin's code in the editor may import only the standard library and
the API. Windows: the clipboard API through ``ctypes``; macOS: ``pbcopy``; Linux:
``wl-copy`` (Wayland), ``xclip`` or ``xsel`` (X11)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys


class ClipboardError(Exception):
    """The text could not be copied (no clipboard tool, the clipboard is locked)."""


def copy_text(text: str) -> None:
    if sys.platform == "win32":
        _windows(text)
        return
    if sys.platform == "darwin":
        commands = [["pbcopy"]]
    else:
        commands = []
        if os.environ.get("WAYLAND_DISPLAY"):
            commands.append(["wl-copy"])
        commands += [["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    for cmd in commands:
        if shutil.which(cmd[0]) is None:
            continue
        try:
            subprocess.run(
                cmd,
                input=text.encode("utf-8"),
                check=True,
                timeout=5,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={**os.environ, "LANG": os.environ.get("LANG") or "en_US.UTF-8"},
            )
            return
        except (OSError, subprocess.SubprocessError):
            continue
    names = ", ".join(c[0] for c in commands)
    raise ClipboardError(f"no clipboard tool found ({names})")


def _windows(text: str) -> None:  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    cf_unicodetext, gmem_moveable = 13, 0x0002

    data = text.encode("utf-16-le") + b"\0\0"
    for _ in range(10):  # another program may hold the clipboard for a moment
        if user32.OpenClipboard(None):
            break
        kernel32.Sleep(20)
    else:
        raise ClipboardError("the clipboard is in use by another program")
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(gmem_moveable, len(data))
        if not handle:
            raise ClipboardError("out of memory")
        ptr = kernel32.GlobalLock(handle)
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(cf_unicodetext, handle):
            kernel32.GlobalFree(handle)
            raise ClipboardError("the clipboard refused the text")
    finally:
        user32.CloseClipboard()
