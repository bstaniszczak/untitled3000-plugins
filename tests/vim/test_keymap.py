"""The generated key map is up to date and every binding's key translates."""

from __future__ import annotations

import json

from tools import vim_keymap as gen_keymap
from vim.engine.keys import translate


def test_keymap_is_generated() -> None:
    current = gen_keymap.MANIFEST.read_text(encoding="utf-8")
    assert current == gen_keymap.render(json.loads(current)), "run tools/vim_keymap.py"


def test_every_bound_key_translates() -> None:
    for b in gen_keymap.keymap():
        key = b["args"]["key"]
        mac = key.startswith("super+")
        assert translate(key, mac=mac) is not None, key
