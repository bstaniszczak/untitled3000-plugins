"""Running a plan: a stand-in compiler (Python printing assembly) everywhere, the real
clang / gcc when this machine has one."""

from __future__ import annotations

import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from asm_view import runner
from asm_view import toolchains as tc

ASM = '\\t.text\\n\\t.file 1 \\"<stdin>\\"\\nf:\\n\\t.loc 1 2 0\\n\\tret\\n'


def fake(code: str) -> tc.Plan:
    return tc.Plan("c", [sys.executable, "-c", code], label="fake")


def test_stdout_and_stdin() -> None:
    code = (
        f"import sys\nsrc = sys.stdin.read()\nassert 'int f' in src\nsys.stdout.write(\"{ASM}\")\n"
    )
    result = runner.compile_text(fake(code), "int f(void);\n")
    assert result.error is None and result.rows == [tc.Row("f:", None, "label"), tc.Row("ret", 2)]


def test_failure_keeps_the_messages() -> None:
    code = "import sys\nsys.stderr.write('<stdin>:1:2: error: bad\\n')\nsys.exit(1)\n"
    result = runner.compile_text(fake(code), "x")
    assert result.error == "<stdin>:1:2: error: bad"
    assert result.messages == [tc.Message(1, 2, "error", "bad")]


def test_copy_and_asm_file() -> None:
    code = (
        "import sys, pathlib\ntmp = sys.argv[1]\n"
        "assert pathlib.Path(tmp, 'src.rs').read_text() == 'fn f() {}'\n"
        f"pathlib.Path(tmp, 'out.s').write_text(\"{ASM}\".replace('<stdin>', 'src.rs'))\n"
    )
    plan = tc.Plan("rust", [sys.executable, "-c", code, "{tmp}"], stdin=False, copy_as="src.rs",
                   asm_file="out.s", cwd="{tmp}")  # fmt: skip
    result = runner.compile_text(plan, "fn f() {}")
    assert result.error is None and result.rows[-1] == tc.Row("ret", 2)


def test_missing_compiler(tmp_path: Path) -> None:
    cc = str(tmp_path / "no" / "cc")  # absolute on Windows too
    result = runner.compile_text(tc.Plan("c", [cc, "-"]), "")
    assert result.error == f"{cc}: not found"


def test_output_is_capped_while_it_streams(monkeypatch: Any) -> None:
    # a compiler that never stops writing: killed once the cap is reached, its start shown
    monkeypatch.setattr(runner, "MAX_OUTPUT", 64 * 1024)
    code = (
        f'import sys\nsys.stdout.write("{ASM}")\n'
        "while True:\n    sys.stdout.write('\\tnop\\n' * 1000)\n"
    )
    started = time.monotonic()
    result = runner.compile_text(fake(code), "")
    assert time.monotonic() - started < 30
    assert result.error is None and result.truncated
    assert result.rows[:2] == [tc.Row("f:", None, "label"), tc.Row("ret", 2)]
    assert 1000 < len(result.rows) < 64 * 1024 // 4


def test_cancel_kills_the_compiler() -> None:
    job = runner.Job()
    threading.Timer(0.5, job.cancel).start()
    started = time.monotonic()
    result = runner.compile_text(fake("import time\ntime.sleep(30)\n"), "", job=job)
    assert result.cancelled and time.monotonic() - started < 20
    job2 = runner.Job()
    job2.cancel()  # cancelled before it started: nothing runs
    assert runner.compile_text(fake("raise SystemExit(3)"), "", job=job2).cancelled


def test_go_runs_without_cgo() -> None:
    code = "import os, sys\nsys.exit(0 if os.environ.get('CGO_ENABLED') == '0' else 1)\n"
    plan = tc.Plan("go", [sys.executable, "-c", code], stdin=False, copy_as="main.go",
                   output_on_stderr=True)  # fmt: skip
    assert runner.compile_text(plan, "package main\n").error is None


def test_hint_follows_a_failure() -> None:
    plan = tc.Plan("c", [sys.executable, "-c", "raise SystemExit(1)"], hint="set asm_view.cc")
    assert runner.compile_text(plan, "").error == "exit code 1\n\nset asm_view.cc"


@pytest.mark.skipif(not (shutil.which("clang") or shutil.which("gcc")), reason="no C compiler")
def test_real_c_compiler(tmp_path: Path) -> None:
    which = {n: shutil.which(n) for n in ("clang", "gcc", "cc")}
    plan = tc.plan("c", tmp_path / "a.c", tc.Options(opt="-O1"), which=which)
    assert isinstance(plan, tc.Plan)
    result = runner.compile_text(plan, "int add(int a, int b) {\n  return a + b;\n}\n")
    assert result.error is None, result.error
    labels = [r.text for r in result.rows if r.kind == "label"]
    assert any(name.lstrip("_").startswith("add:") for name in labels)
    assert {r.line for r in result.rows if r.kind == "instr"} <= {1, 2, 3, None}
    assert any(r.line is not None for r in result.rows)  # which of 1-3: up to the compiler
    bad = runner.compile_text(plan, "int f( {\n")
    assert bad.error and bad.messages and bad.messages[0].line == 1


@pytest.mark.skipif(shutil.which("go") is None, reason="no Go toolchain")
def test_real_go(tmp_path: Path) -> None:
    src = (
        "package main\n\nfunc sum(n int) int {\n\ts := 0\n"
        "\tfor i := 0; i < n; i++ {\n\t\ts += i\n\t}\n\treturn s\n}\n\n"
        "func main() { println(sum(3)) }\n"
    )
    plan = tc.plan("go", tmp_path / "main.go", tc.Options(), which={"go": shutil.which("go")})
    assert isinstance(plan, tc.Plan)
    result = runner.compile_text(plan, src)
    assert result.error is None, result.error
    assert "main.sum:" in [r.text for r in result.rows if r.kind == "label"]
    assert {r.line for r in result.rows if r.line} >= {3, 5}
    bad = runner.compile_text(plan, "package main\nfunc main() { x }\n")
    assert bad.error and "main.go:2:15: undefined: x" in bad.error and "asm_view_" not in bad.error
    assert bad.messages[0].line == 2


def test_taskkill_by_its_full_path() -> None:
    assert runner.taskkill({"SYSTEMROOT": "D:\\Win"}) == "D:\\Win\\System32\\taskkill.exe"
    assert runner.taskkill({"SystemRoot": "C:\\W"}) == "C:\\W\\System32\\taskkill.exe"
    for env in ({}, {"SYSTEMROOT": ""}, {"SYSTEMROOT": "Windows"}):  # unset or relative
        assert runner.taskkill(env) == "C:\\Windows\\System32\\taskkill.exe"


def test_a_bare_program_name_is_not_run() -> None:
    result = runner.compile_text(tc.Plan("c", ["python3", "-c", "pass"]), "")
    assert result.error == "python3: not a full path"
    assert runner._demangle("c++filt", "x", runner.Job()) == "x"


def test_temporary_folder_removed_and_go_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner.tempfile, "tempdir", str(tmp_path))
    code = (
        "import os, sys\n"
        "ok = os.environ.get('GOWORK') == 'off' and os.path.isfile('main.go')\n"
        "sys.exit(0 if ok else 1)\n"
    )
    plan = tc.Plan("go", [sys.executable, "-c", code], stdin=False, copy_as="main.go",
                   cwd="{tmp}", output_on_stderr=True)  # fmt: skip
    assert runner.compile_text(plan, "package main\n").error is None
    assert list(tmp_path.iterdir()) == []
