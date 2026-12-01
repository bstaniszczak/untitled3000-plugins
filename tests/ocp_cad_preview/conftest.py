"""tests/ocp_cad_preview also runs in the CAD backend jobs' Python (CadQuery or build123d,
no editor): the tests of the editor side need the editor's API and are left out there."""

from __future__ import annotations

import importlib.util

import pytest

EDITOR = importlib.util.find_spec("untitled3000") is not None

collect_ignore = (
    []
    if EDITOR
    else ["test_plugin.py", "test_plugin_13.py", "test_panes_follow.py", "test_manifest.py"]
)


@pytest.fixture(autouse=True)
def _panes_follow_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The panes follow the active tab without the editor's debounce delay, and only the
    panes stacked behind hidden ones at once count as such (no time passes in a test)."""
    if EDITOR:
        from ocp_cad_preview import main

        monkeypatch.setattr(main, "FOLLOW_DELAY_S", 0.0)
        monkeypatch.setattr(main, "SWEEP_S", 0.0)
