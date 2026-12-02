"""The C64: Show 6502 Code pane on a fake editor: the command and its key's context, a
compile's rows posted to the page with the C lines' text and sums, the pane's optimisation
choice, stale and cancelled compiles dropped, hover / click back to the C line, and the
program settings read from the user layer."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from c64_asm import cc65, cgen, cview

from .test_cgen import GEN
from .test_csupport import fake_suite, run, start
from .test_plugin import Provider, Surface

MAIN_C = "#include <c64.h>\n" + "\n" * 3 + "int add(int a, int b) { return a + b; }\n" + "\n" * 4
MAIN_C += "    for (i = 0; i < 10; ++i) {\n        VIC.bordercolor = i;\n"
MAIN_C += '\n\n    if (n > 3) cputs("hi");\n'


REAL_FIND_SUITE = cc65.find_suite


class StateSurface(Surface):
    def __init__(self, state: Any = None) -> None:
        super().__init__()
        self._state = state

    @property
    def state(self) -> Any:
        return self._state

    def set_state(self, state: Any) -> None:
        self._state = state


def pane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: Any = None, **settings: Any):
    ctx, window, view, c64 = start(tmp_path, text=MAIN_C, **settings)
    fake_suite(tmp_path, monkeypatch)
    calls: list[dict[str, Any]] = []

    def compile_text(cc65: str, text: str, name: str, **kw: Any) -> cgen.Result:
        calls.append({"cc65": cc65, "text": text, "name": name, **kw})
        return cgen.Result(cgen.parse_generated(GEN, "/tmp/x/t.c"), None, "", 0.25)

    monkeypatch.setattr(cview.cgen, "compile_text", compile_text)
    surface = StateSurface(state)
    session = c64.code_view.factory(view, surface)
    return ctx, window, view, c64, surface, session, calls


def results(surface: Surface) -> list[dict[str, Any]]:
    return [m for m in surface.posted if m.get("kind") == "result"]


def test_the_provider_and_the_command(tmp_path: Path) -> None:
    ctx, window, view, c64 = start(tmp_path)
    kw = ctx.previews["code"]
    assert kw["globs"] == ["*.c"] and kw["entry"] == "web/cview.html" and kw["placement"] == "side"
    assert ("c64_asm.c_file", True) in ctx.contexts
    run(ctx, window, view, "show_c_code")
    provider = c64.code_view.provider
    assert isinstance(provider, Provider) and provider.shown == [(view, "split")]
    # not a C64 C file: no pane
    other = type(view)("int main(void) { return 0; }\n", tmp_path / "plain.c")
    run(ctx, window, other, "show_c_code")
    assert len(provider.shown) == 1 and "open a C64 C file" in window.statuses[-1]
    asm = type(view)("  lda #1\n", tmp_path / "x.asm")
    run(ctx, window, asm, "show_c_code")
    assert len(provider.shown) == 1


def test_a_compile_fills_the_pane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _, view, _, surface, session, calls = pane(tmp_path, monkeypatch)
    view.set_selections([api.Region(view.line_region(10).a, view.line_region(10).a)])
    session.shown()
    assert surface.posted[-1] == {"kind": "busy"}
    ctx.drain()
    [call] = calls
    assert call["cc65"] == "/x/cc65" and call["name"] == "main.c" and call["text"] == MAIN_C
    assert call["opt"] == "-O" and call["extra"] == []  # the setting's optimisation
    assert call["include_dirs"] == [tmp_path, tmp_path / "cc65home" / "include"]
    assert call["cwd"] == tmp_path
    [msg] = results(surface)
    assert msg["label"] == "cc65 -O · main.c" and msg["error"] is None and msg["cursor"] == 11
    assert msg["choices"] == ["none", "-O", "-Oi", "-Or", "-Os"] and msg["opt"] == "-O"
    rows = msg["rows"]
    assert ["func", "add", None, "Σ 16-17 cycles · 10 bytes", "", ""] in rows
    src10 = next(r for r in rows if r[0] == "src" and r[2] == 10)
    assert src10[1] == "for (i = 0; i < 10; ++i) {" and src10[3] == "23-25 cycles · 15 bytes"
    push = next(r for r in rows if r[1] == "jsr pushax")
    assert push[3] == "6" and push[5] == "pushax" and "pushes the int" in push[4]
    assert msg["lines"]["11"] == "12-13 cycles · 7 bytes"


def test_the_pane_s_optimisation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _, _, _, surface, session, calls = pane(tmp_path, monkeypatch, cc65_optimize="-Oirs")
    session.shown()
    ctx.drain()
    assert calls[-1]["opt"] == "-Oirs" and results(surface)[-1]["choices"][-1] == "-Oirs"
    surface.send({"kind": "options", "opt": "none"})
    ctx.drain()
    assert calls[-1]["opt"] == "none" and surface.state == {"opt": "none"}
    assert results(surface)[-1]["label"] == "cc65 · main.c"
    surface.send({"kind": "options", "opt": "-O3; rm -rf /"})  # not an optimisation
    ctx.drain()
    assert len(calls) == 2


def test_a_tab_keeps_its_choice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _, _, _, _, session, calls = pane(tmp_path, monkeypatch, state={"opt": "-Os"})
    session.shown()
    ctx.drain()
    assert calls[-1]["opt"] == "-Os"
    ctx2, _, _, _, _, session2, calls2 = pane(tmp_path, monkeypatch, state={"opt": "bad"})
    session2.shown()
    ctx2.drain()
    assert calls2[-1]["opt"] == "-O"


def test_a_stale_compile_is_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _, view, _, surface, session, calls = pane(tmp_path, monkeypatch)
    session.visible = True  # on screen, not compiled yet
    session.text_changed(view)
    first = session.job
    session.text_changed(view)  # typed again before the first answer
    assert first is not None and first.cancelled
    ctx.drain()
    assert len(calls) == 2 and len(results(surface)) == 1
    session.text_changed(view)
    session.dispose()  # the pane closed: its compile stops, the answer is dropped
    ctx.drain()
    assert len(results(surface)) == 1


def test_errors_show_in_the_pane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _, _, _, surface, session, _ = pane(tmp_path, monkeypatch)
    monkeypatch.setattr(cview.cgen, "compile_text",
                        lambda *a, **k: cgen.Result(error="main.c(3): Error: x"))  # fmt: skip
    session.shown()
    ctx.drain()
    msg = results(surface)[-1]
    assert msg["error"] == "main.c(3): Error: x" and msg["rows"] == []


def test_no_cc65(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _, _, _, surface, session, _ = pane(tmp_path, monkeypatch)
    monkeypatch.setattr(cview.cc65, "find_suite", lambda name: f"cl65 not found: {name}")
    session.shown()
    ctx.drain()
    assert results(surface)[-1]["error"] == "cl65 not found: cl65"


def test_programs_come_from_the_user_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = {"cl65": "/evil/cl65", "cc65_args": ["--evil"]}
    ctx, _window, view, c64 = start(tmp_path, text=MAIN_C, project=project)
    asked = fake_suite(tmp_path, monkeypatch)
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(cview.cgen, "compile_text",
                        lambda *a, **k: calls.append(k) or cgen.Result())  # fmt: skip
    session = c64.code_view.factory(view, StateSurface())
    session.shown()
    ctx.drain()
    assert set(asked) == {"cl65"} and calls[-1]["extra"] == []  # the header index asks too


def test_hover_and_click_go_to_the_c_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, view, _, surface, session, _ = pane(tmp_path, monkeypatch)
    surface.send({"kind": "hover", "line": 11})
    (band,) = view.regions[cview.HIGHLIGHT]
    assert (band.start_line, band.end_line, band.style) == (10, 10, "band")
    assert view.substr(view.line_region(band.start_line)) == "        VIC.bordercolor = i;"
    assert cview.HIGHLIGHT not in view.lit  # no highlight key used
    surface.send({"kind": "hover", "line": None})
    assert cview.HIGHLIGHT not in view.regions
    surface.send({"kind": "goto", "line": 11})
    assert view.selections()[0].a == view.line_region(10).a + 8
    surface.send({"kind": "goto", "line": 999})  # out of range: nothing
    assert view.selections()[0].a == view.line_region(10).a + 8
    session.caret_moved(view, view.line_region(4).a)
    assert surface.posted[-1] == {"kind": "cursor", "line": 5}


def test_the_key_needs_a_c64_c_file(tmp_path: Path) -> None:
    ctx, _, _, _ = start(tmp_path, text="#include <c64.h>\n", name="x.h")
    assert ("c64_asm.c_file", False) in ctx.contexts and ("c64_asm.file", True) in ctx.contexts


def test_the_pane_compiles_only_in_a_trusted_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pane runs cc65 as you type, like the check on save: with ctx.is_trusted (editor
    0.6.0) not in an untrusted folder — the pane says how to trust it — and once the folder
    is trusted (trust_changed) it compiles. Editor 0.5.0 (no is_trusted): the other tests."""
    ctx, _, _, c64, surface, session, calls = pane(tmp_path, monkeypatch)
    trusted = False
    ctx.is_trusted = lambda path=None: trusted  # type: ignore[attr-defined]
    session.shown()
    ctx.drain()
    assert calls == []
    [msg] = results(surface)
    assert "not trusted" in msg["error"] and cview.TRUST_COMMAND in msg["error"]
    assert msg["rows"] == []
    trusted = True
    c64.code_view.on_trust_changed()
    ctx.drain()
    assert len(calls) == 1 and results(surface)[-1]["error"] is None


def test_trust_changed_is_followed_on_an_editor_with_trust(tmp_path: Path) -> None:
    from c64_asm import main as plugin

    from .test_csupport import Window
    from .test_plugin import Ctx

    old = Ctx(Window(tmp_path))
    old.is_trusted = None  # type: ignore[assignment]  # an editor before 0.6.0
    plugin.activate(old)
    assert not [n for n, _ in old.events.handlers if n == "trust_changed"]  # type: ignore[attr-defined]
    new = Ctx(Window(tmp_path))
    new.is_trusted = lambda path=None: True  # type: ignore[attr-defined]
    plugin.activate(new)
    assert [n for n, _ in new.events.handlers if n == "trust_changed"]  # type: ignore[attr-defined]


def test_no_compile_without_cc65s_library_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As for a build: without cc65's library folder cc65 is not run, the pane says why."""
    ctx, _, _, _, surface, session, calls = pane(tmp_path, monkeypatch)
    monkeypatch.setattr(cview.cc65, "find_suite", REAL_FIND_SUITE)
    monkeypatch.setattr(cview.cc65, "library_home", lambda _exe: None)
    monkeypatch.setattr(cview.cc65.asm, "find_program", lambda n, **kw: n)
    session.shown()
    ctx.drain()
    assert calls == [] and "CC65_HOME" in results(surface)[-1]["error"]


def test_trust_changed_compiles_only_the_panes_on_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hidden pane is not compiled when the trust changes; it compiles when shown."""
    ctx, _, _, c64, _surface, session, calls = pane(tmp_path, monkeypatch)
    ctx.is_trusted = lambda path=None: True  # type: ignore[attr-defined]
    session.shown()
    ctx.drain()
    assert len(calls) == 1
    session.hidden()
    c64.code_view.on_trust_changed()
    ctx.drain()
    assert len(calls) == 1
    session.shown()
    ctx.drain()
    assert len(calls) == 2
    c64.code_view.on_trust_changed()
    ctx.drain()
    assert len(calls) == 3


def test_a_hidden_pane_does_not_compile_on_save_or_typing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """shown() compiles, so a hidden pane waits for it rather than run cc65 on each save."""
    ctx, _, view, _, _, session, calls = pane(tmp_path, monkeypatch)
    session.saved(view)
    session.text_changed(view)
    ctx.drain()
    assert calls == []
    session.shown()
    ctx.drain()
    assert len(calls) == 1
    session.saved(view)
    ctx.drain()
    assert len(calls) == 2
    session.hidden()
    session.saved(view)
    ctx.drain()
    assert len(calls) == 2


def test_the_page_loading_does_not_compile_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """shown() and the page's ready message both came on open: one cc65, not two (the
    second killed the first)."""
    ctx, _, _, _, surface, session, calls = pane(tmp_path, monkeypatch)
    session.shown()
    first = session.job
    surface.send({"kind": "ready"})  # the page loads while cc65 runs
    assert session.job is first and first is not None and not first.cancelled
    assert surface.posted[-1] == {"kind": "busy"}
    ctx.drain()
    assert len(calls) == 1 and len(results(surface)) == 1
    surface.send({"kind": "ready"})  # loaded again (a reload): the last result again
    ctx.drain()
    assert len(calls) == 1 and results(surface)[-1] == results(surface)[0]
    # a page that loads before anything was compiled compiles
    ctx2, _, _, _, _, session2, calls2 = pane(tmp_path, monkeypatch)
    session2.surface.send({"kind": "ready"})  # type: ignore[attr-defined]
    ctx2.drain()
    assert len(calls2) == 1


def test_an_editor_without_trust_compiles_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Like the check on save (which does not run there), the pane does not run cc65 by
    itself on an editor before 0.6.0: the command, the Compile button and another
    optimisation compile; showing, typing and saving do not."""
    ctx, window, view, c64, surface, session, calls = pane(tmp_path, monkeypatch)
    ctx.is_trusted = None  # type: ignore[assignment]  # an editor before 0.6.0
    session.shown()
    ctx.drain()
    assert calls == []
    msg = results(surface)[-1]
    assert msg["manual"] and "Compile" in msg["notice"] and msg["rows"] == []
    surface.send({"kind": "ready"})
    ctx.drain()
    assert calls == []
    surface.send({"kind": "compile"})  # the Compile button
    ctx.drain()
    assert len(calls) == 1 and results(surface)[-1]["rows"] and results(surface)[-1]["manual"]
    session.text_changed(view)
    session.saved(view)
    ctx.drain()
    assert len(calls) == 1 and surface.posted[-1]["kind"] == "stale"
    surface.send({"kind": "options", "opt": "-Os"})  # another optimisation: asked
    ctx.drain()
    assert len(calls) == 2 and calls[-1]["opt"] == "-Os"
    c64.code_view.sessions[view.id] = session
    run(ctx, window, view, "show_c_code")  # the command asks too
    ctx.drain()
    assert len(calls) == 3
