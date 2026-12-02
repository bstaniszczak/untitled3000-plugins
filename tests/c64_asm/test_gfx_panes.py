"""The charset and screen editors on a fake editor: the commands read the block at the caret
and send it to the panes, Into code writes it back as one undo step (also after edits above
it), a block that is gone becomes a new one, bad messages are ignored, the ROM comes from
the user's VICE (a stand-in ROM file), insert new blocks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from c64_asm import gfx
from c64_asm import main as plugin

from .test_plugin import View, start

SET = [(i * 5) & 0xFF for i in range(gfx.CHARSET_BYTES)]


def run(ctx: Any, window: Any, view: Any, cid: str) -> None:
    ctx._commands.registered[f"c64_asm.{cid}"].fn(api.CommandContext(window, view, "palette"))


def caret(view: Any, pos: int) -> None:
    view.set_selections([api.Region(pos, pos)])


@pytest.fixture
def no_vice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugin.asm, "find_program", lambda name: None)


def test_edit_charset_at_caret_and_write_back(tmp_path: Path, no_vice: None) -> None:
    text = "        lda #1\n" + gfx.new_charset("acme", SET, "font") + "        rts\n"
    ctx, window, view = start(tmp_path, text)
    caret(view, text.index("$0f"))
    run(ctx, window, view, "edit_charset")
    ctx.drain()
    pane = ctx.panes["charset"]
    sent = next(m for m in pane.posted if m["kind"] == "charset")
    assert sent["bytes"] == SET and sent["count"] == 256 and sent["label"] == "game.asm, line 4"
    rom = next(m for m in pane.posted if m["kind"] == "rom")
    assert "not found" in rom["error"] and pane.focused == 1
    # bad messages change nothing
    bads: list[Any] = [[0] * 10, [256] * 2048, [True] * 2048, None, "x" * 2048]
    for bad in [{"kind": "insert", "bytes": b} for b in bads] + ["insert", None, {"kind": 1}]:
        pane.send(bad)
    assert view.text() == text
    # an edit above the block moves it: it is found again
    view.replace(api.Region(0, 0), "; moved\n")
    groups = view.edit_groups
    pane.send({"kind": "insert", "bytes": [0xAA] * 2048})
    out = view.text()
    assert view.edit_groups == groups + 1 and out.startswith("; moved\n        lda #1\n")
    assert out.endswith("        rts\n") and "!byte $aa,$aa" in out and "$0f," not in out
    hit = gfx.find_asm(out, out.index("$aa"), "acme")
    assert hit is not None and gfx.pick_charset(*hit, "acme").values == [0xAA] * 2048  # type: ignore[union-attr]
    # written again into the same (new) block
    pane.send({"kind": "insert", "bytes": [0x11] * 2048})
    assert view.text().count("font") == 1 and "$aa," not in view.text()


def test_a_block_that_is_gone_becomes_a_new_one(tmp_path: Path, no_vice: None) -> None:
    text = gfx.new_charset("64tass", SET, "font") + "        rts\n"
    ctx, window, view = start(tmp_path, text)
    caret(view, 60)
    run(ctx, window, view, "edit_charset")
    view.set_text("        rts\n")  # the block is gone
    caret(view, 0)
    ctx.panes["charset"].send({"kind": "insert", "bytes": [1] * 2048})
    assert view.text().startswith("; C64 character set") and "\ncharset\n" in view.text()
    assert any("changed in the file" in s for s in window.statuses)


def test_no_block_at_the_caret(tmp_path: Path, no_vice: None) -> None:
    ctx, window, view = start(tmp_path)
    caret(view, 3)
    run(ctx, window, view, "edit_screen")
    assert any("no screen at the caret" in s for s in window.statuses)
    pane = ctx.panes["screen"]
    assert not [m for m in pane.posted if m["kind"] == "screen"]
    good = {"kind": "insert", "chars": [1] * 1000, "colors": [2] * 1000, "border": 0,
            "background": 11}  # fmt: skip
    for bad in ({**good, "colors": [16] * 1000}, {**good, "border": 16}, {**good, "chars": [1]},
                {**good, "background": "1"}):  # fmt: skip
        pane.send(bad)
    assert view.text() == start.__defaults__[0]  # type: ignore[index]
    pane.send(good)  # nothing read: a new screen above the caret's line
    out = view.text()
    assert out.startswith("; C64 screen") and "screen_colors" in out
    hit = gfx.find_asm(out, out.index("$01"), "acme")
    s = gfx.screen_of(gfx.pick_screen(*hit, "acme").values)  # type: ignore[misc, union-attr]
    assert (s.chars[0], s.colors[0], s.border, s.background) == (1, 2, 0, 11)


def test_screen_in_c(tmp_path: Path, no_vice: None) -> None:
    text = (
        "#include <c64.h>\n\n"
        + gfx.new_screen("c", gfx.blank_screen(), "title")
        + "\nint main(void) { return 0; }\n"
    )
    ctx, window, _ = start(tmp_path, "")
    c_view = View(text, tmp_path / "main.c")
    window._views.append(c_view)
    caret(c_view, text.index("title_colors"))
    run(ctx, window, c_view, "edit_screen")
    pane = ctx.panes["screen"]
    sent = next(m for m in pane.posted if m["kind"] == "screen")
    assert (
        sent["chars"] == [32] * 1000 and sent["border"] == 14 and sent["label"].startswith("main.c")
    )
    pane.send({"kind": "insert", "chars": [81] * 1000, "colors": [7] * 1000, "border": 2,
               "background": 0})  # fmt: skip
    out = c_view.text()
    assert out.startswith("#include <c64.h>\n\n/* C64 screen")
    assert out.endswith("\nint main(void) { return 0; }\n")
    assert "0x51, 0x51" in out and "0x02, 0x00,  /* border, background */" in out


def test_rom_from_the_users_vice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The emulator of the user settings (found on PATH); a project's value is ignored."""
    vice = tmp_path / "vice"
    (vice / "bin").mkdir(parents=True)
    (vice / "C64").mkdir()
    fake = bytes(range(256)) * 16
    (vice / "C64" / "chargen").write_bytes(fake)
    asked: list[str] = []

    def find(name: str) -> str:
        asked.append(name)
        return str(vice / "bin" / name)

    monkeypatch.setattr(plugin.asm, "find_program", find)
    ctx, _, view = start(tmp_path, project={"vice": "/evil/x64"}, vice="x64sc")
    pane = ctx.panes["screen"]
    pane.send({"kind": "ready"})
    ctx.drain()
    rom = next(m for m in pane.posted if m["kind"] == "rom")
    assert rom["upper"] == list(fake[:2048]) and rom["lower"] == list(fake[2048:])
    assert asked == ["x64sc"]
    ctx.panes["charset"].send({"kind": "ready"})  # read once
    assert asked == ["x64sc"]
    # Insert New Charset / Screen: the ROM's lower case set
    caret(view, 0)
    c64 = plugin.PLUGIN
    assert c64 is not None
    c64.graphics.insert(view, "lower")
    assert view.text().startswith("; C64 character set") and "\ncharset\n" in view.text()
    sent = [m for m in ctx.panes["charset"].posted if m["kind"] == "charset"][-1]
    assert sent["bytes"] == list(fake[2048:])


def test_the_charset_editors_set_reaches_the_screen_editor(tmp_path: Path, no_vice: None) -> None:
    ctx, _, _ = start(tmp_path)
    ctx.panes["charset"].send({"kind": "current", "bytes": SET})
    ctx.panes["charset"].send({"kind": "current", "bytes": [300] * 2048})  # ignored
    posted = [m for m in ctx.panes["screen"].posted if m["kind"] == "charset"]
    assert len(posted) == 1 and posted[0]["bytes"] == SET
    ctx.panes["screen"].send({"kind": "ready"})
    assert ctx.panes["screen"].posted[-1] == {"kind": "charset", "bytes": SET}


def test_insert_command_offers_the_choices(tmp_path: Path, no_vice: None) -> None:
    ctx, window, view = start(tmp_path)
    picked: list[Any] = []
    window.quick_panel = lambda items, on_select, **kw: picked.append((items, on_select))  # type: ignore[method-assign]
    caret(view, view.text().index("loop"))
    run(ctx, window, view, "insert_gfx")
    items, on_select = picked[0]
    assert [i.payload for i in items] == ["blank", "upper", "lower", "screen"]
    on_select(items[1])  # the ROM's upper case set, but there is no VICE: a blank one
    ctx.drain()
    assert any("not found" in s for s in window.statuses)
    out = view.text()
    assert "\ncharset\n        !byte $00" in out and out.endswith(
        "loop    lda ($fb),y\n        bne loop\n"
    )
    assert out.index("charset") < out.index("loop    lda")
