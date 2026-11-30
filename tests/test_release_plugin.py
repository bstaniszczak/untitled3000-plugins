"""tools/release_plugin.py: versions, the changelog stamp, and both steps in a scratch git
repository (the plugin's tests replaced by a stub)."""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
from pathlib import Path

import pytest

from tools import release_plugin as rp

REPO = Path(__file__).resolve().parent.parent
TODAY = dt.date(2026, 12, 1)

MANIFEST = """\
{
  "name": "demo",
  "display_name": "Demo",
  "version": "0.1.0",
  "entry": "main:activate",
  "min_editor_version": "0.3.0"
}
"""

CHANGELOG = """\
# Changelog — Demo (`demo`)

Releases are tagged `demo/vX.Y.Z`.

## [Unreleased]

### Added

- Something new.

## [0.1.0] - 2026-11-29

### Added

- The first version.

[0.1.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/demo/v0.1.0
"""

README = """\
| Demo | `demo/v0.1.0` |
| Other | `other/v0.1.0` |

    https://example.invalid/plugins path:demo tag:demo/v0.1.0

On old editors use `demo/v0.1.0`.
"""


# -- pure parts ------------------------------------------------------------------------------
def test_versions_and_tags() -> None:
    assert rp.parse_version("0.2.0") == (0, 2, 0)
    assert rp.parse_version("10.0.12") == (10, 0, 12)
    for bad in ("v0.2.0", "0.2", "0.2.0-rc.1", "01.2.3", "0.2.0 "):
        assert rp.parse_version(bad) is None
    assert rp.tag_name("demo", "0.2.0") == "demo/v0.2.0"
    assert rp.parse_tag("demo/v0.2.0") == ("demo", "0.2.0")
    assert rp.parse_tag("refs/tags/black_format/v1.0.0") == ("black_format", "1.0.0")
    for bad in ("v0.2.0", "demo/0.2.0", "demo/v0.2", "Demo/v0.2.0", "demo/vx"):
        with pytest.raises(rp.ReleaseError):
            rp.parse_tag(bad)


def test_set_manifest_version_changes_only_the_version() -> None:
    out = rp.set_manifest_version(MANIFEST, "0.2.0")
    assert json.loads(out)["version"] == "0.2.0"
    assert json.loads(out)["min_editor_version"] == "0.3.0"
    assert out == MANIFEST.replace('"version": "0.1.0"', '"version": "0.2.0"')
    with pytest.raises(rp.ReleaseError):
        rp.set_manifest_version('{"name": "demo"}', "0.2.0")


def test_stamp_releases_unreleased_and_adds_the_link() -> None:
    out = rp.stamp(CHANGELOG, "demo", "0.2.0", "2026-12-01")
    assert [(s.name, s.date) for s in rp.sections(out)] == [
        ("Unreleased", None),
        ("0.2.0", "2026-12-01"),
        ("0.1.0", "2026-11-29"),
    ]
    assert rp.sections(out)[0].body == ""
    assert rp.sections(out)[1].body == "### Added\n\n- Something new."
    assert "## [Unreleased]\n\n## [0.2.0] - 2026-12-01\n\n### Added\n" in out
    assert out.endswith(
        "[0.2.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/demo/v0.2.0\n"
        "[0.1.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/demo/v0.1.0\n"
    )
    assert rp.released(out) == ["0.2.0", "0.1.0"]
    assert rp.changelog_problems(out, "0.2.0") == []


def test_stamp_keeps_crlf_and_adds_a_first_link() -> None:
    text = "# Changelog\r\n\r\n## [Unreleased]\r\n\r\n- First.\r\n"
    out = rp.stamp(text, "demo", "0.1.0", "2026-12-01")
    assert "\n" not in out.replace("\r\n", "")
    assert out.endswith("\r\n\r\n[0.1.0]: " + rp.release_url("demo", "0.1.0") + "\r\n")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("# C\n\n## [0.1.0] - 2026-11-29\n\n- x\n", "no '## [Unreleased]'"),
        ("# C\n\n## [Unreleased]\n\n## [0.1.0] - 2026-11-29\n\n- x\n", "is empty"),
        ("# C\n\n## [Unreleased]\n\n- y\n\n## [0.2.0] - 2026-11-29\n\n- x\n", "already has"),
    ],
)
def test_stamp_refuses(text: str, message: str) -> None:
    with pytest.raises(rp.ReleaseError, match=re.escape(message)):
        rp.stamp(text, "demo", "0.2.0", "2026-12-01")


def test_sections_skip_fenced_headings_and_check_the_release() -> None:
    text = "## [Unreleased]\n\n```\n## [9.9.9] - 2026-01-01\n```\n\n## [0.1.0]\n\n"
    assert [s.name for s in rp.sections(text)] == ["Unreleased", "0.1.0"]
    problems = rp.changelog_problems(text, "0.1.0")
    assert any("no valid date" in p for p in problems)
    assert any("is empty" in p for p in problems)
    assert rp.changelog_problems(text, "0.3.0") == [
        "CHANGELOG.md has no '## [0.3.0] - YYYY-MM-DD' section"
    ]


def test_pytest_command_prefers_the_plugin_test_folder(tmp_path: Path) -> None:
    assert rp.pytest_command(tmp_path, "demo")[-1] == "-q"  # the whole suite
    (tmp_path / "tests" / "demo").mkdir(parents=True)
    assert rp.pytest_command(tmp_path, "demo")[-1] == "tests/demo"


# -- both steps in a scratch repository ------------------------------------------------------
def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "plugins"
    (root / "demo").mkdir(parents=True)
    for path, text in (
        ("demo/plugin.json", MANIFEST),
        ("demo/CHANGELOG.md", CHANGELOG),
        ("README.md", README),
    ):
        (root / path).write_bytes(text.encode())
    git(root, "init", "-q", "-b", "main")
    for key, value in (
        ("user.name", "Release Test"),
        ("user.email", "release-test@example.invalid"),
        ("commit.gpgsign", "false"),
        ("tag.gpgsign", "false"),
        ("core.autocrlf", "false"),
        ("core.hooksPath", str(tmp_path / "no-hooks")),
    ):
        git(root, "config", key, value)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Start")
    return root


class FakeTests:
    """Stands in for the plugin's tests."""

    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls: list[tuple[Path, str]] = []

    def __call__(self, root: Path, plugin: str) -> bool:
        self.calls.append((root, plugin))
        return self.ok


def release(repo: Path, *argv: str, tests: FakeTests | None = None) -> int:
    return rp.main(list(argv), root=repo, today=TODAY, tests=tests or FakeTests())


def test_full_release(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tests = FakeTests()
    assert release(repo, "demo", "0.2.0", tests=tests) == 0
    out = capsys.readouterr().out
    assert tests.calls == [(repo, "demo")]
    assert json.loads((repo / "demo/plugin.json").read_text())["version"] == "0.2.0"
    changelog = (repo / "demo/CHANGELOG.md").read_text()
    assert rp.released(changelog) == ["0.2.0", "0.1.0"]
    assert "## [0.2.0] - 2026-12-01" in changelog
    readme = (repo / "README.md").read_text()
    assert readme == README.replace("`demo/v0.1.0` |", "`demo/v0.2.0` |").replace(
        "tag:demo/v0.1.0", "tag:demo/v0.2.0"
    )
    assert "git add demo/plugin.json demo/CHANGELOG.md README.md" in out
    assert 'git tag -a demo/v0.2.0 -m "demo 0.2.0"' in out
    assert git(repo, "tag") == ""

    # step 1 again: the stamp is not committed yet
    assert release(repo, "demo", "0.2.0") == 1
    assert "not clean" in capsys.readouterr().err
    git(repo, "commit", "-q", "-am", "Release demo 0.2.0")

    # step 3 without --tag: checks and prints the command
    assert release(repo, "demo", "0.2.0") == 0
    assert 'git tag -a demo/v0.2.0 -m "demo 0.2.0"' in capsys.readouterr().out
    assert git(repo, "tag") == ""

    # step 3 with --tag: an annotated tag
    assert release(repo, "demo", "v0.2.0", "--tag") == 0
    assert git(repo, "tag").split() == ["demo/v0.2.0"]
    assert git(repo, "cat-file", "-t", "demo/v0.2.0").strip() == "tag"
    assert git(repo, "tag", "-l", "--format=%(contents:subject)", "demo/v0.2.0").strip() == (
        "demo 0.2.0"
    )
    capsys.readouterr()

    assert release(repo, "demo", "0.2.0", "--tag") == 1
    assert "already exists" in capsys.readouterr().err
    assert rp.main(["--check-tag", "demo/v0.2.0"], root=repo) == 0


def test_tag_refused_before_the_stamp(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tests = FakeTests()
    assert release(repo, "demo", "0.2.0", "--tag", tests=tests) == 1
    assert "not stamped yet" in capsys.readouterr().err
    assert tests.calls == [] and git(repo, "status", "--porcelain") == ""


def test_dirty_tree_refused(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "notes.txt").write_text("x")
    assert release(repo, "demo", "0.2.0") == 1
    assert "not clean" in capsys.readouterr().err
    assert (repo / "demo/CHANGELOG.md").read_bytes() == CHANGELOG.encode()


def test_existing_tag_refused(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    git(repo, "tag", "-a", "demo/v0.2.0", "-m", "demo 0.2.0")
    assert release(repo, "demo", "0.2.0") == 1
    assert "already exists" in capsys.readouterr().err


def test_failing_tests_stop_the_release(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert release(repo, "demo", "0.2.0", tests=FakeTests(ok=False)) == 1
    assert "tests failed" in capsys.readouterr().err
    git(repo, "commit", "-q", "-am", "Release demo 0.2.0")
    assert release(repo, "demo", "0.2.0", "--tag", tests=FakeTests(ok=False)) == 1
    assert "not tagged" in capsys.readouterr().err
    assert git(repo, "tag") == ""


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["demo", "0.0.9"], "not newer than the last release 0.1.0"),
        (["demo", "0.2"], "not a version"),
        (["nothere", "0.2.0"], "not a plugin folder"),
        (["Demo", "0.2.0"], "not a plugin name"),
    ],
)
def test_bad_arguments(
    repo: Path, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    assert release(repo, *argv) == 1
    assert message in capsys.readouterr().err
    assert git(repo, "status", "--porcelain") == ""


def test_folder_name_must_match_the_manifest(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / "other").mkdir()
    (repo / "other/plugin.json").write_text(MANIFEST)
    (repo / "other/CHANGELOG.md").write_text(CHANGELOG)
    with pytest.raises(rp.ReleaseError, match="must be 'other'"):
        rp.find_plugin(repo, "other")


def test_check_tag(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert rp.main(["--check-tag", "demo/v0.1.0"], root=repo) == 0
    assert rp.main(["--check-tag", "demo/v0.2.0"], root=repo) == 1
    err = capsys.readouterr().err
    assert "does not match demo/plugin.json version 0.1.0" in err
    assert "no '## [0.2.0]" in err
    assert rp.main(["--check-tag", "v0.1.0"], root=repo) == 1
    assert "not a plugin tag" in capsys.readouterr().err


def test_the_repository_plugins_pass_the_tag_check_once_released() -> None:
    for manifest in sorted(REPO.glob("*/plugin.json")):
        name = manifest.parent.name
        version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
        changelog = (manifest.parent / "CHANGELOG.md").read_text(encoding="utf-8")
        if version in rp.released(changelog):
            rp.check_tag(REPO, rp.tag_name(name, version))
        else:  # the next version, stamped at release
            assert rp.sections(changelog)[0].name == "Unreleased"
