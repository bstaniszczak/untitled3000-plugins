"""Editor key strings → Vim key notation. Pure, no editor API.

The editor normalises keys as ``mod+mod+key`` (``core/keymap.py``): punctuation is written
**without** Shift (``shift+4`` is ``$`` on a US layout), letters lowercase (``shift+a``).
On macOS the editor's ``ctrl`` is Command and the physical Control key arrives as
``super``; Vim's ``<C-x>`` therefore comes in as ``super+x`` there.

Vim notation used inside the engine: printable characters as themselves (``$``, ``A``),
special keys as ``<Esc>``, ``<CR>``, ``<BS>``, ``<Tab>``, ``<Space>`` is just ``" "``,
control keys as ``<C-r>``.
"""

from __future__ import annotations

# unshifted key → shifted character (US layout)
US_SHIFTED: dict[str, str] = {
    "1": "!", "2": "@", "3": "#", "4": "$", "5": "%", "6": "^", "7": "&", "8": "*",
    "9": "(", "0": ")", "-": "_", "=": "+", "[": "{", "]": "}", "\\": "|", ";": ":",
    "'": '"', ",": "<", ".": ">", "/": "?", "`": "~",
}  # fmt: skip

LAYOUTS: dict[str, dict[str, str]] = {"us": US_SHIFTED}

# every shifted character of the layout (a key may already arrive shifted: ``shift+$``)
_SHIFTED_CHARS = frozenset(US_SHIFTED.values())

SPECIAL: dict[str, str] = {
    "escape": "<Esc>",
    "enter": "<CR>",
    "backspace": "<BS>",
    "tab": "<Tab>",
    "space": " ",
    "delete": "<Del>",
    "insert": "<Insert>",
    "home": "<Home>",
    "end": "<End>",
    "pageup": "<PageUp>",
    "pagedown": "<PageDown>",
    "up": "<Up>",
    "down": "<Down>",
    "left": "<Left>",
    "right": "<Right>",
}

PUNCTUATION = tuple(US_SHIFTED)  # the unshifted punctuation and digit keys


def translate(key: str, *, mac: bool = False, layout: dict[str, str] | None = None) -> str | None:
    """``shift+4`` → ``$``, ``ctrl+r`` → ``<C-r>`` (``super+r`` on macOS), ``escape`` →
    ``<Esc>``. None for combinations Vim has no name for here (e.g. ``ctrl+alt+x``)."""
    layout = layout or US_SHIFTED
    if key == "+":
        return "+"
    parts = key.split("+")
    if key.endswith("++"):
        parts = [*key[:-2].split("+"), "+"]
    *mods, main = parts
    mset = set(mods)
    ctrl_mod = "super" if mac else "ctrl"
    if "alt" in mset:
        return None
    if ctrl_mod in mset:
        mset.discard(ctrl_mod)
        if mset - {"shift"}:
            return None
        if main == "[":
            return "<Esc>"
        name = SPECIAL.get(main)
        if name is not None:
            return f"<C-{name.strip('<>') if name != ' ' else 'Space'}>"
        if len(main) == 1:
            return f"<C-{main.upper() if 'shift' in mset else main}>"
        return None
    if mset - {"shift"}:
        return None
    shift = "shift" in mset
    if main in SPECIAL:
        name = SPECIAL[main]
        if shift and name.startswith("<"):
            return f"<S-{name[1:-1]}>"
        return name
    if len(main) != 1:
        return None  # f1 … f24 and the rest: not used by Vim here
    if not shift:
        return main
    if main.isalpha():
        return main.upper()
    if main in layout:
        return layout[main]
    if main in _SHIFTED_CHARS:  # the platform already gave the shifted character
        return main
    return None
