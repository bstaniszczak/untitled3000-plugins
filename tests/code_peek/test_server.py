"""The project index: definitions across files and languages, methods defined elsewhere,
subtypes, unsaved text, the file limit and the cache."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from code_peek.peek_backend import server


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "shapes.py").write_text(
        "class Shape:\n    def area(self):\n        return 0\n"
    )
    (tmp_path / "pkg" / "square.py").write_text(
        "from .shapes import Shape\n\nclass Square(Shape):\n    side = 1\n"
    )
    (tmp_path / "go").mkdir()
    (tmp_path / "go" / "s.go").write_text("package g\ntype Shape struct { W int }\n")
    (tmp_path / "go" / "m.go").write_text("package g\nfunc (s Shape) Area() int { return s.W }\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.py").write_text("class Shape: pass\n")
    return tmp_path


def handlers() -> server.Handlers:
    return server.Handlers()


def test_peek_by_name_across_files(project: Path) -> None:
    h = handlers()
    sq = project / "pkg" / "square.py"
    res = h.peek(
        {"root": str(project), "path": str(sq), "text": sq.read_text(), "name": "Shape", "line": 2}
    )
    t = res["type"]
    assert t["name"] == "Shape" and t["lang"] == "python"
    assert os.path.basename(t["path"]) == "shapes.py"  # not node_modules, not the Go one
    assert [s["name"] for s in t["subtypes"]] == ["Square"]
    assert res["others"] == []


def test_go_methods_from_another_file(project: Path) -> None:
    h = handlers()
    s = project / "go" / "s.go"
    t = h.peek({"root": str(project), "path": str(s), "text": s.read_text(), "name": "Shape"})[
        "type"
    ]
    assert t["lang"] == "go" and [m["name"] for m in t["extra"]] == ["Area"]
    assert os.path.basename(t["extra"][0]["path"]) == "m.go"


def test_peek_around_the_caret_and_unsaved_text(project: Path) -> None:
    h = handlers()
    sq = project / "pkg" / "square.py"
    text = sq.read_text() + "\nclass Fresh:\n    pass\n"
    res = h.peek({"root": str(project), "path": str(sq), "text": text, "name": "pass", "line": 6})
    assert res["type"]["name"] == "Fresh"
    found = h.find({"root": str(project), "path": str(sq), "text": text, "name": "Fresh"})
    assert [f["name"] for f in found] == ["Fresh"]
    assert h.peek({"root": str(project), "path": str(sq), "text": text, "line": 0})["type"] is None


def test_find_prefers_the_current_file(project: Path) -> None:
    h = handlers()
    other = project / "pkg" / "other.py"
    other.write_text("class Shape:\n    pass\n")
    found = h.find(
        {"root": str(project), "path": str(other), "text": other.read_text(), "name": "Shape"}
    )
    assert [os.path.basename(f["path"]) for f in found] == ["other.py", "shapes.py"]


def test_limit_and_cache(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    idx = server.Index(str(project), max_files=1)
    idx.refresh(force=True)
    assert idx.truncated and len(idx.files) == 1
    idx = server.Index(str(project))
    calls: list[str] = []
    real = server.extract

    def counting(lang: str, src: bytes) -> Any:
        calls.append(lang)
        return real(lang, src)

    monkeypatch.setattr(server, "extract", counting)
    idx.refresh(force=True)
    first = len(calls)
    idx.refresh(force=True)
    assert len(calls) == first  # unchanged files are not read again
    (project / "pkg" / "shapes.py").write_text(
        "class Shape:\n    pass\n\nclass Circle(Shape):\n    pass\n"
    )
    os.utime(project / "pkg" / "shapes.py", (1, 1))
    idx.refresh(force=True)
    assert len(calls) == first + 1


def test_no_root_uses_the_file_alone(tmp_path: Path) -> None:
    h = handlers()
    res = h.find(
        {"root": None, "path": str(tmp_path / "a.rs"), "text": "struct A { x: i32 }\n", "name": "A"}
    )
    assert [r["kind"] for r in res] == ["struct"]
    assert h.find({"root": None, "path": None, "text": None, "name": "A"}) == []


def test_no_root_is_the_folder_without_subfolders(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.rs").write_text("struct B { y: i32 }\n")
    (tmp_path / "c.rs").write_text("struct C { z: i32 }\n")
    h = handlers()
    at = {"root": None, "path": str(tmp_path / "a.rs"), "text": "struct A;\n"}
    assert [r["name"] for r in h.find({**at, "name": "C"})] == ["C"]
    assert h.find({**at, "name": "B"}) == []
    ((_, idx),) = h.indexes.items()
    assert not idx.recursive


def test_a_big_text_falls_back_to_the_saved_file(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "MAX_FILE", 1000)
    path = project / "pkg" / "square.py"
    big = "class Unsaved:\n    pass\n" + "# padding\n" * 200
    h = handlers()
    params = {"root": str(project), "path": str(path), "text": big}
    assert h.find({**params, "name": "Unsaved"}) == []  # the buffer was not parsed
    res = h.peek({**params, "name": None, "line": 3})
    assert res["type"]["name"] == "Square"  # the saved file


def test_a_cancelled_scan_stops_and_resumes(project: Path) -> None:
    calls = 0

    def cancelled() -> bool:
        nonlocal calls
        calls += 1
        return calls > 2

    idx = server.Index(str(project))
    with pytest.raises(server.Cancelled):
        idx.refresh(cancelled=cancelled)
    assert idx.scanned == 0.0 and len(idx.files) <= 2  # still due for a rescan
    idx.refresh()
    assert len(idx.files) == 4


def test_a_cancelled_request_does_not_wait_for_the_lock(project: Path) -> None:
    h = server.Handlers(cancelled=lambda: True)
    idx = server.Index(os.path.realpath(project))
    h.indexes[(idx.root, True)] = idx
    idx.lock.acquire()  # another request is scanning
    try:
        with pytest.raises(server.Cancelled):
            h.find({"root": str(project), "path": None, "text": None, "name": "Shape"})
    finally:
        idx.lock.release()


def test_setup_answers_a_cancelled_request_quietly(project: Path) -> None:
    class FakeServer:
        Error = RuntimeError

        def __init__(self) -> None:
            self.methods: dict[str, Any] = {}

        def method(self, name: str) -> Any:
            def deco(fn: Any) -> Any:
                self.methods[name] = fn
                return fn

            return deco

        def cancelled(self) -> bool:
            return True

    srv = FakeServer()
    server.setup(srv)
    params = {"root": str(project), "path": None, "text": None, "name": "Shape", "line": 0}
    assert srv.methods["find"](params) == []
    assert srv.methods["peek"](params) == {"type": None, "others": []}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_a_named_pipe_is_not_opened(project: Path) -> None:
    os.mkfifo(project / "pkg" / "pipe.py")  # opening it would block until a writer comes
    h = handlers()
    found = h.find({"root": str(project), "name": "Shape"})
    assert {os.path.basename(t["path"]) for t in found} == {"shapes.py", "s.go"}


def test_last() -> None:
    assert [server._last(b) for b in ("pkg.Base", "ns::C<int>", "*Other", "Base")] == [
        "Base",
        "C",
        "Other",
        "Base",
    ]


def test_a_symlink_out_of_the_project_is_not_indexed(project: Path, tmp_path: Path) -> None:
    outside = tmp_path.parent / (tmp_path.name + "_out")
    outside.mkdir()
    secret = outside / "secret.py"
    secret.write_text("class Leaked:\n    pass\n")
    try:
        (project / "pkg" / "link.py").symlink_to(secret)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    idx = server.Index(str(project))
    idx.refresh(force=True)
    assert str(secret.resolve()) not in idx.files
    assert not any(name == "Leaked" for _p, _l, syms in idx.symbols({}) for name in _names(syms))


def _names(syms: Any) -> list[str]:
    return [t.name for t in syms.types]


def test_inside_is_a_path_prefix_check_by_folders() -> None:
    root = os.path.realpath(os.path.join(os.sep, "tmp", "proj"))
    assert server.inside(os.path.join(root, "a.py"), root)
    assert not server.inside(root + "2" + os.sep + "a.py", root)  # proj2 is not under proj


def test_a_parser_failure_skips_the_file_and_logs_once(
    project: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real = server.extract

    def flaky(lang: str, src: bytes) -> Any:
        if b"Circle" in src:
            raise RecursionError("boom")
        return real(lang, src)

    monkeypatch.setattr(server, "extract", flaky)
    (project / "pkg" / "second.py").write_text("class Circle2:\n    pass\n")
    (project / "pkg" / "third.py").write_text("class Circle3:\n    pass\n")
    idx = server.Index(str(project))
    with caplog.at_level("WARNING", logger="code_peek"):
        idx.refresh(force=True)
    assert idx.files  # the other files are indexed
    assert len([r for r in caplog.records if r.name == "code_peek"]) == 1


def test_a_path_resolving_out_of_the_project_is_not_indexed(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same without needing symlinks: realpath says a file lives outside the root."""
    secret = tmp_path.parent / (tmp_path.name + "_out") / "secret.py"
    secret.parent.mkdir()
    secret.write_text("class Leaked:\n    pass\n")
    (project / "pkg" / "link.py").write_text("x = 1\n")
    real = os.path.realpath

    def fake(p: str, *a: Any, **k: Any) -> str:
        return str(secret) if os.path.basename(p) == "link.py" else real(p, *a, **k)

    monkeypatch.setattr(server.os.path, "realpath", fake)
    idx = server.Index(str(project))
    idx.refresh(force=True)
    assert str(secret) not in idx.files
    assert idx.files  # the project's own files are there
