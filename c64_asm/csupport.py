"""C files (cc65) in C64 Studio: which C files are C64 code, building them (the same Build /
Run / Debug / .d64 commands and keys as assembly), a quick cc65 check on save, hover and
completion from the installed cc65 headers, and the commands that set up a folder for
clangd and write a starter program.

Every editor API call happens on the GUI thread; finding programs, reading folders and
headers, and running cc65 happen in workers (``ctx.run_async``).
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000 import api

from . import assemblers as asm
from . import c64map, cc65, cheaders, parse

if TYPE_CHECKING:
    from .main import C64

C_GLOBS = ["*.c", "*.h"]
C_SUFFIXES = {".c", ".h"}
CHECK_DELAY = 0.3
CHECK_TIMEOUT = 30.0
STEP_TIMEOUT = 120.0  # one cc65 / ca65 / ld65 run of a build
MAX_OUTPUT = 1_000_000
MAX_MARKER_FILE = 64 * 1024
MAX_PARENTS = 8  # parent folders looked at for a compile_flags.txt / .clangd
INDEX_RETRY = 60.0  # seconds before the headers are read again after a failure
Files = list[tuple[Path, str]]  # files to write and their text
HEAD = 20000  # the characters of a file looked at for its cc65 includes
# an index has no brackets inside (``[^][]``): an unclosed ``[`` is not scanned to the line's
# end again from every name before it
CHAIN = re.compile(
    r"[A-Za-z_]\w*(?:\s*\[[^\[\]]*\])?(?:\s*\.\s*[A-Za-z_]\w*(?:\s*\[[^\[\]]*\])?)*"
    r"|0[xX][0-9A-Fa-f]+|\d+"
)
SNIPPETS: list[tuple[str, str, str]] = [
    ("c64main", "a C64 main() with border, background and a loop",
     "#include <conio.h>\n#include <c64.h>\n\nint main(void)\n{\n"
     "    bordercolor(${1:COLOR_BLUE});\n    bgcolor(${2:COLOR_BLACK});\n    clrscr();\n"
     "    cputs(\"${3:hello}\");\n    for (;;) {\n        $0\n    }\n    return 0;\n}\n"),
    ("waitraster", "busy-wait for a raster line",
     "while (VIC.rasterline != ${1:250}) {\n}\n$0"),
    ("border", "set the border colour", "VIC.bordercolor = ${1:COLOR_BLUE};$0"),
    ("poke", "POKE an address (peekpoke.h)", "POKE(${1:0xD020}, ${2:0});$0"),
    ("joyread", "read joystick 2 (joystick.h)",
     "joy_install(joy_static_stddrv);\n${1:unsigned char} joy = joy_read(JOY_2);\n"
     "if (JOY_UP(joy)) {\n    $0\n}\n"),
]  # fmt: skip


def is_c(view: api.View | None) -> bool:
    return view is not None and view.path is not None and view.path.suffix.lower() in C_SUFFIXES


def marked(folder: Path, root: Path | None = None) -> bool:
    """Whether ``folder`` was set up for cc65: its ``compile_flags.txt`` or ``.clangd``
    names ``__CC65__``; also a parent's, up to the project folder ``root`` when ``folder``
    is inside it, as clangd looks there too (worker thread: it reads files)."""
    folders = [folder]
    if root is not None and folder.is_relative_to(root):
        folders += [p for p in folder.parents if p.is_relative_to(root)][:MAX_PARENTS]
    for place in folders:
        for name in ("compile_flags.txt", ".clangd"):
            path = place / name
            try:
                small = path.is_file() and path.stat().st_size <= MAX_MARKER_FILE
                if small and cc65.MARKER in path.read_text(encoding="utf-8", errors="replace"):
                    return True
            except OSError:
                continue
    return False


class CSupport:
    def __init__(self, c64: C64) -> None:
        self.c64 = c64
        self.ctx = c64.ctx
        self.folders: dict[str, bool] = {}  # folder -> set up for cc65 (marked)
        self.asked: set[str] = set()  # folders being checked
        self.index: cheaders.Index | None = None
        self.home: Path | None = None
        self.indexing = False
        self.index_error: str | None = None
        self.index_failed = 0.0  # time.monotonic() of the last failure
        self.checks: dict[str, int] = {}  # path -> the latest scheduled check
        self.check_errors: set[str] = set()  # why a check did not run, reported once

    # -- which C files ----------------------------------------------------------------------------
    def files_setting(self) -> str:
        value = str(self.c64.get("c_files", "auto")).lower()
        return value if value in ("auto", "always", "never") else "auto"

    def is_c64(self, view: api.View | None) -> bool:
        """A C file the plugin works on: ``c64_asm.c_files`` is ``always``, or ``auto`` and
        the file includes a cc65-only header (``c64.h``, ``cbm.h``, ``peekpoke.h`` …) or its
        folder was set up by **C64: Set Up C Project**."""
        if not is_c(view) or view is None or view.path is None:
            return False
        mode = self.files_setting()
        if mode != "auto":
            return mode == "always"
        head = view.substr(api.Region(0, min(view.length(), HEAD)))
        return cc65.looks_like_cc65(head) or self.folders.get(str(view.path.parent), False)

    def decorate(self, view: api.View) -> None:
        if view.path is None or not view.is_alive:
            return
        folder = str(view.path.parent)
        if (
            folder not in self.folders
            and folder not in self.asked
            and self.files_setting() == "auto"
        ):
            self.check_folder(view.path.parent)
        on = self.is_c64(view)
        # C64: Show 6502 Code (Ctrl+K 6) in .c files
        self.ctx.set_context("c64_asm.c_file", on and view.path.suffix.lower() == ".c", view=view)
        self.ctx.set_context("c64_asm.file", on, view=view)
        if on:
            self.c64.debugger.show_breakpoints(view)
            self.ensure_index()

    def check_folder(self, folder: Path) -> None:
        key = str(folder)
        self.asked.add(key)

        def done(found: bool) -> None:
            self.asked.discard(key)
            self.folders[key] = found
            if found:
                self.redecorate(folder)

        window = self.ctx.window
        root = window.project_root if window is not None else None
        self.ctx.run_async(
            lambda: marked(folder, root),
            on_done=done,
            on_error=lambda _e: self.asked.discard(key),
        )

    def redecorate(self, folder: Path | None = None) -> None:
        window = self.ctx.window
        for v in window.views() if window is not None else []:
            if is_c(v) and v.path is not None and (folder is None or v.path.parent == folder):
                self.decorate(v)

    # -- the cc65 library ----------------------------------------------------------------------
    def cl65(self) -> str:
        return str(self.c64.get("cl65", "cl65"))

    def ensure_index(self) -> None:
        """Read cc65's headers in a worker, once; after a failure (cc65 not installed yet)
        again when a C file is opened ``INDEX_RETRY`` seconds later."""
        if self.index is not None or self.indexing:
            return
        if self.index_error is not None and time.monotonic() - self.index_failed < INDEX_RETRY:
            return
        self.indexing = True
        name = self.cl65()

        def work() -> tuple[Path, cheaders.Index] | str:
            suite = cc65.find_suite(name)
            if isinstance(suite, str):
                return suite
            return suite.home, cheaders.build(suite.home / "include")

        def done(result: tuple[Path, cheaders.Index] | str) -> None:
            self.indexing = False
            if isinstance(result, str):
                self.index_error = result
                self.index_failed = time.monotonic()
                return
            self.index_error = None
            self.home, self.index = result

        def failed(exc: BaseException) -> None:
            self.indexing = False
            self.index_error = str(exc)
            self.index_failed = time.monotonic()

        self.ctx.run_async(work, on_done=done, on_error=failed)

    def reset(self) -> None:
        """Settings changed (another cl65): read the headers again when next needed."""
        self.index = None
        self.home = None
        self.index_error = None
        self.check_errors.clear()
        self.folders.clear()
        self.redecorate()

    # -- hover ------------------------------------------------------------------------------------
    def hover(self, view: api.View, pos: int) -> api.Hover | None:
        if not self.is_c64(view):
            return None
        line_no = view.line_of(pos)
        region = view.line_region(line_no)
        text = view.substr(region)
        col = pos - region.a
        token = next((m for m in CHAIN.finditer(text) if m.start() <= col <= m.end()), None)
        if token is None or _in_comment_or_string(text, token.start()):
            return None
        reg = api.Region(region.a + token.start(), region.a + token.end())
        word = token.group(0)
        if word[0].isascii() and word[0].isdigit():
            value = parse.value(word, {})
            if value is None:
                return None
            from .main import number_markdown

            return api.Hover(number_markdown(word, value), reg)
        index = self.index
        if index is None:
            self.ensure_index()
            return None
        # the chain's names (indices blanked, offsets kept) and the one under the mouse
        masked = re.sub(r"\[[^\]]*+(?:\]|$)", lambda m: " " * len(m.group(0)), word)
        names = list(re.finditer(r"[A-Za-z_]\w*", masked))
        parts = [m.group(0) for m in names]
        at = next(
            (i for i, m in enumerate(names)
             if token.start() + m.start() <= col <= token.start() + m.end()),
            len(names) - 1,
        )  # fmt: skip
        sub = names[at]
        if at > 0:  # on a field: VIC.bordercolor, VIC.spr_pos[1].x
            found = index.field_at(parts[0], ".".join(parts[1 : at + 1]))
            if found is None:
                return None
            addr, doc, struct = found
            md = f"**{'.'.join(parts[: at + 1])}** · ${addr:04X} · {addr}"
            md += f"\n\n{struct}" + (f": {doc}" if doc else "")
            what = c64map.describe(addr)
            if what:
                md += f"\n\nC64: {what}"
            if "[" in word[: sub.end()]:
                md += "\n\n(the address of the first element)"
            return api.Hover(md, reg)
        name = sub.group(0)
        entry = index.lookup(name)
        if entry is None:
            return None
        md = cheaders.markdown(entry)
        if name in index.bases:
            struct, addr = index.bases[name]
            md += f"\n\n`struct {struct}` at ${addr:04X}"
        elif entry.value is not None:
            md += "\n\n" + _value_markdown(entry.value)
        start = region.a + token.start()
        return api.Hover(md, api.Region(start + sub.start(), start + sub.end()))

    # -- completion -------------------------------------------------------------------------------
    def complete(self, view: api.View, pos: int) -> list[api.CompletionItem] | None:
        if not self.is_c64(view):
            return None
        index = self.index
        if index is None:
            self.ensure_index()
            return None
        region = view.line_region(view.line_of(pos))
        before = view.substr(api.Region(region.a, pos))
        m = re.search(r"(?<!\w)([A-Za-z_]\w*)\s*+\.\s*+(\w*+)$", before)
        if m and m.group(1) in index.bases:
            struct, base = index.bases[m.group(1)]
            prefix = m.group(2)
            replace = api.Region(pos - len(prefix), pos)
            return [
                api.CompletionItem(
                    name,
                    "field",
                    f"${base + f.offset:04X}",
                    f.doc or None,
                    replace=replace,
                    sort_text=f"{f.offset:04x}{name}",
                )
                for name, f in index.structs.get(struct, {}).items()
                if "." not in name and name.lower().startswith(prefix.lower())
            ]
        if re.search(r"(?:\.|->)\s*\w*$", before):
            return []  # a member of the user's own struct: clangd's to complete, not names
        w = re.search(r"(?<!\w)[A-Za-z_]\w*+$", before)
        prefix = w.group(0) if w else ""
        replace = api.Region(pos - len(prefix), pos)
        items = [
            api.CompletionItem(
                e.name,
                "function" if e.kind == "function" else "constant",
                e.signature if e.kind == "function" else e.header,
                cheaders.markdown(e),
                replace=replace,
                sort_text=f"1{e.name}",
            )
            for e in index.complete(prefix)
        ]
        for label, detail, body in SNIPPETS:
            if label.startswith(prefix.lower()):
                items.append(
                    api.CompletionItem(
                        label, "snippet", detail, None, body, replace=replace, sort_text=f"2{label}"
                    )
                )
        return items

    # -- building ---------------------------------------------------------------------------------
    def settings(self) -> cc65.CSettings:
        def strings(key: str) -> list[str]:
            value = self.c64.get(key, [])
            return [str(x) for x in value] if isinstance(value, list) else []

        return cc65.CSettings(
            cl65=self.cl65(),
            optimize=str(self.c64.get("cc65_optimize", "-O")),
            cc65_args=strings("cc65_args"),
            ld65_args=strings("ld65_args"),
        )

    def build(self, view: api.View, then: Any = None) -> None:
        """Build the C program of ``view``'s folder (see :mod:`cc65`): saved first if
        changed, the steps run in a worker one after the other, their messages as
        diagnostics, ``then(build)`` after a good build."""
        from .main import resolve_output_folder, wait_for_save

        window = self.ctx.window
        if view.path is None:
            if window is not None:
                window.status_message("C64: save the file first")
            return
        source = view.path
        text = view.text()
        settings = self.settings()
        out_dirs = self.c64.output_dirs()
        saving = view.is_dirty
        if saving:
            self.ctx.commands.execute("file.save")
        others = [
            v.path.name
            for v in (window.views() if window is not None else [])
            if v.id != view.id
            and v.is_dirty
            and v.path is not None
            and v.path.parent == source.parent
            and v.path.suffix.lower() in (".c", ".h", ".s")
        ]
        if others and window is not None:
            window.status_message(
                f"C64: {', '.join(others[:3])} not saved: the build uses the saved file(s)", 6.0
            )
        rejected: list[tuple[str, Path]] = []

        def work() -> tuple[asm.Build | str, int, str, list[asm.Message]]:
            if saving:
                wait_for_save(source, text)
            folder = resolve_output_folder(source, out_dirs, rejected)
            if isinstance(folder, str):
                return folder, 0, "", []
            return run_build(source, settings, folder)

        def done(result: tuple[asm.Build | str, int, str, list[asm.Message]]) -> None:
            build, code, output, messages = result
            for value, used in rejected:
                self.c64.report_output_dir(value, used)
            if isinstance(build, str):
                if window is not None:
                    window.show_error(f"C64: {build}")
                return
            self.c64.show_messages(source, messages)
            if code != 0 or not build.prg.exists():
                if window is not None:
                    errors = [m for m in messages if m.severity == "error"]
                    first = (
                        (errors or messages)[0].text
                        if messages
                        else (output.strip().splitlines() or ["failed"])[-1]
                    )
                    window.status_message(f"C64: build failed — {first}", 8.0)
                return
            if window is not None:
                size = build.prg.stat().st_size
                window.status_message(f"C64: {build.prg.name} built ({size} bytes, cc65)", 6.0)
            if then is not None:
                then(build)

        def failed(exc: BaseException) -> None:
            if window is not None:
                window.show_error(f"C64: build failed: {exc}")

        self.ctx.run_async(work, on_done=done, on_error=failed)

    # -- the check on save -----------------------------------------------------------------------
    def on_saved(self, view: api.View) -> None:
        self.decorate(view)  # an #include <c64.h> may have been added
        if not self.is_c64(view) or view.path is None or view.path.suffix.lower() != ".c":
            return
        if not self.c64.get("c_check_on_save", True):  # the user settings only
            return
        path = view.path
        # like KickAssembler: on an editor that knows trust (0.6.0), only in a trusted folder;
        # an older editor has no trust, and the check runs when the user's setting is on
        if self.c64.trusted(path) is False:
            return
        key = str(path)
        token = self.checks.get(key, 0) + 1
        self.checks[key] = token
        settings = self.settings()

        async def wait() -> None:
            await asyncio.sleep(CHECK_DELAY)

        def due(_r: Any) -> None:
            if self.checks.get(key) != token:
                return  # saved again since: that check runs instead

            def done(messages: list[asm.Message] | str) -> None:
                if self.checks.get(key) != token:
                    return
                del self.checks[key]
                if isinstance(messages, str):
                    self.report_check_error(messages)
                    return
                items = [
                    api.Diagnostic(m.text, m.severity, line=max(m.line - 1, 0), source="cc65")
                    for m in messages
                ]
                self.c64.diagnostics.set(str(path.resolve()), items)

            self.ctx.run_async(
                lambda: check(path, settings), on_done=done, on_error=lambda _e: None
            )

        self.ctx.run_async(wait(), on_done=due)

    def report_check_error(self, error: str) -> None:
        """Why the check on save did not run (cc65 or its library folder not found): once per
        message, in the status bar."""
        if error in self.check_errors:
            return
        self.check_errors.add(error)
        window = self.ctx.window
        if window is not None:
            window.status_message(f"C64: no cc65 check on save: {error}", 8.0)

    # -- commands ---------------------------------------------------------------------------------
    def folder_for(self, view: api.View | None) -> Path | None:
        window = self.ctx.window
        if window is not None and window.project_root is not None:
            return window.project_root
        if view is not None and view.path is not None:
            return view.path.parent
        return None

    def cmd_setup_project(self, c: api.CommandContext) -> None:
        """Write clangd's compile_flags.txt (cc65's include folder and macros) and .clangd
        (hides the one error cc65's own c64.h gives clang) into the project folder; an
        existing, different file is replaced only after asking."""
        window = c.window or self.ctx.window
        folder = self.folder_for(c.view)
        if folder is None:
            if window is not None:
                window.status_message("C64: open a folder (or a file in it) first")
            return
        name = self.cl65()

        def work() -> tuple[Files, Files] | str:
            suite = cc65.find_suite(name)
            if isinstance(suite, str):
                return suite
            wanted = [
                (folder / "compile_flags.txt",
                 cc65.compile_flags(suite.home, cc65_version(suite.cc65))),
                (folder / ".clangd", cc65.clangd_config()),
            ]  # fmt: skip
            new: Files = []
            different: Files = []
            for target, text in wanted:
                if os.path.islink(target):
                    return f"{target} is a symbolic link: not written through (delete it)"
                if not target.exists():
                    new.append((target, text))
                    continue
                old = target.read_text(encoding="utf-8", errors="replace")[:MAX_MARKER_FILE]
                if old != text:
                    different.append((target, text))
            return new, different

        def write(files: Files) -> None:
            def put() -> None:
                for target, text in files:
                    if os.path.islink(target):
                        raise OSError(f"{target} is a symbolic link: not written through")
                    target.write_text(text, encoding="utf-8")

            def written(_r: Any) -> None:
                self.folders.clear()  # folders under it are set up now too
                self.folders[str(folder)] = True
                self.redecorate()
                if window is not None:
                    names = ", ".join(t.name for t, _ in files) or "nothing"
                    window.status_message(
                        f"C64: {names} written in {folder}; restart clangd (LSP: Restart)", 8.0
                    )

            self.ctx.run_async(
                put, on_done=written, on_error=lambda e: window and window.show_error(f"C64: {e}")
            )

        def done(result: tuple[Files, Files] | str) -> None:
            if isinstance(result, str):
                if window is not None:
                    window.show_error(f"C64: {result}")
                return
            new, different = result
            if not different:
                if new:
                    write(new)
                    return
                self.folders[str(folder)] = True
                self.redecorate()
                if window is not None:
                    window.status_message(f"C64: {folder} is already set up for cc65")
                return
            if window is None:
                return
            names = " and ".join(t.name for t, _ in different)
            items = [
                api.QuickItem(f"Replace {names}", "with the files for cc65", True),
                api.QuickItem(
                    "Keep the existing " + ("file" if len(different) == 1 else "files"),
                    "only missing files are written" if new else "nothing is written",
                    False,
                ),
            ]

            def chosen(item: api.QuickItem) -> None:
                files = new + different if item.payload else new
                if files:
                    write(files)

            window.quick_panel(items, chosen, placeholder=f"{names} exists in {folder}: replace?")

        self.ctx.run_async(
            work, on_done=done, on_error=lambda e: window and window.show_error(f"C64: {e}")
        )

    def cmd_new_program(self, c: api.CommandContext) -> None:
        """Create main.c with a small C64 program (or open it in a new tab)."""
        window = c.window or self.ctx.window
        if window is None:
            return
        folder = self.folder_for(c.view)
        if folder is None:
            window.new_file(cc65.STARTER, title="main.c", syntax="c")
            return
        target = folder / "main.c"

        def work() -> bool:
            try:
                with open(target, "x", encoding="utf-8") as f:  # never over an existing file
                    f.write(cc65.STARTER)
            except FileExistsError:
                return False
            return True

        def done(created: bool) -> None:
            if created:
                window.open_file(target)
                window.status_message("C64: main.c written; Ctrl+F5 builds and runs it", 6.0)
            else:
                window.new_file(cc65.STARTER, title="main.c", syntax="c")
                window.status_message(f"C64: {target} exists: the starter is in a new tab", 6.0)

        self.ctx.run_async(work, on_done=done, on_error=lambda e: window.show_error(f"C64: {e}"))


# -- worker-side helpers -------------------------------------------------------------------------
def _run(argv: list[str], cwd: Path, timeout: float) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            cwd=str(cwd),
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return 1, f"{Path(argv[0]).name} ran longer than {timeout:.0f} s\n"
    except OSError as e:
        return 1, f"{argv[0]}: {e}\n"
    return proc.returncode, (proc.stdout + proc.stderr)[:MAX_OUTPUT]


def _outputs_of(step: list[str]) -> list[Path]:
    """The file after every ``-o`` of a step: the plugin's own and any in the user's
    ``cc65_args`` / ``ld65_args`` (not only the first)."""
    return [Path(step[i + 1]) for i, a in enumerate(step[:-1]) if a == "-o"]


def run_build(
    source: Path, settings: cc65.CSettings, folder: Path
) -> tuple[asm.Build | str, int, str, list[asm.Message]]:
    """Plan and run a C build into ``folder`` (worker thread)."""
    suite = cc65.find_suite(settings.cl65)
    if isinstance(suite, str):
        return suite, 0, "", []
    found = cc65.sources_for(source)
    if isinstance(found, str):
        return found, 0, "", []
    sources, _skipped = found
    build = cc65.plan(source, sources, suite, settings, folder)
    if isinstance(build, str):
        return build, 0, "", []
    return run_steps(source, build)


def run_asm_build(
    source: Path, settings: cc65.CSettings, folder: Path
) -> tuple[asm.Build | str, int, str, list[asm.Message]]:
    """Build a ca65 source into ``folder`` (worker thread): with the folder's C program
    when it has ``.c`` files (a mixed project), else as a pure assembly program. ca65
    builds ``.s`` files only (cl65 and the plugin's own steps tell sources by their suffix)."""
    if source.suffix.lower() != ".s":
        return (
            f"ca65 assembles .s files only: {source.name} is not one. Rename it to .s, or "
            "build the .s file that includes it (set c64_asm.assembler for another assembler)",
            0,
            "",
            [],
        )
    if cc65.has_c_files(source.parent):
        return run_build(source, settings, folder)
    suite = cc65.find_suite(settings.cl65)
    if isinstance(suite, str):
        return suite, 0, "", []
    sources = cc65.asm_sources_for(source)
    if isinstance(sources, str):
        return sources, 0, "", []
    return run_steps(source, cc65.asm_plan(source, sources, suite, settings, folder))


def run_steps(
    source: Path, build: asm.Build
) -> tuple[asm.Build | str, int, str, list[asm.Message]]:
    """Run a cc65 / ca65 build's steps one after the other (worker thread)."""
    obj = build.prg.parent / "obj"
    outputs = [build.prg, build.labels, build.debug_info, *build.extra_outputs]
    outputs += [out for step in build.steps for out in _outputs_of(step)]
    links = asm.linked(outputs)
    if links:
        return f"{links[0]} is a symbolic link: not written through (delete it)", 0, "", []
    obj.mkdir(parents=True, exist_ok=True)
    output = ""
    code = 0
    for argv in build.steps:
        code, out = _run(argv, source.parent, STEP_TIMEOUT)
        output = (output + out)[:MAX_OUTPUT]
        if code != 0:
            break
    messages = cc65.place_messages(cc65.parse_messages(output), source, obj, source.parent)
    return build, code, output, messages


def check(path: Path, settings: cc65.CSettings) -> list[asm.Message] | str:
    """cc65 on one saved C file into a temporary folder: its errors and warnings in that
    file (worker thread), or why cc65 did not run (not found, no library folder)."""
    suite = cc65.find_suite(settings.cl65)
    if isinstance(suite, str):
        return suite
    opt = settings.optimize.strip()
    opt_args = [opt] if cc65.OPTIMIZE.fullmatch(opt) else []
    inc = ["--include-dir", str(suite.home / "include")]
    with tempfile.TemporaryDirectory(prefix="c64-cc65-") as tmp:
        argv = [
            suite.cc65,
            "-t",
            cc65.TARGET,
            *opt_args,
            *inc,
            *settings.cc65_args,
            "-o",
            str(Path(tmp) / "check.s"),
            str(path.absolute()),
        ]
        _code, output = _run(argv, path.parent, CHECK_TIMEOUT)
    want = os.path.normcase(str(path.resolve()))
    out = []
    for m in cc65.parse_messages(output):
        p = Path(m.path) if m.path else None
        if p is not None and not p.is_absolute():
            p = path.parent / p
        if p is not None and os.path.normcase(str(p.resolve())) == want:
            out.append(m)
    return out


def cc65_version(cc65_exe: str) -> int | None:
    _code, out = _run([cc65_exe, "--version"], Path(cc65_exe).parent, 5.0)
    return cc65.version_number(out)


def _in_comment_or_string(text: str, col: int) -> bool:
    before = text[:col]
    if "//" in before or before.count('"') % 2 == 1:
        return True
    start, end = before.rfind("/*"), before.rfind("*/")
    return start > end


def _value_markdown(value: int) -> str:
    parts = [f"= ${value:X} · {value}"]
    what = c64map.describe(value) if 0 <= value <= 0xFFFF and value > 15 else None
    if what:
        parts.append(f"C64: {what}")
    if 0 <= value <= 15:
        parts.append(f"As a colour: {c64map.COLORS[value]}")
    return "\n\n".join(parts)
