"""Shared by the in-editor tests: the plugin installed into an isolated U3K_HOME, the
editor's fixtures (``u3k``, ``wx_app``), and key presses through ``MainFrame._on_char_hook``.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import wx
from tests.ui import conftest as editor_conftest
from tests.ui.conftest import u3k, wx_app  # noqa: F401 - pytest fixtures


def pump(until: Callable[[], bool], timeout: float = 3.0) -> bool:
    """The editor's ``pump`` with ``DispatchTimeout``: on macOS ``Dispatch()`` blocks while
    ``Pending()`` is true but no event is ready (the editor's GUI tests run on Windows)."""
    deadline = time.monotonic() + timeout
    app = wx.GetApp()
    loop = wx.GUIEventLoop()
    previous = wx.EventLoopBase.GetActive()
    wx.EventLoopBase.SetActive(loop)
    try:
        while time.monotonic() < deadline:
            for _ in range(200):
                if not loop.Pending() or loop.DispatchTimeout(1) <= 0:
                    break
            app.ProcessPendingEvents()
            loop.ProcessIdle()
            if until():
                return True
            time.sleep(0.005)
        return until()
    finally:
        wx.EventLoopBase.SetActive(previous)


editor_conftest.pump = pump  # the u3k fixture's teardown pumps too

PLUGIN_SRC = Path(__file__).resolve().parent.parent / "vim"


def editor_version() -> str:
    from importlib.metadata import version

    return version("untitled3000")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "home" / "data"
    (data / "plugins").mkdir(parents=True)
    shutil.copytree(
        PLUGIN_SRC, data / "plugins" / "vim", ignore=shutil.ignore_patterns("__pycache__")
    )
    # an editor checkout in development (0.3.0.dev0) is older than the 0.3.0 the plugin needs
    manifest = data / "plugins" / "vim" / "plugin.json"
    spec = json.loads(manifest.read_text(encoding="utf-8"))
    spec["min_editor_version"] = editor_version()
    manifest.write_text(json.dumps(spec), encoding="utf-8")
    (data / "plugins.json").write_text(json.dumps({"vim": {"enabled": True}}))
    # every Ctrl key to Vim: on Windows / Linux some stay the editor's by default (Ctrl+W …)
    config = tmp_path / "home" / "config"
    config.mkdir(parents=True)
    every = {f"ctrl+{c}": True for c in "abcdefghijklmnopqrstuvwxyz"}
    (config / "settings.jsonc").write_text(json.dumps({"vim": {"handle_keys": every}}))
    return tmp_path / "home"


@pytest.fixture
def frame(home: Path, u3k: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    assert os.environ["U3K_HOME"] == str(home)
    real = u3k.context_keys
    # window focus is unreliable in tests (the window may not be in front)
    monkeypatch.setattr(u3k, "context_keys", lambda: {**real(), "editor_focus": True})
    host = u3k.app.plugins
    host.start(defer=False)
    yield u3k
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def press(
    frame: Any, ch: str, *, shift: bool = False, ctrl: bool = False, code: int | None = None
) -> None:
    evt = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
    evt.SetKeyCode(code if code is not None else ord(ch.upper()))
    evt.SetShiftDown(shift)
    evt.SetControlDown(ctrl)
    frame._on_char_hook(evt)
    pump(lambda: False, timeout=0.02)


def type_char(view: Any, ch: str) -> None:
    """The real typing path: EVT_CHAR on the widget (what Option / AltGr letters produce)."""
    evt = wx.KeyEvent(wx.wxEVT_CHAR)
    evt.SetUnicodeKey(ord(ch))
    evt.SetKeyCode(ord(ch) if ord(ch) < 128 else wx.WXK_NONE)
    evt.SetEventObject(view)
    view.ProcessWindowEvent(evt)


def type_keys(frame: Any, text: str) -> None:
    """Characters as the keyboard sends them (US layout): shifted keys with Shift."""
    shifted = dict(zip('!@#$%^&*()_+{}|:"<>?~', r"1234567890-=[]\;',./`", strict=True))
    for ch in text:
        if ch == "\n":
            press(frame, "", code=wx.WXK_RETURN)
        elif ch.isupper():
            press(frame, ch, shift=True)
        elif ch in shifted:
            press(frame, "", shift=True, code=ord(shifted[ch]))
        elif ch == " ":
            press(frame, "", code=wx.WXK_SPACE)
        else:
            press(frame, "", code=ord(ch.upper()) if ch.isalpha() else ord(ch))
