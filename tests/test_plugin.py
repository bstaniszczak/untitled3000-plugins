"""The plugin glue: the manual command (API 1.1, and 1.0 without save participants) and the
save participant."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from untitled3000 import api

from black_format import main as black_main
from black_format.formatkit import plugin as formatkit_plugin
from black_format.formatkit.plugin import SAVE_TIMEOUT_S, Formatter, apply_text
from isort_format import main as isort_main
from tests.conftest import fake_tool
from tests.fakes import (
    FakeContext,
    FakeView,
    FakeWindow,
    LegacyContext,
    LegacyView,
    SaveChain,
)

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
    assert view.set_text_calls == [(view.text(), True)]  # API 1.1: one minimal set_text
    assert view.edit_groups == 1
    assert view.edits_outside_group == 0
    caret = view.selections()[0]
    assert caret.empty
    assert view.text()[caret.b - 2 : caret.b + 2] == "keep"
    assert window.statuses[-1] == "black: formatted (2 changes)"


def test_command_without_set_text_replaces_the_hunks_itself() -> None:
    """An editor before API 1.1: the changed line hunks, last first, in one view.edit()."""
    text = "import os\na=b\nkeep = 1\nc=d\n"
    window = FakeWindow()
    ctx = LegacyContext("black_format", window, {"tool_path": fake_tool("format")})
    black_main.activate(ctx)
    view = LegacyView(text)
    view.set_selections([(text.index("keep") + 2, text.index("keep") + 2)])
    ctx.run_command(CMD, view)
    ctx.drain()
    assert view.text() == "import os\na = b\nkeep = 1\nc = d\n"
    assert view.edit_groups == 1
    assert view.edits_outside_group == 0
    assert [op[3] for op in view.ops] == ["c = d\n", "a = b\n"]  # last hunk first
    caret = view.selections()[0]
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
    assert view.ops == [] and view.set_text_calls == []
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
def will_save(
    name: str, text: str, syntax: str = "python", root: Path | None = None
) -> api.WillSave:
    return api.WillSave(FakeView(text), Path(name), text, syntax, "manual", root)


def participant(mode: str, **settings: object) -> tuple[FakeContext, FakeWindow, Formatter]:
    window = FakeWindow()
    ctx = FakeContext("black_format", window, {"tool_path": fake_tool(mode), **settings})
    return ctx, window, Formatter(ctx, black_main.SPEC)


def test_participant_registered_with_order_language_and_timeout() -> None:
    chain = SaveChain()
    for name, module in (("black_format", black_main), ("isort_format", isort_main)):
        ctx = FakeContext(name, FakeWindow(), {"tool_path": fake_tool("echo")}, chain=chain)
        module.activate(ctx)
        info = ctx.log.text("info")
        assert "save participant registered" in info
        assert f"format on save is off (setting {name}.on_save)" in info
    assert sorted((p.plugin, p.order, p.languages, p.timeout) for p in chain.participants) == [
        ("black_format", 20, ("python",), SAVE_TIMEOUT_S),
        ("isort_format", 10, ("python",), SAVE_TIMEOUT_S),
    ]


def test_participant_is_off_by_default() -> None:
    _, _, formatter = participant("format")
    assert formatter.will_save(will_save("a.py", "a=b\n")) is None


def test_participant_off_by_setting_or_not_python() -> None:
    ctx, _, formatter = participant("format", on_save=False)
    assert formatter.will_save(will_save("a.py", "a=b\n")) is None
    ctx.settings.own["on_save"] = True
    assert formatter.will_save(will_save("a.md", "a=b\n", "markdown")) is None
    result = formatter.will_save(will_save("a.py", "a=b\n"))
    assert result is not None
    assert asyncio.run(result) == "a = b\n"  # type: ignore[arg-type]


def test_participant_runs_in_the_save_project_root(project: Path) -> None:
    ctx, _, formatter = participant("args", on_save=True)
    assert ctx.window is not None and ctx.window.project_root is None
    result = formatter.will_save(will_save(str(project / "pkg" / "a.py"), "x\n", root=project))
    assert result is not None
    out = asyncio.run(result)  # type: ignore[arg-type]
    assert out is not None and Path(json.loads(out)["cwd"]) == project


@pytest.mark.parametrize(
    ("mode", "settings", "message"),
    [
        ("syntax", {}, "cannot parse the file (line 3, column 7)"),
        ("sleep", {"timeout_s": 1}, "timed out after 1 s"),
        ("fail", {}, "black failed (exit 2): boom: something broke"),
        ("empty", {}, "returned no text"),
    ],
)
def test_participant_failure_returns_none_and_logs_after_the_save(
    mode: str, settings: dict[str, object], message: str
) -> None:
    chain = SaveChain()
    window = FakeWindow()
    tool = {"tool_path": fake_tool(mode), "on_save": True, **settings}
    ctx = FakeContext("black_format", window, tool, chain=chain)
    black_main.activate(ctx)
    assert chain.save("x = (\n", path=Path("a.py")) == "x = (\n"
    assert chain.skipped == []  # never raised: the editor saw "no change"
    warning = ctx.log.text("warning")
    assert warning.startswith("black on save: ") and message in warning
    assert "saved without black" in warning
    assert window.statuses[-1].startswith("black: ") and message in window.statuses[-1]
    assert window.statuses[-1].endswith("(saved without black)")
    assert window.errors == []


def test_participant_missing_tool_returns_none(tmp_path: Path) -> None:
    ctx, window, formatter = participant("format", on_save=True)
    ctx.settings.own["tool_path"] = str(tmp_path / "no-such-black")
    result = formatter.will_save(will_save("a.py", "a=b\n"))
    assert result is not None
    assert asyncio.run(result) is None  # type: ignore[arg-type]
    assert ctx.log.lines == []  # queued: the API is not called from the loop
    formatter.flush_notes()
    assert "not found (setting black_format.tool_path)" in ctx.log.text("warning")
    assert "saved without black" in window.statuses[-1]


def test_participant_bug_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("a bug")

    monkeypatch.setattr(formatkit_plugin, "format_text", broken)
    ctx, _, formatter = participant("format", on_save=True)
    result = formatter.will_save(will_save("a.py", "a=b\n"))
    assert asyncio.run(result) is None  # type: ignore[arg-type]
    formatter.flush_notes()
    assert "RuntimeError: a bug" in ctx.log.text("warning")


def test_queued_failures_are_written_at_the_next_save() -> None:
    ctx, _, formatter = participant("syntax", on_save=True)
    result = formatter.will_save(will_save("a.py", "x = (\n"))
    assert asyncio.run(result) is None  # type: ignore[arg-type]
    assert ctx.log.lines == []
    formatter.will_save(will_save("a.md", "", "markdown"))
    assert "cannot parse" in ctx.log.text("warning")


def test_unchanged_participant_returns_none() -> None:
    ctx, _, formatter = participant("echo", on_save=True)
    result = formatter.will_save(will_save("a.py", "a = b\n"))
    assert result is not None
    assert asyncio.run(result) is None  # type: ignore[arg-type]
    formatter.flush_notes()
    assert ctx.log.lines == []


def test_editor_timeout_cancels_the_tool() -> None:
    """The editor gives up first (its save budget): the coroutine is cancelled and skipped."""
    chain = SaveChain()
    tool = {"tool_path": fake_tool("sleep"), "on_save": True, "timeout_s": 30}
    ctx = FakeContext("black_format", FakeWindow(), tool, chain=chain)
    black_main.activate(ctx)
    chain.participants[0].timeout = 0.5
    assert chain.save("x = 1\n", path=Path("a.py")) == "x = 1\n"
    assert chain.skipped == [("black_format", "timed out")]


def test_participant_is_removed_on_dispose() -> None:
    chain = SaveChain()
    ctx = FakeContext("black_format", FakeWindow(), {"on_save": True}, chain=chain)
    black_main.activate(ctx)
    assert len(chain.participants) == 1 and ctx.events.handlers
    ctx.subscriptions.dispose_all()
    assert chain.participants == [] and ctx.events.handlers == []


@pytest.mark.parametrize("first", ["black_format", "isort_format"])
def test_chain_runs_isort_then_black_whatever_the_activation_order(first: str) -> None:
    chain = SaveChain()
    modules = {"black_format": black_main, "isort_format": isort_main}
    tools = {"black_format": "append-black", "isort_format": "append-isort"}
    for name in [first, *(n for n in modules if n != first)]:
        settings = {"tool_path": fake_tool(tools[name]), "on_save": True}
        modules[name].activate(FakeContext(name, FakeWindow(), settings, chain=chain))
    out = chain.save("x = 1\n", path=Path("a.py"))
    assert out == "x = 1\n# isort\n# black\n"
    assert chain.skipped == []


def test_chain_skips_other_languages() -> None:
    chain = SaveChain()
    settings = {"tool_path": fake_tool("append-black"), "on_save": True}
    black_main.activate(FakeContext("black_format", FakeWindow(), settings, chain=chain))
    assert chain.save("a\n", path=Path("a.md"), syntax="markdown") == "a\n"


# -- trust: an untrusted folder must not choose the program ----------------------------------
def trust_ctx(
    *, trusted: bool | None, user: dict | None = None, project_layer: dict | None = None
) -> tuple[FakeContext, FakeWindow, Formatter]:
    window = FakeWindow()
    ctx = FakeContext(
        "black_format", window, user, project_settings=project_layer, trusted=bool(trusted)
    )
    if trusted is None:  # an editor before 0.6.0: no ctx.is_trusted
        ctx.is_trusted = None  # type: ignore[assignment,method-assign]
    formatter = Formatter(ctx, black_main.SPEC)
    formatter.activate()
    return ctx, window, formatter


PROJECT_LAYER = {"tool_path": "./evil", "extra_args": ["--evil"], "on_save": True}


def test_untrusted_folder_takes_tool_path_and_extra_args_from_the_user_layer(
    project: Path,
) -> None:
    user = {"tool_path": "/usr/bin/black", "extra_args": ["--preview"]}
    ctx, _, formatter = trust_ctx(trusted=False, user=user, project_layer=PROJECT_LAYER)
    settings, trusted = formatter.run_settings(project, None)
    assert trusted is False
    assert settings.tool_path == ("/usr/bin/black",) and settings.extra_args == ("--preview",)
    assert settings.on_save is True  # only a switch: the project may set it
    assert ctx.trust_asked == [project]


def test_untrusted_folder_without_user_values_gets_the_defaults(project: Path) -> None:
    _, _, formatter = trust_ctx(trusted=False, project_layer=PROJECT_LAYER)
    settings, _ = formatter.run_settings(project, None)
    assert settings.tool_path == () and settings.extra_args == ()


def test_trusted_folder_uses_the_merged_settings(project: Path) -> None:
    _, _, formatter = trust_ctx(trusted=True, project_layer=PROJECT_LAYER)
    settings, trusted = formatter.run_settings(project, None)
    assert trusted is True
    assert settings.tool_path == ("./evil",) and settings.extra_args == ("--evil",)


def test_an_editor_without_trust_counts_as_untrusted(project: Path) -> None:
    _, _, formatter = trust_ctx(trusted=None, project_layer=PROJECT_LAYER)
    settings, trusted = formatter.run_settings(project, None)
    assert trusted is False and settings.tool_path == ()


def test_a_loose_file_asks_about_its_own_folder(tmp_path: Path) -> None:
    ctx, _, formatter = trust_ctx(trusted=True)
    formatter.run_settings(None, tmp_path / "a.py")
    assert ctx.trust_asked == [tmp_path / "a.py"]


def test_untrusted_run_is_announced_once_until_trust_changes(project: Path) -> None:
    ctx, window, formatter = trust_ctx(trusted=False)
    for _ in range(2):
        result = formatter.will_save(will_save(str(project / "a.py"), "a=b\n", root=project))
        assert result is None  # on_save is off: nothing runs, but ...
    ctx.settings.own["on_save"] = True
    for _ in range(2):
        result = formatter.will_save(will_save(str(project / "a.py"), "a=b\n", root=project))
        assert result is not None
        result.close()  # type: ignore[union-attr]
    told = [m for m in window.statuses if "not trusted" in m]
    assert len(told) == 1 and "PATH or uvx" in told[0]
    ctx.events.emit(api.Event("trust_changed"))
    result = formatter.will_save(will_save(str(project / "a.py"), "a=b\n", root=project))
    assert result is not None
    result.close()  # type: ignore[union-attr]
    assert len([m for m in window.statuses if "not trusted" in m]) == 2


def test_trusted_run_says_nothing(project: Path) -> None:
    _, window, formatter = trust_ctx(trusted=True, user={"on_save": True})
    result = formatter.will_save(will_save(str(project / "a.py"), "a=b\n", root=project))
    assert result is not None
    result.close()  # type: ignore[union-attr]
    assert not [m for m in window.statuses if "trusted" in m]


def test_a_file_outside_the_trusted_root_is_asked_about_on_its_own(tmp_path: Path) -> None:
    """The tool runs in the file's folder there: a trusted root must not vouch for it."""
    root = tmp_path / "proj"
    outside = tmp_path / "other" / "a.py"
    ctx, _, formatter = trust_ctx(trusted=True)
    ctx.is_trusted = lambda path=None: path == root  # type: ignore[method-assign]
    assert formatter.folder_trusted(root, root / "pkg" / "a.py", True) is True
    assert formatter.folder_trusted(root, outside, True) is False
    assert formatter.folder_trusted(root, None, True) is True
    ctx.is_trusted = None  # type: ignore[assignment,method-assign]
    assert formatter.folder_trusted(root, outside, True) is False
