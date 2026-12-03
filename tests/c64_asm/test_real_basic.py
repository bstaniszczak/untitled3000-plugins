"""BASIC against the real tools, when installed (skipped otherwise; CI has neither):
the built-in tokenizer byte for byte against ``petcat -w2``, the listing against
``petcat -2``, and in VICE (x64sc): a BASIC program setting the border colour, a breakpoint
on a BASIC line, a step to the next line, the variables read from memory, a stop on a BASIC
error, and a structured program run."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from c64_asm import basic, basicsupport, sbasic
from c64_asm.dbg_backend import server
from tests.c64_asm.test_real_vice import FakeServer, free_port, wait

PETCAT = shutil.which("petcat")
VICE = shutil.which("x64sc")
needs_petcat = pytest.mark.skipif(PETCAT is None, reason="petcat (VICE) is not installed")
needs_vice = pytest.mark.skipif(VICE is None, reason="VICE (x64sc) is not installed")

PROGRAMS = [
    '10 print "{clr}{red}hello{wht}"\n20 poke53280,0:goto10\n',
    "10 for i=1 to 10 step 2:print i;:next i\n20 if a<>b then 10\n"
    '30 on x goto 10,20:on y gosub 10\n40 a$=chr$(147)+left$("abc",2):b=peek(197)\n',
    '10 rem a remark: with "quotes"\n20 data 1,2,"x:y",3:read a\n30 input "name";n$\n'
    '40 get k$:if k$="" then 40\n50 print tab(5)spc(2)fn a(3):def fn a(x)=x^2\n',
    '10 a$="{rvon}{CBM-A}{SHIFT-A}{$41}{147}{2 down}{left}{home}{f1}{pur}\\^_~[]@"\n'
    "20 x=1e10:y=.5:z%=-3:print x;y;z%\n30 sys 49152:wait 198,1:end\n",
    "10 go to 20\n20 list 10-20\n30 run 10\n40 stop:cont:clr:new\n",
    '10 a=val("12")+asc("a")+len("xyz")+sgn(-1)+int(2.5)+abs(-1)+sqr(4)+rnd(1)\n'
    "20 b=log(1)+exp(0)+cos(0)+sin(0)+tan(0)+atn(0)+fre(0)+pos(0)+usr(0)\n"
    '30 c$=str$(1)+right$("ab",1)+mid$("abc",2,1):open1,8,15:close1:print#1,a:input#1,a\n',
]


def run_petcat(tmp_path: Path, text: str) -> bytes:
    src = tmp_path / "p.bas"
    src.write_text(text, encoding="latin-1")
    out = tmp_path / "p.prg"
    subprocess.run([PETCAT or "petcat", "-w2", "-o", str(out), "--", str(src)], check=True,
                   capture_output=True)  # fmt: skip
    return out.read_bytes()


@needs_petcat
@pytest.mark.parametrize("text", PROGRAMS)
def test_tokenizer_matches_petcat(tmp_path: Path, text: str) -> None:
    prg, program = basic.tokenize(text)
    assert prg is not None, program.problems
    assert prg == run_petcat(tmp_path, text)


@needs_petcat
@pytest.mark.parametrize("text", PROGRAMS)
def test_listing_matches_petcat(tmp_path: Path, text: str) -> None:
    prg = run_petcat(tmp_path, text)
    (tmp_path / "q.prg").write_bytes(prg)
    proc = subprocess.run([PETCAT or "petcat", "-2", "--", str(tmp_path / "q.prg")],
                          check=True, capture_output=True)  # fmt: skip
    theirs = [ln.strip() for ln in proc.stdout.decode("latin-1").splitlines()]
    theirs = [ln for ln in theirs if ln and not ln.startswith(";")]
    ours, load = basic.detokenize(prg)
    assert load == 0x0801
    assert ours.splitlines() == theirs
    again, _ = basic.tokenize(ours)
    assert again == prg


@needs_petcat
def test_structured_program_through_petcat(tmp_path: Path) -> None:
    """A structured program's listing tokenizes the same with petcat, and petcat lists it
    back as the generated numbered BASIC."""
    out = sbasic.compile_text(STRUCTURED)
    assert out.ok, out.problems
    prg, program = basic.tokenize(out.text)
    assert prg is not None, program.problems
    assert prg == run_petcat(tmp_path, out.text)
    (tmp_path / "s.prg").write_bytes(prg)
    proc = subprocess.run([PETCAT or "petcat", "-2", "--", str(tmp_path / "s.prg")],
                          check=True, capture_output=True)  # fmt: skip
    listed = [ln.strip() for ln in proc.stdout.decode("latin-1").splitlines()]
    assert [ln for ln in listed if ln and not ln.startswith(";")] == out.text.splitlines()


STRUCTURED = """\
const BORDER = $d020
counter = 0
main:
  counter = counter + 1
  poke BORDER, 5
  if counter < 3 then
    goto main
  end if
total = 0
i = 0
do while i < 10
  i = i + 1
  if i > 5 then
    total = total + i * 2  ' 6 … 10: 80
  else
    total = total + i  ' 1 … 5: 15
  end if
loop
n = 3
while n > 0
  total = total + 5  ' 15
  n = n - 1
wend
done:
  goto done
"""


class Vice:
    def __init__(self) -> None:
        self.port = free_port()
        self.proc = subprocess.Popen(
            [VICE or "x64sc", "-binarymonitor", "-binarymonitoraddress",
             f"ip4://127.0.0.1:{self.port}", "+sound", "-warp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.s = FakeServer()
        server.setup(self.s)
        self.s.methods["connect"]({"port": self.port, "timeout": 20})

    def close(self) -> None:
        self.s.methods["quit"](None)
        try:
            self.proc.wait(10)
        finally:
            if self.proc.poll() is None:
                self.proc.terminate()

    def autostart(self, path: Path) -> None:
        """As the plugin does: the autostart's own stops (in the KERNAL) come before the
        answer to a pause; the stops after the resume are the program's."""
        self.s.methods["autostart"]({"path": str(path)})
        self.s.methods["pause"](None)
        self.s.events.clear()
        self.s.methods["resume"](None)

    def stopped(self) -> bool:
        return any(e.get("kind") == "stopped" for e in self.s.events)

    def basic(self) -> tuple[int | None, list[dict[str, object]]]:
        return basicsupport.decode_variables(self.s.methods["basic_memory"](None), None)


def prg_of(tmp_path: Path, text: str) -> Path:
    prg, program = basic.tokenize(text)
    assert prg is not None, program.problems
    path = tmp_path / "b.prg"
    path.write_bytes(prg)
    return path


@needs_vice
def test_border_colour_and_breakpoint_and_variables(tmp_path: Path) -> None:
    path = prg_of(tmp_path, '10 a=1.5:b%=-5:c$="hi"\n20 dim d(3):d(1)=3.5\n'
                            "30 poke53280,5\n40 a=a+1:goto 30\n")  # fmt: skip
    vice = Vice()
    s = vice.s
    try:
        s.methods["basic_breakpoints"]({"lines": [40], "errors": True})
        vice.autostart(path)
        assert wait(vice.stopped, 30)
        line, variables = vice.basic()
        assert line == 40
        values = {v["name"]: v["value"] for v in variables}
        assert values["A"] == "1.5" and values["B%"] == "-5" and values["C$"] == '"hi"'
        assert values["D(3)"] == "0, 3.5, 0, 0"
        st = s.methods["state"]({"memory_start": 0xD020, "memory_length": 1})
        assert int(st["memory"]["bytes"], 16) & 0x0F == 5  # the border colour
        s.events.clear()
        s.methods["basic_breakpoints"]({"lines": [], "errors": True})
        s.methods["basic_step"](None)
        assert wait(vice.stopped, 10)
        assert vice.basic()[0] == 30  # GOTO 30: the next line run
        s.events.clear()
        s.methods["basic_step"](None)
        assert wait(vice.stopped, 10)
        line, variables = vice.basic()
        assert line == 40
        assert {v["name"]: v["value"] for v in variables}["A"] == "2.5"
    finally:
        vice.close()


@needs_vice
def test_ignored_hits_on_a_basic_line(tmp_path: Path) -> None:
    """A BASIC line's breakpoint with 2 hits to ignore: it stops before line 20 runs the
    third time (I = 2), and the hit count is in the state."""
    path = prg_of(tmp_path, "10 i=0\n20 i=i+1\n30 goto 20\n")
    vice = Vice()
    s = vice.s
    try:
        answer = s.methods["basic_breakpoints"](
            {"items": [{"line": 20, "id": "b20", "ignore": 2}], "errors": True}
        )
        assert answer["errors"] == {}
        vice.autostart(path)
        assert wait(vice.stopped, 30)
        stop = next(e for e in s.events if e.get("kind") == "stopped")
        assert stop.get("hits") == ["b20"]
        line, variables = vice.basic()
        assert line == 20
        assert {v["name"]: v["value"] for v in variables}["I"] == "2"  # before line 20 runs
        assert s.methods["state"]({})["hits"] == {"b20": 3}
    finally:
        vice.close()


@needs_vice
def test_a_basic_error_stops_the_debugger(tmp_path: Path) -> None:
    path = prg_of(tmp_path, "10 a=1\n20 print 1/0\n")
    vice = Vice()
    s = vice.s
    try:
        s.methods["basic_breakpoints"]({"lines": [], "errors": True})
        vice.autostart(path)
        assert wait(vice.stopped, 30)
        st = s.methods["state"]({})
        assert st["registers"]["PC"] == 0xA437
        assert basicsupport.error_text(st["registers"]["X"]) == "DIVISION BY ZERO"
        assert vice.basic()[0] == 20
    finally:
        vice.close()


@needs_vice
def test_structured_program_runs(tmp_path: Path) -> None:
    out = sbasic.compile_text(STRUCTURED)
    path = prg_of(tmp_path, out.text)
    vice = Vice()
    s = vice.s
    try:
        done = out.labels["done"]
        s.methods["basic_breakpoints"]({"lines": [done]})
        vice.autostart(path)
        assert wait(vice.stopped, 30)
        line, variables = vice.basic()
        assert line == done
        long = {v["name"]: v["value"] for v in variables}
        assert long[out.basic_name("counter").upper()] == "3"
        assert long[out.basic_name("total").upper()] == "110"
        st = s.methods["state"]({"memory_start": 0xD020, "memory_length": 1})
        assert int(st["memory"]["bytes"], 16) & 0x0F == 5
        time.sleep(0.1)
    finally:
        vice.close()
