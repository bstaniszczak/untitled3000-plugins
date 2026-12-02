"""Types, members, bases, skeletons and methods defined elsewhere, per language."""

from __future__ import annotations

from code_peek.peek_backend.extract import extract


def names(lang: str, src: str) -> list[tuple[str, str, list[str], list[str]]]:
    return [
        (t.kind, t.name, t.bases, [m.name for m in t.members])
        for t in extract(lang, src.encode()).types
    ]


def test_python() -> None:
    src = (
        "class A(Base, mod.Mixin, metaclass=M):\n"
        '    """Doc."""\n    x: int = 1\n    def f(self, a) -> int:\n        return a\n'
        "    @property\n    def g(self):\n        return 2\n    class Inner:\n        pass\n"
        "def outer():\n    class Local(A):\n        pass\n"
    )
    assert names("python", src) == [
        ("class", "A", ["Base", "mod.Mixin"], ["x", "f", "g"]),
        ("class", "Inner", [], []),
        ("class", "Local", ["A"], []),
    ]
    a = extract("python", src.encode()).types[0]
    assert "return a" not in a.skeleton and "def f(self, a) -> int:\n        ..." in a.skeleton
    assert a.members[1].signature == "def f(self, a) -> int" and a.members[1].line == 3


def test_rust() -> None:
    src = (
        "pub struct P<T> { pub x: i32, y: T }\nenum E { A, B(i32) }\n"
        "trait Tr: Clone { fn m(&self) -> i32; fn d(&self) { body() } }\n"
        "impl<T> P<T> { pub fn new(x: i32) -> Self { todo!() } }\n"
        "impl Tr for P<u8> { fn m(&self) -> i32 { 1 } }\n"
    )
    syms = extract("rust", src.encode())
    assert [(t.kind, t.name, t.bases) for t in syms.types] == [
        ("struct", "P", []),
        ("enum", "E", []),
        ("trait", "Tr", ["Clone"]),
    ]
    assert "body()" not in syms.types[2].skeleton and "{ … }" in syms.types[2].skeleton
    attached = [
        (a.type_name, a.member.name if a.member else None, a.implements) for a in syms.attached
    ]
    assert attached == [("P", "new", None), ("P", None, "Tr"), ("P", "m", None)]


def test_go() -> None:
    src = (
        'package m\ntype S struct { Base; *Other; X, Z int `json:"x"`; y string }\n'
        "type I interface { M() int; io.Reader }\ntype ID int\n"
        "func (s *S) M() int { return 1 }\nfunc free() {}\n"
    )
    syms = extract("go", src.encode())
    assert [(t.kind, t.name, t.bases, [m.name for m in t.members]) for t in syms.types] == [
        ("struct", "S", ["Base", "Other"], ["X", "Z", "y"]),
        ("interface", "I", ["io.Reader"], ["M"]),
        ("type", "ID", [], []),
    ]
    assert syms.types[0].skeleton.startswith("type S struct")
    assert [(a.type_name, a.member.name) for a in syms.attached if a.member] == [("S", "M")]


def test_c() -> None:
    src = (
        "struct pt { int x; int *y; };\ntypedef struct { int a[4]; } T;\n"
        "enum color { RED, GREEN };\nstruct pt *p;\n"
    )
    assert names("c", src) == [
        ("struct", "pt", [], ["x", "y"]),
        ("struct", "T", [], ["a"]),
        ("enum", "color", [], ["RED", "GREEN"]),
    ]


def test_cpp() -> None:
    src = (
        "class A : public B, private ns::C<int> {\npublic:\n  A(int x);\n"
        "  int f() const { return 1; }\n  virtual void g() = 0;\n  struct In { int z; };\n"
        "private:\n  int m_;\n};\nvoid A::h() { work(); }\nnamespace n { struct S { int v; }; }\n"
        "template <class T> class V { T t; };\n"
    )
    syms = extract("cpp", src.encode())
    got = {t.name: (t.kind, t.bases, [m.name for m in t.members]) for t in syms.types}
    assert got["A"] == ("class", ["B", "ns::C<int>"], ["A", "f", "g", "m_"])
    assert got["In"] == ("struct", [], ["z"]) and got["S"][0] == "struct" and got["V"][0] == "class"
    a = next(t for t in syms.types if t.name == "A")
    assert "return 1" not in a.skeleton and "int f() const { … }" in a.skeleton
    assert [(x.type_name, x.member.name) for x in syms.attached if x.member] == [("A", "h")]


def test_broken_source_still_gives_what_parses() -> None:
    syms = extract(
        "python", b"class A:\n    def f(self):\n        return (\nclass B(A):\n    pass\n"
    )
    assert "A" in [t.name for t in syms.types]
