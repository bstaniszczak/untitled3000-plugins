from __future__ import annotations

from pathlib import Path

import pytest

from tools import run_editor_tests as r

FLAKY = (
    'E   wx._core.wxAssertionError: C++ assertion "m_flag > 0" failed at …recguard.h(36) in '
    "~wxRecursionGuard(): unbalanced wxRecursionGuards!?"
)


def fake(results: dict[str, list[tuple[int, str]]]) -> tuple[r.Runner, list[str]]:
    """A runner that answers per file, in order; it records the files it ran."""
    ran: list[str] = []

    def runner(cmd: list[str]) -> tuple[int, str]:
        name = Path(cmd[-1]).name
        ran.append(name)
        return results[name].pop(0)

    return runner, ran


def files(*names: str) -> list[Path]:
    return [Path("editor_tests") / n for n in names]


def test_one_process_per_file_with_the_ini_and_extra_args() -> None:
    seen: list[list[str]] = []

    def runner(cmd: list[str]) -> tuple[int, str]:
        seen.append(cmd)
        return 0, "1 passed"

    ini = Path("editor_tests/pytest.ini")
    code = r.run(files("test_a.py", "test_b.py"), ini, ["-x"], runner=runner, python="py")
    assert code == 0
    assert seen == [
        ["py", "-m", "pytest", "-c", str(ini), "-x", str(Path("editor_tests/test_a.py"))],
        ["py", "-m", "pytest", "-c", str(ini), "-x", str(Path("editor_tests/test_b.py"))],
    ]


def test_a_wx_flake_is_run_again_and_passes(capsys: pytest.CaptureFixture[str]) -> None:
    runner, ran = fake({"test_a.py": [(1, FLAKY), (0, "ok")], "test_b.py": [(0, "ok")]})
    assert r.run(files("test_a.py", "test_b.py"), Path("i"), runner=runner) == 0
    assert ran == ["test_a.py", "test_a.py", "test_b.py"]
    out = capsys.readouterr().out
    assert "::warning title=wx flake::test_a.py" in out and "all 2 files passed" in out


def test_a_wx_flake_twice_fails() -> None:
    runner, ran = fake({"test_a.py": [(1, FLAKY), (1, FLAKY)]})
    assert r.run(files("test_a.py"), Path("i"), runner=runner) == 1
    assert ran == ["test_a.py", "test_a.py"]  # retried once only


def test_other_failures_are_not_retried_and_later_files_still_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner, ran = fake(
        {"test_a.py": [(1, "AssertionError: assert 1 == 2")], "test_b.py": [(0, "")]}
    )
    assert r.run(files("test_a.py", "test_b.py"), Path("i"), runner=runner) == 1
    assert ran == ["test_a.py", "test_b.py"]
    assert "failed: test_a.py" in capsys.readouterr().out


def test_a_file_without_tests_is_not_a_failure() -> None:
    runner, _ = fake({"test_a.py": [(r.NO_TESTS, "no tests ran")]})
    assert r.run(files("test_a.py"), Path("i"), runner=runner) == 0


def test_files_in_name_order(tmp_path: Path) -> None:
    for n in ("test_b.py", "conftest.py", "test_a.py", "helper.py"):
        (tmp_path / n).write_text("")
    assert [f.name for f in r.test_files(tmp_path)] == ["test_a.py", "test_b.py"]
    assert r.main([str(tmp_path / "missing")]) == 2


def test_the_real_runner_echoes_and_returns_the_output(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import sys

    code, out = r.run_pytest([sys.executable, "-c", "print('hello'); raise SystemExit(3)"])
    assert code == 3 and out.strip() == "hello" and "hello" in capsys.readouterr().out
