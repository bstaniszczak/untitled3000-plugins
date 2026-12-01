"""The vendored Mermaid build: the pinned version, untouched files, no dynamic code that the
pages' CSP would refuse — and ``tools/bump_mermaid.py`` against a fake registry."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import tarfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
VENDOR = REPO / "django_map" / "web" / "vendor" / "mermaid"
PINNED = "12.4.0"


def tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "bump_mermaid", REPO / "tools" / "bump_mermaid.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_vendored_build_is_the_pinned_one() -> None:
    manifest = json.loads((VENDOR / "VERSION.json").read_text(encoding="utf-8"))
    assert manifest["package"] == "mermaid" and manifest["version"] == PINNED
    assert manifest["license"] == "MIT"
    assert manifest["integrity"].startswith("sha512-")
    assert set(manifest["files"]) == {"mermaid.min.js", "LICENSE", "THIRD_PARTY_NOTICES"}
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((VENDOR / name).read_bytes()).hexdigest() == digest, name
    assert sorted(p.name for p in VENDOR.iterdir()) == sorted([*manifest["files"], "VERSION.json"])
    assert "MIT License" in (VENDOR / "LICENSE").read_text(encoding="utf-8")


def test_no_dynamic_code_the_csp_refuses() -> None:
    js = (VENDOR / "mermaid.min.js").read_text(encoding="utf-8")
    assert tool().dynamic_code(js) == []
    assert 'globalThis["mermaid"]' in js  # the classic script sets window.mermaid


def test_dynamic_code_check() -> None:
    t = tool()
    assert t.dynamic_code('a=b||c||Function("return this")();') == []
    assert t.dynamic_code("function f(t){return i(a),a(),a(),t;(0,eval)(t)}") == []
    assert t.dynamic_code("x=eval(code)") != []
    assert t.dynamic_code("x=new Function('a', body)") != []
    assert t.dynamic_code("y=Function(body)()") != []
    assert t.dynamic_code("o.eval(x); evaluate(x); f.evalFoo(1)") == []


def fake_registry(files: dict[str, bytes], *, integrity: str | None = None) -> dict[str, bytes]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    tgz = buf.getvalue()
    good = "sha512-" + base64.b64encode(hashlib.sha512(tgz).digest()).decode()
    meta = {
        "version": "9.9.9",
        "license": "MIT",
        "dist": {"tarball": "https://registry/mermaid-9.9.9.tgz", "integrity": integrity or good},
    }
    return {
        "https://registry.npmjs.org/mermaid/9.9.9": json.dumps(meta).encode(),
        "https://registry.npmjs.org/mermaid/latest": json.dumps(meta).encode(),
        "https://registry/mermaid-9.9.9.tgz": tgz,
    }


def run_tool(monkeypatch: pytest.MonkeyPatch, urls: dict[str, bytes], target: Path) -> Any:
    t = tool()
    monkeypatch.setattr(t, "fetch", lambda url: urls[url])
    return t, t.bump("9.9.9", target)


GOOD = {
    "package/dist/mermaid.min.js": b'var m=1;globalThis["mermaid"]=m;',
    "package/LICENSE": b"MIT License",
    "package/README.md": b"not copied",
}


def test_bump(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "vendor"
    target.mkdir()
    (target / "old.js").write_text("x")
    _t, manifest = run_tool(monkeypatch, fake_registry(GOOD), target)
    assert manifest["version"] == "9.9.9"
    assert sorted(p.name for p in target.iterdir()) == ["LICENSE", "VERSION.json", "mermaid.min.js"]
    written = json.loads((target / "VERSION.json").read_text(encoding="utf-8"))
    assert written["files"]["LICENSE"] == hashlib.sha256(b"MIT License").hexdigest()


def test_bump_refuses_a_bad_tarball(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    t = tool()
    urls = fake_registry(GOOD, integrity="sha512-AAAA")
    monkeypatch.setattr(t, "fetch", lambda url: urls[url])
    with pytest.raises(t.BumpError, match="does not match"):
        t.bump("9.9.9", tmp_path)
    urls = fake_registry({**GOOD, "package/dist/mermaid.min.js": b"x=eval(y)"})
    monkeypatch.setattr(t, "fetch", lambda url: urls[url])
    with pytest.raises(t.BumpError, match="CSP"):
        t.bump("9.9.9", tmp_path)
    urls = fake_registry({"package/LICENSE": b"MIT"})
    monkeypatch.setattr(t, "fetch", lambda url: urls[url])
    with pytest.raises(t.BumpError, match=r"no mermaid\.min\.js"):
        t.bump("9.9.9", tmp_path)
    with pytest.raises(t.BumpError, match="exact version"):
        t.bump("12", tmp_path)
    assert not any(tmp_path.iterdir())


def test_check(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    t = tool()
    urls = fake_registry(GOOD)
    monkeypatch.setattr(t, "fetch", lambda url: urls[url])
    assert t.main(["--check"]) == 0
    assert capsys.readouterr().out.strip() == f"vendored: {PINNED}; newest on npm: 9.9.9"
    assert t.main([]) == 2
