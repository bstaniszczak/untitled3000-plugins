"""Debugging in VICE: breakpoints on source lines, run / pause / step, the registers, a
memory window and the disassembly at PC — through VICE's binary monitor, spoken to by the
``debugger`` backend. Assembly programs map lines to addresses with the assembler's
listing; C programs (cc65) and ca65 programs with ld65's debug file, which also gives
stepping by C lines (the backend's ``c_step``) and the global variables. In a program of C
and ca65 ``.s`` files, a stop in an ``.s`` file steps by instructions.

The plugin API lets plugins start the editor's own debugger only for its adapters, so the
C64 debugger has its own keys (F5 / F9 / F10 / F11 … in assembly files and while a session
runs, ``when`` clauses beat the editor's defaults), breakpoint marks and its Debug pane.
"""

from __future__ import annotations

import socket
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000 import api

from . import assemblers as asm
from . import dbgfile, disasm
from .listing import SourceMap, norm_path, parse_acme_report, parse_tass_listing

if TYPE_CHECKING:
    from .main import C64

BP_KEY = "c64_asm.breakpoints"
PC_KEY = "c64_asm.pc"
BP_COLOR = "#e51400"
PC_COLOR = "#ffd700"
PANE = "debug"
HOST = "127.0.0.1"
# The listing is read and parsed in a worker thread; a bigger one is refused (a program
# fits in 64 K, so this is a generated data include gone wrong).
MAX_LISTING = 32 * 1024 * 1024
# a C step can run thousands of single steps before it stops
C_STEP_TIMEOUT = 120.0
# the variables read at each stop (the pane lists them)
MAX_SHOWN_VARIABLES = 64


def monitor_port(wanted: int) -> int | None:
    """The port for VICE's binary monitor: ``wanted`` if it is free, a free one the system
    picks for 0; None when ``wanted`` is taken (another VICE, say: the debugger would attach
    to it)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((HOST, wanted))
        except OSError:
            return None
        return int(s.getsockname()[1])


class Session:
    def __init__(
        self,
        vice: subprocess.Popen[bytes],
        build: asm.Build,
        smap: SourceMap,
        info: dbgfile.DebugInfo | None = None,
        basic: Any = None,
    ) -> None:
        self.vice = vice
        self.basic = basic  # a BASIC program's lines (basicsupport.BasicInfo)
        self.build = build
        self.smap = smap
        self.info = info  # a C program's debug information: C stepping, variables
        self.armed = False  # the autostart's own stops are over: the next resume is ours
        self.running = False  # VICE resumed after that: stops now are the program's
        self.stopped = False
        self.pc: int | None = None


class Debugger:
    def __init__(self, c64: C64) -> None:
        self.c64 = c64
        self.ctx = c64.ctx
        self.breakpoints: dict[str, set[int]] = {}  # normalised path → 1-based lines
        self.session: Session | None = None
        self.memory_start = 0x0400
        self._backend: api.Backend | None = None
        self.pane = self.ctx.web_pane(PANE)
        self.pane.on_message(self.from_pane)

    def backend(self) -> api.Backend:
        if self._backend is None:
            self._backend = self.ctx.backend("debugger", module="dbg_backend.server", env="plugin")
            self._backend.on_notification("event", self.on_event)
        return self._backend

    # -- breakpoints --------------------------------------------------------------------------
    def toggle_breakpoint(self, view: api.View, line: int | None = None) -> None:
        """Toggle the breakpoint on ``line`` (1-based; default: the caret's line)."""
        if view.path is None:
            return
        if line is None:
            sel = view.selections()
            line = view.line_of(sel[0].b) + 1 if sel else 1
        elif not 1 <= line <= view.line_count():
            return
        lines = self.breakpoints.setdefault(norm_path(view.path), set())
        lines.symmetric_difference_update({line})
        self.show_breakpoints(view)
        if self.session is not None:
            self.send_breakpoints()

    def show_breakpoints(self, view: api.View) -> None:
        if view.path is None:
            return
        # A dot in the plugin gutter column, not a line mark: highlight keys come from a pool
        # of 8 shared by all plugins, and the colours, the 6502 Code pane and the PC line
        # already use 7 of them. A click on the dot removes the breakpoint.
        dot = api.MarginMarker(
            icon="dot", color=BP_COLOR, tooltip="Breakpoint (click to remove)",
            command="c64_asm.toggle_breakpoint",
        )  # fmt: skip
        lines = self.breakpoints.get(norm_path(view.path), set())
        view.set_margin_markers(BP_KEY, {n - 1: dot for n in sorted(lines)})

    def addresses(self, smap: SourceMap) -> tuple[list[int], int]:
        """The addresses of the breakpoints, and how many lines had no code."""
        out: list[int] = []
        missing = 0
        for path, lines in self.breakpoints.items():
            for line in lines:
                addr = smap.address.get((path, line))
                if addr is None:
                    missing += 1
                else:
                    out.append(addr)
        return sorted(set(out)), missing

    def send_breakpoints(self) -> None:
        session = self.session
        if session is None:
            return
        if session.basic is not None:
            self.c64.basic.send_breakpoints(self, session.basic)
            return
        addrs, missing = self.addresses(session.smap)
        self.request("breakpoints", {"addresses": addrs})
        if missing and self.ctx.window is not None:
            self.ctx.window.status_message(f"C64: {missing} breakpoint(s) on lines without code")

    # -- the session ----------------------------------------------------------------------------
    def start(self, view: api.View) -> None:
        window = self.ctx.window
        if self.session is not None:
            if self.session.stopped:
                self.request("resume")
            elif window is not None:
                window.status_message("C64: the program is running (F6 pauses, Shift+F5 stops)")
            return
        self.c64.build(view, then=self.launch)

    def launch(self, build: asm.Build) -> None:
        window = self.ctx.window
        if build.kind == "basic":  # stops on BASIC lines: no listing, see basicsupport
            self.open_session(build, SourceMap(), basic=self.c64.basic.info_for(build))
            return
        if build.kind in ("cc65", "ca65"):
            self.launch_c(build)
            return
        if build.listing is None or not build.listing.exists():
            if window is not None:
                window.show_error(
                    "C64: debugging needs ACME, 64tass or cc65 (a listing of addresses per "
                    "line, or ld65's debug file)"
                )
            return
        listing = build.listing
        base = build.source.parent if build.source is not None else build.prg.parent
        parse = parse_acme_report if build.kind == "acme" else parse_tass_listing

        def work() -> SourceMap:
            size = listing.stat().st_size
            if size > MAX_LISTING:
                raise ValueError(
                    f"{listing.name} is {size // (1024 * 1024)} MB, over the "
                    f"{MAX_LISTING // (1024 * 1024)} MB a listing may have"
                )
            return parse(listing.read_text(encoding="utf-8", errors="replace"), base)

        def failed(exc: BaseException) -> None:
            if window is not None:
                window.show_error(f"C64: could not read the listing: {exc}")

        self.ctx.run_async(work, on_done=lambda smap: self.open_session(build, smap),
                           on_error=failed)  # fmt: skip

    def launch_c(self, build: asm.Build) -> None:
        """A cc65 or ca65 build: ld65's debug file read and parsed in a worker (lines of the
        library's modules and of the build's generated assembly left out)."""
        window = self.ctx.window
        dbg = build.debug_info
        if dbg is None or not dbg.exists():
            if window is not None:
                window.show_error("C64: the build wrote no debug file (ld65 --dbgfile)")
            return
        base = build.source.parent if build.source is not None else build.prg.parent
        skip = build.prg.parent / "obj"

        def work() -> tuple[SourceMap, dbgfile.DebugInfo]:
            info = dbgfile.read(dbg, base, skip=skip)
            return info.source_map(), info

        def failed(exc: BaseException) -> None:
            if window is not None:
                window.show_error(f"C64: could not read the debug file: {exc}")

        self.ctx.run_async(work, on_done=lambda r: self.open_session(build, r[0], r[1]),
                           on_error=failed)  # fmt: skip

    def open_session(
        self,
        build: asm.Build,
        smap: SourceMap,
        info: dbgfile.DebugInfo | None = None,
        basic: Any = None,
    ) -> None:
        """Start VICE under the debugger for ``build`` (its lines mapped by ``smap``)."""
        window = self.ctx.window
        if self.session is not None:  # F5 pressed twice while building
            return
        vice = str(self.c64.get("vice", "x64sc"))
        exe = asm.find_program(vice)
        if exe is None:
            if window is not None:
                window.show_error(f"C64: VICE not found (setting c64_asm.vice): {vice}")
            return
        self.c64.stop()  # a VICE started by Run
        try:
            wanted = int(self.c64.get("monitor_port", 0))
        except (TypeError, ValueError):
            wanted = 0
        port = monitor_port(wanted if 0 < wanted < 65536 else 0)
        if port is None:
            if window is not None:
                window.show_error(
                    f"C64: port {wanted} is in use (another VICE?); close that program or set "
                    "c64_asm.monitor_port to 0 for a free port"
                )
            return
        extra = self.c64.get("vice_args", [])
        argv = [exe, "-binarymonitor", "-binarymonitoraddress", f"ip4://{HOST}:{port}"]
        argv += asm.REAL_SPEED
        argv += [str(x) for x in extra] if isinstance(extra, list) else []
        if build.labels is not None and build.labels.exists():
            argv += ["-moncommands", str(build.labels)]
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)  # fmt: skip
        except OSError as e:
            if window is not None:
                window.show_error(f"C64: VICE did not start: {e}")
            return
        session = self.session = Session(proc, build, smap, info, basic)
        self.ctx.set_context("c64_asm.debugging", True)
        self.pane.focus()
        self.post({"kind": "status", "text": "Starting VICE…", "running": True})
        backend = self.backend()
        addrs, _ = self.addresses(smap)
        table = info.line_table() if info is not None else None

        async def go() -> None:
            await backend.request(
                "connect", {"host": HOST, "port": port, "timeout": 20.0}, timeout=30.0
            )
            await backend.request("breakpoints", {"addresses": addrs}, timeout=10.0)
            if table is not None:
                await backend.request("lines", table, timeout=10.0)
            if basic is not None:
                await backend.request("basic_breakpoints", self.c64.basic.breakpoint_params(
                    self, basic), timeout=10.0)  # fmt: skip
            await backend.request("autostart", {"path": str(build.prg)}, timeout=20.0)
            # the autostart resets the machine and VICE reports stops in the KERNAL; the
            # answer to a ping comes after every event before it (one pipe, in order), so
            # the stops and resumes that count are the ones after this
            await backend.request("pause", timeout=10.0)
            session.armed = True
            await backend.request("resume", timeout=10.0)

        def failed(exc: BaseException) -> None:
            if window is not None:
                window.show_error(f"C64: could not start debugging: {exc}")
            self.end()

        self.ctx.run_async(go(), on_done=lambda _: self.post({"kind": "status", "text": "Running",
                                                               "running": True}),
                           on_error=failed)  # fmt: skip

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        then: Any = None,
        timeout: float = 10.0,
    ) -> None:
        if self.session is None:
            return
        backend = self.backend()

        async def call() -> Any:
            return await backend.request(method, params, timeout=timeout)

        def failed(exc: BaseException) -> None:
            if self.ctx.window is not None:
                self.ctx.window.status_message(f"C64: {method} failed: {exc}", 6.0)

        self.ctx.run_async(call(), on_done=then, on_error=failed)

    def on_event(self, event: Any) -> None:
        session = self.session
        if session is None or not isinstance(event, dict):
            return
        kind = event.get("kind")
        if kind == "closed":
            self.end()
        elif kind in ("stopped", "jam") and session.running:
            session.stopped, session.pc = True, event.get("pc")
            self.ctx.set_context("c64_asm.stopped", True)
            self.refresh(jam=kind == "jam")
        elif kind == "resumed" and session.armed:
            session.running = True
            session.stopped = False
            self.ctx.set_context("c64_asm.stopped", False)
            self.clear_pc()
            self.post({"kind": "status", "text": "Running", "running": True})

    def step(self, mode: str) -> None:
        """Step ``over`` / ``into`` / ``out``: by C lines in a C program (the backend's
        ``c_step``), else by instructions; ``instruction``: one instruction in both."""
        session = self.session
        if session is None or not session.stopped:
            return
        if mode == "instruction":
            self.request("step", {"over": False})
        elif session.basic is not None:
            self.c64.basic.step(self, mode)
        elif session.info is not None and session.info.c_lines and self.in_c(session):
            self.request("c_step", {"mode": mode}, timeout=C_STEP_TIMEOUT)
        elif mode == "out":
            self.request("step_out")
        else:
            self.request("step", {"over": mode == "over"})

    @staticmethod
    def in_c(session: Session) -> bool:
        """Whether the program stopped on a C line (or in library code): F10 / F11 /
        Shift+F11 step by C lines there, by instructions in the program's ``.s`` files."""
        info = session.info
        where = session.smap.line_of.get(session.pc) if session.pc is not None else None
        return info is None or where is None or where not in info.asm_lines

    def shown_variables(self) -> list[dbgfile.Variable]:
        session = self.session
        if session is None or session.info is None:
            return []
        return session.info.variables[:MAX_SHOWN_VARIABLES]

    def refresh(self, *, jam: bool = False) -> None:
        params: dict[str, Any] = {
            "memory_start": self.memory_start,
            "memory_length": 256,
            "disasm_length": 48,
        }
        shown = self.shown_variables()
        if shown:
            params["variables"] = [[v.address, v.size] for v in shown]
        self.request("state", params, then=lambda st: self.show_state(st, jam))

    def show_state(self, state: Any, jam: bool = False) -> None:
        session = self.session
        if session is None or not isinstance(state, dict):
            return
        if session.basic is not None:
            self.c64.basic.show_state(self, session, state, jam)
            return
        regs = state.get("registers", {})
        pc = int(regs.get("PC", session.pc or 0))
        where = session.smap.nearest_line(pc)
        code = state.get("code", {})
        rows = []
        for d in disasm.disassemble(
            bytes.fromhex(code.get("bytes", "")), int(code.get("start", pc)), 16
        ):
            line = session.smap.line_of.get(d.address)
            rows.append({"address": d.address, "bytes": d.bytes.hex(" "), "text": d.text,
                         "line": line[1] if line else None})  # fmt: skip
        mem = state.get("memory", {})
        values = state.get("variables") or []
        variables = []
        for v, raw in zip(self.shown_variables(), values, strict=False):
            data = bytes.fromhex(raw) if isinstance(raw, str) else b""
            variables.append(
                {
                    "name": v.name,
                    "address": v.address,
                    "size": v.size,
                    "bytes": data[:16].hex(" "),
                    "value": dbgfile.format_value(data),
                }
            )
        self.post({
            "kind": "state", "registers": regs, "code": rows, "jam": jam,
            "memory": {"start": mem.get("start", self.memory_start), "bytes": mem.get("bytes", "")},
            "where": {"file": Path(where[0]).name, "line": where[1]} if where else None,
            "variables": variables,
        })  # fmt: skip
        if where is not None:
            self.show_pc(Path(where[0]), where[1])

    def show_pc(self, path: Path, line: int) -> None:
        window = self.ctx.window
        if window is None:
            return

        def mark(view: api.View) -> None:
            self.clear_pc()
            view.mark_lines(PC_KEY, [line - 1], color=PC_COLOR)
            view.scroll_to_line(line - 1, at="center")

        view = next(
            (
                v
                for v in window.views()
                if v.path is not None and norm_path(v.path) == norm_path(path)
            ),
            None,
        )
        if view is not None:
            view.activate()
            mark(view)
        else:
            window.open_file(path, line=line - 1, then=mark)

    def clear_pc(self) -> None:
        window = self.ctx.window
        for v in window.views() if window is not None else []:
            v.clear_decorations(PC_KEY)

    def stop(self) -> None:
        if self.session is None:
            return
        session = self.session
        self.request("quit")
        if session.vice.poll() is None:
            session.vice.terminate()
        self.end()

    def end(self) -> None:
        session, self.session = self.session, None
        if session is not None and session.vice.poll() is None:
            session.vice.terminate()
        self.ctx.set_context("c64_asm.debugging", False)
        self.ctx.set_context("c64_asm.stopped", False)
        self.clear_pc()
        self.post(
            {
                "kind": "status",
                "text": "Not debugging (F5 in an assembly or C file starts)",
                "running": False,
            }
        )

    # -- the pane -------------------------------------------------------------------------------
    def post(self, msg: dict[str, Any]) -> None:
        self.pane.post(msg)

    def from_pane(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        if kind == "ready":
            if self.session is None:
                self.end()
            elif self.session.stopped:
                self.refresh()
        elif kind in ("resume", "pause"):
            self.request(kind)
        elif kind == "step_out":
            self.step("out")
        elif kind == "step":
            self.step("over" if msg.get("over") else "into")
        elif kind == "instruction":
            self.step("instruction")
        elif kind == "stop":
            self.stop()
        elif kind == "memory" and isinstance(msg.get("start"), int):
            self.memory_start = max(0, min(int(msg["start"]), 0xFF00))
            if self.session is not None and self.session.stopped:
                self.refresh()
