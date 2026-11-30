"""The plugin glue: the manual command (API 1.1, and 1.0 without save participants) and the
save participant."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from untitled3000 import api

from black_format import main as black_main
from black_format.formatkit.plugin import FormatError, Formatter, apply_text
from isort_format import main as isort_main
from tests.conftest import fake_tool
from tests.fakes import FakeContext, FakeView, FakeWindow, LegacyContext, SaveChain

CMD = "black_format.format_file"


def setup(mode: str, text: str, *, root: Path | None = None, path: Path | None = None, **settings):
    window = FakeWindow(root)
    ctx = FakeContext("black_format", window, {"tool_path": fake_tool(mode), **settings})
    black_main.activate(ctx)
    view = FakeView(text, path=path)
    return ctx, window, view


def test_activation_on_api_1_0_registers_the_command_only() -> None:
    ctx = LegacyContext("black_format", FakeWindow(), {"tool_path": fake_tool("format")})
    black_main.activate(ctx)
    assert ctx.chain.participants == []
    cmd = ctx.commands.registered[CMD]
    assert (cmd.kind, cmd.when) == ("text", "syntax == 'python'")
    assert "save participants" in ctx.log.text("info")


def test_command_formats_in_one_undo_step_touching_only_changed_lines() -> None:
    text = "import os\na=b\nkeep = 1\nc=d\n"
    ctx, window, view = setup("format", text)
    view.set_selections([(text.index("keep") + 2, text.index("keep") + 2)])
    ctx.run_command(CMD, view)
    assert view.text() == text  # nothing happens before the tool is back
    ctx.drain()
    assert view.text() == "import os\na = b\nkeep = 1\nc = d\n"
    assert view.edit_groups == 1
    assert view.edits_outside_group == 0
    assert [op[3] for op in view.ops] == ["c = d\n", "a = b\n"]  # last hunk first
    caret = view.selections()[0]
    assert caret.empty
    assert view.text()[caret.b - 2 : caret.b + 2] == "keep"
    assert window.statuses[-1] == "black: formatted (2 changes)"


def test_selections_follow_the_hunks() -> None:
    text = "a=b\nxyz\n"
    ctx, _, view = setup("format", text)
    view.set_selections([(4, 7), (2, 0)])  # "xyz" selected, a backwards selection on line 1
    ctx.run_command(CMD, view)
    ctx.drain()
    new = view.text()
    first, second = view.selections()
    assert new[first.begin : first.end] == "xyz"
    assert (second.a, second.b) == (new.index("b"), 0)


def test_typing_while_the_tool_runs_drops_the_result() -> None:
    ctx, window, view = setup("format", "a=b\n")
    ctx.run_command(CMD, view)
    view.type_text(0, "# typed\n")
    ctx.drain()
    assert view.text() == "# typed\na=b\n"
    assert view.ops == []
    assert "changed meanwhile" in window.statuses[-1]


def test_closed_tab_is_left_alone() -> None:
    ctx, window, view = setup("format", "a=b\n")
    ctx.run_command(CMD, view)
    view.close()
    ctx.drain()
    assert view.ops == []
    assert window.statuses == [] and window.errors == []


def test_second_run_cancels_the_first() -> None:
    ctx, _, view = setup("format", "a=b\n")
    ctx.run_command(CMD, view)
    ctx.run_command(CMD, view)
    first, second = ctx.pending
    assert first.task.cancelled and not second.task.cancelled
    ctx.drain()
    assert view.text() == "a = b\n"
    assert view.edit_groups == 1


def test_already_formatted() -> None:
    ctx, window, view = setup("echo", "a = b\n")
    ctx.run_command(CMD, view)
    ctx.drain()
    assert view.ops == []
    assert window.statuses[-1] == "black: already formatted"


def test_failure_reports_and_changes_nothing() -> None:
    ctx, window, view = setup("syntax", "x = (\n")
    ctx.run_command(CMD, view)
    ctx.drain()
    assert view.text() == "x = (\n" and view.ops == []
    assert window.errors == ["black: cannot parse the file (line 3, column 7) — not formatted"]
    assert "cannot parse" in ctx.log.text("warning")


def test_timeout_reports() -> None:
    ctx, window, view = setup("sleep", "x = 1\n", timeout_s=1)
    ctx.run_command(CMD, view)
    ctx.drain()
    assert view.ops == []
    assert "timed out" in window.errors[-1]


def test_not_a_python_file() -> None:
    ctx, window, _ = setup("format", "")
    view = FakeView("a=b", path=Path("notes.md"), syntax="markdown")
    ctx.run_command(CMD, view)
    assert ctx.pending == []
    assert window.statuses == ["black: not a Python file"]


def test_dispose_cancels_running_tasks() -> None:
    ctx, _, view = setup("format", "a=b\n")
    ctx.run_command(CMD, view)
    ctx.subscriptions.dispose_all()
    assert ctx.pending[0].task.cancelled
    assert CMD not in ctx.commands.registered
    ctx.drain()  # closes the cancelled coroutine
    assert view.ops == []


def test_apply_text_pure_insertion_uses_insert() -> None:
    view = FakeView("b\n")
    assert apply_text(view, "a\nb\n") == 1
    assert view.ops == [("insert", 0, 0, "a\n")]
    assert apply_text(view, "a\nb\n") == 0


# -- API 1.1: save participants ----------------------------------------------------------------
def will_save(name: str, text: str, syntax: str = "python") -> api.WillSave:
    return api.WillSave(FakeView(text), Path(name), text, syntax, "manual")


def test_participant_registered_with_order_and_language() -> None:
    chain = SaveChain()
    for name, module in (("black_format", black_main), ("isort_format", isort_main)):
        ctx = FakeContext(name, FakeWindow(), {"tool_path": fake_tool("echo")}, chain=chain)
        module.activate(ctx)
        assert "save participant registered" in ctx.log.text("info")
    assert sorted((p.plugin, p.order, p.languages) for p in chain.participants) == [
        ("black_format", 20, ("python",)),
        ("isort_format", 10, ("python",)),
    ]


def test_participant_off_by_setting_or_not_python() -> None:
    ctx = FakeContext(
        "black_format", FakeWindow(), {"tool_path": fake_tool("format"), "on_save": False}
    )
    formatter = Formatter(ctx, black_main.SPEC)
    assert formatter.will_save(will_save("a.py", "a=b\n")) is None
    ctx.settings.own["on_save"] = True
    assert formatter.will_save(will_save("a.md", "a=b\n", "markdown")) is None
    result = formatter.will_save(will_save("a.py", "a=b\n"))
    assert result is not None
    assert asyncio.run(result) == "a = b\n"  # type: ignore[arg-type]


def test_participant_failure_raises_for_the_editor_to_skip() -> None:
    chain = SaveChain()
    ctx = FakeContext("black_format", FakeWindow(), {"tool_path": fake_tool("syntax")}, chain=chain)
    black_main.activate(ctx)
    out = asyncio.run(chain.run("x = (\n", path=Path("a.py")))
    assert out == "x = (\n"
    [(plugin, why)] = chain.skipped
    assert plugin == "black_format"
    assert why.startswith(f"raised {FormatError.__name__}: black: cannot parse")


def test_unchanged_participant_returns_none() -> None:
    ctx = FakeContext("black_format", FakeWindow(), {"tool_path": fake_tool("echo")})
    formatter = Formatter(ctx, black_main.SPEC)
    result = formatter.will_save(will_save("a.py", "a = b\n"))
    assert result is not None
    assert asyncio.run(result) is None  # type: ignore[arg-type]


@pytest.mark.parametrize("first", ["black_format", "isort_format"])
def test_chain_order_is_isort_then_black_whatever_the_activation_order(first: str) -> None:
    chain = SaveChain()
    modules = {"black_format": black_main, "isort_format": isort_main}
    order = [first, *(n for n in modules if n != first)]
    for name in order:
        ctx = FakeContext(name, FakeWindow(), {"tool_path": fake_tool("args")}, chain=chain)
        modules[name].activate(ctx)
    ran = [p.plugin for p in sorted(chain.participants, key=lambda p: (p.order, p.plugin))]
    assert ran == ["isort_format", "black_format"]
