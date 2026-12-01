"""The CAD panes follow the active tab (``ocp_cad_preview.panes_follow_tab``): the pure memory
(``panes.py``) and the shim inside a fake editor (plugin API 1.3) — a tab that is not a CAD
script hides the shown CAD panes, the next CAD script shows exactly those again (also after a
restart: ``ctx.project_storage``), only a change of kind acts, the user's own choices are
kept, panes stacked behind others in a dock are caught too."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from ocp_cad_preview import main as plugin
from ocp_cad_preview.panes import HEAD_CHARS, PaneMemory, is_cad_head

from .fakes_cad import CadContext, CadView, CadWindow

SCRIPT = 'import cadquery as cq\n\nshow_object(cq.Workplane("XY").box(1, 2, 3), name="box")\n'
PLAIN = "print('hello')\n"
TOGGLE = "plugins.toggle_pane"


# -- the memory (pure) -------------------------------------------------------------------------
def test_only_a_change_of_kind_acts() -> None:
    m = PaneMemory()
    assert m.switch(True, ["objects", "log"]) == ([], [])  # the first CAD tab: nothing to show
    assert m.switch(True, ["objects"]) == ([], [])  # CAD to CAD
    assert m.switch(False, ["log", "objects"]) == (["objects", "log"], [])
    assert m.hidden == ("objects", "log")
    assert m.switch(False, ["console"]) == ([], [])  # other to other: shown by hand stays
    assert m.switch(True, ["console", "log"]) == ([], ["objects"])  # log is shown already
    assert m.hidden == ()
    assert m.switch(False, []) == ([], [])  # nothing shown: nothing to remember
    assert m.switch(True, []) == ([], [])


def test_memory_from_before_a_restart() -> None:
    m = PaneMemory.load(["log", "nope", "console", 3])
    assert m.hidden == ("console", "log") and m.cad is None
    assert m.switch(False, ["objects"]) == (["objects"], [])  # the first tab is no CAD script
    assert m.hidden == ("objects", "console", "log")  # still remembered: shown at the next one
    assert m.switch(True, []) == ([], ["objects", "console", "log"])
    assert PaneMemory.load(None).hidden == () and PaneMemory.load("log").hidden == ()


def test_stacked_panes_are_hidden_too() -> None:
    m = PaneMemory()
    assert m.hide_too(["console"]) == []  # no other tab active yet
    m.switch(True, [])
    m.switch(False, ["log"])
    assert m.hide_too(["console", "log"]) == ["console"]
    assert m.hidden == ("console", "log")
    m.switch(True, [])
    assert m.hide_too(["console"]) == []  # a CAD script: nothing


def test_forget_gives_back_what_was_hidden() -> None:
    m = PaneMemory()
    m.switch(True, [])
    m.switch(False, ["inspector", "variables"])
    assert m.forget(["variables"]) == ["inspector"]
    assert m.hidden == () and m.cad is None


@pytest.mark.parametrize(
    ("text", "cad"),
    [
        ("import cadquery as cq\n", True),
        ("from build123d import *\n", True),
        ("import numpy as np, build123d as bd\n", True),
        ("try:\n    import cadquery\nexcept ImportError:\n    pass\n", True),
        ("import os\nprint('cadquery')\n", False),
        ("# import cadquery\n", False),
    ],
)
def test_cad_scripts_are_told_by_their_imports(text: str, cad: bool) -> None:
    assert is_cad_head(text) is cad


# -- in the shim ------------------------------------------------------------------------------
@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[CadContext]:
    c = CadContext(CadWindow(tmp_path))
    plugin.activate(c)
    yield c
    c.discard()


def window(ctx: CadContext) -> CadWindow:
    w = ctx.window
    assert isinstance(w, CadWindow)
    return w


def tab(ctx: CadContext, text: str, name: str, syntax: str = "python") -> CadView:
    root = window(ctx).project_root
    assert root is not None
    path = root / name
    path.write_text(text, encoding="utf-8")
    return CadView(text, path=path, syntax=syntax)


def activate(ctx: CadContext, view: CadView | None, *, settle: bool = True) -> None:
    """``view`` becomes the active tab (None: no editor tab)."""
    if view is not None:
        w = window(ctx)
        if view in w.views():
            w.activate(view)
        else:
            w.add(view)
    ctx.events.emit(api.Event("view_activated", view=view))
    if settle:
        ctx.run_all()


def shown(ctx: CadContext) -> set[str]:
    return {p for p, s in ctx.panes.items() if s.visible}


def toggles(ctx: CadContext) -> list[str]:
    return [str((a or {})["pane"]).rsplit(".", 1)[-1] for c, a in ctx.executed if c == TOGGLE]


def remembered(ctx: CadContext) -> Any:
    storage = ctx.project_storage
    assert storage is not None
    return storage.get(plugin.HIDDEN_BY_TAB)


def cad_tab(ctx: CadContext, name: str = "part.py") -> CadView:
    """A CAD script, active, with its preview (the first one ever opens Objects and Log)."""
    view = tab(ctx, SCRIPT, name)
    activate(ctx, view)
    ctx.open_preview(view)
    ctx.run_all()
    return view


def notes(ctx: CadContext, name: str = "notes.md") -> CadView:
    return tab(ctx, "# notes\n", name, syntax="markdown")


def test_the_panes_hide_on_other_tabs_and_come_back(ctx: CadContext) -> None:
    part = cad_tab(ctx)
    assert shown(ctx) == {"objects", "log"}
    activate(ctx, notes(ctx))
    assert shown(ctx) == set() and remembered(ctx) == ["objects", "log"]
    activate(ctx, part)
    assert shown(ctx) == {"objects", "log"} and remembered(ctx) == []
    activate(ctx, tab(ctx, PLAIN, "plain.py"))  # Python without cadquery / build123d
    assert shown(ctx) == set()
    activate(ctx, part)
    assert shown(ctx) == {"objects", "log"}
    activate(ctx, None)  # the last tab closed: no CAD script
    assert shown(ctx) == set()


def test_no_flicker_between_tabs_of_one_kind(ctx: CadContext) -> None:
    cad_tab(ctx)
    other = cad_tab(ctx, "other.py")
    before = len(toggles(ctx))
    activate(ctx, other)
    activate(ctx, notes(ctx, "a.md"))
    after_hide = len(toggles(ctx))
    assert after_hide == before + 2
    activate(ctx, tab(ctx, PLAIN, "plain.py"))
    activate(ctx, tab(ctx, "{}", "b.json", syntax="json"))
    assert len(toggles(ctx)) == after_hide


def test_a_burst_of_activations_counts_once(ctx: CadContext) -> None:
    part = cad_tab(ctx)
    before = len(toggles(ctx))
    other = notes(ctx)
    activate(ctx, other, settle=False)
    activate(ctx, part, settle=False)  # back before the first one acted
    ctx.run_all()
    assert len(toggles(ctx)) == before and shown(ctx) == {"objects", "log"}
    activate(ctx, part, settle=False)
    activate(ctx, other, settle=False)
    ctx.run_all()
    assert shown(ctx) == set()


def test_a_tab_closed_before_it_counted_changes_nothing(ctx: CadContext) -> None:
    cad_tab(ctx)
    other = notes(ctx)
    activate(ctx, other, settle=False)
    other.close()
    ctx.run_all()
    assert shown(ctx) == {"objects", "log"}


def test_the_users_choices_are_kept(ctx: CadContext) -> None:
    part = cad_tab(ctx)
    ctx.run_cmd("cad.toggle_log", part)  # hidden by hand on a CAD tab: stays hidden
    other = notes(ctx)
    activate(ctx, other)
    assert shown(ctx) == set() and remembered(ctx) == ["objects"]
    ctx.run_cmd("cad.toggle_console", other)  # shown by hand on another tab: stays shown
    activate(ctx, tab(ctx, PLAIN, "plain.py"))
    assert shown(ctx) == {"console"}
    activate(ctx, part)
    assert shown(ctx) == {"objects", "console"}
    activate(ctx, other)
    assert shown(ctx) == set() and remembered(ctx) == ["objects", "console"]


def test_panes_stacked_in_one_dock_are_hidden_too(
    ctx: CadContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``visible`` means on screen (API 1.3): Console behind Log in the bottom dock comes on
    screen when Log is hidden — at once or a moment later — and is hidden too, then comes
    back with Log."""
    monkeypatch.setattr(plugin, "SWEEP_S", 60.0)
    part = cad_tab(ctx)
    log, console = ctx.panes["log"], ctx.panes["console"]
    log.visibility_handlers.append(lambda visible: console.set_visible(not visible))
    activate(ctx, notes(ctx))
    assert shown(ctx) == set() and remembered(ctx) == ["objects", "console", "log"]
    log.visibility_handlers.pop()
    activate(ctx, part)
    assert shown(ctx) == {"objects", "console", "log"}
    ctx.run_cmd("cad.toggle_console", part)
    activate(ctx, notes(ctx, "b.md"))
    assert shown(ctx) == set() and remembered(ctx) == ["objects", "log"]
    ctx.panes["variables"].set_visible(True)  # settled a moment later: behind Objects
    assert shown(ctx) == set() and remembered(ctx) == ["objects", "variables", "log"]


def test_a_script_that_gets_its_import_is_followed(ctx: CadContext) -> None:
    cad_tab(ctx)
    plain = tab(ctx, PLAIN, "plain.py")
    activate(ctx, plain)
    assert shown(ctx) == set()
    plain.type_text(0, "from build123d import *\n")
    ctx.run_cmd("cad.run", plain)
    ctx.run_all()
    assert shown(ctx) == {"objects", "log"}


def test_the_panes_come_back_after_a_restart(tmp_path: Path) -> None:
    """Closed on another tab: the layout saved the panes hidden, the project's storage what
    they were — the first CAD script shows exactly those again (not the auto-open's)."""
    c = CadContext(CadWindow(tmp_path))
    c._project_storage.set(plugin.HIDDEN_BY_TAB, ["objects", "console"])
    plugin.activate(c)
    assert toggles(c) == []
    cad_tab(c)
    assert shown(c) == {"objects", "console"}  # not Log of auto_open_panes
    assert sorted(toggles(c)) == ["console", "objects"]
    assert remembered(c) == [] and c.storage.get(plugin.PANES_OPENED) is True
    c.discard()


def test_closed_panes_stay_closed_after_a_restart(tmp_path: Path) -> None:
    """C2.7: panes closed by hand are not remembered — after a restart the CAD script opens
    none of them (the auto-open was once, ever)."""
    c = CadContext(CadWindow(tmp_path))
    c.storage.set(plugin.PANES_OPENED, True)
    c._project_storage.set(plugin.HIDDEN_BY_TAB, [])
    plugin.activate(c)
    cad_tab(c)
    activate(c, notes(c))
    activate(c, tab(c, SCRIPT, "again.py"))
    assert toggles(c) == [] and shown(c) == set()
    c.discard()


def test_the_tab_that_started_the_plugin_counts(tmp_path: Path) -> None:
    w = CadWindow(tmp_path)
    c = CadContext(w)
    w.add(CadView(PLAIN, syntax="python"))
    plugin.activate(c)
    c.panes["log"].set_visible(True)  # the layout's
    c.run_all()
    assert not c.panes["log"].visible and remembered(c) == ["log"]
    c.discard()


def test_switched_off_the_panes_stay(ctx: CadContext) -> None:
    part = cad_tab(ctx)
    other = notes(ctx)
    activate(ctx, other)
    assert shown(ctx) == set()
    keys = frozenset({"ocp_cad_preview.panes_follow_tab"})
    ctx.settings.own["panes_follow_tab"] = False
    ctx.events.emit(api.Event("settings_changed", keys=keys))
    assert shown(ctx) == {"objects", "log"} and remembered(ctx) == []  # given back
    before = len(toggles(ctx))
    activate(ctx, part)
    activate(ctx, other)
    assert len(toggles(ctx)) == before and shown(ctx) == {"objects", "log"}
    ctx.settings.own["panes_follow_tab"] = True
    ctx.events.emit(api.Event("settings_changed", keys=keys))
    ctx.run_all()
    assert shown(ctx) == set()  # the active tab counts at once


def test_commands_on_other_python_run_nothing(ctx: CadContext) -> None:
    part = cad_tab(ctx)
    plain = tab(ctx, PLAIN, "plain.py")
    activate(ctx, plain)
    runs = ctx.fake_backend.runs
    for command in (
        "cad.run",
        "cad.debug",
        "cad.export",
        "cad.screenshot",
        "cad.view_fit",
        "cad.mode_wireframe",
        "cad.clear",
        "cad.inspect_at_caret",
    ):
        window(ctx).statuses.clear()
        ctx.run_cmd(command, plain)
        ctx.run_all()
        assert window(ctx).statuses == [plugin.NOT_CAD], command
    assert ctx.fake_backend.runs == runs
    assert plugin.PLUGIN is not None and plugin.PLUGIN.current is plugin.PLUGIN.tabs[part.id]


def test_only_the_start_of_a_large_file_is_searched(ctx: CadContext) -> None:
    assert plugin.PLUGIN is not None
    big = tab(ctx, "x = 1\n" * (HEAD_CHARS // 6 + 10) + "import cadquery\n", "big.py")
    assert plugin.PLUGIN.is_cad(big) is False
    assert plugin.PLUGIN.is_cad(tab(ctx, SCRIPT + "x = 1\n" * HEAD_CHARS, "big2.py")) is True
