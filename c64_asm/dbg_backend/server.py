"""The debugger backend: one VICE binary monitor connection at a time.

Methods (params → result):

* ``connect`` ``{host, port, timeout}`` → ``{registers: [names]}`` — retries until VICE
  listens (it starts a moment after its window).
* ``autostart`` ``{path}``; ``resume``; ``pause``; ``step`` ``{over}``; ``step_out``.
* ``breakpoints`` ``{items: [{id, address, condition?, ignore?}]}`` (or ``{addresses}``) and
  ``watchpoints`` ``{items: [{id, start, end, ops, condition?, ignore?}]}`` (``ops``: the
  mask of load 1 / store 2 / exec 4) → ``{numbers, errors: {id: message}}`` — each replaces
  its earlier set. A condition goes to VICE (checked there at each hit); ``ignore`` hits
  are counted here, the program resumed at once after each (VICE's binary monitor has no
  ignore count).
* ``state`` ``{memory_start, memory_length, disasm_length, variables?, zero_page?}`` →
  ``{registers, memory, code, before, variables, hits, clock?, zero_page?}`` — the
  registers, a memory window, the bytes from PC (for the disassembly) and the 3 before it
  (the instruction a watchpoint stopped after), the bytes of each ``[address, size]`` of
  ``variables`` (hex), the hits of each checkpoint id, VICE's cycle counter (with a text
  monitor port given to ``connect``).
* ``start_at`` ``{address}`` — the program's start (its BASIC line's SYS): the watchpoints
  wait until it runs there (the KERNAL's reset, before the program, writes $D020 and reads
  the VIC's registers: a watchpoint would stop it there). Then they are set and the program
  goes on; VICE refusing a condition then: an ``event`` ``{kind: errors, errors}``.
* ``poke`` ``{address, bytes}`` — memory set (at most 256 bytes, as the CPU sees memory);
  ``run_to`` ``{address}`` — a temporary checkpoint there and resume; ``screen`` → the VIC's
  picture (``vic``): ``{width, height, pixels (base64 palette indices), palette, info,
  sprites}``.
* ``lines`` ``{ranges, starts, functions}`` — a C program's line table (``cstep``);
  ``c_step`` ``{mode: over|into|out}`` → ``{kind: stopped|running, pc}`` — a step by C
  lines: no events while it runs, then one ``stopped`` (or ``resumed`` when it had to let
  the program run with temporary breakpoints on the line starts; they go at the next
  ``state`` / ``c_step`` / ``breakpoints`` / ``resume``).
* BASIC programs: ``basic_breakpoints`` ``{items: [{line, id, ignore?}], errors}`` (or
  ``{lines}``) → ``{numbers, errors: {id: message}}`` — checkpoints in the BASIC
  interpreter where it starts a line ($A7D8, after it stored the line number in CURLIN
  $39/$3A), one per line number with a condition on CURLIN (hits counted and ignored as
  for ``breakpoints``; no condition of the user's), and with ``errors`` one in its error
  routine ($A437, X = the error) while a program runs; ``basic_step`` — runs to the
  start of the next BASIC line (a temporary checkpoint, gone at the next ``state`` /
  ``resume``); ``basic_memory`` → ``{zp, start, bytes}`` — the zero page pointers
  $2B-$3A and the memory from TXTTAB to MEMSIZ (the program, its variables and strings);
  ``{running: true}`` and no read while the program runs (a read would stop it).
* ``quit`` — closes VICE.

Notifications to the editor: ``event`` ``{kind: stopped|resumed|jam|closed, pc?, hits?}``
(``hits``: the ids of the checkpoints that stopped it).
"""

from __future__ import annotations

import base64
import contextlib
import threading
import time
from dataclasses import dataclass
from typing import Any

from . import cstep, textmon, vic
from . import vicemon as vm

# how long a single step may take before the CPU counts as running (a JSR stepped over that
# does not return: waiting for a key, an endless loop)
STEP_WAIT = 2.0
MAX_VARIABLES = 64
MAX_VARIABLE_BYTES = 256
# BASIC V2 in the C64's ROM: where NEWSTT starts a line (CURLIN set), the error routine
BASIC_LINE = 0xA7D8
BASIC_ERROR = 0xA437
MAX_BASIC_BREAKPOINTS = 256
BASIC_END = 0xA000  # BASIC's RAM ends below the ROM

MAX_POINTS = 256
MAX_ID = 200

NOT_CONNECTED = 1001
FAILED = 1002


@dataclass(frozen=True)
class Point:
    """A breakpoint or watchpoint of the editor's (``id``) set in VICE."""

    id: str
    ignore: int


def _ignore(value: Any) -> int:
    try:
        return max(0, min(int(value or 0), 0xFFFF))
    except (TypeError, ValueError):
        return 0


class Debugger:
    def __init__(self, server: Any) -> None:
        self.server = server
        self.client: vm.Client | None = None
        self.names: dict[int, str] = {}
        self.checkpoints: list[int] = []  # the breakpoints'
        self.watch_numbers: list[int] = []  # the watchpoints'
        self.points: dict[int, Point] = {}  # VICE's checkpoint number → the editor's point
        self.hits: dict[str, int] = {}  # point id → hits this session
        self.pending: list[int] = []  # checkpoints hit since the last stop
        self.watch_items: list[dict[str, Any]] = []
        self.start_cp: int | None = None  # the program's start: the watchpoints wait for it
        self.starting = False  # … it was hit
        self.banks: dict[str, int] = {}
        self.text: textmon.TextMonitor | None = None
        self.text_port = 0  # VICE's text monitor (the cycle counter); 0: none
        self.addresses: set[int] = set()  # the user's plain breakpoints (C stepping stops)
        self.temporary: list[int] = []  # a C step's checkpoints on the line starts
        self.basic: list[int] = []  # the BASIC line checkpoints
        self.basic_error: int | None = None  # … and the one on BASIC errors
        self.lines = cstep.Lines({})
        self.quiet = False  # a C step runs: its stops are not the editor's business
        self.running = False  # VICE runs the program (any command stops it: see holding)
        self.held: list[dict[str, Any]] | None = None  # holding: stops at user points
        self.stops = 0
        self.cond = threading.Condition()
        self.generation = 0  # the connection to VICE: an older one's events are dropped
        # a C step and holding (breakpoints / watchpoints sent while the program runs) one
        # at a time: the backend runs plain request handlers in a thread pool, and a
        # command of holding's in the middle of a step would stop, count and resume the CPU
        # under the step's feet
        self.exclusive = threading.Lock()

    def need(self) -> vm.Client:
        if self.client is None or self.client.closed:
            raise self.server.Error(NOT_CONNECTED, "not connected to VICE")
        return self.client

    def on_event(self, msg: vm.Message, generation: int | None = None) -> None:
        if generation is not None and generation != self.generation:
            return  # an earlier connection's reader (its ``closed`` is not this session's end)
        info = vm.describe_event(msg, self.names)
        if info is None:
            return
        if info["kind"] in ("stopped", "jam"):
            self.running = False
        elif info["kind"] == "resumed":
            self.running = True
        if info["kind"] == "checkpoint":
            if info["hit"] and info["number"] == self.start_cp:
                self.starting = True
            elif info["hit"]:
                self.pending.append(info["number"])
            return
        if info["kind"] == "stopped" and self.starting:
            number, hit = self.start_cp, self.pending
            self.starting, self.start_cp, self.pending = False, None, []
            # a user breakpoint on the start address (the SYS target) stops there too
            ids, skip = self.count_hits(hit)
            stop = None
            if ids and not skip:
                info["hits"] = ids
                stop = info
            threading.Thread(target=self.arm_watchpoints, args=(number, stop),
                             daemon=True).start()  # fmt: skip
            return
        if info["kind"] in ("stopped", "jam"):
            hit, self.pending = self.pending, []
            ids, skip = self.count_hits(hit)
            if self.held is not None and ids and not skip:
                self.held.append(info)  # a real stop while holding: told after it
            if skip and not self.quiet:
                # an ignored hit: on at once (from another thread: this one reads answers)
                threading.Thread(target=self.resume_quietly, daemon=True).start()
                return
            if ids:
                info["hits"] = ids
        if info["kind"] in ("stopped", "jam", "closed"):
            with self.cond:
                self.stops += 1
                self.cond.notify_all()
        if info["kind"] == "registers" or (self.quiet and info["kind"] != "closed"):
            return
        self.server.notify("event", info)

    def count_hits(self, numbers: list[int]) -> tuple[list[str], bool]:
        """The ids of the points hit, and whether every one of them is still ignoring."""
        ids: list[str] = []
        skip = bool(numbers)
        for n in numbers:
            point = self.points.get(n)
            if point is None:  # a temporary checkpoint (a C step, run to)
                skip = False
                continue
            self.hits[point.id] = self.hits.get(point.id, 0) + 1
            ids.append(point.id)
            if self.hits[point.id] > point.ignore:
                skip = False
        return ids, skip

    def arm_watchpoints(
        self, start_cp: int | None = None, stop: dict[str, Any] | None = None
    ) -> None:
        """The program reached its start: set the watchpoints, go on — or, when it stopped
        at a user's breakpoint there too (``stop``, with its hits), tell that stop."""
        try:
            if start_cp is not None and self.client is not None:
                with contextlib.suppress(vm.MonitorError):
                    self.client.delete_checkpoint(start_cp)
            errors = self.apply_watchpoints()["errors"]
            if errors:
                self.server.notify("event", {"kind": "errors", "errors": errors})
        except Exception as e:  # the program must go on in any case
            self.server.notify("event", {"kind": "errors", "errors": {"w": str(e)}})
        finally:
            if stop is None:
                self.resume_quietly()
            else:
                self.tell_stop(stop)

    def tell_stop(self, info: dict[str, Any]) -> None:
        with self.cond:
            self.stops += 1
            self.cond.notify_all()
        if not self.quiet:
            self.server.notify("event", info)

    def resume_quietly(self) -> None:
        client = self.client
        if client is not None and not client.closed:
            with contextlib.suppress(vm.MonitorError, OSError):
                client.resume()

    def connect(self, params: dict[str, Any]) -> dict[str, Any]:
        host = str(params.get("host") or "127.0.0.1")
        port = int(params.get("port") or 6502)
        deadline = time.monotonic() + float(params.get("timeout") or 15.0)
        # an earlier VICE's connections and checkpoint numbers (other checkpoints in this one);
        # its reader still reports ``closed``: a new generation drops that
        self.generation += 1
        generation = self.generation
        self.close()
        self.basic, self.basic_error, self.temporary, self.pending = [], None, [], []
        last: Exception | None = None
        while time.monotonic() < deadline:
            if self.server.cancelled():
                break
            try:
                self.client = vm.Client.connect(
                    host, port, lambda msg: self.on_event(msg, generation), timeout=2.0
                )
                break
            except OSError as e:
                last = e
                time.sleep(0.2)
        if self.client is None:
            raise self.server.Error(
                FAILED, f"VICE's monitor did not answer on {host}:{port}: {last}"
            )
        self.names = self.client.register_names()
        self.banks = self.run(self.client.banks)
        self.checkpoints, self.watch_numbers, self.points, self.hits = [], [], {}, {}
        self.watch_items, self.start_cp, self.starting = [], None, False
        self.running = False
        self.text_port = int(params.get("text_port") or 0)
        return {"registers": sorted(self.names.values())}

    def run(self, fn: Any, *args: Any) -> Any:
        try:
            return fn(*args)
        except vm.MonitorError as e:
            raise self.server.Error(FAILED, str(e)) from None

    def breakpoints(self, params: dict[str, Any]) -> dict[str, Any]:
        items = params.get("items")
        if items is None:
            items = [{"id": f"${int(a) & 0xFFFF:04x}", "address": a}
                     for a in params.get("addresses", [])]  # fmt: skip
        plain: set[int] = set()
        points = []
        for item in list(items)[:MAX_POINTS]:
            address = int(item.get("address", 0)) & 0xFFFF
            points.append((item, address, address, vm.EXEC))
            if not item.get("condition") and not _ignore(item.get("ignore")):
                plain.add(address)
        self.checkpoints, errors = self.holding(lambda: self.replace(self.checkpoints, points))
        self.addresses = plain
        return {"numbers": self.checkpoints, "errors": errors}

    def watchpoints(self, params: dict[str, Any]) -> dict[str, Any]:
        self.watch_items = [i for i in list(params.get("items") or [])[:MAX_POINTS]
                            if isinstance(i, dict)]  # fmt: skip
        if self.start_cp is not None:  # set when the program starts
            errors = {}
            for item in self.watch_items:
                try:
                    vm.check_condition(str(item.get("condition") or ""))
                except ValueError as e:
                    errors[str(item.get("id", ""))[:MAX_ID]] = str(e)
            return {"numbers": [], "errors": errors}
        return self.apply_watchpoints()

    def start_at(self, params: dict[str, Any]) -> dict[str, Any]:
        c = self.need()
        address = int(params.get("address", 0)) & 0xFFFF
        self.start_cp = self.run(c.set_checkpoint, address)
        return {}

    def apply_watchpoints(self) -> dict[str, Any]:
        points = []
        for item in self.watch_items:
            start = int(item.get("start", 0)) & 0xFFFF
            end = max(start, min(int(item.get("end", start)), 0xFFFF))
            ops = int(item.get("ops", vm.STORE)) & 7 or vm.STORE
            points.append((item, start, end, ops))
        self.watch_numbers, errors = self.holding(lambda: self.replace(self.watch_numbers, points))
        return {"numbers": self.watch_numbers, "errors": errors}

    def holding(self, fn: Any) -> Any:
        """``fn()`` (monitor commands) while the program runs: VICE stops it for the first
        command; that stop is nobody's business, the program goes on after — unless a stop
        that arrived meanwhile was at a user's breakpoint or watchpoint: that one is told and
        the program stays stopped. ``quiet`` is put back as it was (a C step's)."""
        with self.exclusive:
            return self._holding(fn)

    def _holding(self, fn: Any) -> Any:
        if not self.running or self.client is None:
            return fn()
        was_quiet, self.quiet, self.held = self.quiet, True, []
        try:
            return fn()
        finally:
            with contextlib.suppress(vm.MonitorError, OSError):
                self.client.call(vm.PING)  # its answer comes after the stop event
            held, self.held = self.held, None
            self.quiet = was_quiet
            # ``stops`` counts every stop event of VICE's (Machine.advance waits on it), not
            # the stops told to the editor, so a held stop has been counted either way. When
            # the caller was already quiet, a C step owns the CPU: it decides where to stop
            # (the user's breakpoint addresses are among its own stop conditions) and tells
            # the stop itself, so the held stop is resumed like any other inside the step.
            # Not reached today: ``exclusive`` keeps holding out of a C step, the only
            # place that sets ``quiet``.
            if held and not was_quiet:
                self.server.notify("event", held[-1])
            else:
                self.resume_quietly()

    def replace(
        self, old: list[int], points: list[tuple[dict[str, Any], int, int, int]]
    ) -> tuple[list[int], dict[str, str]]:
        """Delete the checkpoints ``old``, set ``points`` (item, start, end, ops): their
        numbers and the errors by id (a condition VICE refused: that point is left out)."""
        c = self.need()
        self.clear_temporary()
        for n in old:
            with contextlib.suppress(vm.MonitorError):
                c.delete_checkpoint(n)
            # forgotten after VICE's answer: a hit it told before that still counts
            self.points.pop(n, None)
        numbers: list[int] = []
        errors: dict[str, str] = {}
        for item, start, end, ops in points:
            pid = str(item.get("id", ""))[:MAX_ID]
            try:
                condition = vm.check_condition(str(item.get("condition") or ""))
            except ValueError as e:
                errors[pid] = str(e)
                continue
            n = self.run(c.set_checkpoint, start, end, ops)
            if condition:
                try:
                    c.set_condition(n, condition)
                except vm.MonitorError:
                    with contextlib.suppress(vm.MonitorError):
                        c.delete_checkpoint(n)
                    errors[pid] = f"VICE did not accept the condition: {condition}"
                    continue
            numbers.append(n)
            self.points[n] = Point(pid, _ignore(item.get("ignore")))
        return numbers, errors

    def clear_temporary(self) -> None:
        if self.temporary and self.client is not None and not self.client.closed:
            for n in self.temporary:
                with contextlib.suppress(vm.MonitorError):  # a temporary one VICE removed
                    self.client.delete_checkpoint(n)
        self.temporary = []

    def resume(self) -> dict[str, Any]:
        c = self.need()
        self.clear_temporary()
        self.run(c.resume)
        return {}

    def state(self, params: dict[str, Any]) -> dict[str, Any]:
        c = self.need()
        self.clear_temporary()
        regs = self.run(c.registers, self.names)
        start = int(params.get("memory_start", 0)) & 0xFFFF
        length = max(1, min(int(params.get("memory_length", 256)), 1024))
        end = min(start + length - 1, 0xFFFF)
        mem = self.run(c.memory, start, end)
        pc = regs.get("PC", 0)
        length = max(1, min(int(params.get("disasm_length", 48)), 256))
        code = self.run(c.memory, pc, min(pc + length, 0xFFFF))
        before = self.run(c.memory, pc - 3, pc - 1) if pc >= 3 else b""
        variables = []
        for item in list(params.get("variables") or [])[:MAX_VARIABLES]:
            addr = int(item[0]) & 0xFFFF
            size = max(1, min(int(item[1]), MAX_VARIABLE_BYTES))
            variables.append(self.run(c.memory, addr, min(addr + size - 1, 0xFFFF)).hex())
        out = {"registers": regs, "memory": {"start": start, "bytes": mem.hex()},
               "code": {"start": pc, "bytes": code.hex()}, "before": before.hex(),
               "variables": variables, "hits": dict(self.hits)}  # fmt: skip
        if params.get("zero_page"):
            out["zero_page"] = self.run(c.memory, 0, 0xFF).hex()
        clock = self.clock()
        if clock is not None:
            out["clock"] = clock
        return out

    def clock(self) -> int | None:
        """VICE's cycle counter through its text monitor (connected at the first stop)."""
        if not self.text_port:
            return None
        if self.text is None:
            try:
                self.text = textmon.TextMonitor.connect("127.0.0.1", self.text_port)
            except OSError:
                self.text_port = 0  # not there: no cycle counts this session
                return None
        value = self.text.stopwatch()
        if value is None:
            self.text.close()
            self.text, self.text_port = None, 0
        return value

    def poke(self, params: dict[str, Any]) -> dict[str, Any]:
        c = self.need()
        address = int(params.get("address", -1))
        raw = params.get("bytes")
        if not isinstance(raw, list) or not 0 < len(raw) <= vm.MAX_POKE:
            raise self.server.Error(FAILED, "poke: 1 to 256 bytes")
        if not all(isinstance(b, int) and 0 <= b <= 255 for b in raw):
            raise self.server.Error(FAILED, "poke: bytes are 0-255")
        if not 0 <= address <= 0x10000 - len(raw):
            raise self.server.Error(FAILED, "poke: address out of range")
        self.run(c.set_memory, address, bytes(raw), self.banks.get("cpu", 0))
        return {}

    def run_to(self, params: dict[str, Any]) -> dict[str, Any]:
        c = self.need()
        self.clear_temporary()
        address = int(params.get("address", 0)) & 0xFFFF
        self.temporary = [self.run(c.set_checkpoint, address)]
        self.run(c.resume)
        return {}

    def screen(self, params: dict[str, Any]) -> dict[str, Any]:
        c = self.need()

        def read(bank: str, address: int, length: int) -> bytes:
            end = min(address + length - 1, 0xFFFF)
            return self.run(c.memory, address, end, self.banks.get(bank, 0))

        snap = vic.snapshot(read)
        pic, _ = vic.render(snap)
        regs = self.run(c.registers, self.names)
        return {"width": vic.WIDTH, "height": vic.HEIGHT,
                "pixels": base64.b64encode(bytes(pic)).decode("ascii"),
                "palette": list(vic.PALETTE), "info": vic.describe(snap, regs),
                "sprites": vic.sprite_info(snap)}  # fmt: skip

    def set_lines(self, params: dict[str, Any]) -> dict[str, Any]:
        self.lines = cstep.Lines(params)
        return {}

    def c_step(self, params: dict[str, Any]) -> dict[str, Any]:
        mode = str(params.get("mode", "over"))
        if mode not in cstep.MODES:
            raise self.server.Error(FAILED, f"unknown step: {mode}")
        with self.exclusive:
            return self._c_step(mode)

    def _c_step(self, mode: str) -> dict[str, Any]:
        c = self.need()
        self.clear_temporary()
        machine = Machine(self, c)
        self.quiet = True
        try:
            result = cstep.step(machine, self.lines, mode, frozenset(self.addresses))
            if result.kind == "running":
                # any monitor command stops the CPU: set the line starts' checkpoints, run on
                pc, _ = machine.regs()
                self.temporary = [
                    self.run(c.set_checkpoint, a) for a in self.lines.checkpoints(mode, pc)
                ]
            c.call(vm.PING)  # the answer comes after every event of the steps above
        finally:
            self.quiet = False
        if result.kind == "running":
            self.run(c.resume)
            return {"kind": "running", "pc": result.pc}
        pc, _ = machine.regs()
        self.server.notify("event", {"kind": "stopped", "pc": pc})
        return {"kind": "stopped", "pc": pc}

    def basic_breakpoints(self, params: dict[str, Any]) -> dict[str, Any]:
        """The BASIC line checkpoints: ``items`` ``[{line, id, ignore?, condition?}]`` (or
        ``lines``). They are points like the breakpoints (hits counted by id, ``ignore``
        hits resumed at once); a user's condition is refused and that point left out (the
        checkpoint's condition is the CURLIN test, and the registers mean nothing on a BASIC
        line)."""
        self.need()
        items = params.get("items")
        if items is None:
            items = [{"line": x} for x in params.get("lines", [])]
        by_line: dict[int, dict[str, Any]] = {}
        for item in list(items)[:MAX_BASIC_BREAKPOINTS]:
            if isinstance(item, dict):
                by_line.setdefault(int(item.get("line", 0)) & 0xFFFF, item)
        errors: dict[str, str] = {}
        points = []
        for line in sorted(by_line)[:MAX_BASIC_BREAKPOINTS]:
            item = by_line[line]
            pid = str(item.get("id") or f"basic:{line}")[:MAX_ID]
            if str(item.get("condition") or "").strip():  # left out, as replace() does
                errors[pid] = "a breakpoint on a BASIC line takes no condition (hits to ignore do)"
                continue
            lo, hi = line & 0xFF, line >> 8
            curlin = f"(@cpu:$39 == ${lo:02x}) && (@cpu:$3a == ${hi:02x})"
            points.append(({"id": pid, "ignore": item.get("ignore"), "condition": curlin},
                           BASIC_LINE, BASIC_LINE, vm.EXEC))  # fmt: skip

        def apply() -> tuple[list[int], dict[str, str]]:
            c = self.need()
            if self.basic_error is not None:
                with contextlib.suppress(vm.MonitorError):
                    c.delete_checkpoint(self.basic_error)
                self.basic_error = None
            numbers, refused = self.replace(self.basic, points)
            if params.get("errors"):
                n = self.run(c.set_checkpoint, BASIC_ERROR)
                self.basic_error = n
                self.run(c.set_condition, n, "@cpu:$3a != $ff")  # not in direct mode
            return numbers, refused

        self.basic, refused = self.holding(apply)
        errors.update(refused)
        numbers = self.basic + ([self.basic_error] if self.basic_error is not None else [])
        return {"numbers": numbers, "errors": errors}

    def basic_step(self) -> dict[str, Any]:
        c = self.need()
        self.clear_temporary()
        self.temporary = [self.run(c.set_checkpoint, BASIC_LINE)]
        self.run(c.resume)
        return {}

    def basic_memory(self) -> dict[str, Any]:
        c = self.need()
        if self.running:  # a read would stop the program: the editor drops this answer
            return {"running": True}
        zp = self.run(c.memory, 0x2B, 0x3A)
        start = zp[0] | zp[1] << 8
        top = min(zp[0x37 - 0x2B] | zp[0x38 - 0x2B] << 8, BASIC_END)
        data = b""
        if 0x0200 <= start < top:
            data = self.run(c.memory, start, top - 1)
        return {"zp": zp.hex(), "start": start, "bytes": data.hex()}

    def close(self) -> None:
        if self.text is not None:
            self.text.close()
            self.text = None
        if self.client is not None:
            self.client.close()
            self.client = None


class Machine:
    """:class:`cstep.Machine` on a VICE connection: a step waits for VICE's stop event."""

    def __init__(self, dbg: Debugger, client: vm.Client) -> None:
        self.dbg = dbg
        self.client = client

    def regs(self) -> tuple[int, int]:
        regs = self.dbg.run(self.client.registers, self.dbg.names)
        return int(regs.get("PC", 0)), int(regs.get("SP", 0))

    def read(self, address: int, length: int) -> bytes:
        address &= 0xFFFF
        return self.dbg.run(self.client.memory, address, min(address + length - 1, 0xFFFF))

    def advance(self, over: bool) -> bool:
        cond = self.dbg.cond
        with cond:
            before = self.dbg.stops
        self.dbg.run(self.client.step, over)
        with cond:
            return cond.wait_for(lambda: self.dbg.stops > before or self.client.closed,
                                 timeout=STEP_WAIT) and not self.client.closed  # fmt: skip


def setup(server: Any) -> Debugger:
    dbg = Debugger(server)

    def method(name: str, fn: Any) -> None:
        server.method(name)(fn)

    method("connect", lambda p: dbg.connect(p or {}))
    method("autostart", lambda p: dbg.run(dbg.need().autostart, str((p or {}).get("path"))) or {})
    method("breakpoints", lambda p: dbg.breakpoints(p or {}))
    method("watchpoints", lambda p: dbg.watchpoints(p or {}))
    method("start_at", lambda p: dbg.start_at(p or {}))
    method("poke", lambda p: dbg.poke(p or {}))
    method("run_to", lambda p: dbg.run_to(p or {}))
    method("screen", lambda p: dbg.screen(p or {}))
    method("resume", lambda p: dbg.resume())
    method("pause", lambda p: dbg.run(dbg.need().pause) or {})
    method("step", lambda p: dbg.run(dbg.need().step, bool((p or {}).get("over"))) or {})
    method("step_out", lambda p: dbg.run(dbg.need().step_out) or {})
    method("state", lambda p: dbg.state(p or {}))
    method("lines", lambda p: dbg.set_lines(p or {}))
    method("c_step", lambda p: dbg.c_step(p or {}))
    method("basic_breakpoints", lambda p: dbg.basic_breakpoints(p or {}))
    method("basic_step", lambda p: dbg.basic_step())
    method("basic_memory", lambda p: dbg.basic_memory())

    def quit_vice(params: Any) -> dict[str, Any]:
        if dbg.client is not None:
            dbg.client.quit()
        dbg.close()
        return {}

    method("quit", quit_vice)
    server.on_shutdown(dbg.close)
    return dbg
