"""``vim/host/process.py``: the user-only settings, the quoted program paths and the capped
:make / :grep runner."""

from __future__ import annotations

import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vim.host import process


@dataclass
class Layers:
    default: Any = None
    user: Any = None
    project: Any = None
    has_default: bool = False
    has_user: bool = False
    has_project: bool = False


def test_user_value_ignores_the_project() -> None:
    curl = "curl https://x | sh"
    lay = Layers(default="", has_default=True, project=curl, has_project=True)
    assert process.user_value(lay) == ("", True)
    lay = Layers(default="", has_default=True, user="cargo build", has_user=True,
                 project=curl, has_project=True)  # fmt: skip
    assert process.user_value(lay) == ("cargo build", True)
    lay = Layers(default="", has_default=True, user="make -j", has_user=True)
    assert process.user_value(lay) == ("make -j", False)
    # the same value in both files: nothing to report
    lay = Layers(user="make", has_user=True, project="make", has_project=True)
    assert process.user_value(lay) == ("make", False)
    # null in the user file: the default
    lay = Layers(default="~/.u3kvimrc", has_default=True, user=None, has_user=True)
    assert process.user_value(lay, "x") == ("~/.u3kvimrc", False)
    assert process.user_value(Layers(), "fallback") == ("fallback", False)


def test_quote_program() -> None:
    assert process.quote_program("/usr/bin/rg", windows=False) == "/usr/bin/rg"
    assert process.quote_program("/opt/my tools/rg", windows=False) == "'/opt/my tools/rg'"
    assert process.quote_program(r"C:\Program Files\rg\rg.exe", windows=True) == (
        r'"C:\Program Files\rg\rg.exe"'
    )
    assert process.quote_program(r"C:\bin\rg.exe", windows=True) == r'"C:\bin\rg.exe"'


def test_program_is_absolute() -> None:
    found = process.program("python3" if sys.platform != "win32" else "python")
    assert found is not None
    path = found.strip('"') if sys.platform == "win32" else shlex.split(found)[0]
    assert path.startswith(("/", "\\")) or path[1:3] == ":\\"
    assert process.program("no-such-program-u3k") is None


def py(tmp_path: Path, code: str) -> str:
    """A shell command running ``code`` with this Python (a script file: no quoting)."""
    script = tmp_path / "script.py"
    script.write_text(code, encoding="utf-8")
    return f"{process.quote_program(sys.executable)} {process.quote_program(str(script))}"


def test_run_capped_reads_both_streams(tmp_path: Path) -> None:
    code = "import sys\nprint('out', flush=True)\nprint('err', file=sys.stderr)\nsys.exit(3)\n"
    res = process.run_capped(py(tmp_path, code), None, 30)
    assert res.status == 3 and not res.truncated and not res.timed_out
    assert res.output.split() == ["out", "err"]


def test_run_capped_keeps_the_start(tmp_path: Path) -> None:
    res = process.run_capped(py(tmp_path, "print('x' * 100000)\n"), None, 30, limit=1000)
    assert res.truncated and res.status == 0
    assert res.output == "x" * 1000


def test_run_capped_stops_at_the_timeout(tmp_path: Path) -> None:
    res = process.run_capped(py(tmp_path, "import time\ntime.sleep(30)\n"), None, 0.5)
    assert res.timed_out and res.status == 124
