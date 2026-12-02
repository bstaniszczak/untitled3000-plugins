"""Run the in-editor tests one file per process, retrying a file once after a known wx flake.

Usage, from an editor checkout (as the CI does)::

    uv run python ../tools/run_editor_tests.py ../editor_tests [pytest args …]

All the files in one process share one ``wx.App``. On Windows, wxWidgets sometimes fails
the assertion ``unbalanced wxRecursionGuards!?`` (seen in a test with a WebView2 page).
After it the App is broken, and every later test fails in its fixture, whatever its file.
One process per file keeps that to the file it happened in. A file that failed and whose
output has that assertion is run once more in a fresh process: a file that also fails the
second time fails the run. Any other failure is not retried. Each retry leaves a warning
in the CI log (a GitHub Actions annotation), so the flake stays visible.

Standard library only: it runs in the editor's environment.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

FLAKE = "unbalanced wxRecursionGuards"
NO_TESTS = 5  # pytest's exit code when a file has no tests (all deselected)

Runner = Callable[[list[str]], tuple[int, str]]


def run_pytest(cmd: list[str]) -> tuple[int, str]:
    """Run ``cmd``, echo its output as it comes, return the exit code and the output."""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None
    lines: list[str] = []
    for line in proc.stdout:
        sys.stdout.write(line)
        lines.append(line)
    sys.stdout.flush()
    return proc.wait(), "".join(lines)


def test_files(folder: Path) -> list[Path]:
    """The test files of ``folder`` in pytest's own order (by name)."""
    return sorted(folder.glob("test_*.py"))


def run(
    files: Sequence[Path],
    ini: Path,
    extra: Sequence[str] = (),
    *,
    runner: Runner = run_pytest,
    python: str = sys.executable,
) -> int:
    """Run every file; 0 when all passed (a flake retried and then passed counts as passed)."""
    failed: list[str] = []
    retried: list[str] = []
    for f in files:
        cmd = [python, "-m", "pytest", "-c", str(ini), *extra, str(f)]
        code, out = runner(cmd)
        if code not in (0, NO_TESTS) and FLAKE in out:
            retried.append(f.name)
            print(f"::warning title=wx flake::{f.name}: '{FLAKE}', running the file again")
            code, out = runner(cmd)
        if code not in (0, NO_TESTS):
            failed.append(f.name)
    print()
    if retried:
        print(f"run again after '{FLAKE}': {', '.join(retried)}")
    print(f"failed: {', '.join(failed)}" if failed else f"all {len(files)} files passed")
    return 1 if failed else 0


def main(argv: Sequence[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    folder = Path(argv[0])
    files = test_files(folder)
    if not files:
        print(f"no test files in {folder}")
        return 2
    return run(files, folder / "pytest.ini", argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
