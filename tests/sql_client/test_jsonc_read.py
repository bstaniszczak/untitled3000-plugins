"""The plugin's JSONC reader: comments, trailing commas, dotted keys, errors."""

from __future__ import annotations

import pytest

from sql_client import jsonc


def test_comments_trailing_commas_and_strings() -> None:
    text = """\ufeff{
      // a comment
      "a": [1, 2,], /* block
      over lines */ "s": "http://x//y /* not */ , ]",
    }"""
    assert jsonc.loads(text) == {"a": [1, 2], "s": "http://x//y /* not */ , ]"}
    assert jsonc.loads("  // only a comment\n") is None


def test_get_reads_every_spelling_the_last_wins() -> None:
    text = """{
      "sql_client": {"connections": [1]},
      "sql_client.connections": [2]
    }"""
    assert jsonc.get(text, ("sql_client", "connections")) == [2]
    project = '{"settings": {"sql_client.connections": [{"name": "x"}]}}'
    assert jsonc.get(project, ("settings", "sql_client", "connections")) == [{"name": "x"}]
    assert jsonc.get(project, ("settings", "other")) is None
    assert jsonc.get("[1]", ("a",)) is None


def test_errors_say_where() -> None:
    with pytest.raises(jsonc.JsoncError) as e:
        jsonc.get('{\n  // x\n  "a": [}\n', ("a",))
    assert e.value.line == 3
