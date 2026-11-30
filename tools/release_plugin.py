"""Release one plugin of this repository: stamp its version, run its tests, tag it.

    uv run python tools/release_plugin.py black_format 0.2.0         # 1. stamp, test
    git commit -m "Release black_format 0.2.0"                        # 2. commit the stamp
    uv run python tools/release_plugin.py black_format 0.2.0 --tag   # 3. check, test, tag
    git push origin main black_format/v0.2.0                          # 4. publish

Step 1 (the plugin's ``CHANGELOG.md`` has no ``[X.Y.Z]`` section yet) checks the plugin
folder and the version (``X.Y.Z``, newer than the last release), then

* sets ``"version"`` in ``<plugin>/plugin.json``;
* stamps ``<plugin>/CHANGELOG.md``: ``## [Unreleased]`` becomes ``## [X.Y.Z] - <today>``
  under a fresh, empty ``## [Unreleased]``, plus the link ``[X.Y.Z]: <release URL>``;
* points the repository README at the new tag: the plugin's row of the plugins table
  and its install lines (``path:<plugin>``), not the prose;
* runs the plugin's tests (``tests/<plugin>/`` when it exists, else the whole suite).

Step 3 (the stamp is committed) checks that ``plugin.json`` and the changelog name the
version, runs the tests and, with ``--tag``, creates the annotated tag
``<plugin>/vX.Y.Z``. Without ``--tag`` it prints the tag command only. Both steps refuse a
dirty working tree and a tag that already exists; nothing is pushed.

``--check-tag <plugin>/vX.Y.Z`` (CI, on a tag push) only checks that the tag's version is
the one in ``<plugin>/plugin.json`` and that the changelog has its dated section: no git,
no tests, the standard library only (any Python 3.10+). Exit code 0 = ok, 1 = a problem
(printed), 2 = wrong arguments.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO_URL = "https://github.com/mstaniszczak/untitled3000-plugins"

_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_HEADING = re.compile(
    r"^##[ \t]+\[(?P<name>[^\]]+)\](?:[ \t]+-[ \t]+(?P<date>\d{4}-\d{2}-\d{2}))?[ \t]*$"
)
_MANIFEST_VERSION = re.compile(r'(?m)^(\s*"version"\s*:\s*)"[^"\r\n]*"')
_VERSION_LINK = re.compile(r"^\[\d+\.\d+\.\d+\]:")
UNRELEASED = "Unreleased"


class ReleaseError(Exception):
    """A problem that stops the release (the message says what to do)."""


# -- versions and tags --------------------------------------------------------------------
def parse_version(text: str) -> tuple[int, int, int] | None:
    """``X.Y.Z`` (no ``v``, no pre-release) as a tuple, else None."""
    m = _VERSION.match(text)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def tag_name(plugin: str, version: str) -> str:
    return f"{plugin}/v{version}"


def parse_tag(tag: str) -> tuple[str, str]:
    """``<plugin>/vX.Y.Z`` → ``(plugin, "X.Y.Z")``; :class:`ReleaseError` otherwise."""
    plugin, sep, rest = tag.removeprefix("refs/tags/").partition("/")
    if not sep or not _NAME.match(plugin) or not rest.startswith("v"):
        raise ReleaseError(f"{tag!r} is not a plugin tag <plugin>/vX.Y.Z")
    version = rest[1:]
    if parse_version(version) is None:
        raise ReleaseError(f"{tag!r}: {version!r} is not a version X.Y.Z")
    return plugin, version


def release_url(plugin: str, version: str) -> str:
    return f"{REPO_URL}/releases/tag/{tag_name(plugin, version)}"


# -- plugin.json --------------------------------------------------------------------------------
def manifest_version(text: str) -> str:
    data = json.loads(text)
    version = data.get("version") if isinstance(data, dict) else None
    if not isinstance(version, str):
        raise ReleaseError('plugin.json has no "version"')
    return version


def set_manifest_version(text: str, version: str) -> str:
    """``plugin.json`` with the top-level ``"version"`` set (only that value changes)."""
    out, n = _MANIFEST_VERSION.subn(lambda m: f'{m.group(1)}"{version}"', text, count=1)
    if n != 1 or manifest_version(out) != version:
        raise ReleaseError('plugin.json: no top-level "version" line to change')
    return out


# -- CHANGELOG.md ----------------------------------------------------------------------------
@dataclass(frozen=True)
class Section:
    name: str  # "0.2.0", "Unreleased"
    date: str | None
    line: int  # index of the heading line
    body: str  # the text up to the next section (or the trailing links), stripped


def _lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").split("\n")


def sections(text: str) -> list[Section]:
    """The ``## [name]`` sections, in file order (headings in code fences skipped)."""
    lines = _lines(text)
    heads: list[tuple[int, re.Match[str]]] = []
    fence = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif not fence and (m := _HEADING.match(line)):
            heads.append((i, m))
    out: list[Section] = []
    for k, (i, m) in enumerate(heads):
        stop = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        body = [ln for ln in lines[i + 1 : stop] if not _VERSION_LINK.match(ln)]
        out.append(Section(m.group("name").strip(), m.group("date"), i, "\n".join(body).strip()))
    return out


def released(text: str) -> list[str]:
    """The released versions of a changelog, newest first (file order)."""
    return [s.name for s in sections(text) if parse_version(s.name) is not None]


def stamp(text: str, plugin: str, version: str, date: str) -> str:
    """``Unreleased`` released as ``version`` on ``date``, a fresh empty ``Unreleased`` above
    it, and the link ``[version]: <release URL>`` before the other version links (at the end
    without any). Line endings are kept."""
    secs = sections(text)
    if any(s.name == version for s in secs):
        raise ReleaseError(f"CHANGELOG.md already has a section for {version}")
    unreleased = next((s for s in secs if s.name.casefold() == UNRELEASED.casefold()), None)
    if unreleased is None:
        raise ReleaseError("CHANGELOG.md has no '## [Unreleased]' section to stamp")
    if not unreleased.body:
        raise ReleaseError("the '## [Unreleased]' section of CHANGELOG.md is empty")
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = _lines(text)
    lines[unreleased.line : unreleased.line + 1] = [
        f"## [{UNRELEASED}]",
        "",
        f"## [{version}] - {date}",
    ]
    link = f"[{version}]: {release_url(plugin, version)}"
    first = next((i for i, ln in enumerate(lines) if _VERSION_LINK.match(ln)), None)
    if first is not None:
        lines.insert(first, link)
    else:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["", link, ""]
    return eol.join(lines)


def changelog_problems(text: str, version: str) -> list[str]:
    """What is wrong with the released section of ``version`` (empty: nothing)."""
    section = next((s for s in sections(text) if s.name == version), None)
    if section is None:
        return [f"CHANGELOG.md has no '## [{version}] - YYYY-MM-DD' section"]
    problems: list[str] = []
    try:
        dt.date.fromisoformat(section.date or "")
    except ValueError:
        problems.append(f"the CHANGELOG.md heading of {version} has no valid date")
    if not section.body:
        problems.append(f"the {version} section of CHANGELOG.md is empty")
    return problems


# -- the plugin folder ---------------------------------------------------------------------
@dataclass(frozen=True)
class Plugin:
    name: str
    folder: Path

    @property
    def manifest(self) -> Path:
        return self.folder / "plugin.json"

    @property
    def changelog(self) -> Path:
        return self.folder / "CHANGELOG.md"


def find_plugin(root: Path, name: str) -> Plugin:
    """The plugin folder ``<root>/<name>``: a manifest named like the folder, a changelog."""
    if not _NAME.match(name):
        raise ReleaseError(f"{name!r} is not a plugin name (lowercase letters, digits, _)")
    plugin = Plugin(name, root / name)
    if not plugin.manifest.is_file():
        raise ReleaseError(f"{name}/plugin.json not found: not a plugin folder")
    try:
        data = json.loads(_read(plugin.manifest))
    except ValueError as e:
        raise ReleaseError(f"{name}/plugin.json is not valid JSON: {e}") from None
    if not isinstance(data, dict) or data.get("name") != name:
        raise ReleaseError(f'{name}/plugin.json: "name" must be {name!r} (the folder name)')
    if not plugin.changelog.is_file():
        raise ReleaseError(f"{name}/CHANGELOG.md not found")
    return plugin


def _read(path: Path) -> str:
    with path.open(encoding="utf-8", newline="") as f:  # line endings kept as they are
        return f.read()


def _write(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write(text)


# -- git and tests (replaceable in tests) ------------------------------------------------
class Git:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=self.root, capture_output=True, text=True, encoding="utf-8"
        )

    def dirty(self) -> list[str]:
        """``git status --porcelain`` lines (untracked files included)."""
        r = self._run("status", "--porcelain")
        if r.returncode != 0:
            raise ReleaseError(f"git status failed: {r.stderr.strip()}")
        return [ln for ln in r.stdout.splitlines() if ln.strip()]

    def tag_exists(self, tag: str) -> bool:
        return self._run("rev-parse", "-q", "--verify", f"refs/tags/{tag}").returncode == 0

    def create_tag(self, tag: str, message: str) -> None:
        r = self._run("tag", "-a", tag, "-m", message)
        if r.returncode != 0:
            raise ReleaseError(f"git tag failed: {r.stderr.strip()}")


def pytest_command(root: Path, plugin: str) -> list[str]:
    """pytest on ``tests/<plugin>/`` when the plugin has its own folder, else everything."""
    own = root / "tests" / plugin
    paths = [own.relative_to(root).as_posix()] if own.is_dir() else []
    return [sys.executable, "-m", "pytest", "-q", *paths]


def run_tests(root: Path, plugin: str) -> bool:
    cmd = pytest_command(root, plugin)
    print("running: " + " ".join(cmd[1:]), flush=True)
    return subprocess.run(cmd, cwd=root).returncode == 0


# -- the steps ---------------------------------------------------------------------------------
def tag_command(plugin: str, version: str) -> str:
    return f'git tag -a {tag_name(plugin, version)} -m "{plugin} {version}"'


def check_tag(root: Path, tag: str) -> None:
    """CI: the tag's version is ``plugin.json``'s and the changelog has its section."""
    name, version = parse_tag(tag)
    plugin = find_plugin(root, name)
    have = manifest_version(_read(plugin.manifest))
    problems: list[str] = []
    if have != version:
        problems.append(f"tag {tag} does not match {name}/plugin.json version {have}")
    problems += changelog_problems(_read(plugin.changelog), version)
    if problems:
        raise ReleaseError("; ".join(problems))


def _preflight(git: Git, tag: str) -> None:
    dirty = git.dirty()
    if dirty:
        shown = "\n  ".join(dirty[:10])
        raise ReleaseError(f"the working tree is not clean; commit or stash first:\n  {shown}")
    if git.tag_exists(tag):
        raise ReleaseError(f"the tag {tag} already exists")


def prepare(
    root: Path,
    plugin: Plugin,
    version: str,
    today: dt.date,
) -> list[Path]:
    """Step 1: plugin.json, the changelog and the README. Returns the files changed."""
    changelog = _read(plugin.changelog)
    last = released(changelog)
    newest = parse_version(last[0]) if last else None
    want = parse_version(version)
    assert want is not None
    if newest is not None and want <= newest:
        raise ReleaseError(f"{version} is not newer than the last release {last[0]}")
    manifest = _read(plugin.manifest)
    new_manifest = set_manifest_version(manifest, version)
    new_changelog = stamp(changelog, plugin.name, version, today.isoformat())
    changed: list[Path] = []
    if new_manifest != manifest:
        _write(plugin.manifest, new_manifest)
        changed.append(plugin.manifest)
    _write(plugin.changelog, new_changelog)
    changed.append(plugin.changelog)
    readme = root / "README.md"
    if last and readme.is_file():
        text = _read(readme)
        new_text = bump_readme(text, plugin.name, last[0], version)
        if new_text != text:
            _write(readme, new_text)
            changed.append(readme)
    return changed


def bump_readme(text: str, plugin: str, old: str, new: str) -> str:
    """The README with the plugin's tag ``old`` → ``new`` in the lines that name the latest
    release: table rows (``| … |``) and install lines (``path:<plugin>``)."""
    before, after = tag_name(plugin, old), tag_name(plugin, new)
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.lstrip().startswith("|") or f"path:{plugin}" in line:
            lines[i] = line.replace(before, after)
    return "\n".join(lines)


def main(
    argv: Sequence[str] | None = None,
    *,
    root: Path = ROOT,
    today: dt.date | None = None,
    git: Git | None = None,
    tests: Callable[[Path, str], bool] = run_tests,
) -> int:
    ap = argparse.ArgumentParser(
        description="Release one plugin: stamp its version and changelog, run its tests, tag it."
    )
    ap.add_argument("plugin", nargs="?", help="the plugin folder, e.g. black_format")
    ap.add_argument("version", nargs="?", help="the new version X.Y.Z")
    ap.add_argument("--tag", action="store_true", help="create the annotated tag (step 3)")
    ap.add_argument("--check-tag", metavar="TAG", help="CI: check <plugin>/vX.Y.Z and stop")
    args = ap.parse_args(argv)
    try:
        if args.check_tag is not None:
            if args.plugin or args.version or args.tag:
                ap.error("--check-tag takes only the tag")
            check_tag(root, args.check_tag)
            print(f"ok: {args.check_tag} matches the plugin's version and changelog")
            return 0
        if not args.plugin or not args.version:
            ap.error("the plugin and the version are required")
        return _release(root, args.plugin, args.version, args.tag, today, git, tests)
    except ReleaseError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


def _release(
    root: Path,
    name: str,
    version: str,
    create: bool,
    today: dt.date | None,
    git: Git | None,
    tests: Callable[[Path, str], bool],
) -> int:
    if parse_version(version.removeprefix("v")) is None:
        raise ReleaseError(f"{version!r} is not a version X.Y.Z")
    version = version.removeprefix("v")
    plugin = find_plugin(root, name)
    tag = tag_name(name, version)
    git = git or Git(root)
    _preflight(git, tag)
    stamped = any(s.name == version for s in sections(_read(plugin.changelog)))

    if not stamped:  # step 1
        if create:
            raise ReleaseError(
                f"{name} {version} is not stamped yet: run without --tag, commit, then tag"
            )
        changed = prepare(root, plugin, version, today or dt.date.today())
        files = " ".join(p.relative_to(root).as_posix() for p in changed)
        print(f"stamped {name} {version}: {files}")
        if not tests(root, name):
            raise ReleaseError("the tests failed (the stamped files are left as they are)")
        print("tests passed. Next:")
        print(f"  git add {files}")
        print(f'  git commit -m "Release {name} {version}"')
        print(f"  uv run python tools/release_plugin.py {name} {version} --tag")
        print(f"  (or by hand: {tag_command(name, version)})")
        return 0

    # step 3: the stamp is committed
    problems: list[str] = []
    have = manifest_version(_read(plugin.manifest))
    if have != version:
        problems.append(f"{name}/plugin.json has the version {have}, not {version}")
    problems += changelog_problems(_read(plugin.changelog), version)
    if problems:
        raise ReleaseError("; ".join(problems))
    if not tests(root, name):
        raise ReleaseError("the tests failed: not tagged")
    if create:
        git.create_tag(tag, f"{name} {version}")
        print(f"tagged {tag}. Publish the release commit and the tag:")
        print(f"  git push origin main {tag}")
    else:
        print(f"ok: {name} {version} is ready. Tag it:")
        print(f"  {tag_command(name, version)}")
        print(f"  git push origin main {tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
