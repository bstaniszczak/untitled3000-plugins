"""Update the third-party code the OCP CAD preview ships: three-cad-viewer (the 3D view,
JavaScript) and ocp_tessellate (the backend's tessellation, Python) with its pure-Python
dependencies.

    uv run python tools/bump_cad_viewer.py --check               # newer upstream versions?
    uv run python tools/bump_cad_viewer.py --tcv 5.2.1            # three-cad-viewer from npm
    uv run python tools/bump_cad_viewer.py --tessellate 3.7.0     # ocp_tessellate from PyPI

``--tcv X.Y.Z`` downloads the npm tarball of ``three-cad-viewer``, checks it against the
registry's ``dist.integrity`` (sha512) and copies ``dist/three-cad-viewer.esm.min.js``,
``dist/three-cad-viewer.css``, ``LICENSE`` and ``THIRD_PARTY_LICENSES`` into
``ocp_cad_preview/web/vendor/three-cad-viewer/`` with a ``VERSION.json`` (version,
integrity, the sha256 of each file, the components bundled in its ``dist``).

``--tessellate X.Y.Z`` downloads the ``ocp_tessellate`` wheel and the newest wheels of its
dependencies that its pins allow (every wheel checked against PyPI's sha256), skipping what
the project's environment provides (numpy, OCP), and replaces
``ocp_cad_preview/backend/_vendor/`` with them: the packages, each one's license files
(``_vendor/licenses/<dist>/``) and ``_vendor/VENDOR.json``. A dependency must have a pure
``py3-none-any`` wheel and support Python 3.11 to 3.14 (the backend's range).

Both regenerate ``ocp_cad_preview/THIRD_PARTY_LICENSES.md`` from the two manifests. The
tool uses the standard library only; the network is reached through :func:`fetch` (the
tests replace it). Exit code 0 = done, 1 = a problem (printed), 2 = wrong arguments.
"""

from __future__ import annotations

import argparse
import base64
import email.parser
import hashlib
import io
import json
import re
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "ocp_cad_preview"
NPM = "https://registry.npmjs.org"
PYPI = "https://pypi.org/pypi"
TCV = "three-cad-viewer"
TESSELLATE = "ocp-tessellate"
# what the project's environment provides (never vendored)
ENV_PROVIDED = {"numpy", "ocp", "cadquery-ocp", "cadquery-ocp-novtk", "nanocct"}
# the Python versions the backend supports (OCP wheels exist for these)
PYTHONS = ((3, 11), (3, 12), (3, 13), (3, 14))
TCV_FILES = {
    "package/dist/three-cad-viewer.esm.min.js": "three-cad-viewer.esm.min.js",
    "package/dist/three-cad-viewer.css": "three-cad-viewer.css",
    "package/LICENSE": "LICENSE",
    "package/THIRD_PARTY_LICENSES": "THIRD_PARTY_LICENSES",
}
_LICENSE_FILE = re.compile(r"^(licen[cs]e|copying|notice|authors)", re.IGNORECASE)
# a heading of three-cad-viewer's THIRD_PARTY_LICENSES: "three 0.187.0 (MIT)"
_BUNDLED = re.compile(r"^(?P<name>[@\w./-]+) (?P<version>\d[\w.+-]*) \((?P<license>[^)]+)\)$")


class BumpError(Exception):
    """A problem that stops the update (the message says what went wrong)."""


def fetch(url: str) -> bytes:
    """GET ``url`` (the tests replace this function)."""
    req = urllib.request.Request(url, headers={"User-Agent": "u3k-plugins-vendor-tool"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def fetch_json(url: str) -> Any:
    try:
        return json.loads(fetch(url))
    except (OSError, ValueError) as e:
        raise BumpError(f"cannot read {url}: {e}") from None


# -- versions and specifiers (PEP 440, the subset package metadata uses) ----------------
_RELEASE = re.compile(r"^v?(\d+(?:\.\d+)*)$")


def release_tuple(version: str) -> tuple[int, ...] | None:
    """The release numbers of a final version (``"7.3.5"`` → ``(7, 3, 5)``); None for a
    pre-release, dev or local version."""
    m = _RELEASE.match(version.strip())
    return tuple(int(p) for p in m.group(1).split(".")) if m else None


def _padded(a: tuple[int, ...], n: int) -> tuple[int, ...]:
    return a + (0,) * (n - len(a))


def _cmp(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    n = max(len(a), len(b))
    pa, pb = _padded(a, n), _padded(b, n)
    return (pa > pb) - (pa < pb)


def _clause_ok(version: tuple[int, ...], op: str, target: str) -> bool:
    wildcard = target.endswith(".*")
    t = release_tuple(target[:-2] if wildcard else target)
    if t is None:
        return False  # a pre-release bound: never matched by a final version here
    if op in ("==", "!=") and wildcard:
        same = version[: len(t)] == t or _padded(version, len(t))[: len(t)] == t
        return same if op == "==" else not same
    c = _cmp(version, t)
    if op in ("==", "==="):
        return c == 0
    if op == "!=":
        return c != 0
    if op == ">=":
        return c >= 0
    if op == "<=":
        return c <= 0
    if op == ">":
        return c > 0
    if op == "<":
        return c < 0
    if op == "~=":
        if len(t) < 2:
            return False
        return c >= 0 and _padded(version, len(t))[: len(t) - 1] == t[:-1]
    raise BumpError(f"unknown version operator {op!r}")


_CLAUSE = re.compile(r"^\s*(===|==|!=|~=|>=|<=|>|<)\s*([^\s,;]+)\s*$")


def satisfies(version: str | tuple[int, ...], spec: str) -> bool:
    """Whether a final ``version`` matches a specifier like ``">=5.5.0,<8"`` (empty: any)."""
    v = release_tuple(version) if isinstance(version, str) else version
    if v is None:
        return False
    for clause in (c for c in spec.split(",") if c.strip()):
        m = _CLAUSE.match(clause)
        if m is None:
            raise BumpError(f"cannot read the version specifier {spec!r}")
        if not _clause_ok(v, m.group(1), m.group(2)):
            return False
    return True


@dataclass(frozen=True)
class Requirement:
    name: str  # normalized (PEP 503)
    spec: str
    extra_only: bool  # only with an extra (``; extra == "dev"``): never vendored


_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*\(?([^;()]*)\)?\s*(;.*)?$")


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_requirement(text: str) -> Requirement:
    m = _REQ.match(text)
    if m is None:
        raise BumpError(f"cannot read the requirement {text!r}")
    marker = m.group(4) or ""
    return Requirement(normalize(m.group(1)), m.group(3).strip(), "extra" in marker)


def supports_backend_pythons(requires_python: str | None) -> bool:
    return all(satisfies(v, requires_python or "") for v in PYTHONS)


# -- PyPI --------------------------------------------------------------------------------
@dataclass
class Wheel:
    dist: str  # normalized name
    version: str
    filename: str
    url: str
    sha256: str
    requires: list[Requirement] = field(default_factory=list)


def _pure_wheel(files: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    for f in files:
        name = str(f.get("filename", ""))
        if f.get("packagetype") == "bdist_wheel" and name.endswith("-py3-none-any.whl"):
            return f
    return None


def pypi_release(dist: str, version: str) -> Wheel:
    data = fetch_json(f"{PYPI}/{dist}/{version}/json")
    info = data.get("info") or {}
    if not supports_backend_pythons(info.get("requires_python")):
        raise BumpError(
            f"{dist} {version} requires Python {info.get('requires_python')}: the backend "
            "runs on 3.11 to 3.14"
        )
    f = _pure_wheel(data.get("urls") or [])
    if f is None:
        raise BumpError(f"{dist} {version} has no pure-Python wheel (py3-none-any)")
    reqs = [parse_requirement(r) for r in info.get("requires_dist") or []]
    return Wheel(normalize(dist), version, f["filename"], f["url"], f["digests"]["sha256"], reqs)


def newest_allowed(dist: str, spec: str) -> str:
    """The newest final release of ``dist`` that ``spec`` allows, with a pure wheel and
    support for the backend's Pythons."""
    data = fetch_json(f"{PYPI}/{dist}/json")
    candidates = []
    for version, files in (data.get("releases") or {}).items():
        v = release_tuple(version)
        if v is None or not satisfies(v, spec) or any(f.get("yanked") for f in files):
            continue
        f = _pure_wheel(files)
        if f is None or not supports_backend_pythons(f.get("requires_python")):
            continue
        candidates.append((v, version))
    if not candidates:
        raise BumpError(f"no release of {dist} matches {spec or 'any version'!r}")
    return max(candidates)[1]


def resolve(root: str, version: str) -> list[Wheel]:
    """``root`` at ``version`` and its runtime dependencies (newest allowed), without what
    the project's environment provides; the root first."""
    wheels = [pypi_release(root, version)]
    seen = {normalize(root)}
    todo = list(wheels[0].requires)
    while todo:
        req = todo.pop(0)
        if req.extra_only or req.name in ENV_PROVIDED:
            continue
        if req.name in seen:
            # a second pin on a package already chosen must allow it
            chosen = next(w for w in wheels if w.dist == req.name)
            if not satisfies(chosen.version, req.spec):
                raise BumpError(f"{req.name} {chosen.version} does not match {req.spec!r}")
            continue
        seen.add(req.name)
        wheel = pypi_release(req.name, newest_allowed(req.name, req.spec))
        wheels.append(wheel)
        todo.extend(wheel.requires)
    return wheels


def download_wheel(wheel: Wheel) -> bytes:
    data = fetch(wheel.url)
    digest = hashlib.sha256(data).hexdigest()
    if digest != wheel.sha256:
        raise BumpError(f"{wheel.filename}: sha256 {digest} is not PyPI's {wheel.sha256}")
    return data


def _safe_member(name: str) -> PurePosixPath:
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or not p.parts or ":" in p.parts[0]:
        raise BumpError(f"unsafe path in an archive: {name!r}")
    return p


def _wheel_metadata(zf: zipfile.ZipFile) -> tuple[str | None, Any]:
    info = next(
        (n for n in zf.namelist() if n.count("/") == 1 and n.endswith(".dist-info/METADATA")),
        None,
    )
    if info is None:
        return None, None
    return info.split("/")[0], email.parser.Parser().parsestr(zf.read(info).decode("utf-8"))


def license_of(meta: Any) -> str:
    """The license of a wheel: ``License-Expression``, else a short ``License``, else the
    license classifiers."""
    if meta is None:
        return "unknown"
    expr = meta.get("License-Expression")
    if expr:
        return str(expr).strip()
    text = str(meta.get("License") or "").strip()
    if text and "\n" not in text and len(text) <= 60:
        return text
    classifiers = [
        c.split("::")[-1].strip()
        for c in meta.get_all("Classifier") or []
        if c.startswith("License ::")
    ]
    return ", ".join(classifiers) or "unknown"


def unpack_wheel(wheel: Wheel, data: bytes, vendor: Path) -> dict[str, Any]:
    """Unpack the importable files and the license files; the manifest entry."""
    top: set[str] = set()
    licenses: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        dist_info, meta = _wheel_metadata(zf)
        for name in zf.namelist():
            if name.endswith("/"):
                continue
            p = _safe_member(name)
            head = p.parts[0]
            if head.endswith(".dist-info"):
                if len(p.parts) >= 2 and (
                    p.parts[1] == "licenses" or _LICENSE_FILE.match(p.parts[-1])
                ):
                    rest = p.parts[2:] if p.parts[1] == "licenses" else p.parts[1:]
                    rel = PurePosixPath("licenses", wheel.dist, *rest)
                    target = vendor.joinpath(*rel.parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(zf.read(name))
                    licenses.append(str(rel))
                continue
            if head.endswith(".data"):
                continue
            top.add(head[:-3] if head.endswith(".py") and len(p.parts) == 1 else head)
            target = vendor.joinpath(*p.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(name))
    if dist_info is None:
        raise BumpError(f"{wheel.filename} has no METADATA")
    if not licenses:
        raise BumpError(f"{wheel.filename} ships no license file")
    return {
        "version": wheel.version,
        "wheel": wheel.filename,
        "sha256": wheel.sha256,
        "url": f"https://pypi.org/project/{wheel.dist}/{wheel.version}/",
        "license": license_of(meta),
        "top_level": sorted(top),
        "licenses": sorted(licenses),
        "requires": [f"{r.name}{r.spec}" for r in wheel.requires if not r.extra_only],
    }


def vendor_tessellate(version: str, plugin: Path = PLUGIN) -> dict[str, Any]:
    """Replace ``backend/_vendor/`` with ocp_tessellate ``version`` and its dependencies."""
    if release_tuple(version) is None:
        raise BumpError(f"not a release version: {version!r}")
    wheels = resolve(TESSELLATE, version)
    blobs = [(w, download_wheel(w)) for w in wheels]
    vendor = plugin / "backend" / "_vendor"
    staging = vendor.with_name("_vendor.new")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        packages = {w.dist: unpack_wheel(w, b, staging) for w, b in blobs}
        manifest = {
            "comment": "written by tools/bump_cad_viewer.py --tessellate; do not edit",
            "root": normalize(TESSELLATE),
            "env_provided": sorted(ENV_PROVIDED),
            "packages": packages,
        }
        (staging / "VENDOR.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        (staging / "README.md").write_text(_VENDOR_README, encoding="utf-8", newline="\n")
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(vendor, ignore_errors=True)
    staging.rename(vendor)
    return manifest


_VENDOR_README = """\
# Vendored Python packages (do not edit)

Written by `tools/bump_cad_viewer.py --tessellate X.Y.Z` from the wheels on PyPI (sha256
checked): ocp_tessellate and its pure-Python dependencies. `VENDOR.json` lists each
package, version, license and license files (`licenses/<dist>/`). The backend imports them
ahead of the project's own packages (`backend/vendored.py`) without installing anything.
"""


# -- npm -----------------------------------------------------------------------------------
def verify_integrity(data: bytes, integrity: str) -> None:
    """Check an npm ``dist.integrity`` (Subresource Integrity, ``sha512-<base64>``)."""
    algo, _, expected = integrity.partition("-")
    if algo != "sha512" or not expected:
        raise BumpError(f"unsupported integrity {integrity!r} (sha512 expected)")
    got = base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")
    if got != expected:
        raise BumpError(f"the tarball's sha512 {got} is not the registry's {expected}")


def parse_bundled(text: str) -> list[dict[str, str]]:
    """The components three-cad-viewer's ``THIRD_PARTY_LICENSES`` lists (each heading
    ``name version (license)``, the next line its URL)."""
    lines = text.splitlines()
    out = []
    for i, line in enumerate(lines):
        m = _BUNDLED.match(line.strip())
        if m is None:
            continue
        url = lines[i + 1].strip() if i + 1 < len(lines) else ""
        out.append(
            {
                "name": m.group("name"),
                "version": m.group("version"),
                "license": m.group("license"),
                "url": url if url.startswith("http") else "",
            }
        )
    return out


def vendor_tcv(version: str, plugin: Path = PLUGIN) -> dict[str, Any]:
    """Replace ``web/vendor/three-cad-viewer/`` with ``version`` from npm."""
    if release_tuple(version) is None:
        raise BumpError(f"not a release version: {version!r}")
    meta = fetch_json(f"{NPM}/{TCV}/{version}")
    dist = meta.get("dist") or {}
    tarball, integrity = dist.get("tarball"), dist.get("integrity")
    if not tarball or not integrity:
        raise BumpError(f"{TCV} {version}: the registry gives no tarball / integrity")
    data = fetch(tarball)
    verify_integrity(data, integrity)
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for member in tf.getmembers():
            if member.name in TCV_FILES and member.isfile():
                f = tf.extractfile(member)
                assert f is not None
                files[TCV_FILES[member.name]] = f.read()
        pkg_member = tf.getmember("package/package.json")
        pkg_file = tf.extractfile(pkg_member)
        package = json.loads(pkg_file.read()) if pkg_file else {}
    missing = sorted(set(TCV_FILES.values()) - set(files))
    if missing:
        raise BumpError(f"{TCV} {version}: the tarball has no {', '.join(missing)}")
    if package.get("version") != version:
        raise BumpError(f"the tarball is version {package.get('version')}, not {version}")
    target = plugin / "web" / "vendor" / TCV
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    for name, blob in files.items():
        (target / name).write_bytes(blob)
    manifest = {
        "comment": "written by tools/bump_cad_viewer.py --tcv; do not edit",
        "name": TCV,
        "version": version,
        "license": package.get("license", "unknown"),
        "tarball": tarball,
        "integrity": integrity,
        "files": {name: hashlib.sha256(blob).hexdigest() for name, blob in sorted(files.items())},
        "bundled": parse_bundled(files["THIRD_PARTY_LICENSES"].decode("utf-8", "replace")),
    }
    (target / "VERSION.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return manifest


# -- THIRD_PARTY_LICENSES.md -----------------------------------------------------------
def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def third_party_md(plugin: Path = PLUGIN) -> str:
    py = _read_json(plugin / "backend" / "_vendor" / "VENDOR.json")
    js = _read_json(plugin / "web" / "vendor" / TCV / "VERSION.json")
    out = [
        "# Third-party components of OCP CAD Preview",
        "",
        "The plugin itself is MIT licensed (the repository's `LICENSE`). It ships the",
        "components below unchanged, each under its own license; the full license texts are",
        "next to them. This file is written by `tools/bump_cad_viewer.py` — do not edit it.",
        "",
        "## Python — `backend/_vendor/` (the backend's tessellation)",
        "",
    ]
    if py:
        out += ["| Component | Version | License | License text |", "|---|---|---|---|"]
        for dist, p in py["packages"].items():
            texts = ", ".join(f"`backend/_vendor/{t}`" for t in p["licenses"])
            out.append(f"| [{dist}]({p['url']}) | {p['version']} | {p['license']} | {texts} |")
        provided = ", ".join(sorted(py.get("env_provided", [])))
        out += [
            "",
            "Not shipped — taken from the project's Python environment: CadQuery /",
            f"build123d themselves and {provided}.",
        ]
    else:
        out.append("(not vendored yet: `tools/bump_cad_viewer.py --tessellate X.Y.Z`)")
    out += ["", f"## JavaScript — `web/vendor/{TCV}/` (the 3D view)", ""]
    if js:
        out += [
            "| Component | Version | License | License text |",
            "|---|---|---|---|",
            f"| [{TCV}](https://github.com/bernhard-42/three-cad-viewer) | {js['version']} |"
            f" {js['license']} | `web/vendor/{TCV}/LICENSE` |",
        ]
        if js.get("bundled"):
            out += [
                "",
                f"Bundled inside {TCV}'s build (texts: `web/vendor/{TCV}/THIRD_PARTY_LICENSES`):",
                "",
                "| Component | Version | License |",
                "|---|---|---|",
            ]
            for b in js["bundled"]:
                name = f"[{b['name']}]({b['url']})" if b.get("url") else b["name"]
                out.append(f"| {name} | {b['version']} | {b['license']} |")
    else:
        out.append("(not vendored yet: `tools/bump_cad_viewer.py --tcv X.Y.Z`)")
    return "\n".join(out) + "\n"


def write_third_party(plugin: Path = PLUGIN) -> Path:
    path = plugin / "THIRD_PARTY_LICENSES.md"
    path.write_text(third_party_md(plugin), encoding="utf-8", newline="\n")
    return path


# -- --check -------------------------------------------------------------------------------
def check(plugin: Path = PLUGIN) -> list[str]:
    """One line per vendored component: its version and the newest upstream one."""
    lines = []
    js = _read_json(plugin / "web" / "vendor" / TCV / "VERSION.json")
    latest = (fetch_json(f"{NPM}/{TCV}").get("dist-tags") or {}).get("latest", "?")
    current = js["version"] if js else "(none)"
    lines.append(_check_line(TCV, current, latest))
    py = _read_json(plugin / "backend" / "_vendor" / "VENDOR.json")
    packages = py["packages"] if py else {}
    root = packages.get(normalize(TESSELLATE))
    latest = str((fetch_json(f"{PYPI}/{TESSELLATE}/json").get("info") or {}).get("version"))
    lines.append(_check_line(TESSELLATE, root["version"] if root else "(none)", latest))
    pins: dict[str, str] = {}
    for p in packages.values():
        for r in p.get("requires", []):
            req = parse_requirement(r)
            pins[req.name] = ",".join(s for s in (pins.get(req.name, ""), req.spec) if s)
    for dist, p in packages.items():
        if dist == normalize(TESSELLATE):
            continue
        allowed = newest_allowed(dist, pins.get(dist, ""))
        lines.append(_check_line(dist, p["version"], allowed, "allowed by the pins"))
    return lines


def _check_line(name: str, current: str, latest: str, what: str = "upstream") -> str:
    a, b = release_tuple(current), release_tuple(latest)
    newer = a is None or (b is not None and b > a)
    flag = f"newer {what}: {latest}" if newer else "up to date"
    return f"{name:<20} {current:<10} {flag}"


def main(argv: list[str] | None = None, out: Callable[[str], None] = print) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--tcv", metavar="X.Y.Z", help="vendor three-cad-viewer X.Y.Z from npm")
    ap.add_argument("--tessellate", metavar="X.Y.Z", help="vendor ocp_tessellate X.Y.Z")
    ap.add_argument("--check", action="store_true", help="list newer upstream versions")
    ap.add_argument("--plugin-dir", type=Path, default=PLUGIN, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if not (args.tcv or args.tessellate or args.check):
        ap.print_usage(sys.stderr)
        return 2
    plugin: Path = args.plugin_dir
    try:
        if args.tcv:
            m = vendor_tcv(args.tcv, plugin)
            out(f"{TCV} {m['version']} → {plugin / 'web' / 'vendor' / TCV}")
        if args.tessellate:
            m = vendor_tessellate(args.tessellate, plugin)
            for dist, p in m["packages"].items():
                out(f"{dist} {p['version']} ({p['license']})")
        if args.tcv or args.tessellate:
            out(f"wrote {write_third_party(plugin)}")
        if args.check:
            for line in check(plugin):
                out(line)
    except BumpError as e:
        out(f"error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
