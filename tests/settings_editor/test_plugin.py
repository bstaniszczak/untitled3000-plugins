"""The plugin against fakes of plugin API 1.6: the page's messages, the writes, the layers."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from settings_editor import main as plugin
from tests.fakes import FakeContext, FakeSettingInfo, FakeWindow

from .fakes_se import SeContext, start


def ready(ctx: SeContext) -> None:
    ctx.pane.send({"kind": "ready"})


def post_edit(ctx: SeContext, rid: int, key: str, scope: str = "user", **kw: Any) -> None:
    ctx.pane.send({"kind": "edit", "rid": rid, "key": key, "scope": scope, **kw})


def edit(ctx: SeContext, rid: int, key: str, **kw: Any) -> dict[str, Any]:
    post_edit(ctx, rid, key, **kw)
    return ctx.pane.of("result")[-1]


def test_open_shows_and_focuses_the_pane() -> None:
    ctx = start()
    assert "settings_editor.open" in ctx.commands.registered
    assert (
        ctx.commands.registered["settings_editor.open"].title == "Preferences: Open Settings Editor"
    )
    ctx.run_command("settings_editor.open", None)  # type: ignore[arg-type]
    assert ctx.pane.focused == 1


def test_ready_sends_the_schema_and_every_settings_layers() -> None:
    ctx = start(own={"editor.font_size": 18})
    ready(ctx)
    init = ctx.pane.of("init")[0]
    assert [e["key"] for e in init["entries"]] == [
        "editor.font_size",
        "editor.word_wrap",
        "editor.rulers",
        "files.encoding",
        "files.trim_ratio",
        "lsp.servers",
        "hello.greeting",
    ]
    servers = next(e for e in init["entries"] if e["key"] == "lsp.servers")
    assert servers["machine"] is True and servers["docs"] == {
        "pyright.command": "The program to start"
    }
    assert init["env"] == {"project_open": False, "project_name": "", "trusted": True}
    layers = ctx.pane.of("layers")[0]["layers"]
    assert len(layers) == 7  # one batched message for all keys
    assert layers["editor.font_size"]["user"] == {"set": True, "value": 18, "origin": "user"}
    assert layers["editor.word_wrap"]["user"] == {"set": False, "value": False, "origin": "default"}
    assert layers["editor.word_wrap"]["project"] == {
        "set": False,
        "value": False,
        "origin": "default",
    }
    assert layers["editor.word_wrap"]["default"] is False


def test_inspect_of_all_keys_is_fast_for_a_big_schema() -> None:
    big = [FakeSettingInfo(f"ns{i // 20}.key{i}", i, "integer", f"setting {i}") for i in range(800)]
    ctx = start(schema=big)
    t0 = time.perf_counter()
    ready(ctx)
    assert time.perf_counter() - t0 < 1.0
    assert len(ctx.pane.of("layers")[0]["layers"]) == 800
    assert len(ctx.settings.inspected) == 801  # all of them, and one probe of the permission
    ctx.settings.inspected.clear()
    ctx.pane.send({"kind": "inspect", "keys": ["ns0.key3", "nope", 5]})
    assert ctx.settings.inspected == ["ns0.key3"]  # a group's keys only, unknown ones skipped


def test_env_reports_the_project_and_trust(tmp_path: Path) -> None:
    ctx = start(root=tmp_path / "proj", trusted=False)
    ctx.pane.send({"kind": "env"})
    assert ctx.pane.of("env")[-1] == {
        "kind": "env",
        "project_open": True,
        "project_name": "proj",
        "trusted": False,
    }
    ctx.trusted = True
    ctx.events.emit(api.Event("trust_changed"))
    assert ctx.pane.of("env")[-1]["trusted"] is True


# -- writes ----------------------------------------------------------------------------------
def test_a_scalar_edit_writes_the_user_settings_and_answers_with_the_layers() -> None:
    ctx = start()
    ready(ctx)
    r = edit(ctx, 1, "editor.font_size", op="set", path=[], mode="text", raw="20")
    assert (r["ok"], r["rid"], r["key"], r["error"]) == (True, 1, "editor.font_size", None)
    assert ctx.settings.own == {"editor.font_size": 20}
    assert ctx.settings.write_log == [("set", "editor.font_size", 20, "user")]
    assert r["layers"]["user"] == {"set": True, "value": 20, "origin": "user"}


def test_a_bad_value_is_reported_and_nothing_is_written() -> None:
    ctx = start()
    ready(ctx)
    r = edit(ctx, 1, "editor.font_size", op="set", path=[], mode="text", raw="1.5")
    assert r["ok"] is False and "no fraction" in r["error"]
    assert ctx.settings.write_log == []
    r = edit(ctx, 2, "editor.rulers", op="set", path=[], mode="json", raw="{")
    assert "Not valid JSON" in r["error"]


def test_a_nested_edit_writes_the_whole_setting_from_the_scope_value() -> None:
    ctx = start()
    ready(ctx)
    # the scope has no value yet: the edit starts from the default
    r = edit(ctx, 1, "lsp.servers", op="set", path=["pyright", "command"], mode="text", raw="ty")
    assert r["ok"], r
    assert ctx.settings.own["lsp.servers"] == {"pyright": {"command": "ty", "args": ["--stdio"]}}
    edit(ctx, 2, "lsp.servers", op="add", path=["pyright"], name="env", raw='{"A": "1"}')
    edit(ctx, 3, "lsp.servers", op="remove", path=["pyright", "args", 0])
    assert ctx.settings.own["lsp.servers"] == {
        "pyright": {"command": "ty", "args": [], "env": {"A": "1"}}
    }
    edit(ctx, 4, "editor.rulers", op="add", path=[], raw="120")
    assert ctx.settings.own["editor.rulers"] == [80, 100, 120]


def test_the_project_scope_starts_from_the_user_value(tmp_path: Path) -> None:
    ctx = start(root=tmp_path, own={"editor.rulers": [72]})
    ready(ctx)
    ctx.pane.send(
        {
            "kind": "edit",
            "rid": 1,
            "key": "editor.rulers",
            "scope": "project",
            "op": "add",
            "path": [],
            "raw": "99",
        }
    )
    assert ctx.settings.project == {"editor.rulers": [72, 99]}
    assert ctx.settings.own == {"editor.rulers": [72]}


def test_both_slots_are_sent_and_edited_in_their_own_file(tmp_path: Path) -> None:
    ctx = start(root=tmp_path, own={"editor.font_size": 18}, project={"editor.font_size": 20})
    ready(ctx)
    layers = ctx.pane.of("layers")[0]["layers"]["editor.font_size"]
    assert layers["user"]["value"] == 18 and layers["project"]["value"] == 20
    assert layers["default"] == 14
    edit(ctx, 1, "editor.font_size", op="set", path=[], mode="text", raw="19")
    post_edit(ctx, 2, "editor.font_size", "project", op="set", path=[], mode="text", raw="21")
    r = ctx.pane.of("result")[-1]
    assert r["ok"] and r["layers"]["user"]["value"] == 19 and r["layers"]["project"]["value"] == 21
    assert ctx.settings.own == {"editor.font_size": 19}
    assert ctx.settings.project == {"editor.font_size": 21}
    post_edit(ctx, 3, "editor.font_size", "project", op="reset")
    assert ctx.settings.project == {} and ctx.settings.own == {"editor.font_size": 19}


def test_reset_unsets_and_restore_undoes_it() -> None:
    ctx = start(own={"editor.font_size": 18})
    ready(ctx)
    r = edit(ctx, 1, "editor.font_size", op="reset")
    assert r["ok"] and ctx.settings.own == {}
    r = edit(ctx, 2, "editor.font_size", op="restore", snapshot={"set": True, "value": 18})
    assert r["ok"] and ctx.settings.own == {"editor.font_size": 18}
    r = edit(ctx, 3, "editor.font_size", op="restore", snapshot={"set": False, "value": 14})
    assert r["ok"] and ctx.settings.own == {}


def test_a_project_write_without_a_project_says_so() -> None:
    ctx = start()
    ready(ctx)
    post_edit(ctx, 1, "editor.font_size", "project", op="reset")
    r = ctx.pane.of("result")[-1]
    assert r["ok"] is False and "folder" in r["error"]


def test_the_editors_refusal_is_shown(tmp_path: Path) -> None:
    ctx = start(root=tmp_path, trusted=False)
    ready(ctx)
    ctx.pane.send(
        {
            "kind": "edit",
            "rid": 1,
            "key": "lsp.servers",
            "scope": "project",
            "op": "set",
            "path": [],
            "mode": "json",
            "raw": '{"y": {"command": "y"}}',
        }
    )
    r = ctx.pane.of("result")[-1]
    assert r["ok"] is False and "lsp.servers" in r["error"] and "not trusted" in r["error"]
    assert ctx.settings.project == {}
    # the refusal names the held-back parts; an object with a command is refused, unset is not
    ctx.pane.send(
        {
            "kind": "edit",
            "rid": 2,
            "key": "lsp.servers",
            "scope": "project",
            "op": "set",
            "path": [],
            "mode": "json",
            "raw": '{"x": {"command": "x"}}',
        }
    )
    assert "lsp.servers.x.command" in ctx.pane.of("result")[-1]["error"]
    post_edit(ctx, 3, "lsp.servers", "project", op="reset")
    assert ctx.pane.of("result")[-1]["ok"] is True


def test_a_missing_permission_is_shown() -> None:
    ctx = start(permissions=[])
    ready(ctx)
    r = edit(ctx, 1, "editor.font_size", op="set", path=[], mode="text", raw="20")
    assert r["ok"] is False and "settings.write_any" in r["error"]
    ctx.pane.of("init").clear()
    ready(ctx)
    assert "settings.write_any" in ctx.pane.of("init")[-1]["denied"]
    assert ctx.pane.of("layers")[-1]["layers"] == {}  # every inspect was refused


def test_with_the_permission_nothing_is_denied() -> None:
    ctx = start()
    ready(ctx)
    assert ctx.pane.of("init")[0]["denied"] is None


def test_the_editors_type_error_is_shown_as_it_is() -> None:
    ctx = start()
    ready(ctx)
    # an editor setting of the string type refuses a number: the plugin's own check says so
    r = edit(ctx, 1, "files.encoding", op="set", path=[], mode="json", raw="5")
    assert r["ok"] is False and "string" in r["error"]
    assert ctx.settings.write_log == []


def test_unknown_keys_and_scopes_are_refused() -> None:
    ctx = start()
    ready(ctx)
    assert edit(ctx, 1, "no.such", op="reset")["ok"] is False
    post_edit(ctx, 2, "editor.font_size", "machine", op="reset")
    assert ctx.pane.of("result")[-1]["ok"] is False


def test_edits_of_one_key_are_computed_one_after_another() -> None:
    ctx = start()
    ready(ctx)
    ctx.settings.manual = True
    post_edit(ctx, 1, "editor.rulers", op="add", path=[], raw="1")
    post_edit(ctx, 2, "editor.rulers", op="add", path=[], raw="2")
    assert len(ctx.settings.pending_writes) == 1  # the second waits for the first
    ctx.settings.release()
    assert ctx.pane.of("result")[0]["ok"] is True
    ctx.settings.release()
    assert ctx.settings.own["editor.rulers"] == [80, 100, 1, 2]  # the second saw the first
    assert [r["rid"] for r in ctx.pane.of("result")] == [1, 2]


def test_a_failed_write_is_reported_and_the_next_one_still_runs() -> None:
    ctx = start()
    ready(ctx)
    ctx.settings.manual = True
    post_edit(ctx, 1, "files.encoding", op="set", path=[], mode="text", raw="a")
    post_edit(ctx, 2, "files.encoding", op="set", path=[], mode="text", raw="b")
    ctx.settings.release(OSError("disk full"))
    first = ctx.pane.of("result")[0]
    assert first["ok"] is False and first["error"] == "disk full"
    ctx.settings.release()
    assert ctx.settings.own == {"files.encoding": "b"}


def test_other_keys_are_written_in_parallel() -> None:
    ctx = start()
    ready(ctx)
    ctx.settings.manual = True
    post_edit(ctx, 1, "files.encoding", op="set", path=[], mode="text", raw="a")
    post_edit(ctx, 2, "hello.greeting", op="set", path=[], mode="text", raw="b")
    assert len(ctx.settings.pending_writes) == 2


# -- events and logging ----------------------------------------------------------------------
def test_settings_changed_sends_the_layers_of_those_keys() -> None:
    ctx = start()
    ready(ctx)
    ctx.settings.own["files.encoding"] = "latin-1"
    ctx.events.emit(api.Event("settings_changed", keys=frozenset({"files.encoding", "other.key"})))
    msg = ctx.pane.of("layers")[-1]["layers"]
    assert list(msg) == ["files.encoding"] and msg["files.encoding"]["user"]["value"] == "latin-1"
    ctx.events.emit(api.Event("settings_changed", keys=frozenset()))  # unknown: everything
    assert len(ctx.pane.of("layers")[-1]["layers"]) == 7


def test_settings_changed_before_the_page_is_ready_posts_nothing() -> None:
    ctx = start()
    ctx.events.emit(api.Event("settings_changed", keys=frozenset({"files.encoding"})))
    assert ctx.pane.posted == []


def test_the_log_never_holds_setting_values() -> None:
    ctx = start(own={"files.encoding": "SECRET-VALUE"})
    ready(ctx)
    edit(ctx, 1, "files.encoding", op="set", path=[], mode="text", raw="SECRET-VALUE-2")
    edit(ctx, 2, "files.encoding", op="set", path=[], mode="json", raw="SECRET {")
    ctx.pane.send({"kind": "edit", "rid": 3, "key": 5})
    ctx.pane.send("not a dict")
    assert "SECRET" not in ctx.log.text()


# -- older editors ---------------------------------------------------------------------------
class OldSettings:
    """Settings of an editor before plugin API 1.6: no ``schema``."""

    def __init__(self, real: Any) -> None:
        self._real = real

    def __getattr__(self, name: str) -> Any:
        if name == "schema":
            raise AttributeError(name)
        return getattr(self._real, name)


class OldContext(FakeContext):
    @property
    def settings(self) -> Any:  # type: ignore[override]
        return OldSettings(super().settings)

    def web_pane(self, pane_id: str, **kwargs: Any) -> api.WebSurface:
        raise AssertionError("an old editor must not get a pane")


def test_an_older_editor_gets_a_message_and_nothing_else() -> None:
    window = FakeWindow()
    ctx = OldContext("settings_editor", window)
    plugin.activate(ctx)
    assert list(ctx.commands.registered) == ["settings_editor.open"]
    assert ctx.events.handlers == []
    ctx.run_command("settings_editor.open", None)  # type: ignore[arg-type]
    assert window.errors == [plugin.TOO_OLD] and "0.8.0" in plugin.TOO_OLD


@pytest.fixture(autouse=True)
def _reset() -> Any:
    yield
    plugin.deactivate()
