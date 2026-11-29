from __future__ import annotations

import pytest

from shared.formatkit import jsonc


def test_comments_and_trailing_commas() -> None:
    text = """\ufeff{
      // the interpreter
      "python": ".venv", /* inline */
      "list": [1, 2,],
      "url": "http://x//y", "s": "a /* not */ b, ]",
    }"""
    assert jsonc.loads(text) == {
        "python": ".venv",
        "list": [1, 2],
        "url": "http://x//y",
        "s": "a /* not */ b, ]",
    }


def test_escaped_quotes_in_strings() -> None:
    assert jsonc.loads(r'{"a": "say \"hi\" // ok"}') == {"a": 'say "hi" // ok'}


def test_broken_json_raises_value_error() -> None:
    with pytest.raises(ValueError):
        jsonc.loads("{nope")
