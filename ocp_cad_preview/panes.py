"""The CAD panes follow the active tab (``ocp_cad_preview.panes_follow_tab``): which panes to
hide when a tab that is not a CAD script becomes the active one, and which to show again when
a CAD script does. Pure (no editor API): ``main.py`` asks the panes and toggles them."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .scripts import CAD_CONTENT
from .settings import PANES

#: how much of a tab's text is searched for the imports when the tab becomes the active one
#: (its start, as the preview provider's content condition does; a run checks the whole
#: script)
HEAD_CHARS = 64 * 1024
_CAD = re.compile(CAD_CONTENT, re.MULTILINE)


def is_cad_head(head: str) -> bool:
    """The start of a Python file imports cadquery or build123d (the preview provider's
    content condition: the tabs that get the 3D preview)."""
    return _CAD.search(head) is not None


@dataclass
class PaneMemory:
    """``hidden``: the panes hidden because a tab that is not a CAD script became the active
    one (shown again by the next CAD script; kept across restarts). ``cad``: the kind of the
    last active tab (None: none seen yet). Only a change of kind acts — CAD to CAD or other
    to other changes nothing, so a pane the user shows or hides by hand stays so until the
    next change."""

    hidden: tuple[str, ...] = ()
    cad: bool | None = None

    @classmethod
    def load(cls, raw: Any) -> PaneMemory:
        """From the saved list of pane ids (anything else: nothing remembered)."""
        names = raw if isinstance(raw, list) else []
        return cls(hidden=tuple(p for p in PANES if p in names))

    def switch(self, cad: bool, shown: Iterable[str]) -> tuple[list[str], list[str]]:
        """The active tab is now a CAD script (``cad``) or not; ``shown``: the panes shown
        now. Returns ``(hide, show)``: a CAD script after another tab shows the remembered
        panes that are not shown; another tab after a CAD script hides the shown ones and
        remembers them (together with those still remembered from before a restart)."""
        now = set(shown)
        if cad == self.cad:
            return [], []
        self.cad = cad
        if cad:
            show = [p for p in PANES if p in self.hidden and p not in now]
            self.hidden = ()
            return [], show
        hide = [p for p in PANES if p in now]
        self.hidden = tuple(p for p in PANES if p in now or p in self.hidden)
        return hide, []

    def hide_too(self, shown: Iterable[str]) -> list[str]:
        """While another tab is the active one, panes that came on screen because the ones
        in front of them were hidden (stacked in one dock): hidden and remembered too."""
        if self.cad is not False:
            return []
        hide = [p for p in PANES if p in set(shown) and p not in self.hidden]
        self.hidden = tuple(p for p in PANES if p in hide or p in self.hidden)
        return hide

    def forget(self, shown: Iterable[str]) -> list[str]:
        """Following stops (the setting was switched off): the remembered panes that are not
        shown, to show again; nothing is remembered any more."""
        now = set(shown)
        show = [p for p in PANES if p in self.hidden and p not in now]
        self.hidden = ()
        self.cad = None
        return show
