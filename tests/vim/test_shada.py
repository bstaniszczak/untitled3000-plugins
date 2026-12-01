"""What is remembered between sessions (``vim/engine/shada.py``)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.vim.test_grammar import run
from vim.engine import shada
from vim.engine.core import Engine, Register, Shared


def session() -> Shared:
    eng = Engine()
    eng.buffer_key = "/f"
    run("|one\ntwo", '"ayiwjyy/tw<CR>:s/t/T/<CR>mA', eng)
    eng.shared.global_marks["B"] = ("#3", (0, 0))  # an untitled tab
    eng.registers.regs["+"] = Register("clip")
    eng.registers.regs["b"] = Register("x" * (shada.MAX_REGISTER + 1))
    return eng.shared


def test_round_trip() -> None:
    old = session()
    data = json.loads(json.dumps(shada.dump(old)))  # it is plain JSON data
    new = Shared()
    shada.load(new, data)
    assert new.registers.regs["a"] == Register("one")
    assert new.registers.regs["0"] == old.registers.regs["0"]
    assert "+" not in new.registers.regs and "b" not in new.registers.regs
    assert new.search_history == ["tw"]
    assert new.ex_history == ["s/t/T/"]
    assert new.last_search == old.last_search
    assert new.last_substitute == old.last_substitute
    assert new.global_marks == {"A": old.global_marks["A"]}


def test_this_session_wins() -> None:
    data = shada.dump(session())
    new = Shared()
    new.registers.regs["a"] = Register("new")
    new.ex_history.append("w")
    new.ex_history.append("s/t/T/")
    shada.load(new, data)
    assert new.registers.regs["a"] == Register("new")
    assert new.ex_history == ["w", "s/t/T/"]  # stored entries go before, no duplicates


def test_history_is_capped() -> None:
    old = Shared()
    old.ex_history[:] = [str(i) for i in range(150)]
    data = shada.dump(old)
    assert len(data["ex_history"]) == shada.MAX_HISTORY
    new = Shared()
    new.ex_history.append("now")
    shada.load(new, data)
    assert len(new.ex_history) == shada.MAX_HISTORY and new.ex_history[-1] == "now"


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {"version": 99, "registers": {"a": ["x", False, False]}},
        {"version": 1, "registers": {"a": ["x", "no", False], "+": ["x", False, False]}},
        {"version": 1, "registers": [1]},
        {"version": 1, "marks": {"a": ["/f", 0, 0], "B": ["/f", -1, 0], "C": ["", 0, 0]}},
        {"version": 1, "marks": {"D": ["/f", True, 0]}},
        {"version": 1, "ex_history": [1, None, ""], "last_search": ["x"]},
        {"version": 1, "last_substitute": ["a", "b"]},
    ],
)
def test_malformed_data_is_skipped(data: Any) -> None:
    new = Shared()
    shada.load(new, data)
    assert new.registers.regs == {}
    assert new.global_marks == {} and new.ex_history == []
    assert new.last_search is None and new.last_substitute is None
