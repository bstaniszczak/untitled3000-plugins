"""Update the Mermaid build the Django map's diagram pane ships.

    uv run python tools/bump_mermaid.py --check      # is there a newer Mermaid on npm?
    uv run python tools/bump_mermaid.py 12.4.0       # vendor exactly this version

Downloads the npm tarball of ``mermaid``, checks it against the registry's
``dist.integrity`` (sha512), and copies ``dist/mermaid.min.js`` (the self-contained,
minified build: one classic script that sets ``window.mermaid``), ``LICENSE`` and
``THIRD_PARTY_NOTICES`` into ``django_map/web/vendor/mermaid/`` with a ``VERSION.json``
(version, integrity, the sha256 of each file).

It also checks the build against the plugin pages' Content Security Policy (no ``eval``,
no ``new Function``): every ``eval`` / ``Function(`` in the file must be one of the known
unreachable or never-taken spots (:data:`KNOWN_DYNAMIC_CODE`); anything else stops the
update for a human to look at. The tool uses the standard library only; the network is
reached through :func:`fetch` (the tests replace it). Exit code 0 = done, 1 = a problem
(printed), 2 = wrong arguments.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import sys
import tarfile
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "django_map" / "web" / "vendor" / "mermaid"
NPM = "https://registry.npmjs.org"
PACKAGE = "mermaid"
FILES = {
    "package/dist/mermaid.min.js": "mermaid.min.js",
    "package/LICENSE": "LICENSE",
    "package/THIRD_PARTY_NOTICES": "THIRD_PARTY_NOTICES",
}
REQUIRED = {"mermaid.min.js", "LICENSE"}

# Dynamic code in the build that never runs under the pages' CSP:
# * lodash's global lookup `x||y||Function("return this")()` — `self` exists in a page, so
#   the Function call is never reached;
# * chevrotain's toFastProperties `…,a(),a(),t;(0,eval)(t)}` — after its `return`.
KNOWN_DYNAMIC_CODE = (
    re.compile(r"\|\|Function\(\"return this\"\)\(\)"),
    re.compile(r"return [^;{}]{0,200},t;\(0,eval\)\(t\)\}"),
)
_DYNAMIC = re.compile(r"(?<![\w$.])(?:new\s+Function\b|Function\s*\(|eval\s*\)?\s*\()")


class BumpError(Exception):
    """A problem that stops the update (the message says what went wrong)."""


def fetch(url: str) -> bytes:
    """GET ``url`` (the tests replace this function)."""
    req = urllib.request.Request(url, headers={"User-Agent": "u3k-plugins-vendor-tool"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def fetch_json(url: str) -> Any:
    try:
        return json.loads(fetch(url))
    except (OSError, ValueError) as e:
        raise BumpError(f"cannot read {url}: {e}") from None


def integrity_of(data: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")


def dynamic_code(js: str) -> list[str]:
    """Spots of ``eval`` / ``Function(`` that are not known to be unreachable (each as a
    short excerpt); ``[]`` = fine under a CSP without ``'unsafe-eval'``."""
    known: list[tuple[int, int]] = []
    for pattern in KNOWN_DYNAMIC_CODE:
        known += [(m.start(), m.end()) for m in pattern.finditer(js)]
    out: list[str] = []
    for m in _DYNAMIC.finditer(js):
        if any(a <= m.start() < b for a, b in known):
            continue
        out.append(js[max(0, m.start() - 60) : m.end() + 40].replace("\n", " "))
    return out


def current_version(target: Path = TARGET) -> str | None:
    try:
        return json.loads((target / "VERSION.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return None


def latest_version() -> str:
    data = fetch_json(f"{NPM}/{PACKAGE}/latest")
    version = data.get("version") if isinstance(data, dict) else None
    if not isinstance(version, str):
        raise BumpError("the registry names no latest version")
    return version


def bump(version: str, target: Path = TARGET) -> dict[str, Any]:
    """Vendor ``version``; returns the new ``VERSION.json`` content."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise BumpError(f"{version!r} is not an exact version X.Y.Z")
    meta = fetch_json(f"{NPM}/{PACKAGE}/{version}")
    dist = meta.get("dist") if isinstance(meta, dict) else None
    if not isinstance(dist, dict) or not dist.get("tarball") or not dist.get("integrity"):
        raise BumpError(f"{PACKAGE} {version}: no tarball / integrity in the registry")
    integrity = str(dist["integrity"])
    if not integrity.startswith("sha512-"):
        raise BumpError(f"{PACKAGE} {version}: integrity is not sha512 ({integrity[:16]}…)")
    tarball = fetch(str(dist["tarball"]))
    if integrity_of(tarball) != integrity:
        raise BumpError(f"{PACKAGE} {version}: the tarball does not match dist.integrity")
    found: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as tar:
        for member in tar.getmembers():
            name = FILES.get(member.name)
            if name is None or not member.isfile():
                continue
            f = tar.extractfile(member)
            if f is not None:
                found[name] = f.read()
    missing = sorted(REQUIRED - set(found))
    if missing:
        raise BumpError(f"{PACKAGE} {version}: the tarball has no {', '.join(missing)}")
    problems = dynamic_code(found["mermaid.min.js"].decode("utf-8", "replace"))
    if problems:
        listed = "\n".join(f"  … {p} …" for p in problems[:10])
        raise BumpError(
            f"{PACKAGE} {version}: eval / Function in the build (CSP forbids them):\n{listed}"
        )
    target.mkdir(parents=True, exist_ok=True)
    for old in target.iterdir():
        if old.is_file():
            old.unlink()
    for name, data in found.items():
        (target / name).write_bytes(data)
    manifest = {
        "package": PACKAGE,
        "version": version,
        "license": str(meta.get("license") or ""),
        "tarball": str(dist["tarball"]),
        "integrity": integrity,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(found.items())},
        "csp": "no reachable eval / new Function (tools/bump_mermaid.py)",
    }
    with (target / "VERSION.json").open("w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("version", nargs="?", help="the exact Mermaid version to vendor")
    p.add_argument("--check", action="store_true", help="compare with the newest on npm")
    ns = p.parse_args(argv)
    if bool(ns.version) == bool(ns.check):
        p.print_usage(sys.stderr)
        return 2
    try:
        if ns.check:
            have, latest = current_version(), latest_version()
            print(f"vendored: {have or 'none'}; newest on npm: {latest}")
            return 0
        manifest = bump(ns.version)
    except BumpError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"vendored {PACKAGE} {manifest['version']} into {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
