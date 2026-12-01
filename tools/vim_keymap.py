"""Generate ``contributes.keymap`` of ``vim/plugin.json``.

Every key Vim handles outside insert mode is bound to ``vim.feed`` with the raw editor key
as its argument; ``when`` clauses use the context keys the plugin provides (``vim.on``,
``vim.mode``, ``vim.mac``, ``vim.ctrl.<letter>``; in insert mode ``vim.ictrl.<letter>``)::

    uv run python tools/vim_keymap.py          # rewrite the manifest's key map
    uv run python tools/vim_keymap.py --check  # exit 1 if it is out of date (also a test)
"""

from __future__ import annotations

import argparse
import json
import string
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "vim" / "plugin.json"

BASE = "editor_focus && vim.on"
NOT_INSERT = f"{BASE} && vim.mode != 'insert'"
INSERT = f"{BASE} && vim.mode == 'insert'"

PUNCT = ["`", "-", "=", "[", "]", "\\", ";", "'", ",", ".", "/"]
SHIFTED = ["~", "!", "@", "#", "$", "%", "^", "&", "*", "(", ")", "_", "+",
           "{", "}", "|", ":", '"', "<", ">", "?"]  # fmt: skip
NAMED = ["space", "enter", "backspace", "tab", "escape", "delete", "up", "down", "left",
         "right", "home", "end", "pageup", "pagedown"]  # fmt: skip
# Ctrl keys used in insert mode (each gated by vim.ictrl.<letter>: fewer are on by default)
INSERT_CTRL = "cowuhtdnpeyrav"


def feed(keys: str, when: str) -> dict[str, Any]:
    return {"keys": [keys], "command": "vim.feed", "args": {"key": keys}, "when": when}


def ctrl_pair(letter: str, base_when: str, gate_key: str = "vim.ctrl") -> list[dict[str, Any]]:
    """``ctrl+x`` (Windows / Linux) and ``super+x`` (macOS: the physical Control key)."""
    gate = f"{gate_key}.{letter}"
    return [
        feed(f"ctrl+{letter}", f"{base_when} && !vim.mac && {gate}"),
        feed(f"super+{letter}", f"{base_when} && vim.mac && {gate}"),
    ]


def keymap() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    plain = [*string.ascii_lowercase, *string.digits, *PUNCT, *NAMED]
    for k in plain:
        out.append(feed(k, NOT_INSERT))
    for k in [*string.ascii_lowercase, *string.digits, *PUNCT, *NAMED]:
        out.append(feed(f"shift+{k}", NOT_INSERT))
    # a platform / layout that reports the shifted character itself
    for ch in SHIFTED:
        out.append(feed(f"shift+{ch}", NOT_INSERT))
    for letter in string.ascii_lowercase:
        out.extend(ctrl_pair(letter, NOT_INSERT))
    # Ctrl-[ = Esc in every mode
    out.append(feed("ctrl+[", f"{BASE} && !vim.mac"))
    out.append(feed("super+[", f"{BASE} && vim.mac"))
    # insert mode: Esc leaves (a completion list closes first), a few Ctrl keys
    out.append(feed("escape", f"{INSERT} && !completion_visible"))
    for letter in INSERT_CTRL:
        out.extend(ctrl_pair(letter, INSERT, "vim.ictrl"))
    return out


def render(manifest: dict[str, Any]) -> str:
    manifest = dict(manifest)
    contributes = dict(manifest.get("contributes", {}))
    contributes["keymap"] = keymap()
    manifest["contributes"] = contributes
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    current = MANIFEST.read_text(encoding="utf-8")
    wanted = render(json.loads(current))
    if args.check:
        if current != wanted:
            print("vim/plugin.json: key map out of date (run tools/vim_keymap.py)")
            return 1
        return 0
    MANIFEST.write_text(wanted, encoding="utf-8")
    print(f"vim/plugin.json: {len(keymap())} key bindings")
    return 0


if __name__ == "__main__":
    sys.exit(main())
