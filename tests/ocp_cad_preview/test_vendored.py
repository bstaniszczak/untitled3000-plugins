"""The committed vendor folders are what tools/bump_cad_viewer.py wrote (no hand edits)."""

from __future__ import annotations

import hashlib
import json

import pytest

from tools import bump_cad_viewer as bump

PLUGIN = bump.PLUGIN


def test_python_packages_match_the_manifest() -> None:
    vendor = PLUGIN / "backend" / "_vendor"
    py = json.loads((vendor / "VENDOR.json").read_text("utf-8"))
    assert "ocp-tessellate" in py["packages"]
    for dist, p in py["packages"].items():
        for top in p["top_level"]:
            assert (vendor / top).is_dir() or (vendor / f"{top}.py").is_file(), dist
        assert p["licenses"], dist
        for lic in p["licenses"]:
            assert (vendor / lic).is_file()


def test_three_cad_viewer_files_match_the_manifest() -> None:
    tcv = PLUGIN / "web" / "vendor" / "three-cad-viewer"
    if not (tcv / "VERSION.json").exists():
        pytest.skip("three-cad-viewer is not vendored in this checkout")
    meta = json.loads((tcv / "VERSION.json").read_text("utf-8"))
    for name, digest in meta["files"].items():
        assert hashlib.sha256((tcv / name).read_bytes()).hexdigest() == digest, name


def test_third_party_licenses_is_up_to_date() -> None:
    text = (PLUGIN / "THIRD_PARTY_LICENSES.md").read_text("utf-8")
    assert text == bump.third_party_md(PLUGIN), "run tools/bump_cad_viewer.py"
