"""What plugin API 1.3 brought to the CAD preview's shim, against the fake editor: the
content condition, run errors as diagnostics with mapped paths, autoreload (``ctx.watch``),
panes that get data only while visible, and *CAD: Debug Script* (``ctx.debug``: stops,
snapshots, variables, picks and the console at a stop, the end)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from ocp_cad_preview import main as plugin
from ocp_cad_preview.scripts import CAD_CONTENT

from .fakes_cad import CadContext, CadView, CadWindow, FakeSurface

SCRIPT = """import cadquery as cq
from jig import WIDTH

plate = cq.Workplane("XY").box(WIDTH, 10, 4)
pin = cq.Workplane("XY").cylinder(8, 1.5)
show_object(plate, name="plate")
show_object(pin, name="pin")
"""


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[CadContext]:
    c = CadContext(CadWindow(tmp_path))
    plugin.activate(c)
    for pane in c.panes.values():
        pane.shown = True
    yield c
    c.discard()


def cad(ctx: CadContext) -> plugin.CadPreview:
    assert plugin.PLUGIN is not None and plugin.PLUGIN.ctx is ctx
    return plugin.PLUGIN


def root_of(ctx: CadContext) -> Path:
    window = ctx.window
    assert isinstance(window, CadWindow) and window.project_root is not None
    return window.project_root


def shown(ctx: CadContext, text: str = SCRIPT) -> tuple[CadView, FakeSurface, plugin.Tab]:
    path = root_of(ctx) / "part.py"
    path.write_text(text, encoding="utf-8")
    view = CadView(text, path=path, syntax="python")
    window = ctx.window
    assert isinstance(window, CadWindow)
    window.add(view)
    surface = ctx.open_preview(view)
    ctx.run_all()
    return view, surface, cad(ctx).tabs[view.id]


def lines(tab: plugin.Tab) -> list[str]:
    return [line["message"] for line in tab.state.log]


# -- the content condition ---------------------------------------------------------------------
def test_the_preview_applies_to_cad_scripts_only(ctx: CadContext) -> None:
    assert ctx.providers["viewer"]["content"] == CAD_CONTENT
