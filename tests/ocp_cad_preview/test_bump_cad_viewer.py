"""tools/bump_cad_viewer.py with fake npm / PyPI downloads (no network)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tools import bump_cad_viewer as bump


def wheel(dist: str, version: str, files: dict[str, str], *, license_expr: str = "MIT") -> bytes:
    buf = io.BytesIO()
    info = f"{dist.replace('-', '_')}-{version}.dist-info"
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
        zf.writestr(
            f"{info}/METADATA",
            f"Metadata-Version: 2.4\nName: {dist}\nVersion: {version}\n"
            f"License-Expression: {license_expr}\n",
        )
        zf.writestr(f"{info}/licenses/LICENSE", f"{dist} license text\n")
        zf.writestr(f"{info}/RECORD", "")
    return buf.getvalue()


class FakeNet:
    """PyPI and npm answers keyed by URL."""

    def __init__(self) -> None:
        self.urls: dict[str, bytes] = {}
        self.pypi: dict[str, dict[str, Any]] = {}

    def add_wheel(
        self,
        dist: str,
        version: str,
        files: dict[str, str],
        requires: list[str] | None = None,
        requires_python: str = ">=3.10",
        **kw: Any,
    ) -> None:
        blob = wheel(dist, version, files, **kw)
        filename = f"{dist.replace('-', '_')}-{version}-py3-none-any.whl"
        url = f"https://files.example/{filename}"
        self.urls[url] = blob
        entry = {
            "filename": filename,
            "packagetype": "bdist_wheel",
            "url": url,
            "digests": {"sha256": hashlib.sha256(blob).hexdigest()},
            "requires_python": requires_python,
            "yanked": False,
        }
        project = self.pypi.setdefault(dist, {"releases": {}, "info": {}})
        project["releases"][version] = [entry]
        project["info"] = {
            "version": max(project["releases"], key=lambda v: bump.release_tuple(v) or ())
        }
        self.urls[f"{bump.PYPI}/{dist}/{version}/json"] = json.dumps(
            {
                "info": {"requires_dist": requires or [], "requires_python": requires_python},
                "urls": [entry],
            }
        ).encode()
        self.urls[f"{bump.PYPI}/{dist}/json"] = json.dumps(project).encode()

    def add_tcv(self, version: str, *, tamper: bool = False) -> None:
        buf = io.BytesIO()
        third = (
            "Third-party software bundled in three-cad-viewer\n\n"
            "three 0.187.0 (MIT)\nhttps://github.com/mrdoob/three.js\n\nMIT text\n\n"
            "postprocessing 6.39.6 (Zlib)\nhttps://github.com/pmndrs/postprocessing\n\nZlib\n"
        )
        members = {
            "package/dist/three-cad-viewer.esm.min.js": "export const v = 1;",
            "package/dist/three-cad-viewer.css": ".tcv {}",
            "package/dist/three-cad-viewer.js": "not copied",
            "package/LICENSE": "MIT tcv",
            "package/THIRD_PARTY_LICENSES": third,
            "package/package.json": json.dumps({"version": version, "license": "MIT"}),
        }
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, text in members.items():
                data = text.encode()
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
        blob = buf.getvalue()
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(blob).digest()).decode()
        url = f"https://npm.example/tcv-{version}.tgz"
        self.urls[url] = blob + (b"x" if tamper else b"")
        self.urls[f"{bump.NPM}/{bump.TCV}/{version}"] = json.dumps(
            {"dist": {"tarball": url, "integrity": integrity}}
        ).encode()
        self.urls[f"{bump.NPM}/{bump.TCV}"] = json.dumps(
            {"dist-tags": {"latest": version}}
        ).encode()

    def __call__(self, url: str) -> bytes:
        if url not in self.urls:
            raise OSError(f"404 {url}")
        return self.urls[url]


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> FakeNet:
    fake = FakeNet()
    monkeypatch.setattr(bump, "fetch", fake)
    return fake


@pytest.fixture
def plugin(tmp_path: Path) -> Path:
    p = tmp_path / "ocp_cad_preview"
    (p / "backend").mkdir(parents=True)
    return p


def tessellate_world(net: FakeNet) -> None:
    net.add_wheel(
        "ocp-tessellate",
        "3.7.0",
        {"ocp_tessellate/__init__.py": "V = '3.7.0'\n"},
        requires=[
            "webcolors>=24.8.0",
            "numpy>=2.0",
            "cachetools<8,>=5.5.0",
            "typing_extensions>=4.0",
            'pytest; extra == "dev"',
        ],
        license_expr="Apache-2.0",
    )
    net.add_wheel("webcolors", "25.10.0", {"webcolors/__init__.py": ""})
    net.add_wheel("cachetools", "7.3.5", {"cachetools/__init__.py": "V = 7\n"})
    net.add_wheel("cachetools", "8.0.4", {"cachetools/__init__.py": "V = 8\n"})
    net.add_wheel("cachetools", "7.4.0", {"cachetools/__init__.py": ""}, requires_python=">=3.12")
    net.add_wheel("typing-extensions", "4.16.0", {"typing_extensions.py": ""})


def test_specifiers() -> None:
    assert bump.satisfies("7.3.5", "<8,>=5.5.0")
    assert not bump.satisfies("8.0.0", "<8,>=5.5.0")
    assert bump.satisfies("2.0", "~=2.0") and not bump.satisfies("3.0", "~=2.0")
    assert bump.satisfies("1.10.4", "~=1.10.0") and not bump.satisfies("1.11", "~=1.10.0")
    assert bump.satisfies("3.11", ">=3.10") and not bump.satisfies("3.11", ">=3.12")
    assert bump.satisfies("1.4.2", "==1.4.*") and bump.satisfies("1.5", "!=1.4.*")
    assert bump.satisfies("1.0", "")
    assert bump.release_tuple("1.0rc1") is None
    req = bump.parse_requirement("Typing_Extensions (>=4.0) ; python_version < '3.13'")
    assert (req.name, req.spec, req.extra_only) == ("typing-extensions", ">=4.0", False)
    assert bump.parse_requirement('black; extra == "dev"').extra_only


def test_tessellate_vendors_the_wheels_respecting_the_pins(net: FakeNet, plugin: Path) -> None:
    tessellate_world(net)
    out: list[str] = []
    assert bump.main(["--tessellate", "3.7.0", "--plugin-dir", str(plugin)], out.append) == 0
    vendor = plugin / "backend" / "_vendor"
    manifest = json.loads((vendor / "VENDOR.json").read_text(encoding="utf-8"))
    versions = {d: p["version"] for d, p in manifest["packages"].items()}
    # cachetools: <8 from the pin, 7.4.0 skipped (no Python 3.11); numpy / pytest not vendored
    assert versions == {
        "ocp-tessellate": "3.7.0",
        "webcolors": "25.10.0",
        "cachetools": "7.3.5",
        "typing-extensions": "4.16.0",
    }
    assert (vendor / "cachetools" / "__init__.py").read_text() == "V = 7\n"
    assert (vendor / "typing_extensions.py").exists()
    assert (vendor / "licenses" / "ocp-tessellate" / "LICENSE").exists()
    assert manifest["packages"]["typing-extensions"]["top_level"] == ["typing_extensions"]
    assert manifest["packages"]["ocp-tessellate"]["license"] == "Apache-2.0"
    assert not list(vendor.glob("*.dist-info"))
    md = (plugin / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
    assert "| 3.7.0 | Apache-2.0 |" in md and "cachetools" in md
    assert "not vendored yet: `tools/bump_cad_viewer.py --tcv" in md


def test_tessellate_refuses_a_wrong_checksum_and_keeps_the_old_copy(
    net: FakeNet, plugin: Path
) -> None:
    tessellate_world(net)
    vendor = plugin / "backend" / "_vendor"
    vendor.mkdir()
    (vendor / "old.txt").write_text("keep")
    url = next(u for u in net.urls if u.endswith("webcolors-25.10.0-py3-none-any.whl"))
    net.urls[url] += b"tampered"
    out: list[str] = []
    assert bump.main(["--tessellate", "3.7.0", "--plugin-dir", str(plugin)], out.append) == 1
    assert "sha256" in out[-1]
    assert (vendor / "old.txt").read_text() == "keep"


def test_unsafe_wheel_paths_are_refused() -> None:
    with pytest.raises(bump.BumpError):
        bump._safe_member("../evil.py")
    with pytest.raises(bump.BumpError):
        bump._safe_member("/abs.py")


def test_tcv_checks_the_integrity_and_copies_the_files(net: FakeNet, plugin: Path) -> None:
    net.add_tcv("5.2.1")
    assert bump.main(["--tcv", "5.2.1", "--plugin-dir", str(plugin)], lambda s: None) == 0
    target = plugin / "web" / "vendor" / "three-cad-viewer"
    assert sorted(p.name for p in target.iterdir()) == [
        "LICENSE",
        "THIRD_PARTY_LICENSES",
        "VERSION.json",
        "three-cad-viewer.css",
        "three-cad-viewer.esm.min.js",
    ]
    meta = json.loads((target / "VERSION.json").read_text(encoding="utf-8"))
    assert meta["version"] == "5.2.1" and meta["integrity"].startswith("sha512-")
    assert [b["name"] for b in meta["bundled"]] == ["three", "postprocessing"]
    assert meta["bundled"][1] == {
        "name": "postprocessing",
        "version": "6.39.6",
        "license": "Zlib",
        "url": "https://github.com/pmndrs/postprocessing",
    }
    md = (plugin / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
    assert "three-cad-viewer" in md and "| 0.187.0 | MIT |" in md


def test_tcv_refuses_a_tampered_tarball(net: FakeNet, plugin: Path) -> None:
    net.add_tcv("5.2.1", tamper=True)
    out: list[str] = []
    assert bump.main(["--tcv", "5.2.1", "--plugin-dir", str(plugin)], out.append) == 1
    assert "sha512" in out[-1]
    assert not (plugin / "web").exists()


def test_check_lists_newer_versions(net: FakeNet, plugin: Path) -> None:
    tessellate_world(net)
    net.add_tcv("5.2.1")
    bump.main(["--tessellate", "3.7.0", "--tcv", "5.2.1", "--plugin-dir", str(plugin)], print)
    net.add_tcv("5.3.0")
    net.add_wheel("webcolors", "25.11.0", {"webcolors/__init__.py": ""})
    out: list[str] = []
    assert bump.main(["--check", "--plugin-dir", str(plugin)], out.append) == 0
    text = "\n".join(out)
    assert "three-cad-viewer     5.2.1      newer upstream: 5.3.0" in text
    assert "ocp-tessellate       3.7.0      up to date" in text
    assert "newer allowed by the pins: 25.11.0" in text
    assert "cachetools           7.3.5      up to date" in text


def test_no_arguments_is_a_usage_error() -> None:
    assert bump.main([], print) == 2
