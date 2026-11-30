"""Marks, the jumplist, the changelist and macro key notation. Pure, no editor API.

Marks (``:help mark-motions``): ``a``-``z`` belong to a buffer, ``A``-``Z`` name a buffer and
a position (they jump between files); special marks: ``'`` / ````` (the position before the
latest jump), ``.`` (the latest change), ``^`` (where insert mode was left), ``[`` / ``]``
(the start / end of the latest changed text), ``<`` / ``>`` (the latest visual selection).

Positions are ``(line, column)``. Edits move them like Vim does (:func:`shift`): lines after
an edit move with the line count; a mark on a deleted line is deleted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

Pos = tuple[int, int]
Spot = tuple[str, Pos]  # (buffer key, position)

LOCAL = frozenset("abcdefghijklmnopqrstuvwxyz'.^[]")
GLOBAL = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
SETTABLE = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ'`[]<>")
JUMP_MAX = 100
CHANGE_MAX = 100


@dataclass(frozen=True)
class Edit:
    """One replace in a buffer, in lines: ``first`` to ``last`` were touched, the line count
    changed by ``delta``; ``whole`` when only whole lines ``first`` .. ``last - 1`` went."""

    first: int
    last: int
    delta: int
    whole: bool


def shift(p: Pos, e: Edit) -> Pos | None:
    """``p`` after the edit ``e``; None when its line was deleted."""
    line, col = p
    if e.whole:
        if e.first <= line < e.last:
            return None
        return (line + e.delta, col) if line >= e.last else p
    if line > e.last:
        return line + e.delta, col
    if e.first < line <= e.last and e.delta < 0:
        return e.first, col
    return p


@dataclass
class Marks:
    """What one buffer keeps: its marks and its changelist."""

    local: dict[str, Pos] = field(default_factory=dict)
    changes: list[Pos] = field(default_factory=list)
    change_index: int = 0  # == len(changes): not walking it

    def adjust(self, e: Edit) -> None:
        for name, p in list(self.local.items()):
            moved = shift(p, e)
            if moved is None:
                del self.local[name]
            else:
                self.local[name] = moved
        kept = [q for q in (shift(p, e) for p in self.changes) if q is not None]
        self.changes = kept
        self.change_index = min(self.change_index, len(kept))

    def note_change(self, p: Pos) -> None:
        """A change at ``p``: the ``.`` mark and a changelist entry (one per line in a row)."""
        self.local["."] = p
        if self.changes and self.changes[-1][0] == p[0]:
            self.changes[-1] = p
        else:
            self.changes.append(p)
            del self.changes[:-CHANGE_MAX]
        self.change_index = len(self.changes)

    def walk_changes(self, n: int) -> Pos | None:
        """``g;`` (``n`` < 0) / ``g,`` (``n`` > 0)."""
        target = self.change_index + n
        if not self.changes or not 0 <= target < len(self.changes):
            return None
        self.change_index = target
        return self.changes[target]


@dataclass
class JumpList:
    """``<C-o>`` / ``<C-i>``: positions before jumps, in every buffer."""

    spots: list[Spot] = field(default_factory=list)
    index: int = 0  # == len(spots): at the newest end

    def _add(self, spot: Spot) -> None:
        self.spots = [s for s in self.spots if not (s[0] == spot[0] and s[1][0] == spot[1][0])]
        self.spots.append(spot)
        del self.spots[:-JUMP_MAX]

    def push(self, spot: Spot) -> None:
        """A jump from ``spot``."""
        self._add(spot)
        self.index = len(self.spots)

    def older(self, here: Spot, n: int = 1) -> Spot | None:
        if self.index >= len(self.spots):  # leaving the newest end: remember where we are
            self._add(here)
            self.index = len(self.spots) - 1
        target = self.index - n
        if target < 0:
            return None
        self.index = target
        return self.spots[target]

    def newer(self, n: int = 1) -> Spot | None:
        target = self.index + n
        if target >= len(self.spots):
            return None
        self.index = target
        return self.spots[target]

    def adjust(self, key: str, e: Edit) -> None:
        kept: list[Spot] = []
        for k, p in self.spots:
            moved = shift(p, e) if k == key else p
            if moved is not None:
                kept.append((k, moved))
        self.spots = kept
        self.index = min(self.index, len(kept))

    def rekey(self, old: str, new: str) -> None:
        self.spots = [(new if k == old else k, p) for k, p in self.spots]


# -- macros -----------------------------------------------------------------------------------
_TOKEN = re.compile(r"<lt>|<(?:[CSM]-)?[A-Za-z0-9\[\]]+>")


def keys_to_text(keys: list[str]) -> str:
    """Recorded keys → register text in Vim notation (``ihi<Esc>``; ``<`` is ``<lt>``)."""
    return "".join("<lt>" if k == "<" else k for k in keys)


def text_to_keys(text: str) -> list[str]:
    """Register text → keys: ``<Esc>``-style names are one key, a line break is ``<CR>``."""
    out: list[str] = []
    i = 0
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    while i < len(text):
        m = _TOKEN.match(text, i) if text[i] == "<" else None
        if m is not None:
            out.append("<" if m.group() == "<lt>" else m.group())
            i = m.end()
            continue
        out.append("<CR>" if text[i] == "\n" else text[i])
        i += 1
    return out


def typed_keys(text: str) -> list[str]:
    """Text typed in insert mode → keys that type it again (line breaks as ``<CR>``)."""
    return ["<CR>" if ch == "\n" else ch for ch in text.replace("\r\n", "\n").replace("\r", "\n")]
